"""供应商模型的生效模型事实：能力覆盖 > 对应条目 > 运行时回落（ADR 0015、ADR 0013）。

模型事实（文本的图片输入、结构化输出、最大输出 token；图片的文生图、图生图与参考图上限；视频的可选时长、
分辨率与时长联动约束）记在模型条目上。用户负责的供应商模型可以用能力覆盖整维替换其中任一维度，覆盖优先级最高；
未覆盖的维度取对应条目的值。对应不上条目时：可选时长取按名字推断的时长预设（一个族都匹配不上时为
``[4, 8]``），其余模型事实不加约束（``None``），超出范围由上游拒绝。回落结果只在这里现算，不写入任何字段。

通道事实（视频的输入模式、参考上限、提示词长度上限、音轨形态）的覆盖由
:mod:`lib.custom_provider.capabilities` 与调用通道声明合成，不在本模块。两类维度共用
``CustomProviderModel.capability_overrides`` 这一个稀疏字典，图片与视频的参考图上限共用键名，按媒体类型校验。

ComfyUI 端点的能力从节点绑定推导（ADR 0014），不经过本模块。
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from types import EllipsisType

from arcreel_catalog_core import (
    REASONING_EFFORTS,
    CatalogEntry,
    DecisionFacts,
    DurationConstraints,
    ImageFacts,
    TextFacts,
    VideoFacts,
)
from lib.backends.builtin_endpoints import builtin_model_endpoint, select_provider_endpoint
from lib.backends.decision_backends import clamp_decision_facts, unsupported_decision_input_keys
from lib.backends.providers import decision_defaults
from lib.backends.text_backends.reasoning import text_endpoint
from lib.capabilities.kernel import CapabilitySnapshot, Endpoint, resolve
from lib.capabilities.override_schema import valid_value
from lib.catalog import query as catalog
from lib.custom_provider.duration_presets import infer_supported_durations

logger = logging.getLogger(__name__)

MODEL_FACT_OVERRIDE_KEYS: Mapping[str, frozenset[str]] = {
    "text": frozenset({"image_input", "structured_output", "max_output_tokens", "reasoning_efforts"}),
    "image": frozenset({"text_to_image", "image_to_image", "max_reference_images"}),
    "video": frozenset({"durations", "resolutions", "duration_constraints"}),
    "audio": frozenset(),
    "decision": frozenset(f.name for f in fields(DecisionFacts)),
}

ALL_MODEL_FACT_OVERRIDE_KEYS: frozenset[str] = frozenset().union(*MODEL_FACT_OVERRIDE_KEYS.values())

_BOOL_KEYS = frozenset(
    {
        "image_input",
        "structured_output",
        "text_to_image",
        "image_to_image",
        "video_input",
        "audio_input",
        "document_input",
        "score_confidence",
    }
)
_UNCONSTRAINED_TEXT_ENDPOINT = Endpoint("text", reasoning_efforts=REASONING_EFFORTS)


def model_fact_value_matches(key: str, value: object) -> bool:
    if key in _BOOL_KEYS:
        return isinstance(value, bool)
    if key in ("max_images_per_request", "max_images_per_question", "max_questions_per_request"):
        return type(value) is int and value > 0
    if key == "question_kinds":
        return (
            isinstance(value, list)
            and bool(value)
            and all(v in DecisionFacts.question_kinds for v in value)
            and len(value) == len(set(value))
        )
    return key in ALL_MODEL_FACT_OVERRIDE_KEYS and valid_value(key, value)


_TYPE_NAMES: Mapping[str, str] = {
    "question_kinds": "list[binary | choice | score]",
    "max_questions_per_request": "int > 0",
    "max_images_per_request": "int > 0",
    "max_images_per_question": "int > 0",
    "max_output_tokens": "int > 0",
    "reasoning_efforts": "list[off | low | medium | high | xhigh | max]",
    "max_reference_images": "int >= 0",
    "durations": "list[int > 0]（非空）",
    "resolutions": "list[str]（非空）",
    "duration_constraints": "{by_resolution: {str: list[int > 0]}, with_reference_images: list[int > 0], with_end_frame: list[int > 0]}",
}


def model_fact_type_name(key: str) -> str:
    """模型事实维度期望的值形状，供 422 文案使用。"""
    return "bool" if key in _BOOL_KEYS else _TYPE_NAMES.get(key, "unknown")


def model_fact_overrides(overrides: object | None, media_type: str, *, model_id: str = "") -> dict[str, object]:
    """取覆盖字典里该媒体类型的模型事实维度，丢弃不合法的值（落 warning，不让一条脏配置拖垮执行）。"""
    if not isinstance(overrides, Mapping):
        return {}
    keys = MODEL_FACT_OVERRIDE_KEYS.get(media_type, frozenset())
    applied: dict[str, object] = {}
    for key, value in overrides.items():
        if key not in keys:
            continue
        if not model_fact_value_matches(key, value):
            logger.warning("忽略 %s 的能力覆盖 %s=%r：值不合法，该维度回到条目或回落值", model_id, key, value)
            continue
        applied[key] = value
    return applied


@dataclass(frozen=True)
class TextModelFacts:
    """``None`` 表示这一维不加约束（对应不上条目且没有覆盖）。"""

    image_input: bool | None = None
    structured_output: bool | None = None
    max_output_tokens: int | None = None
    reasoning_efforts: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ImageModelFacts:
    """``None`` 表示这一维不加约束（对应不上条目且没有覆盖）。

    ``max_reference_images`` 是条目记录的参考图上限（``None`` 为未收录，``0`` 为显式不接受）；它与调用通道的
    上限两侧取较小值，见 :func:`lib.backends.image_capabilities.image_reference_limit`。
    """

    text_to_image: bool | None = None
    image_to_image: bool | None = None
    max_reference_images: int | None = None


@dataclass(frozen=True)
class VideoModelFacts:
    """可选时长恒有值（对应不上条目时取按名字推断的预设）；分辨率为 ``None`` 表示不加约束。"""

    durations: tuple[int, ...] = ()
    resolutions: tuple[str, ...] | None = None
    duration_constraints: DurationConstraints = field(default_factory=DurationConstraints)


def model_entry(
    model_id: str, media_type: str, entry_binding: str | None = None, *, pending: CatalogEntry | None = None
) -> CatalogEntry | None:
    """供应商模型对应的条目：先看条目绑定，再按名字现查（ADR 0013）。媒体类型取调用端点。"""
    binding = catalog.binding_key(entry_binding, media_type)
    if pending and binding == pending.key:
        return pending
    matched = catalog.find_entry(model_id, media_type=media_type, binding=binding)
    return pending if pending and matched and pending.key == matched.key else matched


def decision_overridable_keys(endpoint: str | None = None) -> frozenset[str]:
    keys = MODEL_FACT_OVERRIDE_KEYS["decision"]
    if endpoint is None:
        return keys
    return keys - unsupported_decision_input_keys(endpoint)


def decision_fact_overrides(
    overrides: object | None, *, endpoint: str | None = None, model_id: str = ""
) -> dict[str, object]:
    applied = model_fact_overrides(overrides, "decision", model_id=model_id)
    if endpoint is None or not applied:
        return applied
    unsupported = unsupported_decision_input_keys(endpoint)
    if not unsupported:
        return applied
    kept: dict[str, object] = {}
    for key, value in applied.items():
        if key in unsupported:
            logger.warning("忽略 %s 的能力覆盖 %s=%r：端点 %s 不支持该输入", model_id, key, value, endpoint)
            continue
        kept[key] = value
    return kept


def decision_model_facts(
    model_id: str, overrides: object | None, *, endpoint: str, entry_binding: str | None = None
) -> DecisionFacts:
    entry = model_entry(model_id, "decision", entry_binding)
    base = entry.facts if entry and isinstance(entry.facts, DecisionFacts) else decision_defaults(endpoint, model_id)
    merged = catalog.apply_decision_overrides(
        base, decision_fact_overrides(overrides, endpoint=endpoint, model_id=model_id)
    )
    return clamp_decision_facts(merged, endpoint)


def _text_entry_facts(entry: CatalogEntry | None) -> dict[str, object]:
    if entry is not None and isinstance(entry.facts, TextFacts):
        return {
            "image_input": entry.facts.image_input,
            "structured_output": entry.facts.structured_output,
            "max_output_tokens": entry.facts.max_output_tokens,
            "reasoning_efforts": entry.facts.reasoning_efforts,
        }
    return {}


def _resolve_text_endpoint(endpoint: str | Endpoint | None) -> Endpoint:
    if isinstance(endpoint, Endpoint):
        return endpoint
    if isinstance(endpoint, str):
        return text_endpoint(endpoint)
    return _UNCONSTRAINED_TEXT_ENDPOINT


def text_capability_snapshot(
    model_id: str,
    overrides: object | None = None,
    *,
    endpoint: str | Endpoint | None = None,
    entry: CatalogEntry | EllipsisType | None = ...,
    entry_binding: str | None = None,
    official: bool = False,
    provider_id: str = "",
    pending: CatalogEntry | None = None,
    base_facts: Mapping[str, object] | None = None,
) -> CapabilitySnapshot:
    """经纯能力内核求值文本模型的能力快照：端点协议边界 × 模型事实 ⊕ 能力覆盖。"""
    if base_facts is not None:
        facts: Mapping[str, object] = base_facts
    else:
        resolved_entry = model_entry(model_id, "text", entry_binding, pending=pending) if entry is ... else entry
        facts = _text_entry_facts(resolved_entry)
    return resolve(
        _resolve_text_endpoint(endpoint),
        facts=facts,
        overrides=overrides,
        official=official,
        provider_id=provider_id,
        model_id=model_id,
    )


def builtin_text_snapshot_from_view(
    provider_id: str,
    model_id: str,
    view: catalog.ProviderModelView | None,
    *,
    endpoint: str | None = None,
    overrides: object = None,
    official: bool | None = None,
    base_model: catalog.CatalogModel | None = None,
) -> CapabilitySnapshot:
    """内置文本模型的能力快照：按挂接端点协议边界 × 目录条目事实 ⊕ 能力覆盖求值。"""
    entry = view.entry if view is not None else None
    fallback = (view.base_model or view.model) if view is not None else base_model
    base_facts: dict[str, object] | None = None
    if entry is None and fallback is not None:
        caps = set(fallback.capabilities)
        base_facts = {
            "image_input": "vision" in caps,
            "structured_output": "structured_output" in caps,
            "max_output_tokens": fallback.max_output_tokens,
            "reasoning_efforts": (None if fallback.reasoning_efforts is None else tuple(fallback.reasoning_efforts)),
        }
    effective_overrides = view.capability_overrides if view is not None and overrides is None else overrides
    is_official = view.official if official is None and view is not None else bool(official)
    resolved_endpoint = (
        select_provider_endpoint(provider_id, "text", endpoint)
        if endpoint is not None
        else builtin_model_endpoint(provider_id, "text", model_id)
    )
    return text_capability_snapshot(
        model_id,
        effective_overrides,
        endpoint=resolved_endpoint,
        entry=entry,
        official=is_official,
        provider_id=provider_id,
        base_facts=base_facts,
    )


def builtin_text_snapshot(
    provider_id: str,
    model_id: str,
    *,
    endpoint: str | None = None,
    overrides: object = None,
    official: bool | None = None,
    base_model: catalog.CatalogModel | None = None,
) -> CapabilitySnapshot:
    view = catalog.provider_model_view(provider_id, model_id, media_type="text")
    return builtin_text_snapshot_from_view(
        provider_id,
        model_id,
        view,
        endpoint=endpoint,
        overrides=overrides,
        official=official,
        base_model=base_model,
    )


def text_model_facts(
    model_id: str,
    overrides: object | None,
    *,
    endpoint: str | Endpoint | None = None,
    entry_binding: str | None = None,
) -> TextModelFacts:
    """文本供应商模型的生效模型事实：经纯能力内核求值（端点协议边界 × 对应条目 ⊕ 能力覆盖）。"""
    if isinstance(overrides, Mapping):
        text_keys = MODEL_FACT_OVERRIDE_KEYS["text"]
        for key, value in overrides.items():
            if key in text_keys and not model_fact_value_matches(key, value):
                logger.warning("忽略 %s 的能力覆盖 %s=%r：值不合法，该维度回到条目或回落值", model_id, key, value)
    snapshot = text_capability_snapshot(model_id, overrides, endpoint=endpoint, entry_binding=entry_binding)
    image_input = snapshot.effective.get("image_input")
    structured_output = snapshot.effective.get("structured_output")
    max_output_tokens = snapshot.effective.get("max_output_tokens")
    reasoning_efforts = snapshot.effective.get("reasoning_efforts")
    return TextModelFacts(
        image_input=image_input if isinstance(image_input, bool) else None,
        structured_output=structured_output if isinstance(structured_output, bool) else None,
        max_output_tokens=max_output_tokens if isinstance(max_output_tokens, int) else None,
        reasoning_efforts=tuple(reasoning_efforts) if isinstance(reasoning_efforts, tuple) else None,
    )


def image_model_facts(model_id: str, overrides: object | None, *, entry_binding: str | None = None) -> ImageModelFacts:
    """图片供应商模型的生效模型事实（未与调用通道取交集，交集见 :mod:`lib.backends.image_capabilities`）。"""
    applied = model_fact_overrides(overrides, "image", model_id=model_id)
    entry = model_entry(model_id, "image", entry_binding)
    facts = entry.facts if entry is not None and isinstance(entry.facts, ImageFacts) else None
    return ImageModelFacts(
        text_to_image=_bool_fact(applied, "text_to_image", None if facts is None else facts.text_to_image),
        image_to_image=_bool_fact(applied, "image_to_image", None if facts is None else facts.image_to_image),
        max_reference_images=None if facts is None else facts.max_reference_images,
    )


def video_model_facts(model_id: str, overrides: object | None, *, entry_binding: str | None = None) -> VideoModelFacts:
    """视频供应商模型的生效模型事实。

    可选时长：能力覆盖 > 对应条目 > 按名字推断的时长预设（对应不上条目时）。
    """
    applied = model_fact_overrides(overrides, "video", model_id=model_id)
    entry = model_entry(model_id, "video", entry_binding)
    facts = entry.facts if entry is not None and isinstance(entry.facts, VideoFacts) else None

    overridden = applied.get("durations")
    if isinstance(overridden, list):
        durations = tuple(sorted({int(d) for d in overridden}))
    elif facts is not None:
        durations = tuple(facts.durations)
    else:
        durations = tuple(infer_supported_durations(model_id))

    raw_resolutions = applied.get("resolutions")
    if isinstance(raw_resolutions, list):
        resolutions: tuple[str, ...] | None = tuple(str(r).strip() for r in raw_resolutions)
    else:
        resolutions = tuple(facts.resolutions) if facts is not None else None

    raw_constraints = applied.get("duration_constraints")
    if isinstance(raw_constraints, dict):
        constraints = _constraints_from_override(raw_constraints)
    else:
        constraints = facts.duration_constraints if facts is not None else DurationConstraints()
    return VideoModelFacts(durations=durations, resolutions=resolutions, duration_constraints=constraints)


COMFYUI_VIDEO_OVERRIDE_KEYS: frozenset[str] = frozenset({"durations"})


def _bool_fact(applied: Mapping[str, object], key: str, entry_value: bool | None) -> bool | None:
    value = applied.get(key)
    return value if isinstance(value, bool) else entry_value


def _constraints_from_override(raw: Mapping[str, object]) -> DurationConstraints:
    """覆盖里的时长联动约束转成条目同一形状；分辨率键与条目一样按小写比较。"""
    by_resolution_raw = raw.get("by_resolution")
    by_resolution: dict[str, tuple[int, ...]] = {}
    if isinstance(by_resolution_raw, Mapping):
        for res, allowed in by_resolution_raw.items():
            if isinstance(allowed, list):
                by_resolution[str(res).strip().lower()] = tuple(int(d) for d in allowed)
    with_reference_raw = raw.get("with_reference_images")
    with_reference = tuple(int(d) for d in with_reference_raw) if isinstance(with_reference_raw, list) else ()
    end_raw = raw.get("with_end_frame")
    return DurationConstraints(
        by_resolution=by_resolution,
        with_reference_images=with_reference,
        with_end_frame=tuple(int(d) for d in end_raw) if isinstance(end_raw, list) else (),
    )


def matched_entry_summary(model_id: str, media_type: str, entry_binding: str | None = None) -> dict[str, object] | None:
    """供应商模型对应到的条目摘要，供设置页显示「对应到的模型」或「未定价」；对应不上条目时为 ``None``。

    ``priced`` 表示条目有当前代码认得的价目表：为假时这个模型的调用同样记为未定价。
    """
    entry = model_entry(model_id, media_type, entry_binding)
    return entry_summary(entry) if entry is not None else None


def entry_summary(entry: CatalogEntry) -> dict[str, object]:
    """条目摘要：厂商、官方模型名、媒体类型、显示名与是否有价格（见 :func:`matched_entry_summary`）。"""
    return {
        "maker": entry.maker,
        "name": entry.name,
        "media_type": entry.media_type,
        "display_name": entry.display_name,
        "priced": entry.price is not None and entry.price.is_priceable,
    }
