"""自定义供应商模型发现（按 discovery_format 选 SDK；返回 endpoint）。"""

import asyncio
import logging
from collections.abc import Mapping

from arcreel_catalog_core import MEDIA_TYPES, CatalogEntry
from lib.backends.artifact_download_guard import artifact_http_client
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.probe_clients import (
    MAX_ANTHROPIC_MODEL_PAGES,
    next_anthropic_model_cursor,
    open_google_aistudio_probe_client,
    open_openai_probe_client,
    openai_probe_extra_headers,
)
from lib.catalog import query as catalog
from lib.config.sponsors import match_sponsor_preset_by_base_url
from lib.config.url_utils import anthropic_auth_headers, anthropic_endpoint_url, validate_anthropic_base_url
from lib.custom_provider.endpoints import endpoint_to_media_type, infer_endpoint, infer_media_type
from lib.custom_provider.model_facts import matched_entry_summary

logger = logging.getLogger(__name__)

_DISCOVERY_TIMEOUT_SECONDS = 15.0


class UnsupportedDiscoveryFormatError(ValueError):
    """discovery_format 取值不在受支持集合内，与 SDK 调用期的凭证/网络类 ValueError 区分。"""


async def discover_models(
    *,
    discovery_format: str,
    base_url: str | None,
    api_key: str,
) -> list[dict]:
    """查询供应商可用模型列表，每项标注 endpoint。

    接口地址对应赞助商预设时，按预设改写调用端点并附上路径覆盖（见 :func:`_apply_sponsor_preset`）。

    Returns:
        list of dict: model_id, display_name, endpoint, is_default, is_enabled, path_overrides,
        path_overrides_by_endpoint 等
    """
    if discovery_format == "openai":
        models = await _discover_openai(base_url, api_key)
    elif discovery_format == "google":
        models = await _discover_google(base_url, api_key)
    elif discovery_format == "anthropic":
        models = await _discover_anthropic(base_url, api_key)
    else:
        raise UnsupportedDiscoveryFormatError(
            f"不支持的 discovery_format: {discovery_format!r}，支持: 'openai', 'google', 'anthropic'"
        )
    return _apply_sponsor_preset(models, base_url)


def _apply_sponsor_preset(models: list[dict], base_url: str | None) -> list[dict]:
    """接口地址对应赞助商预设时，按预设改写每项的 ``endpoint`` 与 ``endpoint_by_media_type``。

    ``path_overrides`` 是所选端点的路径覆盖，``path_overrides_by_endpoint`` 是预设给出的全部端点覆盖，供界面在
    用户改选端点时换上对应覆盖或清空。没有对应预设时两项分别为 ``None`` 与空字典。预设规则只在同一媒体类型内
    改写端点，模型的媒体类型不变。
    """
    preset = match_sponsor_preset_by_base_url(base_url)
    for item in models:
        if preset is None:
            item["path_overrides"] = None
            item["path_overrides_by_endpoint"] = {}
            continue
        model_id = item["model_id"]
        item["endpoint"] = preset.discovered_endpoint(model_id, item["endpoint"])
        item["endpoint_by_media_type"] = {
            media: preset.discovered_endpoint(model_id, endpoint)
            for media, endpoint in item["endpoint_by_media_type"].items()
        }
        item["path_overrides"] = preset.path_overrides_for(item["endpoint"])
        item["path_overrides_by_endpoint"] = preset.path_overrides_by_endpoint()
    return models


async def _discover_openai(base_url: str | None, api_key: str) -> list[dict]:
    def _sync():
        with open_openai_probe_client(
            api_key=api_key,
            base_url=base_url,
            timeout=_DISCOVERY_TIMEOUT_SECONDS,
            normalize_v1=bool((base_url or "").strip()),
            require_api_key=False,
        ) as client:
            raw_models = client.models.list(extra_headers=openai_probe_extra_headers(api_key))
            models = sorted(raw_models, key=lambda m: m.id)
            return _build_result_list([m.id for m in models], "openai")

    return await asyncio.to_thread(_sync)


async def _discover_google(base_url: str | None, api_key: str) -> list[dict]:
    def _sync():
        with open_google_aistudio_probe_client(
            api_key=api_key,
            base_url=base_url,
            timeout=_DISCOVERY_TIMEOUT_SECONDS,
            require_api_key=False,
            require_base_url=False,
        ) as client:
            raw_models = client.models.list()

            model_ids: list[str] = []
            output_limits: dict[str, int] = {}
            for m in raw_models:
                if not m.name:
                    continue
                model_id: str = m.name
                if model_id.startswith("models/"):
                    model_id = model_id[len("models/") :]
                model_ids.append(model_id)
                limit = getattr(m, "output_token_limit", None)
                if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
                    output_limits[model_id] = limit

            model_ids.sort()
            return _build_result_list(model_ids, "google", output_limits=output_limits)

    return await asyncio.to_thread(_sync)


async def _discover_anthropic(base_url: str | None, api_key: str) -> list[dict]:
    """Anthropic 协议 GET {base_url}/v1/models 发现可用模型。

    base_url 与 Agent 调用地址同一个值，不剥子路径：网关把 Claude 协议挂在
    /anthropic 等子路径下时，模型列表也在同一子路径下。

    出站目的地经 ``artifact_http_client`` 校验，与产物下载同一道闸：链路本地与云元数据地址
    一律拒绝，环回与私网放行（自建网关合法地跑在其中）。所有分页、鉴权重试及主机名解析共用一次发现的超时预算。

    Raises:
        InvalidAnthropicBaseUrlError: base_url 含 query / fragment / userinfo 或不是绝对 http(s) 地址。
        ArtifactDestinationRejectedError: 目标协议或解析出的地址不在允许范围内。
    """
    normalized = validate_anthropic_base_url(base_url or "https://api.anthropic.com")
    url = anthropic_endpoint_url(normalized, "/v1/models")
    model_ids: dict[str, None] = {}
    display_names: dict[str, str] = {}
    seen_cursors: set[str] = set()
    after_id = None
    bearer = False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _DISCOVERY_TIMEOUT_SECONDS
    async with (
        asyncio.timeout_at(deadline),
        artifact_http_client(timeout=_DISCOVERY_TIMEOUT_SECONDS, follow_redirects=False) as client,
    ):

        async def get_page(cursor: str | None, *, bearer: bool):
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError("Anthropic model discovery timed out")
            params = {"after_id": cursor} if cursor is not None else None
            return await client.get(
                url, params=params, headers=anthropic_auth_headers(api_key, bearer=bearer), timeout=remaining
            )

        for _ in range(MAX_ANTHROPIC_MODEL_PAGES):
            resp = await get_page(after_id, bearer=bearer)
            if resp.status_code == 401 and api_key and not bearer:
                bearer = True
                resp = await get_page(after_id, bearer=True)
            raise_for_status_redacted(resp)
            payload = resp.json()
            for model in payload.get("data", []):
                if isinstance(model, Mapping) and isinstance(model_id := model.get("id"), str) and model_id:
                    model_ids[model_id] = None
                    if isinstance(name := model.get("display_name"), str) and name:
                        display_names.setdefault(model_id, name)
            after_id = next_anthropic_model_cursor(payload, seen_cursors)
            if after_id is None:
                break
    return await asyncio.to_thread(_build_result_list, sorted(model_ids), "anthropic", display_names=display_names)


def match_discovered_model(
    model_id: str, discovery_format: str, media_type: str | None = None
) -> tuple[CatalogEntry | None, str | None]:
    """获取到的模型 ID 对应的条目与默认调用端点（ADR 0013）。

    还没有调用端点，先不限媒体类型对应条目；两栖模型这样对应不上，再按 ``media_type`` 取，没给时按名字推断的
    媒体类型取。对应上条目的，在条目的媒体类型内选端点；对应不上的，按名字同时推断媒体类型与端点。
    """
    if media_type == "decision":
        return catalog.find_entry(model_id, media_type=media_type), infer_endpoint(
            model_id, discovery_format, media_type
        )
    entry = catalog.find_entry(model_id) or catalog.find_entry(
        model_id, media_type=media_type or infer_media_type(model_id, discovery_format)
    )
    if entry is None:
        return None, infer_endpoint(model_id, discovery_format, media_type)
    return entry, infer_endpoint(model_id, discovery_format, entry.media_type)


def _build_result_list(
    model_ids: list[str],
    discovery_format: str,
    *,
    output_limits: Mapping[str, int] | None = None,
    display_names: Mapping[str, str] | None = None,
) -> list[dict]:
    """每个模型带上对应的条目摘要与默认调用端点；每个媒体类型首个有端点的模型为 default。

    无法预填的端点用空字符串表示，供表单手动选择。
    ``output_limits`` 是协议给出的模型最大输出长度，只对文本模型给出；没有给出时为 None。
    ``endpoint_by_media_type`` 是改为对应其他媒体类型的条目时各媒体类型下的默认端点，供获取模型对话框在
    用户选了「对应模型」后换端点。
    """
    seen_media: set[str] = set()
    result: list[dict] = []
    for model_id in model_ids:
        entry, endpoint = match_discovered_model(model_id, discovery_format)
        media = (
            endpoint_to_media_type(endpoint) if endpoint is not None else infer_media_type(model_id, discovery_format)
        )
        is_default = endpoint is not None and media not in seen_media
        if is_default:
            seen_media.add(media)
        result.append(
            {
                "model_id": model_id,
                "display_name": (display_names or {}).get(model_id) or model_id,
                "endpoint": endpoint or "",
                "media_type": media,
                "is_default": is_default,
                "is_enabled": True,
                "max_output_tokens": (output_limits or {}).get(model_id) if media == "text" else None,
                "matched_entry": matched_entry_summary(model_id, media) if entry is not None else None,
                "recognized": entry is not None,
                "endpoint_by_media_type": {m: infer_endpoint(model_id, discovery_format, m) or "" for m in MEDIA_TYPES},
            }
        )
    return result
