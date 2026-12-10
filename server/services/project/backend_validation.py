"""服务层共享的后端标识与文本推理强度校验。"""

from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError, validate_reasoning_effort
from lib.catalog import query as catalog
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.model_setting_keys import MODEL_SETTING_MEDIA_TYPES
from lib.config.registry import PROVIDER_REGISTRY
from lib.config.resolver import (
    ConfigResolver,
    ProviderModel,
    TextTierKey,
    resolve_text_reasoning_effort_value,
    split_provider_model_pair,
)
from lib.infra.api_errors import BadRequestError, UnprocessableError


def validate_backend_value(value: str, field_name: str) -> None:
    """校验 ``provider/model`` 格式的 backend 字段值。

    只接受 ``provider/model`` 完整形态，provider 部分须是规范 provider id（``PROVIDER_REGISTRY`` 的 key 或 ``custom-`` 前缀）。legacy provider 名
    （``gemini``/``aistudio``/``vertex``/``seedance``）一律拒绝——它们是待清除的历史数据，由一次性项目迁移
    转为规范 id 后即不再被接受（见 ``docs/adr/0001``）。

    额外校验模型目录内登记模型的 ``media_type`` 与 ``field_name``（经 ``MODEL_SETTING_MEDIA_TYPES``）期望的
    一致（如 text 档位字段不接受 video 模型）；只对模型目录内登记的内置模型判定，目录外
    （自定义供应商等）无逐模型能力事实，放行交由供应商 API 把关，不做猜测。

    Raises:
        BadRequestError: 格式不合法、provider 不在注册表中、为 legacy 名、或 media_type 不匹配。
            字段名只进诊断信息，不进面向使用者的摘要。
    """
    if "/" not in value:
        raise BadRequestError("invalid_backend_format").with_diagnostic(f"field: {field_name}")
    provider_id, model_id = value.split("/", 1)
    if provider_id not in PROVIDER_REGISTRY and not provider_id.startswith("custom-"):
        raise BadRequestError("unknown_provider", value=provider_id).with_diagnostic(f"field: {field_name}")
    expected_media_type = MODEL_SETTING_MEDIA_TYPES.get(field_name)
    if expected_media_type is not None:
        model_info = catalog.get_model(provider_id, model_id)
        if model_info is not None and model_info.media_type != expected_media_type:
            raise BadRequestError(
                "backend_media_type_mismatch",
                provider=provider_id,
                model=model_id,
                expected=expected_media_type,
                actual=model_info.media_type,
            ).with_diagnostic(f"field: {field_name}")


def _effective_text_pair(
    settings: Mapping[str, str],
    project: Mapping[str, object] | None,
    tier: TextTierKey,
) -> ProviderModel | None:
    tier_key = f"text_backend_{tier}"
    candidates: list[object] = []
    if project is not None:
        candidates.extend([project.get(tier_key), project.get("default_text_backend")])
    candidates.extend([settings.get(tier_key), settings.get("default_text_backend")])
    for raw in candidates:
        pair = split_provider_model_pair(raw)
        if pair is not None:
            return ProviderModel(*pair)
    return None


async def validate_text_tier_reasoning_efforts(
    session: AsyncSession,
    *,
    settings: Mapping[str, str],
    project: Mapping[str, object] | None = None,
    tiers: tuple[TextTierKey, ...] = ("simple", "complex"),
) -> None:
    """按统一能力求值校验全局/项目文本任务档位的生效推理强度；已知不支持或端点不可表达时 422 拒收。"""
    from lib.db import async_session_factory
    from lib.video_runtime.text import inspect_text_model_capabilities

    resolver = ConfigResolver(async_session_factory, _bound_session=session)
    for tier in tiers:
        try:
            effort = resolve_text_reasoning_effort_value(project, settings, tier)
        except ValueError as exc:
            key = f"text_reasoning_effort_{tier}"
            value = (project or {}).get(key) or settings.get(key)
            raise UnprocessableError("reasoning_effort_invalid", value=value) from exc
        if effort is None:
            continue
        selected = _effective_text_pair(settings, project, tier)
        try:
            caps = await inspect_text_model_capabilities(resolver, selected, allow_default_fallback=True)
            validate_reasoning_effort(
                effort,
                endpoint=caps.endpoint,
                snapshot=caps.snapshot,
                provider=caps.provider_id,
                model=caps.model_id,
            )
        except UnsupportedReasoningEffortError as exc:
            raise UnprocessableError(exc.code, **exc.params) from exc
        except ModelNotInCatalogError:
            raise
        except ValueError:
            continue
