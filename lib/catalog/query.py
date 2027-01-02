"""目录查询：模型级信息的唯一读入口。

模型的显示名、媒体类型、能力、可选时长与分辨率、最大输出 token、价格，以及供应商在某媒体类型下的
默认模型，一律经这里读取。注册表（``lib.config.registry``）只登记供应商一级的代码事实（凭证形态、调用通道、
默认地址、并发默认），不含模型。

模型清单、条目事实与默认模型取自合成后的目录（``lib.catalog.composition``）：官方数据是随代码打包的出厂快照
（``arcreel-catalog-data``，加载时过 ``arcreel_catalog_core`` 的实例侧校验）与官方同步取回的数据
（``lib.catalog.official_sync``）中较新的一份，用户修改的条目副本整条替换官方条目。
价格是条目的价目表，见 :func:`provider_model_price`。
生命周期（可用、即将下线、已下线）按当天日期计算（:func:`lib.catalog.lifecycle.entry_lifecycle`），排序缓存按 UTC 日期更新：已下线的模型仍在
清单里（:func:`list_models` 标 ``hidden``），但不作默认模型（:func:`default_model`），也不能调用（:func:`callable_model_view`）。
应用版本低于最低应用版本的官方收录模型不进清单，只经 :func:`version_gated_models` 供设置页列出（ADR 0013）。
供应商模型一级的查询返回目录自己的值对象（:class:`CatalogModel`、:class:`CatalogSearchHit`）；按名字对应条目的
:func:`find_entry` 返回 ``arcreel_catalog_core`` 的 ``CatalogEntry``，调用方要的正是条目本身的键、事实与价目表。
"""

import contextlib
import logging
import re
import threading
from collections.abc import Generator, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Literal, assert_never

import arcreel_catalog_data
from packaging.version import InvalidVersion, Version

from arcreel_catalog_core import (
    CATALOG_FILENAME,
    MANIFEST_FILENAME,
    MEDIA_TYPES,
    AudioFacts,
    CatalogData,
    CatalogEntry,
    DecisionFacts,
    EntryKey,
    ImageFacts,
    MediaType,
    PriceTable,
    TextFacts,
    VideoFacts,
    load_catalog,
    normalize_model_name,
    provider_endpoint_options,
)
from lib.app_version import app_version
from lib.backends.providers import decision_defaults
from lib.catalog import lifecycle
from lib.catalog.composition import ComposedCatalog, EntrySource, compose_catalog, merge_official
from lib.catalog.entry_matching import EntryMatchIndex
from lib.catalog.errors import ModelDiscontinuedError, ModelNotInCatalogError
from lib.catalog.lifecycle import AVAILABLE, Lifecycle, entry_lifecycle
from lib.catalog.reload_order import LatestReadWins

logger = logging.getLogger(__name__)

ModelCapability = Literal[
    "decision",
    "text_generation",
    "structured_output",
    "vision",
    "text_to_image",
    "image_to_image",
    "text_to_speech",
]

_LEGACY_MODEL_KEYS: Mapping[tuple[str, str, str], str] = {
    ("kling", "kling-v3", "image"): "kling-v3-image",
    ("kling", "kling-v3-omni", "image"): "kling-v3-omni-image",
    ("kling", "kling-4.0", "image"): "kling-4.0-image",
}


@dataclass(frozen=True)
class CatalogModel:
    """供应商名下一个模型键在目录中的信息：模型条目的事实，加上这个供应商模型自己的事实。

    条目事实：``display_name``、``media_type``、``capabilities``、可选时长与时长约束、
    ``resolutions``、``max_output_tokens``、``max_reference_images``（图片与视频的参考图上限，``None`` 为未收录）、``hidden``（条目已下线，不出现在候选里，按当天日期现算）。供应商模型事实：
    ``default``（这个供应商在该媒体类型下的默认模型；已下线时为假）、``api_model_name``（发给供应商的模型名，``None``
    时用模型键）。价格不在这里，经 :func:`provider_model_price` 取。

    字段名与顺序即设置接口里模型信息的序列化形状（``dataclasses.asdict``）。
    """

    display_name: str
    media_type: str
    capabilities: list[ModelCapability]
    default: bool = False
    supported_durations: list[int] = field(default_factory=list)
    duration_resolution_constraints: dict[str, list[int]] = field(default_factory=dict)
    reference_image_durations: list[int] = field(default_factory=list)
    end_frame_durations: list[int] = field(default_factory=list)
    resolutions: list[str] = field(default_factory=list)
    hidden: bool = False
    api_model_name: str | None = None
    max_output_tokens: int | None = None
    max_reference_images: int | None = None
    reasoning_efforts: list[str] | None = None
    agent_protocols: list[str] | None = None
    default_agent_protocol: str | None = None
    decision: DecisionFacts | None = None


class CatalogRuntime:
    """Owns the catalog snapshot cache, official sync overlay, user overlays, and derived indexes."""

    def __init__(self, *, snapshot_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._snapshot_dir = snapshot_dir
        self._snapshot_cache: CatalogData | None = None
        self._synced: CatalogData | None = None
        self._official_cache: tuple[CatalogData, CatalogData, CatalogData] | None = None
        self._user_added: tuple[UserAddedModel, ...] = ()
        self._user_added_revision: int = 0
        self._user_entries: tuple[tuple[CatalogEntry, ...], frozenset[EntryKey]] = ((), frozenset())
        self.user_entries_reloads = LatestReadWins()
        self.user_added_reloads = LatestReadWins()
        self._composed_cache: tuple[CatalogData, ComposedCatalog] | None = None
        self._ranked: dict[str, _ProviderIndex] = {}
        self._ranked_day: date | None = None
        self._index_cache: tuple[CatalogData, str, dict[str, _ProviderIndex]] | None = None

    def factory_snapshot(self) -> CatalogData:
        with self._lock:
            if self._snapshot_cache is None:
                if self._snapshot_dir is None:
                    manifest = arcreel_catalog_data.read_manifest_bytes()
                    data = arcreel_catalog_data.read_catalog_bytes()
                else:
                    manifest = (self._snapshot_dir / MANIFEST_FILENAME).read_bytes()
                    data = (self._snapshot_dir / CATALOG_FILENAME).read_bytes()
                self._snapshot_cache = load_catalog(manifest, data)
            return self._snapshot_cache

    def install_synced_data(self, data: CatalogData | None) -> None:
        with self._lock:
            self._synced = data
            self._official_cache = None
            self._composed_cache = None
            self._index_cache = None

    def synced_data(self) -> CatalogData | None:
        with self._lock:
            return self._synced

    def official_data(self, snapshot: CatalogData) -> CatalogData:
        with self._lock:
            synced = self._synced
            if synced is None:
                return snapshot
            if (
                self._official_cache is None
                or self._official_cache[0] is not snapshot
                or self._official_cache[1] is not synced
            ):
                self._official_cache = (snapshot, synced, merge_official(snapshot, synced))
            return self._official_cache[2]

    def install_user_added_models(self, models: Iterable[UserAddedModel]) -> None:
        with self._lock:
            self._user_added = tuple(models)
            self._user_added_revision += 1
            self._index_cache = None

    def user_added_revision(self) -> int:
        with self._lock:
            return self._user_added_revision

    def install_user_entries(self, entries: Iterable[CatalogEntry], created: Iterable[EntryKey] = ()) -> None:
        with self._lock:
            self._user_entries = (tuple(entries), frozenset(created))
            self._composed_cache = None
            self._index_cache = None

    def composed_catalog(self, official: CatalogData) -> ComposedCatalog:
        with self._lock:
            if self._composed_cache is None or self._composed_cache[0] is not official:
                self._composed_cache = (official, compose_catalog(official, *self._user_entries))
            return self._composed_cache[1]

    def provider_index(self, data: CatalogData, current_version: str, provider_id: str) -> _ProviderIndex | None:
        with self._lock:
            if self._index_cache is None or self._index_cache[0] is not data or self._index_cache[1] != current_version:
                if not self._user_added:
                    built = _cached_pure_index(data, current_version)
                else:
                    built = _build_index(data, self._user_added, current_version)
                self._index_cache = (data, current_version, built)
                self._ranked.clear()
            today = lifecycle.utc_today()
            if today != self._ranked_day:
                self._ranked.clear()
                self._ranked_day = today
            provider = self._index_cache[2].get(provider_id)
            if provider is not None and provider_id not in self._ranked:
                self._ranked[provider_id] = _rank_provider(provider, today)
            return self._ranked.get(provider_id)


_PURE_INDEX_LOCK = threading.RLock()
_PURE_INDEX_CACHE: list[tuple[CatalogData, str, dict[str, _ProviderIndex]]] = []
_PURE_INDEX_CACHE_MAX = 2


def _cached_pure_index(data: CatalogData, current_version: str) -> dict[str, _ProviderIndex]:
    """Immutable index cache for pure (zero user-added models) CatalogData instances."""
    with _PURE_INDEX_LOCK:
        for idx, (cached_data, cached_version, built) in enumerate(_PURE_INDEX_CACHE):
            if cached_data is data and cached_version == current_version:
                if idx != 0:
                    _PURE_INDEX_CACHE.insert(0, _PURE_INDEX_CACHE.pop(idx))
                return built
    built = _build_index(data, (), current_version)
    with _PURE_INDEX_LOCK:
        for cached_data, cached_version, existing in _PURE_INDEX_CACHE:
            if cached_data is data and cached_version == current_version:
                return existing
        _PURE_INDEX_CACHE.insert(0, (data, current_version, built))
        del _PURE_INDEX_CACHE[_PURE_INDEX_CACHE_MAX:]
    return built


from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container

_CATALOG_RUNTIME_SLOT = "catalog"


def get_catalog_runtime() -> CatalogRuntime:
    """Return the active :class:`CatalogRuntime` container."""
    return get_runtime_container(_CATALOG_RUNTIME_SLOT, CatalogRuntime)


@contextlib.contextmanager
def bind_catalog_runtime(runtime: CatalogRuntime | None = None) -> Generator[CatalogRuntime]:
    """Bind an isolated :class:`CatalogRuntime` for the duration of the block."""
    next_runtime = runtime if runtime is not None else CatalogRuntime()
    with bind_runtime_containers({_CATALOG_RUNTIME_SLOT: next_runtime}):
        yield next_runtime


def factory_snapshot() -> CatalogData:
    """随代码打包的出厂快照，按当前生命周期容器只读一次。快照无法通过校验时抛 ``CatalogFormatError``。"""
    return get_catalog_runtime().factory_snapshot()


def install_synced_data(data: CatalogData | None) -> None:
    """换上官方同步取回的数据，之后的查询读它与出厂快照合成的官方数据（:func:`merge_official`）。

    应用启动时装入已存的数据，每次同步应用新数据集之后再装入；整份替换，读点要么看到旧数据、要么看到新数据。
    """
    get_catalog_runtime().install_synced_data(data)


def synced_data() -> CatalogData | None:
    """已装入的官方同步数据；没有同步过、或存的数据读不进来时为 ``None``。"""
    return get_catalog_runtime().synced_data()


def official_data() -> CatalogData:
    """官方数据：出厂快照与官方同步中数据集版本较新的一份，保留另一份独有的条目；没有同步数据时即出厂快照。"""
    return get_catalog_runtime().official_data(factory_snapshot())


def _effective_provider_resolutions(
    facts_resolutions: tuple[str, ...], provider_resolutions: tuple[str, ...] | None
) -> list[str]:
    if provider_resolutions is None:
        return list(facts_resolutions)
    if not facts_resolutions:
        return list(provider_resolutions)
    allowed_cf = {res.casefold() for res in facts_resolutions}
    return [res for res in provider_resolutions if res.casefold() in allowed_cf]


def _narrow_price_table(price: PriceTable, resolutions: tuple[str, ...]) -> PriceTable:
    """按供应商模型收窄后的分辨率裁剪价目表中未开放档位的报价行，避免未确认渠道按共享条目费率定价。"""
    allowed_cf = {res.casefold() for res in resolutions}
    narrowed_meters = []
    changed = False
    for meter in price.meters:
        if "resolution" not in meter.dims:
            narrowed_meters.append(meter)
            continue
        rows = tuple(
            row
            for row in meter.rows
            if not isinstance(row.when.get("resolution"), str) or str(row.when["resolution"]).casefold() in allowed_cf
        )
        defaults = dict(meter.defaults)
        default_res = defaults.get("resolution")
        if isinstance(default_res, str) and default_res.casefold() not in allowed_cf:
            defaults.pop("resolution", None)
        if len(rows) != len(meter.rows) or defaults != dict(meter.defaults):
            changed = True
            narrowed_meters.append(replace(meter, rows=rows, defaults=defaults))
        else:
            narrowed_meters.append(meter)
    return replace(price, meters=tuple(narrowed_meters)) if changed else price


def _effective_price(entry: CatalogEntry | None, provider_resolutions: tuple[str, ...] | None) -> PriceTable | None:
    price = entry.price if entry is not None else None
    if price is not None and provider_resolutions is not None:
        return _narrow_price_table(price, provider_resolutions)
    return price


def _to_catalog_model(
    entry: CatalogEntry,
    api_model_name: str,
    key: str,
    *,
    provider_resolutions: tuple[str, ...] | None = None,
    agent_protocols: tuple[str, ...] | None = None,
    default_agent_protocol: str | None = None,
) -> CatalogModel:
    capabilities: list[ModelCapability] = []
    durations: list[int] = []
    by_resolution: dict[str, list[int]] = {}
    reference_durations: list[int] = []
    end_frame_durations: list[int] = []
    resolutions: list[str] = []
    max_output_tokens: int | None = None
    max_reference_images: int | None = None
    reasoning_efforts: list[str] | None = None
    model_protocols: list[str] | None = []
    decision = None
    facts = entry.facts
    match facts:
        case TextFacts():
            model_protocols = None if agent_protocols is None else list(agent_protocols)
            capabilities.append("text_generation")
            if facts.structured_output:
                capabilities.append("structured_output")
            if facts.image_input:
                capabilities.append("vision")
            max_output_tokens = facts.max_output_tokens
            reasoning_efforts = None if facts.reasoning_efforts is None else list(facts.reasoning_efforts)
        case ImageFacts():
            if facts.text_to_image:
                capabilities.append("text_to_image")
            if facts.image_to_image:
                capabilities.append("image_to_image")
            resolutions = _effective_provider_resolutions(facts.resolutions, provider_resolutions)
            max_reference_images = facts.max_reference_images
        case VideoFacts():
            max_reference_images = facts.max_reference_images
            durations = list(facts.durations)
            resolutions = _effective_provider_resolutions(facts.resolutions, provider_resolutions)
            constraints = facts.duration_constraints
            allowed_resolutions = {res.casefold() for res in resolutions} if provider_resolutions is not None else None
            by_resolution = {
                res: list(allowed)
                for res, allowed in constraints.by_resolution.items()
                if allowed_resolutions is None or res.casefold() in allowed_resolutions
            }
            reference_durations = list(constraints.with_reference_images)
            end_frame_durations = list(constraints.with_end_frame)
        case DecisionFacts():
            capabilities.append("decision")
            resolutions = _effective_provider_resolutions(facts.resolutions, provider_resolutions)
            decision = replace(facts, resolutions=tuple(resolutions))
        case AudioFacts():
            capabilities.append("text_to_speech")
        case _:
            assert_never(facts)
    return CatalogModel(
        display_name=entry.display_name,
        decision=decision,
        media_type=entry.media_type,
        capabilities=capabilities,
        supported_durations=durations,
        duration_resolution_constraints=by_resolution,
        reference_image_durations=reference_durations,
        end_frame_durations=end_frame_durations,
        resolutions=resolutions,
        api_model_name=None if key == api_model_name else api_model_name,
        max_output_tokens=max_output_tokens,
        max_reference_images=max_reference_images,
        reasoning_efforts=reasoning_efforts,
        agent_protocols=model_protocols,
        default_agent_protocol=default_agent_protocol if entry.media_type == "text" else None,
    )


def _unmatched_catalog_model(user: UserAddedModel) -> CatalogModel:
    """对应不上条目的用户添加模型：只知道媒体类型，模型事实按运行时回落（ADR 0015）。

    文本与音频只有基本能力；图片的文生图与图生图不加约束；视频的可选时长取装入时给出的回落时长。
    """
    model_id, media_type = user.model_id, user.media_type
    match media_type:
        case "text":
            return CatalogModel(display_name=model_id, media_type=media_type, capabilities=["text_generation"])
        case "image":
            return CatalogModel(
                display_name=model_id,
                media_type=media_type,
                capabilities=["text_to_image", "image_to_image"],
                agent_protocols=[],
            )
        case "video":
            return CatalogModel(
                display_name=model_id,
                media_type=media_type,
                capabilities=[],
                supported_durations=list(user.fallback_durations),
                agent_protocols=[],
            )
        case "decision":
            options = provider_endpoint_options(user.provider_id, media_type)
            endpoint = user.endpoint or (options.default if options else None)
            decision = decision_defaults(endpoint, model_id) if endpoint else DecisionFacts()
            return CatalogModel(
                display_name=model_id,
                media_type=media_type,
                capabilities=["decision"],
                agent_protocols=[],
                decision=decision,
                resolutions=list(decision.resolutions),
            )
        case "audio":
            return CatalogModel(
                display_name=model_id, media_type=media_type, capabilities=["text_to_speech"], agent_protocols=[]
            )
        case _:
            assert_never(media_type)


@dataclass(frozen=True)
class UserAddedModel:
    """内置供应商下用户添加的供应商模型，数据来自内置供应商模型表。

    ``model_id`` 是 API 模型名，也是设置里引用它的模型键；``entry_binding`` 是「模型厂商/官方模型名」。
    ``fallback_durations`` 是对应不上条目的视频模型在运行时回落的可选时长（按名字推断的时长预设），由装入方给出。
    ``capability_overrides`` 是用户的能力覆盖（ADR 0015），装入方已按媒体类型滤掉不合法的键值：模型事实维度
    在这里整维替换目录信息，通道事实维度经 :func:`user_added_capability_overrides` 交给调用通道一侧合并。
    ``endpoint`` 是用户为它选的内置调用端点，``None`` 表示没有记下（装配取供应商在这个媒体类型下的默认端点）。
    """

    provider_id: str
    model_id: str
    media_type: MediaType
    multiplier: float = 1.0
    entry_binding: str | None = None
    fallback_durations: tuple[int, ...] = ()
    capability_overrides: Mapping[str, object] = field(default_factory=dict)
    endpoint: str | None = None


@dataclass(frozen=True)
class _IndexedModel:
    """索引里的一个供应商模型：对外的目录信息，加上它对应的条目（对应不上时为 ``None``）与供应商模型倍率。

    ``base_model`` 是未叠加能力覆盖的目录信息（条目的值或运行时回落）；只有用户添加的模型带覆盖，其余与 ``model`` 相同。
    """

    model: CatalogModel
    entry: CatalogEntry | None
    multiplier: float
    api_model_name: str
    official: bool
    base_model: CatalogModel | None = None
    capability_overrides: Mapping[str, object] = field(default_factory=dict)
    endpoint: str | None = None
    min_app_version: str | None = None
    provider_resolutions: tuple[str, ...] | None = None


@dataclass(frozen=True)
class _ProviderIndex:
    """一个供应商的索引：``models`` 是清单（可作候选、默认与调用的模型，官方收录在前、用户添加在后）；
    ``version_gated`` 是应用版本不满足最低应用版本的官方收录模型，按清单顺序，只供设置页列出。"""

    models: dict[str, _IndexedModel]
    version_gated: dict[str, _IndexedModel]
    revision: object = field(default_factory=object, compare=False, repr=False)


def meets_min_app_version(required: str | None, current: str) -> bool:
    """应用版本 ``current`` 是否达到供应商模型标注的最低应用版本；没有标注时总是满足。

    任一侧判不出高低时视为不满足：宁可不启用，也不让旧实例调用它的调用通道不会编码的模型。
    """
    if required is None:
        return True
    try:
        return Version(current) >= Version(required)
    except InvalidVersion:
        return False


def _official_models(data: CatalogData, provider_id: str, current_version: str) -> _ProviderIndex:
    listing = data.builtin_providers[provider_id]
    models: dict[str, _IndexedModel] = {}
    version_gated: dict[str, _IndexedModel] = {}
    for model in listing.models:
        entry = data.entry_of(model)
        if entry is None:
            logger.warning(
                "内置供应商 %s 的模型 %s 引用不到条目 %s，已跳过", provider_id, model.api_model_name, model.entry
            )
            continue
        key = _LEGACY_MODEL_KEYS.get((provider_id, model.api_model_name, entry.media_type), model.api_model_name)
        if key in models or key in version_gated:
            logger.warning("内置供应商 %s 的模型键 %s 重复，已跳过后一个", provider_id, key)
            continue
        callable_here = meets_min_app_version(model.min_app_version, current_version)
        (models if callable_here else version_gated)[key] = _IndexedModel(
            _to_catalog_model(
                entry,
                model.api_model_name,
                key,
                provider_resolutions=model.resolutions,
                agent_protocols=model.agent_protocols,
                default_agent_protocol=model.default_agent_protocol,
            ),
            entry,
            model.multiplier,
            model.api_model_name,
            official=True,
            endpoint=model.endpoint,
            min_app_version=model.min_app_version,
            provider_resolutions=model.resolutions,
        )
    return _ProviderIndex(models, version_gated)


_VERSION = re.compile(r"(?<!\d)\d{1,3}(?!\d)(?:[.-]\d{1,3}(?!\d))*")
_SPECIALIZED = re.compile(
    r"(?:^|[-_.])(?:preview|beta|alpha|exp|healthcare|codex|deep-research|audio|realtime|search|edit|pro-theta)(?=$|[-_.])"
)
_LIGHT = re.compile(r"(?:^|[-_.])(?:mini|lite|nano|turbo)(?=$|[-_.])")


def _rank_provider(provider: _ProviderIndex, today: date) -> _ProviderIndex:
    """仅为可见的官方清单排名。版本受限的模型单列，用户添加的模型按原顺序附后。"""
    official = {key: item for key, item in provider.models.items() if item.official}
    # 同系列仅旧版有日期时，未标日期的新主版本可按版本号参与比较。
    latest: dict[tuple[str, str], tuple[int, int]] = {}
    ranks = {}
    for key, item in official.items():
        entry = item.entry
        assert entry is not None
        state = entry_lifecycle(entry, today)
        health = 2 if state.discontinued else int(entry.shutdown_date is not None or entry.successor is not None)
        name = key.lower()
        match = _VERSION.search(name) or _VERSION.search(entry.name.lower())
        version = tuple(map(int, re.split(r"[.-]", match[0]))) if match else ()
        family = (entry.media_type, match.string[: match.start()] if match else name)
        special = _SPECIALIZED.search(name)
        tier = 2 if special else int(bool(_LIGHT.search(name)))
        released = entry.release_date
        # 专用变体晚于同名通用版发布时，以通用版的发布日期比较，避免专用版抢占首位。
        if special and released:
            base = official.get(key[: special.start()])
            if base and base.entry and base.entry.release_date:
                released = min(released, base.entry.release_date)
        ordinal = released.toordinal() if released else 0
        if ordinal and version and not health:
            latest[family] = max(latest.get(family, (0, 0)), (version[0], ordinal))
        ranks[key] = health, ordinal, version, tier, family

    def rank(key: str) -> tuple[int, int, tuple[int, ...], int]:
        health, ordinal, version, tier, family = ranks[key]
        if not ordinal and version and family in latest and version[0] > latest[family][0]:
            ordinal = latest[family][1]
        return -health, ordinal, version, -tier

    models = {}
    selected: set[str] = set()
    # 稳定排序，同分时沿用目录顺序。排名与默认标记共享同一份结果。
    for key in sorted(official, key=rank, reverse=True):
        item = official[key]
        media = item.model.media_type
        if media not in selected and ranks[key][0] < 2:
            selected.add(media)
            item = replace(item, model=replace(item.model, default=True))
        models[key] = item
    models.update((key, item) for key, item in provider.models.items() if not item.official)
    return _ProviderIndex(models, provider.version_gated)


def _toggle(capabilities: list[ModelCapability], capability: ModelCapability, value: object) -> list[ModelCapability]:
    if not isinstance(value, bool):
        return capabilities
    kept: list[ModelCapability] = [c for c in capabilities if c != capability]
    if value:
        kept.append(capability)
    return kept


def apply_decision_overrides(facts: DecisionFacts, overrides: Mapping[str, object]) -> DecisionFacts:
    return replace(facts, **{k: tuple(v) if isinstance(v, list) else v for k, v in overrides.items()})


def _with_model_fact_overrides(model: CatalogModel, overrides: Mapping[str, object]) -> CatalogModel:
    """把能力覆盖里的模型事实维度整维替换进目录信息（ADR 0015）。值已由装入方校验过形状。"""
    if model.decision is not None:
        decision = apply_decision_overrides(model.decision, overrides)
        return replace(model, decision=decision, resolutions=list(decision.resolutions))
    capabilities = list(model.capabilities)
    capabilities = _toggle(capabilities, "vision", overrides.get("image_input"))
    capabilities = _toggle(capabilities, "structured_output", overrides.get("structured_output"))
    capabilities = _toggle(capabilities, "text_to_image", overrides.get("text_to_image"))
    capabilities = _toggle(capabilities, "image_to_image", overrides.get("image_to_image"))
    max_output_tokens = overrides.get("max_output_tokens")
    reasoning_efforts = overrides.get("reasoning_efforts")
    durations = overrides.get("durations")
    resolutions = overrides.get("resolutions")
    constraints = overrides.get("duration_constraints")
    by_resolution = model.duration_resolution_constraints
    reference_durations = model.reference_image_durations
    end_frame_durations = model.end_frame_durations
    if isinstance(constraints, Mapping):
        raw_by_resolution = constraints.get("by_resolution")
        raw_reference = constraints.get("with_reference_images")
        raw_end_frame = constraints.get("with_end_frame")
        by_resolution = (
            {str(res).strip().lower(): [int(d) for d in allowed] for res, allowed in raw_by_resolution.items()}
            if isinstance(raw_by_resolution, Mapping)
            else {}
        )
        reference_durations = [int(d) for d in raw_reference] if isinstance(raw_reference, list) else []
        end_frame_durations = [int(d) for d in raw_end_frame] if isinstance(raw_end_frame, list) else []
    return replace(
        model,
        capabilities=capabilities,
        max_output_tokens=max_output_tokens if isinstance(max_output_tokens, int) else model.max_output_tokens,
        reasoning_efforts=(
            [str(level) for level in reasoning_efforts]
            if isinstance(reasoning_efforts, (list, tuple))
            else model.reasoning_efforts
        ),
        supported_durations=(
            sorted({int(d) for d in durations}) if isinstance(durations, list) else model.supported_durations
        ),
        resolutions=[str(r).strip() for r in resolutions] if isinstance(resolutions, list) else model.resolutions,
        duration_resolution_constraints=by_resolution,
        reference_image_durations=reference_durations,
        end_frame_durations=end_frame_durations,
    )


def _user_added_model(entry_index: EntryMatchIndex, user: UserAddedModel) -> _IndexedModel:
    binding = binding_key(user.entry_binding, user.media_type)
    entry = entry_index.match(user.model_id, media_type=user.media_type, binding=binding)
    base = (
        _to_catalog_model(entry, user.model_id, user.model_id) if entry is not None else _unmatched_catalog_model(user)
    )
    model = _with_model_fact_overrides(base, user.capability_overrides) if user.capability_overrides else base
    return _IndexedModel(
        model,
        entry,
        user.multiplier,
        user.model_id,
        official=False,
        base_model=base,
        capability_overrides=user.capability_overrides,
        endpoint=user.endpoint,
    )


def _build_index(
    data: CatalogData, user_models: tuple[UserAddedModel, ...], current_version: str
) -> dict[str, _ProviderIndex]:
    index = {
        provider_id: _official_models(data, provider_id, current_version) for provider_id in data.builtin_providers
    }
    if user_models:
        entry_index = EntryMatchIndex.from_entries(data.entries)
        for user in user_models:
            provider = index.setdefault(user.provider_id, _ProviderIndex({}, {}))
            if user.model_id not in provider.models:
                provider.models[user.model_id] = _user_added_model(entry_index, user)
                provider.version_gated.pop(user.model_id, None)
    return index


def install_user_added_models(models: Iterable[UserAddedModel]) -> None:
    """换上内置供应商下用户添加的模型，之后的查询把它们并进各自供应商的模型清单。

    应用启动时与每次写入内置供应商模型表之后由写入方调用。读目录的代码（生成 worker、Agent 会话的工具、
    接口）都跑在应用进程里，进程内替换即对全部读点生效。
    """
    get_catalog_runtime().install_user_added_models(models)


def install_user_entries(entries: Iterable[CatalogEntry], created: Iterable[EntryKey] = ()) -> None:
    """换上用户修改的条目副本，之后的查询（门面、能力、计价、按名字对应条目、搜索）都读合成后的条目。

    应用启动时与每次写入用户条目表之后由写入方调用；与 :func:`install_user_added_models` 同理，全部读点都在
    应用进程里，进程内替换即对全部读点生效。``created`` 是其中用户新建的条目身份。
    """
    get_catalog_runtime().install_user_entries(entries, created)


def composed_catalog() -> ComposedCatalog:
    """合成后的目录：官方数据加上用户修改的条目副本。"""
    return get_catalog_runtime().composed_catalog(official_data())


def catalog_data() -> CatalogData:
    """运行时读的目录数据（合成后）。"""
    return composed_catalog().data


def entry_source(key: EntryKey) -> EntrySource:
    """条目由谁维护：跟随官方、用户改过，或官方没有、由用户填写。"""
    return composed_catalog().source_of(key)


def official_entry(key: EntryKey) -> CatalogEntry | None:
    """官方数据里这个身份的条目，用于显示官方值与恢复官方数据；用户新建的条目没有。"""
    return composed_catalog().official_entry(key)


def get_entry(key: EntryKey) -> CatalogEntry | None:
    """按身份取合成后的条目；目录里没有时为 ``None``。"""
    return composed_catalog().entry_index.get(key)


def _provider_index(provider_id: str) -> _ProviderIndex | None:
    return get_catalog_runtime().provider_index(catalog_data(), app_version(), provider_id)


def _indexed_models(provider_id: str) -> dict[str, _IndexedModel]:
    provider = _provider_index(provider_id)
    return provider.models if provider is not None else {}


def _copy_catalog_model(
    model: CatalogModel, *, hidden: bool | None = None, default: bool | None = None
) -> CatalogModel:
    """Return a copy of *model* with detached mutable collection fields so callers cannot mutate shared index data."""
    return replace(
        model,
        capabilities=list(model.capabilities),
        supported_durations=list(model.supported_durations),
        duration_resolution_constraints={k: list(v) for k, v in model.duration_resolution_constraints.items()},
        reference_image_durations=list(model.reference_image_durations),
        end_frame_durations=list(model.end_frame_durations),
        resolutions=list(model.resolutions),
        reasoning_efforts=list(model.reasoning_efforts) if model.reasoning_efforts is not None else None,
        agent_protocols=list(model.agent_protocols) if model.agent_protocols is not None else None,
        hidden=model.hidden if hidden is None else hidden,
        default=model.default if default is None else default,
    )


def _current_model(indexed: _IndexedModel) -> CatalogModel:
    """索引项在今天的目录信息：条目已下线时标 ``hidden``、去掉默认标记。索引里缓存的是与日期无关的部分。"""
    if not entry_lifecycle(indexed.entry).discontinued:
        return _copy_catalog_model(indexed.model)
    return _copy_catalog_model(indexed.model, hidden=True, default=False)


def _indexed_model(provider_id: str, model_id: str, media_type: str | None) -> _IndexedModel | None:
    """按供应商与模型键取索引项；给了 ``media_type`` 时，模型不是这一媒体类型也视为不存在。"""
    indexed = _indexed_models(provider_id).get(model_id)
    if indexed is None or media_type not in (None, indexed.model.media_type):
        return None
    return indexed


def get_model(provider_id: str, model_id: str, *, media_type: str | None = None) -> CatalogModel | None:
    """按供应商与模型键取目录信息；供应商或模型不在目录中时返回 ``None``。

    给了 ``media_type`` 时，模型不是这一媒体类型也返回 ``None``：调用方要的是「这个供应商的这类模型」，
    模型键引用到别的媒体类型与不在清单里同样不可用。
    """
    indexed = _indexed_model(provider_id, model_id, media_type)
    return _current_model(indexed) if indexed is not None else None


def _discontinued_error(provider_id: str, model_id: str, media_type: str, state: Lifecycle) -> ModelDiscontinuedError:
    return ModelDiscontinuedError(
        provider_id=provider_id,
        model_id=model_id,
        media_type=media_type,
        shutdown_date=state.shutdown_date.isoformat() if state.shutdown_date is not None else None,
        successor=state.successor,
    )


def require_listed(provider_id: str, model_id: str, media_type: str) -> CatalogModel:
    """内置供应商模型在该供应商这一媒体类型的清单里时返回它的目录信息，否则抛 :class:`ModelNotInCatalogError`；不看生命周期。

    供续跑已提交给厂商的任务使用：只轮询厂商侧已存在的任务、不发起新调用，模型已下线也照常取回结果。新调用一律经
    :func:`callable_model_view`。
    """
    indexed = _indexed_model(provider_id, model_id, media_type)
    if indexed is None:
        raise ModelNotInCatalogError(provider_id=provider_id, model_id=model_id, media_type=media_type)
    return _copy_catalog_model(indexed.model)


def reject_discontinued(provider_id: str, model_id: str, media_type: str) -> None:
    """引用的内置供应商模型今天已下线时抛 :class:`ModelDiscontinuedError`；不检查它在不在清单里。

    清单里的模型看它所引的条目（用户添加的看条目绑定或名字对应），不在清单里的按名字对应本地保留的条目。
    供复用 backend 实例的调用方在取缓存前使用；完整的调用检查见 :func:`callable_model_view`。
    """
    reject_discontinued_entry(provider_id, model_id, media_type, referenced_entry(provider_id, model_id, media_type))


def referenced_entry(provider_id: str, model_id: str, media_type: str) -> CatalogEntry | None:
    """设置里引用的内置供应商模型所对应的条目，供生命周期判定使用。

    清单里的模型取它所引的条目；不在清单里的按名字对应本地保留的条目（官方数据删除条目后本地仍保留最后一个版本）。
    对应不上时为 ``None``。
    """
    indexed = _indexed_model(provider_id, model_id, media_type)
    return indexed.entry if indexed is not None else find_entry(model_id, media_type=media_type)


def reject_discontinued_entry(provider_id: str, model_id: str, media_type: str, entry: CatalogEntry | None) -> None:
    """供应商模型所对应的条目今天已下线时抛 :class:`ModelDiscontinuedError`，带下线日期与后继。

    调用方自己定好了条目：内置供应商经 :func:`reject_discontinued`，自定义供应商按条目绑定或名字对应
    （``lib.custom_provider.model_facts.model_entry``）。``entry`` 为 ``None`` 时没有生命周期信息，不拦。
    """
    state = entry_lifecycle(entry)
    if state.discontinued:
        raise _discontinued_error(provider_id, model_id, media_type, state)


def provider_model_entry(provider_id: str, model_id: str, media_type: str) -> CatalogEntry | None:
    """内置供应商模型对应的条目：官方收录的取清单所引的条目，用户添加的取条目绑定或按名字现查的结果。

    供应商或模型键不在目录中、模型不是这一媒体类型，或用户添加的模型对应不上条目时为 ``None``。
    """
    indexed = _indexed_model(provider_id, model_id, media_type)
    return indexed.entry if indexed is not None else None


def provider_revision(provider_id: str) -> object | None:
    """Opaque token for derived projections. Replaced on index rebuild and UTC day rollover."""
    index = _provider_index(provider_id)
    return index.revision if index else None


def list_models(provider_id: str) -> dict[str, CatalogModel]:
    """列出供应商的全部模型（按供应商模型排名顺序，含 ``hidden`` 的模型）；供应商不在目录中时为空。"""
    return {key: _current_model(indexed) for key, indexed in _indexed_models(provider_id).items()}


def user_added_revision() -> int:
    """Monotonic revision bumped whenever user-added builtin models are reinstalled."""
    return get_catalog_runtime().user_added_revision()


def model_display_names(provider_id: str) -> dict[str, str]:
    """只读投影：供应商名下各模型的 ``model_id -> display_name``，不复制 ``CatalogModel``。"""
    return {key: indexed.model.display_name for key, indexed in _indexed_models(provider_id).items()}


def provider_model_lifecycles(provider_id: str) -> list[tuple[str, str, Lifecycle]]:
    """只读投影：``(model_id, media_type, lifecycle)``，避免全量复制 ``CatalogModel``。"""
    return [
        (key, indexed.model.media_type, entry_lifecycle(indexed.entry))
        for key, indexed in _indexed_models(provider_id).items()
    ]


def provider_models_with_entry_key(provider_id: str, entry_key: EntryKey) -> list[tuple[str, Lifecycle]]:
    """只读投影：引用指定 ``entry_key`` 的模型 ``(model_id, lifecycle)``。"""
    return [
        (key, entry_lifecycle(indexed.entry))
        for key, indexed in _indexed_models(provider_id).items()
        if indexed.entry is not None and indexed.entry.key == entry_key
    ]


def provider_decision_models(provider_id: str) -> list[tuple[str, DecisionFacts, Lifecycle]]:
    """只读投影：具备决策事实的模型 ``(model_id, decision_facts, lifecycle)``。"""
    return [
        (key, indexed.model.decision, entry_lifecycle(indexed.entry))
        for key, indexed in _indexed_models(provider_id).items()
        if indexed.model.decision is not None
    ]


@dataclass(frozen=True, slots=True)
class ProviderTextModelInfo:
    """Agent 模型列表消费的只读文本模型摘要，避免复制 ``CatalogModel`` 与 ``base_model``。"""

    model_id: str
    display_name: str
    agent_protocols: tuple[str, ...] | None
    default_agent_protocol: str | None
    entry: CatalogEntry | None
    lifecycle: Lifecycle


def provider_text_models(provider_id: str) -> list[ProviderTextModelInfo]:
    """只读投影：供应商名下全部文本模型及其 Agent 协议摘要。"""
    return [
        ProviderTextModelInfo(
            model_id=key,
            display_name=indexed.model.display_name,
            agent_protocols=(
                tuple(indexed.model.agent_protocols) if indexed.model.agent_protocols is not None else None
            ),
            default_agent_protocol=indexed.model.default_agent_protocol,
            entry=indexed.entry,
            lifecycle=entry_lifecycle(indexed.entry),
        )
        for key, indexed in _indexed_models(provider_id).items()
        if indexed.model.media_type == "text"
    ]


@dataclass(frozen=True)
class ProviderModelView:
    """供应商模型列表里的一个模型：目录信息、对应的条目（对应不上时为 ``None``），以及它是官方收录还是用户添加。

    ``price`` 是该供应商模型的有效价目表（与 :func:`provider_model_price` 同一收窄口径）；``entry`` 保持完整共用条目。
    """

    model_id: str
    api_model_name: str
    model: CatalogModel
    entry: CatalogEntry | None
    official: bool
    multiplier: float
    price: PriceTable | None = None
    base_model: CatalogModel | None = None
    capability_overrides: Mapping[str, object] = field(default_factory=dict)
    lifecycle: Lifecycle = AVAILABLE
    endpoint: str | None = None
    min_app_version: str | None = None
    min_app_version_satisfied: bool = True


def _view(key: str, indexed: _IndexedModel, *, min_app_version_satisfied: bool = True) -> ProviderModelView:
    return ProviderModelView(
        key,
        indexed.api_model_name,
        _current_model(indexed),
        indexed.entry,
        indexed.official,
        indexed.multiplier,
        price=_effective_price(indexed.entry, indexed.provider_resolutions),
        base_model=_copy_catalog_model(indexed.base_model or indexed.model),
        capability_overrides=indexed.capability_overrides,
        lifecycle=entry_lifecycle(indexed.entry),
        endpoint=indexed.endpoint if not indexed.official else None,
        min_app_version=indexed.min_app_version,
        min_app_version_satisfied=min_app_version_satisfied,
    )


def provider_model_view(provider_id: str, model_id: str, media_type: str | None = None) -> ProviderModelView | None:
    indexed = _indexed_model(provider_id, model_id, media_type)
    return _view(model_id, indexed) if indexed is not None else None


def callable_model_view(
    provider_id: str, model_id: str, media_type: str, *, submitted: bool
) -> tuple[ProviderModelView, str | None]:
    """一次取出装配所需的条目、覆盖与挂接端点，生命周期检查使用同一条目。"""
    indexed = _indexed_model(provider_id, model_id, media_type)
    if indexed is None:
        if not submitted:
            reject_discontinued_entry(provider_id, model_id, media_type, find_entry(model_id, media_type=media_type))
        raise ModelNotInCatalogError(provider_id=provider_id, model_id=model_id, media_type=media_type)
    view = _view(model_id, indexed)
    if not submitted and view.lifecycle.discontinued:
        raise _discontinued_error(provider_id, model_id, media_type, view.lifecycle)
    return view, indexed.endpoint


def provider_models(provider_id: str) -> list[ProviderModelView]:
    """列出内置供应商的全部供应商模型：官方收录的按生命周期、发布日期、版本与用途排序在前，用户添加的随后。

    低于最低应用版本的官方收录模型不在其中，见 :func:`version_gated_models`。启用状态不在目录里，由内置供应商
    模型表决定。已下线的模型仍在其中，``lifecycle`` 标明状态。
    """
    return [_view(key, indexed) for key, indexed in _indexed_models(provider_id).items()]


def version_gated_models(provider_id: str) -> list[ProviderModelView]:
    """内置供应商下应用版本低于最低应用版本的官方收录模型，按清单顺序（ADR 0013）。

    只供设置页的模型列表显示所需版本：它们不在 :func:`provider_models` 与 :func:`list_models` 里，因此不作候选、
    不作默认模型，也不能调用或启用。用户添加了同一模型键的模型时，列的是用户添加的那个。
    """
    provider = _provider_index(provider_id)
    if provider is None:
        return []
    return [_view(key, indexed, min_app_version_satisfied=False) for key, indexed in provider.version_gated.items()]


def user_added_capability_overrides(provider_id: str, model_id: str) -> Mapping[str, object]:
    """内置供应商下用户添加的模型的能力覆盖；官方收录的模型、不在目录中的模型为空。

    模型事实维度已并进 :func:`get_model` 的目录信息；通道事实维度（输入模式、参考上限、音轨形态等）在调用通道
    的声明与模型条目两侧求值之后整维替换（``lib.backends.backend_assembly.specs.builtin_video_capabilities_for_model``）。
    """
    indexed = _indexed_models(provider_id).get(model_id)
    return indexed.capability_overrides if indexed is not None else {}


def provider_model_endpoint(provider_id: str, model_id: str, media_type: str) -> str | None:
    """内置供应商模型声明或用户选择的调用端点；没有声明、不在目录中或不是这一媒体类型时为 ``None``。"""
    indexed = _indexed_model(provider_id, model_id, media_type)
    return indexed.endpoint if indexed is not None else None


def default_model(provider_id: str, media_type: str) -> str | None:
    """供应商在该媒体类型下的默认模型键；没有可调用的官方模型时返回 ``None``（按没有默认处理）。"""
    for model_id, indexed in _indexed_models(provider_id).items():
        if indexed.model.media_type == media_type and indexed.model.default:
            return model_id
    return None


def default_model_in(data: CatalogData, provider_id: str, media_type: str, app_version: str) -> str | None:
    """应用版本为 ``app_version`` 的实例读这份目录数据时，供应商在该媒体类型下的默认模型键。

    仅用于升级固化，沿用历史目录指定的默认值。模型已下线或应用版本不满足要求时返回 ``None``。
    """
    if provider_id not in data.builtin_providers:
        return None
    pinned = data.builtin_providers[provider_id].defaults.get(media_type)
    for key, indexed in _official_models(data, provider_id, app_version).models.items():
        if (
            indexed.model.media_type == media_type
            and indexed.api_model_name == pinned
            and not entry_lifecycle(indexed.entry).discontinued
        ):
            return key
    return None


def provider_media_types(provider_id: str) -> list[str]:
    """供应商的模型覆盖到的媒体类型，升序。"""
    return sorted({indexed.model.media_type for indexed in _indexed_models(provider_id).values()})


def provider_capabilities(provider_id: str) -> list[str]:
    """供应商全部模型的能力并集，升序。"""
    return sorted({cap for indexed in _indexed_models(provider_id).values() for cap in indexed.model.capabilities})


def find_entry(
    model_name: str, *, media_type: str | None = None, binding: EntryKey | None = None
) -> CatalogEntry | None:
    """模型名对应的模型条目（ADR 0013）：先看条目绑定，再按名字在当前目录里现查。

    供自定义供应商的模型、Agent 凭证的档位这类只有模型名的场景使用；内置供应商的模型直接引用条目，不走这里。
    ``media_type`` 取供应商模型调用端点的媒体类型，还没有调用端点时取按名字推断的媒体类型；``binding`` 是用户
    为这个模型指定的条目（尚无存储时传 ``None``）。对应不上、或两栖模型没给 ``media_type`` 时返回 ``None``。
    对应关系不缓存，目录变化（官方同步带来新条目或模型别名）后下次调用即得到新结果。规则见 :func:`match_entry`。
    """
    return composed_catalog().entry_index.match(model_name, media_type=media_type, binding=binding)


def binding_key(ref: str | None, media_type: str) -> EntryKey | None:
    """条目绑定存的「模型厂商/官方模型名」加上调用端点的媒体类型，还原为条目键；没有绑定或形状不对时为 ``None``。"""
    if not ref or media_type not in MEDIA_TYPES:
        return None
    maker, sep, name = ref.partition("/")
    if not sep or not maker or not name:
        return None
    return EntryKey(maker, name, media_type)


def find_bound_entry(ref: str, media_type: str) -> CatalogEntry | None:
    """条目绑定指向的条目；目录里没有这个条目（或媒体类型不符）时为 ``None``。供写入侧校验绑定使用。"""
    key = binding_key(ref, media_type)
    if key is None:
        return None
    return get_entry(key)


def entry_ref(entry: CatalogEntry) -> str:
    """条目绑定的存储形状：「模型厂商/官方模型名」。"""
    return entry.key.ref


@dataclass(frozen=True)
class ModelPrice:
    """内置供应商模型的计价依据：所对应条目的价目表（没有时为 ``None``）与这个供应商模型的倍率。

    ``entry_found`` 为假时，这是一个对应不上条目的用户添加模型。
    """

    price: PriceTable | None
    multiplier: float
    entry_found: bool = True


def provider_model_price(provider_id: str, model_id: str, media_type: str) -> ModelPrice | None:
    """内置供应商模型的价目表与供应商模型倍率。

    供应商或模型键不在目录中、或模型不是调用的 ``media_type``（与 :func:`get_model` 同一口径）时返回 ``None``，
    按对应不上条目计。供应商模型声明了 ``resolutions`` 收窄时，同步裁剪未开放档位的报价行。
    """
    indexed = _indexed_model(provider_id, model_id, media_type)
    if indexed is None:
        return None
    entry = indexed.entry
    price = _effective_price(entry, indexed.provider_resolutions)
    return ModelPrice(price=price, multiplier=indexed.multiplier, entry_found=entry is not None)


@dataclass(frozen=True)
class CatalogSearchHit:
    """目录搜索命中的一个模型条目。``maker`` 加 ``name`` 加 ``media_type`` 唯一确定条目（两栖模型有两个条目）。"""

    maker: str
    name: str
    media_type: str
    display_name: str
    discontinued: bool


def _search_keys(entry: CatalogEntry) -> list[str]:
    """条目可被搜索词命中的名称：官方模型名与模型别名按归一化后的写法，显示名只忽略大小写并视点号同连字符。"""
    names = [entry.name, *entry.aliases]
    return [normalize_model_name(name) for name in names] + [entry.display_name.lower().replace(".", "-")]


def search_entries(query: str = "", media_type: str | None = None) -> list[CatalogSearchHit]:
    """按名称与媒体类型搜索模型条目。

    搜索词按空白切成若干词，每个词都要命中条目的官方模型名、模型别名或显示名之一（忽略大小写，
    点号视同连字符，写成「厂商/模型名」时忽略厂商）。空搜索词列出全部。整句与名称相同的排最前，
    其次是以整句开头的，其余按目录顺序；已下线的条目（按当天日期判定）一律排在后面。
    """
    tokens = [normalize_model_name(token) for token in query.split()]
    whole = normalize_model_name(query.strip())
    ranked: list[tuple[bool, int, int, CatalogSearchHit]] = []
    seen: set[tuple[str, str, str]] = set()
    for index, entry in enumerate(catalog_data().entries):
        identity = (entry.maker, entry.name, entry.media_type)
        if identity in seen or (media_type is not None and entry.media_type != media_type):
            continue
        keys = _search_keys(entry)
        if not all(any(token in key for key in keys) for token in tokens):
            continue
        seen.add(identity)
        rank = 0 if whole in keys else 1 if any(key.startswith(whole) for key in keys) else 2
        discontinued = entry_lifecycle(entry).discontinued
        hit = CatalogSearchHit(entry.maker, entry.name, entry.media_type, entry.display_name, discontinued)
        ranked.append((discontinued, rank, index, hit))
    ranked.sort(key=lambda item: item[:3])
    return [hit for *_, hit in ranked]
