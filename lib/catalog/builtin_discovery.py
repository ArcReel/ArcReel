"""内置供应商的「获取模型」：调用供应商的模型列表接口，只取模型 ID，按清单中的 API 模型名精确匹配（docs/adr/0105）。

7 家内置供应商有可用的列表接口：gemini-aistudio、gemini-vertex 用 google 形态，openai、grok、dashscope、minimax、
agnes 用 OpenAI 兼容形态。列表接口返回的其他元信息不读取；获取结果也不用来判断模型是否可用，它会因账号、地域而不同。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Literal

from arcreel_catalog_core import CatalogEntry
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.probe_clients import (
    DEFAULT_DISCOVERY_TIMEOUT_SECONDS,
    MAX_ANTHROPIC_MODEL_PAGES,
    XAI_OPENAI_BASE_URL,
    ProbeConfigError,
    fetch_anthropic_models_sync,
    load_vertex_probe_credentials,
    next_anthropic_model_cursor,
    open_google_aistudio_probe_client,
    open_google_vertex_probe_client,
    open_openai_probe_client,
    resolve_builtin_openai_base_url,
)
from lib.catalog import query as catalog
from lib.catalog.model_id import has_dot_segment
from lib.config.registry import PROVIDER_REGISTRY
from lib.config.url_utils import OFFICIAL_ANTHROPIC_BASE_URL
from lib.custom_provider.endpoints import infer_media_type

__all__ = [
    "BUILTIN_DISCOVERY_FORMS",
    "VERTEX_DISCOVERY_LOCATIONS",
    "XAI_OPENAI_BASE_URL",
    "BuiltinDiscoveryConfigError",
    "DiscoveredBuiltinModel",
    "DiscoveryForm",
    "DiscoveryListResult",
    "DiscoveryRegionFailure",
    "classify_model_ids",
    "discover_model_ids",
    "is_discoverable",
    "list_model_ids",
    "match_by_name",
    "name_media_type",
]

DiscoveryForm = Literal["google", "openai", "anthropic"]

VERTEX_DISCOVERY_LOCATIONS: tuple[str, ...] = ("global", "us-central1")

BUILTIN_DISCOVERY_FORMS: Mapping[str, DiscoveryForm] = {
    "gemini-aistudio": "google",
    "gemini-vertex": "google",
    "openai": "openai",
    "anthropic": "anthropic",
    "deepseek": "openai",
    "grok": "openai",
    "dashscope": "openai",
    "minimax": "openai",
    "minimax-coding-plan": "openai",
    "zhipu": "openai",
    "zhipu-coding-plan": "openai",
    "moonshot": "openai",
    "kimi-code": "anthropic",
    "agnes": "openai",
}


class BuiltinDiscoveryConfigError(ProbeConfigError):
    """凭证缺少获取模型需要的字段（如 Vertex 凭证文件不存在或没有 project_id）。``code`` 是错误文案的 i18n key。"""


@dataclass(frozen=True)
class DiscoveryRegionFailure:
    """多区域模型发现中单个区域的失败信息。"""

    location: str
    error: BaseException


@dataclass(frozen=True)
class DiscoveryListResult:
    """内置供应商模型 ID 发现结果，附带多区域发现时的部分失败记录。"""

    model_ids: list[str]
    region_failures: tuple[DiscoveryRegionFailure, ...] = ()


@dataclass(frozen=True)
class DiscoveredBuiltinModel:
    """获取到的一个模型。

    ``recognized`` 为真时对上了清单里的官方收录模型，``model_key`` 是它的模型键（两栖模型的 API 模型名对上两个
    模型键，各列一行）；对不上时 ``model_key`` 为 ``None``，``media_type`` 先看名字对应上的条目，再按名字推断，
    添加时作为用户添加的模型的媒体类型；``entry`` 是名字对应上的条目（对应不上为 ``None``），添加后调用按它计价。
    """

    model_id: str
    media_type: str
    recognized: bool
    model_key: str | None
    entry: CatalogEntry | None


def is_discoverable(provider_id: str) -> bool:
    return provider_id in BUILTIN_DISCOVERY_FORMS


def match_by_name(provider_id: str, model_id: str) -> tuple[str, CatalogEntry | None]:
    """对不上官方收录模型时，按名字对应的条目与媒体类型（docs/adr/0105）。

    名字直接对应上条目时取条目的媒体类型；两栖模型的名字对应不上单个条目，先按名字推断媒体类型，再在该媒体类型内
    查一次。与添加后用户添加的模型经 ``catalog.find_entry`` 对应条目的口径一致，所以这里对应到的条目就是添加后
    计价所依据的条目。
    """
    entry = catalog.find_entry(model_id)
    if entry is not None:
        return entry.media_type, entry
    media_type = infer_media_type(model_id, BUILTIN_DISCOVERY_FORMS.get(provider_id, "openai"))
    return media_type, catalog.find_entry(model_id, media_type=media_type)


def name_media_type(provider_id: str, model_id: str) -> str:
    """对不上官方收录模型时的媒体类型：名字对应上条目取条目的，否则按名字推断（规则同自定义供应商的模型发现）。"""
    return match_by_name(provider_id, model_id)[0]


def classify_model_ids(provider_id: str, model_ids: list[str]) -> list[DiscoveredBuiltinModel]:
    """按清单中的 API 模型名精确匹配；结果按模型 ID 排序、去重。"""
    official: dict[str, list[catalog.ProviderModelView]] = {}
    for view in catalog.provider_models(provider_id):
        if view.official:
            official.setdefault(view.api_model_name, []).append(view)
    result: list[DiscoveredBuiltinModel] = []
    for model_id in sorted({m for m in model_ids if not has_dot_segment(m)}):
        views = official.get(model_id)
        if views:
            result.extend(
                DiscoveredBuiltinModel(model_id, view.model.media_type, True, view.model_id, view.entry)
                for view in views
            )
        else:
            media_type, entry = match_by_name(provider_id, model_id)
            result.append(DiscoveredBuiltinModel(model_id, media_type, False, None, entry))
    return result


_LIST_TIMEOUT_SECONDS = DEFAULT_DISCOVERY_TIMEOUT_SECONDS


type _RegionFuture = Future[list[str]]
type _WaitForRegions = Callable[[Iterable[_RegionFuture], float], tuple[set[_RegionFuture], set[_RegionFuture]]]


def discover_model_ids(
    provider_id: str,
    config: Mapping[str, str],
    *,
    timeout: float = _LIST_TIMEOUT_SECONDS,
    wait_fn: _WaitForRegions = wait,
) -> DiscoveryListResult:
    """调用内置供应商的模型列表接口，返回模型 ID 与多区域部分失败记录；同步执行网络请求，调用方放进线程。

    ``config`` 是叠加了凭证的供应商配置（``api_key``、``base_url``、``credentials_path``）。

    Raises:
        BuiltinDiscoveryConfigError: 凭证缺少获取模型需要的字段。
        ValueError: ``provider_id`` 没有模型列表接口。
    """
    try:
        match BUILTIN_DISCOVERY_FORMS.get(provider_id):
            case "google":
                if provider_id == "gemini-vertex":
                    return _list_google_vertex(config, timeout=timeout, wait_fn=wait_fn)
                return DiscoveryListResult(model_ids=_list_google_aistudio(config, timeout=timeout))
            case "openai":
                return DiscoveryListResult(
                    model_ids=_list_openai(
                        config.get("api_key"),
                        resolve_builtin_openai_base_url(provider_id, config.get("base_url")),
                        timeout=timeout,
                    )
                )
            case "anthropic":
                meta = PROVIDER_REGISTRY.get(provider_id)
                default_url = meta.default_base_url if meta and meta.default_base_url else OFFICIAL_ANTHROPIC_BASE_URL
                return DiscoveryListResult(
                    model_ids=_list_anthropic(
                        config.get("api_key"),
                        config.get("base_url") or default_url,
                        timeout=timeout,
                    )
                )
            case _:
                raise ValueError(f"provider {provider_id!r} has no model list API")
    except ProbeConfigError as exc:
        if isinstance(exc, BuiltinDiscoveryConfigError):
            raise
        raise BuiltinDiscoveryConfigError(exc.code, error_code=exc.error_code, **exc.params) from exc


def list_model_ids(
    provider_id: str,
    config: Mapping[str, str],
    *,
    timeout: float = _LIST_TIMEOUT_SECONDS,
) -> list[str]:
    """调用内置供应商的模型列表接口，仅返回模型 ID 列表。"""
    return discover_model_ids(provider_id, config, timeout=timeout).model_ids


def _list_openai(api_key: str | None, base_url: str, *, timeout: float = _LIST_TIMEOUT_SECONDS) -> list[str]:
    with open_openai_probe_client(
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        normalize_v1=False,
        require_api_key=True,
    ) as client:
        return [m.id for m in client.models.list() if m.id]


def _list_anthropic(api_key: str | None, base_url: str, *, timeout: float = _LIST_TIMEOUT_SECONDS) -> list[str]:
    ids: dict[str, None] = {}
    seen_cursors: set[str] = set()
    after_id = None
    deadline = time.monotonic() + timeout
    for _ in range(MAX_ANTHROPIC_MODEL_PAGES):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Anthropic model discovery timed out")
        resp = fetch_anthropic_models_sync(base_url, api_key, timeout=remaining, after_id=after_id)
        raise_for_status_redacted(resp)
        payload = resp.json()
        for model in payload.get("data", []):
            if isinstance(model, Mapping) and isinstance(model_id := model.get("id"), str) and model_id:
                ids[model_id] = None
        after_id = next_anthropic_model_cursor(payload, seen_cursors)
        if after_id is None:
            break
    return list(ids)


def _short_name(name: str | None) -> str:
    """去掉 ``models/``、``publishers/google/models/`` 这类路径前缀。"""
    return (name or "").rsplit("/", 1)[-1]


def _list_google_aistudio(config: Mapping[str, str], *, timeout: float = _LIST_TIMEOUT_SECONDS) -> list[str]:
    with open_google_aistudio_probe_client(
        api_key=config.get("api_key"),
        base_url=config.get("base_url"),
        timeout=timeout,
    ) as client:
        return [name for m in client.models.list() if (name := _short_name(m.name))]


def _list_google_vertex(config: Mapping[str, str], *, timeout: float, wait_fn: _WaitForRegions) -> DiscoveryListResult:
    stop_event = threading.Event()
    deadline = time.monotonic() + timeout
    project_id, credentials = load_vertex_probe_credentials(config.get("credentials_path"))

    def _fetch_location(location: str) -> list[str]:
        with open_google_vertex_probe_client(
            project_id=project_id,
            credentials=credentials,
            location=location,
            timeout=timeout,
        ) as client:
            ids: list[str] = []
            if not stop_event.is_set() and time.monotonic() < deadline:
                models = iter(client.models.list())
                while not stop_event.is_set() and time.monotonic() < deadline:
                    model = next(models, None)
                    if model is None:
                        return ids
                    if name := _short_name(model.name):
                        ids.append(name)
            raise TimeoutError(f"Vertex AI model discovery timed out for location {location}")

    executor = ThreadPoolExecutor(max_workers=len(VERTEX_DISCOVERY_LOCATIONS))
    try:
        futures = {executor.submit(_fetch_location, loc): loc for loc in VERTEX_DISCOVERY_LOCATIONS}
        done, not_done = wait_fn(futures.keys(), max(0.0, deadline - time.monotonic()))
        per_location_ids: dict[str, list[str]] = {}
        failures_by_location: dict[str, DiscoveryRegionFailure] = {}
        for fut in done:
            loc = futures[fut]
            exc = fut.exception()
            if exc is not None:
                failures_by_location[loc] = DiscoveryRegionFailure(location=loc, error=exc)
            else:
                per_location_ids[loc] = fut.result()
        for fut in not_done:
            loc = futures[fut]
            failures_by_location[loc] = DiscoveryRegionFailure(
                location=loc,
                error=TimeoutError(f"Vertex AI model discovery timed out for location {loc}"),
            )
    finally:
        stop_event.set()
        executor.shutdown(wait=False, cancel_futures=True)

    failures = tuple(failures_by_location[loc] for loc in VERTEX_DISCOVERY_LOCATIONS if loc in failures_by_location)
    if len(failures) == len(VERTEX_DISCOVERY_LOCATIONS):
        raise failures[0].error

    merged_ids: list[str] = []
    for loc in VERTEX_DISCOVERY_LOCATIONS:
        merged_ids.extend(per_location_ids.get(loc, ()))
    return DiscoveryListResult(model_ids=list(dict.fromkeys(merged_ids)), region_failures=failures)
