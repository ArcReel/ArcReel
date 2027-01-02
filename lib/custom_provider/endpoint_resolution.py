"""按端点键分流的 spec 解析：内置查表，``ce-`` 前缀读库现构造（带引擎隔离的只读缓存）。

``get_endpoint_spec`` 保持同步纯查表（内置注册表是 import 期就位的常量），需要同时看到两个
命名空间的调用方改走本模块的 :func:`resolve_endpoint_spec` / :func:`resolve_endpoint_specs_bulk`。
顺序完全由前缀决定，不存在「先自定义后内置」的兜底——两个命名空间同域但永不重叠（内置键禁用
``ce-`` 前缀，见 ``lib.custom_provider.endpoints``）。

定义本体是唯一真相源，spec 与镜像列都是它的投影，两者都按定义的 ``kind`` 分派到该 kind 的投影
实现：媒体类型一律由定义决定，端点键不蕴含任何媒体类型。某一种 kind 的投影实现本身不在本模块——
两种 kind 各有一份，都落在 ``endpoints``（``EndpointSpec`` 与它的不变式在那里），声明式的那份
另与随版定义共用，用户定义与随版定义本就是同一种东西；本模块只管「读库取行 → 按 kind 找投影」。
缓存按运行时容器 + SQLAlchemy ``Engine`` 隔离，命中前用主键 ``updated_at`` 校验行存在且未变更，
写入经事务提交钩子立即失效，且缓存的 ``definition`` 深度冻结为只读视图，保证定义原地更新立即
对新任务生效且调用方无法篡改缓存对象。
"""

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NoReturn

from sqlalchemy import inspect as sa_inspect

from arcreel_market_core.endpoint_definition import COMFYUI_KIND, DECLARATIVE_KIND, definition_media_type
from lib.custom_provider import is_custom_endpoint, make_endpoint_key, parse_endpoint_key
from lib.custom_provider.endpoints import (
    ENDPOINT_REGISTRY,
    EndpointSpec,
    comfyui_endpoint_spec,
    declarative_endpoint_spec,
    get_endpoint_spec,
)
from lib.db.read_cache import (
    EndpointSpecCacheEntry,
    engine_for_session,
    get_db_read_cache,
    session_is_clean_for,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from lib.db.models.custom_endpoint import CustomEndpoint

logger = logging.getLogger(__name__)


def _readonly_error(*_args: Any, **_kwargs: Any) -> NoReturn:
    raise TypeError("Cached endpoint definition is read-only")


class _ReadOnlyDict(dict[str, Any]):
    """Read-only ``dict`` view that passes ``isinstance(x, dict)`` and JSON serialization."""

    __setitem__ = _readonly_error  # type: ignore[assignment]
    __delitem__ = _readonly_error  # type: ignore[assignment]
    pop = _readonly_error  # type: ignore[assignment]
    popitem = _readonly_error  # type: ignore[assignment]
    clear = _readonly_error  # type: ignore[assignment]
    update = _readonly_error  # type: ignore[assignment]
    setdefault = _readonly_error  # type: ignore[assignment]
    __ior__ = _readonly_error  # type: ignore[assignment]

    def __copy__(self) -> dict[str, Any]:
        return dict(self)

    def __deepcopy__(self, memo: dict[int, Any]) -> dict[str, Any]:
        copied: dict[str, Any] = {}
        memo[id(self)] = copied
        for key, value in self.items():
            copied[deepcopy(key, memo)] = deepcopy(value, memo)
        return copied


class _ReadOnlyList(list[Any]):
    """Read-only ``list`` view that passes ``isinstance(x, list)`` and JSON serialization."""

    __setitem__ = _readonly_error  # type: ignore[assignment]
    __delitem__ = _readonly_error  # type: ignore[assignment]
    append = _readonly_error  # type: ignore[assignment]
    extend = _readonly_error  # type: ignore[assignment]
    insert = _readonly_error  # type: ignore[assignment]
    pop = _readonly_error  # type: ignore[assignment]
    remove = _readonly_error  # type: ignore[assignment]
    clear = _readonly_error  # type: ignore[assignment]
    reverse = _readonly_error  # type: ignore[assignment]
    sort = _readonly_error  # type: ignore[assignment]
    __iadd__ = _readonly_error  # type: ignore[assignment]
    __imul__ = _readonly_error  # type: ignore[assignment]

    def __copy__(self) -> list[Any]:
        return list(self)

    def __deepcopy__(self, memo: dict[int, Any]) -> list[Any]:
        copied: list[Any] = []
        memo[id(self)] = copied
        copied.extend(deepcopy(item, memo) for item in self)
        return copied


def _freeze_definition(value: Any) -> Any:
    """Detach and recursively freeze a JSON definition into read-only dict/list views."""
    if isinstance(value, dict):
        return _ReadOnlyDict((k, _freeze_definition(v)) for k, v in value.items())
    if isinstance(value, list):
        return _ReadOnlyList(_freeze_definition(item) for item in value)
    return value


@dataclass(frozen=True)
class MirrorColumns:
    """写入时由定义派生的只读镜像列，供 DB 层不解析 JSON 就能过滤与展示。"""

    kind: str
    schema_version: str
    media_type: str
    display_name: str


_SPEC_BY_KIND: Mapping[str, Callable[[str, Mapping[str, Any]], EndpointSpec]] = {
    DECLARATIVE_KIND: lambda key, definition: declarative_endpoint_spec(key, definition, source="custom"),
    COMFYUI_KIND: comfyui_endpoint_spec,
}


def _dispatch[T](table: Mapping[str, T], definition: Mapping[str, Any]) -> T:
    kind = str(definition["kind"])
    implementation = table.get(kind)
    if implementation is None:
        raise ValueError(f"unsupported endpoint definition kind: {kind!r}")
    return implementation


def derive_mirror_columns(definition: Mapping[str, Any]) -> MirrorColumns:
    """从一份**已过校验**的定义派生镜像列。

    校验保证了 ``kind`` / ``schema_version`` / ``meta.name`` 存在且是字符串，故此处直接取值：
    在未过校验的定义上派生只会把残缺结构写进库。
    """
    meta: Mapping[str, Any] = definition["meta"]
    return MirrorColumns(
        kind=str(definition["kind"]),
        schema_version=str(definition["schema_version"]),
        media_type=definition_media_type(definition),
        display_name=str(meta["name"]),
    )


def endpoint_spec_from_row(row: CustomEndpoint) -> EndpointSpec:
    """按库里的行构造只读 spec；键由行的自增 id 派生，来源标为 ``custom``。

    Raises:
        ValueError: 行上定义的 ``kind`` 在本层没有投影实现。
    """
    definition: Mapping[str, Any] = _freeze_definition(row.definition)
    return _dispatch(_SPEC_BY_KIND, definition)(make_endpoint_key(row.id), definition)


def endpoint_specs_from_rows(
    session: AsyncSession,
    rows: Iterable[CustomEndpoint],
) -> dict[int, EndpointSpec]:
    """批量从已加载的 ``CustomEndpoint`` 行获取只读 spec，命中缓存且未改动时跳过重新编译。

    单行定义构造不出 spec（只可能来自手工改库）时跳过并告警，不阻断其余健康行。
    """
    row_list = list(rows)
    if not row_list:
        return {}

    engine = engine_for_session(session)
    use_cache = engine is not None and session_is_clean_for(session, "custom_endpoint")
    cache = get_db_read_cache() if use_cache else None
    cached: dict[int, EndpointSpecCacheEntry] = {}
    generation = 0
    if cache is not None and engine is not None:
        cached, generation = cache.get_endpoint_specs(engine, (row.id for row in row_list))

    specs: dict[int, EndpointSpec] = {}
    to_store: dict[int, EndpointSpecCacheEntry] = {}
    for row in row_list:
        entry = cached.get(row.id)
        state = sa_inspect(row, raiseerr=False) if use_cache else None
        row_clean = state is None or (state.has_identity and not state.modified)
        if entry is not None and row_clean and entry.updated_at == row.updated_at:
            specs[row.id] = entry.spec
            continue
        try:
            spec = endpoint_spec_from_row(row)
        except KeyError, TypeError, ValueError:
            logger.warning("自定义调用端点定义无法构造 spec，已跳过: id=%s", row.id, exc_info=True)
            continue
        specs[row.id] = spec
        if use_cache and row_clean:
            to_store[row.id] = EndpointSpecCacheEntry(row.updated_at, spec)

    if cache is not None and engine is not None and to_store:
        cache.put_endpoint_specs(engine, to_store, expected_generation=generation)
    return specs


def _split_endpoints(endpoints: Iterable[str]) -> tuple[dict[str, EndpointSpec], dict[int, str]]:
    """Separate deduplicated endpoint keys into builtin specs and valid custom endpoint IDs."""
    builtin_specs: dict[str, EndpointSpec] = {}
    custom_ids: dict[int, str] = {}
    for endpoint in dict.fromkeys(endpoints):
        if not is_custom_endpoint(endpoint):
            spec = ENDPOINT_REGISTRY.get(endpoint)
            if spec is not None:
                builtin_specs[endpoint] = spec
            continue
        try:
            endpoint_id = parse_endpoint_key(endpoint)
        except ValueError:
            continue
        custom_ids[endpoint_id] = endpoint
    return builtin_specs, custom_ids


async def resolve_endpoint_media_types_bulk(
    session: AsyncSession,
    endpoints: Iterable[str],
) -> dict[str, str]:
    """批量解析端点键的 ``media_type``：内置纯查表，自定义端点单次轻量查镜像列（不读 JSON 定义）。

    不存在或不可解析的端点键不在返回映射中，调用方据此按原有策略记录告警或跳过。
    """
    from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository

    builtin_specs, custom_ids = _split_endpoints(endpoints)
    media_types = {key: spec.media_type for key, spec in builtin_specs.items()}
    if not custom_ids:
        return media_types

    rows = await CustomEndpointRepository(session).get_kind_and_media_types(custom_ids.keys())
    for endpoint_id, (kind, media_type) in rows.items():
        if kind in _SPEC_BY_KIND:
            media_types[custom_ids[endpoint_id]] = media_type
    return media_types


async def resolve_endpoint_specs_bulk(
    session: AsyncSession,
    endpoints: Iterable[str],
) -> dict[str, EndpointSpec]:
    """批量解析端点键到只读 ``EndpointSpec``，消除 N+1 查询与重复编译。

    不存在或定义损坏的端点键不在返回映射中，调用方按各自边界处理（跳过告警或回 422）。
    """
    from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository

    specs, custom_ids = _split_endpoints(endpoints)
    if not custom_ids:
        return specs

    repo = CustomEndpointRepository(session)
    engine = engine_for_session(session)
    use_cache = engine is not None and session_is_clean_for(session, "custom_endpoint")

    if not use_cache or engine is None:
        rows = await repo.get_many(custom_ids.keys())
        for endpoint_id, row in rows.items():
            try:
                specs[custom_ids[endpoint_id]] = endpoint_spec_from_row(row)
            except KeyError, TypeError, ValueError:
                logger.warning("自定义调用端点定义无法构造 spec，已跳过: id=%s", row.id, exc_info=True)
        return specs

    cache = get_db_read_cache()
    cached, generation = cache.get_endpoint_specs(engine, custom_ids.keys())
    missing_ids: list[int] = []
    evict_ids: list[int] = []

    if cached:
        live_updated = await repo.get_updated_at_map(cached.keys())
        for endpoint_id in custom_ids:
            entry = cached.get(endpoint_id)
            if entry is None:
                missing_ids.append(endpoint_id)
            elif endpoint_id not in live_updated:
                evict_ids.append(endpoint_id)
            elif live_updated[endpoint_id] == entry.updated_at:
                specs[custom_ids[endpoint_id]] = entry.spec
            else:
                missing_ids.append(endpoint_id)
        if evict_ids:
            cache.evict_endpoints(engine, evict_ids)
    else:
        missing_ids = list(custom_ids.keys())

    if missing_ids:
        rows = await repo.get_many(missing_ids)
        to_store: dict[int, EndpointSpecCacheEntry] = {}
        for endpoint_id, row in rows.items():
            try:
                spec = endpoint_spec_from_row(row)
            except KeyError, TypeError, ValueError:
                logger.warning("自定义调用端点定义无法构造 spec，已跳过: id=%s", row.id, exc_info=True)
                continue
            specs[custom_ids[endpoint_id]] = spec
            to_store[endpoint_id] = EndpointSpecCacheEntry(row.updated_at, spec)
        if to_store:
            cache.put_endpoint_specs(engine, to_store, expected_generation=generation)

    return specs


async def resolve_endpoint_spec(
    endpoint: str,
    get_custom_endpoint: Callable[[int], Awaitable[CustomEndpoint | None]],
) -> EndpointSpec:
    """按端点键取 spec：``ce-`` 前缀读 ``custom_endpoint`` 表，其余委托内置查表。

    Raises:
        ValueError: 键不存在（内置注册表查无此键，或自定义端点已被删除）
    """
    if not is_custom_endpoint(endpoint):
        return get_endpoint_spec(endpoint)

    try:
        endpoint_id = parse_endpoint_key(endpoint)
    except ValueError:
        raise ValueError(f"unknown endpoint: {endpoint!r}") from None

    from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository

    owner = getattr(get_custom_endpoint, "__self__", None)
    func = getattr(get_custom_endpoint, "__func__", None)
    if isinstance(owner, CustomEndpointRepository) and func is CustomEndpointRepository.get:
        resolved = await resolve_endpoint_specs_bulk(owner.session, (endpoint,))
        spec = resolved.get(endpoint)
        if spec is None:
            raise ValueError(f"unknown endpoint: {endpoint!r}")
        return spec

    row = await get_custom_endpoint(endpoint_id)
    if row is None:
        raise ValueError(f"unknown endpoint: {endpoint!r}")
    return endpoint_spec_from_row(row)
