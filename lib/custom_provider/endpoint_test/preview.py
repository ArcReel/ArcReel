"""预览请求：按定义与参数渲染出将要发出的请求，一个字节都不外发。

渲染走的是运行时那一份 :func:`render_request`，因此预览出来的形状与真发出去的完全一致；差别只
在三处替换，且都不改模板语义：凭证以打码值进渲染上下文（api_key 占位符只允许出现在 auth 节，
打码因此天然只落在凭证注入点上，不碰 host / prompt / 请求体里恰好相同的无关子串）、素材换成
体积摘要、轮询节的 ``task_id`` / ``result_id`` 保持占位符原样（提交之前它们本就还不存在）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from arcreel_market_core.endpoint_definition import (
    RenderedRequest,
    TemplateRenderError,
    build_context,
    definition_media_type,
    render_request,
)
from lib.backends.video_frame_slots import resolve_first_frame_aspect_ratio
from lib.custom_provider.builtin_definitions import declarative_video_capabilities
from lib.custom_provider.declarative_backend import (
    OVERRIDE_BASE_URL,
    apply_path_overrides,
    normalize_declarative_base_url,
)
from lib.custom_provider.path_overrides import NO_PATH_OVERRIDES, PathOverrides, raw_base_url

from .errors import EndpointTestDefinitionError
from .inputs import ASSET_SOURCES, EndpointTestAssets, EndpointTestCredentials, EndpointTestParameters

UNRESOLVED_API_KEY = "{{ api_key }}"
UNRESOLVED_BASE_URL = "{{ base_url }}"

UNRESOLVED_TASK_ID = "{{ task_id }}"
UNRESOLVED_RESULT_ID = "{{ result_id }}"

_MASK_TAIL = 4
_MASK = "****"
_ENCODED_MASK = quote(_MASK, safe="")


@dataclass(frozen=True)
class PreviewedRequest:
    """渲染并脱敏后的一节请求。"""

    method: str
    url: str
    headers: dict[str, str]
    body: object | None


@dataclass(frozen=True)
class RequestPreview:
    """一次预览的全部产出：提交、轮询，以及定义声明了二次取件节时的取件请求。

    ``conversions`` 是「这份请求是怎么算出来的」的说明，形状由 kind 决定、原样进响应体：声明式
    端点的请求全部来自模板直填，没有可说明的换算，故为 ``None``；ComfyUI 端点的尺寸、帧数、种子
    与改图都是算出来的，键见 :class:`~.comfyui.ComfyuiConversions`。
    """

    submit: PreviewedRequest
    poll: PreviewedRequest
    result: PreviewedRequest | None
    conversions: Mapping[str, Any] | None = None


def preview_request(
    definition: Mapping[str, Any],
    parameters: EndpointTestParameters,
    *,
    credentials: EndpointTestCredentials | None = None,
    assets: EndpointTestAssets | None = None,
    placeholder_missing_assets: bool = True,
    path_overrides: PathOverrides = NO_PATH_OVERRIDES,
) -> RequestPreview:
    """渲染 submit / poll / result 三节请求。定义须已过共享校验器。

    ``path_overrides`` 是模型行的路径覆盖（``docs/adr/0101``），与真发同样相对原样 base_url。

    ``placeholder_missing_assets`` 只在独立预览为 True：那里未上传的素材按声明生成占位摘要，
    好让用户对照文档核字段。测试连接的结果体传 False——记录的必须是真发出去的形状，运行时对
    缺席素材是整个字段删除。
    """
    api_key = masked_api_key(credentials.api_key) if credentials else UNRESOLVED_API_KEY
    base_url = _preview_base_url(definition, credentials)
    definition = apply_path_overrides(definition, path_overrides)
    inputs = asset_summaries(definition.get("inputs") or {}, assets, placeholder_missing=placeholder_missing_assets)
    media_type = definition_media_type(definition)
    generation = (
        _video_variables(definition, parameters, inputs)
        if media_type == "video"
        else {
            "prompt": parameters.prompt,
            "aspect_ratio": parameters.aspect_ratio,
            "resolution": parameters.resolution,
            "seed": None,
        }
    )
    context = build_context(
        {
            "api_key": api_key,
            "base_url": base_url,
            OVERRIDE_BASE_URL: raw_base_url(credentials.base_url) if credentials else base_url,
            "model": parameters.model,
            **generation,
            "task_id": UNRESOLVED_TASK_ID,
            "result_id": UNRESOLVED_RESULT_ID,
        },
        inputs,
        definition.get("defaults"),
        media_type=media_type,
    )
    return RequestPreview(
        submit=_preview_section(definition, "submit", context),
        poll=_preview_section(definition, "poll", context),
        result=_preview_section(definition, "result", context) if "result" in definition else None,
    )


def _video_variables(
    definition: Mapping[str, Any], parameters: EndpointTestParameters, inputs: Mapping[str, object]
) -> dict[str, object]:
    """视频定义的生成参数变量。"""
    aspect_ratio = resolve_first_frame_aspect_ratio(
        caps=declarative_video_capabilities(definition),
        aspect_ratio=parameters.aspect_ratio,
        has_first_frame=any(
            inputs.get(name) is not None
            for name, declaration in (definition.get("inputs") or {}).items()
            if declaration.get("source") == "start_image"
        ),
    )
    return {
        "prompt": parameters.prompt,
        "duration": parameters.duration_seconds,
        "duration_seconds": parameters.duration_seconds,
        "aspect_ratio": aspect_ratio,
        "resolution": parameters.resolution,
        "generate_audio": parameters.generate_audio,
        "seed": None,
    }


def asset_summaries(
    declarations: Mapping[str, Mapping[str, str]],
    assets: EndpointTestAssets | None,
    *,
    placeholder_missing: bool = True,
) -> dict[str, object]:
    """把素材换成 ``<data:image/png;base64, 1234 bytes>`` 这样的摘要。

    ``placeholder_missing`` 为 True 时（独立预览），未上传的来源按声明生成占位摘要而不是留空：
    留空会让 ``$when`` 守卫与整串占位符把整个字段删掉，预览出来的请求就少了一节，而真发时用户
    是会带上素材的。为 False 时（测试连接结果体）保持缺席为 ``None``——与运行时
    ``encode_inputs`` 同形，字段照真发那样被删除。
    """
    summaries: dict[str, object] = {}
    for name, declaration in declarations.items():
        source = declaration["source"]
        encoding = declaration["encoding"]
        if ASSET_SOURCES.get(source, False):
            items = assets.items(source) if assets else []
            if items:
                summaries[name] = [
                    _example_url(source, item.mime_type, index)
                    if encoding == "url"
                    else _summary(encoding, item.mime_type, len(item.content))
                    for index, item in enumerate(items, 1)
                ]
            elif placeholder_missing:
                summaries[name] = [
                    _example_url(source, _PLACEHOLDER_MIME_TYPES[source], 1)
                    if encoding == "url"
                    else _placeholder_summary(encoding, source)
                ]
            else:
                summaries[name] = None
            continue
        raw = assets.single(source) if assets else None
        if raw is not None:
            summaries[name] = (
                _example_url(source, raw.mime_type)
                if encoding == "url"
                else _summary(encoding, raw.mime_type, len(raw.content))
            )
        elif placeholder_missing:
            summaries[name] = (
                _example_url(source, _PLACEHOLDER_MIME_TYPES[source])
                if encoding == "url"
                else _placeholder_summary(encoding, source)
            )
        else:
            summaries[name] = None
    return summaries


def masked_api_key(api_key: str) -> str:
    """凭证的打码形：``****`` 加尾 4 位。空串原样返回——空凭证没有可打码的内容。"""
    if not api_key:
        return api_key
    return f"{_MASK}{api_key[-_MASK_TAIL:]}" if len(api_key) > _MASK_TAIL else _MASK


def restore_mask_in_url(url: str) -> str:
    """把 URL 里百分号编码过的打码记号还原成 ``****``。

    只替换编码形，不对凭证本身做任何子串替换——``****`` 的编码形不会出现在一个真实的地址里。
    """
    return url.replace(_ENCODED_MASK, _MASK)


def _preview_base_url(definition: Mapping[str, Any], credentials: EndpointTestCredentials | None) -> str:
    if credentials:
        return normalize_declarative_base_url(credentials.base_url, definition)
    meta = definition.get("meta")
    hints = meta.get("hints") if isinstance(meta, Mapping) else None
    hinted = hints.get("base_url") if isinstance(hints, Mapping) else None
    if isinstance(hinted, str) and hinted:
        return normalize_declarative_base_url(hinted, definition)
    return UNRESOLVED_BASE_URL


def _preview_section(
    definition: Mapping[str, Any],
    section: str,
    context: Mapping[str, object],
) -> PreviewedRequest:
    rendered = _render(definition, section, context)
    return PreviewedRequest(
        method=rendered.method,
        url=rendered.url.replace(_ENCODED_MASK, _MASK),
        headers=dict(rendered.headers),
        body=rendered.body,
    )


def _render(definition: Mapping[str, Any], section: str, context: Mapping[str, object]) -> RenderedRequest:
    try:
        return render_request(
            definition[section],
            context,
            enum_maps=definition.get("enum_maps"),
            auth=definition.get("auth"),
        )
    except TemplateRenderError as exc:
        raise EndpointTestDefinitionError.from_render_failure(section, exc) from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise EndpointTestDefinitionError.from_render_failure(section, str(exc)) from exc


def _summary(encoding: str, mime_type: str, size: int) -> str:
    return f"<{_encoding_label(encoding, mime_type)}, {size} bytes>"


def _placeholder_summary(encoding: str, source: str) -> str:
    return f"<{_encoding_label(encoding, _PLACEHOLDER_MIME_TYPES[source])}, {source} not uploaded>"


def _encoding_label(encoding: str, mime_type: str) -> str:
    return f"data:{mime_type};base64" if encoding == "data_uri" else "base64"


def _example_url(source: str, mime_type: str, index: int | None = None) -> str:
    ext = _URL_EXT_BY_MIME.get(mime_type, ".png")
    suffix = f"_{index}" if index is not None else ""
    return f"https://example.com/arcreel-preview/{source}{suffix}{ext}"


_URL_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


_PLACEHOLDER_MIME_TYPES = {
    "start_image": "image/png",
    "end_image": "image/png",
    "reference_images": "image/png",
    "reference_audio_files": "audio/mpeg",
}
