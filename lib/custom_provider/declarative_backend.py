"""声明式 JSON 提交/轮询调用通道：媒体无关的运行时引擎，以及在其上组装的视频 backend。

住在 ``lib.custom_provider`` 而非 ``lib.backends.video_backends``：本 backend 的输入是自定义调用端点
的定义格式，读定义要用模板引擎与响应提取，而分层契约（``pyproject.toml``
``[tool.importlinter]``）不允许 backend 层反向依赖 ``lib.custom_provider``。方向与
``endpoints.py`` 装配各家 backend 一致——上层消费下层，下层不知道声明式定义的存在。
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
from collections.abc import Awaitable, Callable, Collection, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import httpx2

from arcreel_catalog_core import CatalogEntry
from arcreel_market_core.endpoint_definition import (
    AssetData,
    JsonPathEvaluationError,
    RenderedRequest,
    TemplateRenderError,
    build_context,
    definition_media_type,
    encode_inputs,
    extract_value,
    map_status,
    render_request,
)
from arcreel_market_core.validation_messages import ValidationMessage
from arcreel_market_core.video_backend_contract import (
    ProviderJobStatus,
    ProviderResponseStage,
    ResumeExpiredError,
    VideoCapabilities,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.artifact_download_guard import VIDEO_ARTIFACT_MAX_BYTES, artifact_http_client
from lib.backends.backend_runtime import (
    ProviderJobIdPersistenceMixin,
    faststart_video_artifact,
    notify_provider_response_to,
    poll_with_retry,
    read_reference_images,
    read_video_image_slots,
    request_with_scoped_credentials,
    should_retry_poll,
    stream_to_file,
    submit_post,
    url_origin,
    with_artifact_retry,
)
from lib.backends.external_image_inputs import is_definite_external_submit_rejection, on_submit_attempt_ambiguous
from lib.backends.http_status_errors import redacted_status_error
from lib.backends.image_errors import ImageCapabilityError
from lib.backends.video_backends.metering import video_usage
from lib.billing.metering import Usage
from lib.config.url_utils import strip_base_url_version
from lib.custom_provider.declarative_image_inputs import (
    PreparedDeclarativeInputs,
    definition_image_slot_only_uses_url,
    definition_image_slot_uses_url,
    finalize_declarative_leases,
    prepare_declarative_inputs,
)
from lib.custom_provider.path_overrides import NO_PATH_OVERRIDES, PathOverrides, raw_base_url
from lib.db.engine import AsyncSessionFactory
from lib.db.repositories.usage_repo import MAX_BILLED_DURATION_SECONDS
from lib.infra.logging_utils import format_kwargs_for_log
from lib.infra.retry import NonRetryableError
from lib.infra.validation_messages import default_translate

_HTTP_TIMEOUT_SECONDS = 60
logger = logging.getLogger(__name__)


def _url_without_auth_query(rendered: RenderedRequest) -> str:
    """日志用 URL：``auth.query`` 的凭证是明文参数，写进日志前整段摘掉。

    ``format_kwargs_for_log`` 按键名遮蔽，URL 是单个字符串遮不到里面的凭证；渲染结果
    单列了 ``auth_query``，据此把这些参数从查询串里删掉再入日志。
    """
    if not rendered.auth_query:
        return rendered.url
    head, separator, query = rendered.url.partition("?")
    if not separator:
        return rendered.url
    secrets = {quote(name, safe="") for name in rendered.auth_query}
    kept = [item for item in query.split("&") if item.partition("=")[0] not in secrets]
    return f"{head}?{'&'.join(kept)}" if kept else head


_BASE64_LOG_THRESHOLD = 256
_BASE64_PATTERN = re.compile(r"[A-Za-z0-9+/=\r\n]+")


def _asset_payloads(context: Mapping[str, object]) -> frozenset[str]:
    """一次渲染编码出的素材值。日志据此按来源摘素材，不靠体积猜——一张 1×1 的 PNG 编出来
    比任何阈值都短，按长度判会把它整串写进日志。"""
    inputs = context.get("inputs")
    if not isinstance(inputs, Mapping):
        return frozenset()
    payloads: set[str] = set()
    for value in inputs.values():
        candidates = value if isinstance(value, list) else [value]
        payloads.update(item for item in candidates if isinstance(item, str) and item)
    return frozenset(payloads)


def _body_for_log(value: object, assets: frozenset[str]) -> object:
    """日志用请求体：``encoding: "base64"`` 的素材渲染出来是裸 base64 串，通用格式化器认不出
    （data URI 有前缀可识别，裸串没有），截断后仍会把用户媒体的可还原前缀写进日志。

    首选按来源摘：``assets`` 是同一次渲染编码出的素材值，出现在字符串里就整段换掉，与长度无关，
    也不要求整串相等——定义允许把素材拼进 ``"prefix{{ inputs.first_frame }}"` 这类混合文本，
    那种形状既不等值也过不了纯 base64 兜底。长的先换，短值才不会先吃掉长值的一段。

    形状兜底留给对不上任何素材值的串（如定义在渲染后又拼接过），真实提示词带空格与标点，
    不会命中。"""
    if isinstance(value, str):
        redacted = value
        for payload in sorted(assets, key=len, reverse=True):
            redacted = redacted.replace(payload, f"<asset:{len(payload)} chars>")
        if redacted != value:
            return redacted
        if len(value) >= _BASE64_LOG_THRESHOLD and _BASE64_PATTERN.fullmatch(value):
            return f"<base64:{len(value)} chars>"
        return value
    if isinstance(value, list):
        return [_body_for_log(item, assets) for item in value]
    if isinstance(value, dict):
        return {key: _body_for_log(item, assets) for key, item in value.items()}
    return value


def _headers_with_auth_masked(headers: Mapping[str, str], auth: Mapping[str, Any] | None) -> dict[str, str]:
    """日志用 headers：``auth.headers`` 允许任意名字（如 ``Ocp-Apim-Subscription-Key``），
    ``format_kwargs_for_log`` 按通用敏感词遮不到，按定义声明的键名整体遮掉。"""
    auth_names = {name.lower() for name in (auth or {}).get("headers", {})}
    return {name: "***" if name.lower() in auth_names else value for name, value in headers.items()}


REQUEST_SECTIONS = ("submit", "poll", "result")
_VERSIONED_BASE_URL = re.compile(r"^\s*\{\{\s*base_url\s*\}\}/v\d")


def request_urls(definition: Mapping[str, Any]) -> list[str]:
    """定义里三节请求各自的 URL 模板，缺席的节跳过。

    与 base_url 有关的判定（是否必需、要不要剥版本段）都按整份定义算：提交写死绝对地址、
    轮询才引用 base_url 的定义是合法的，只看提交会让判定与真正发出去的 URL 脱节。
    """
    urls: list[str] = []
    for section in REQUEST_SECTIONS:
        node = definition.get(section)
        if isinstance(node, Mapping):
            urls.append(str(node.get("url", "")))
    return urls


def strips_base_url_version(definition: Mapping[str, Any]) -> bool:
    """定义里有请求以 ``{{ base_url }}`` 加显式版本段起头时，配置末尾的版本段要剥掉。"""
    return any(_VERSIONED_BASE_URL.match(url) for url in request_urls(definition))


def normalize_declarative_base_url(base_url: str, definition: Mapping[str, Any]) -> str:
    """补协议 + 去尾斜杠；定义带显式版本路径时剥配置末尾版本段，避免拼成 ``/v1/v2``。

    无 scheme 的纯域名（如 ``api.aimlapi.com``）补 ``https://``——httpx2 拒收缺协议的相对
    URL，而存量自定义供应商的 ``base_url`` 是不受约束的字符串。预览与真发共用这一份归一化：
    分叉会让预览展示的 URL 与实际提交的不一致。
    """
    stripped = base_url.strip().rstrip("/")
    if stripped and "://" not in stripped:
        stripped = f"https://{stripped}"
    if strips_base_url_version(definition):
        return strip_base_url_version(stripped)
    return stripped


OVERRIDE_BASE_URL = "override_base_url"


def apply_path_overrides(definition: Mapping[str, Any], path_overrides: PathOverrides) -> Mapping[str, Any]:
    """把有覆盖的请求节的 URL 换成「原样 base_url + 覆盖路径」，其余部分原样保留。"""
    if not path_overrides:
        return definition
    rewritten = dict(definition)
    for section, path in path_overrides.items():
        node = definition.get(section)
        if isinstance(node, Mapping):
            rewritten[section] = {**node, "url": f"{{{{ {OVERRIDE_BASE_URL} }}}}{path}"}
    return rewritten


class DeclarativeRuntimeError(RuntimeError):
    """声明式定义执行失败，携带可持久化、本地化的稳定错误码。"""

    def __init__(self, code: str, *, detail: str | ValidationMessage) -> None:
        self.code = code
        self.params = {
            "detail": {"key": detail.key, "params": dict(detail.params)}
            if isinstance(detail, ValidationMessage)
            else detail
        }
        super().__init__(detail.render(default_translate) if isinstance(detail, ValidationMessage) else detail)


@dataclass(frozen=True)
class JobState:
    """一次供应商响应按定义读出的媒体无关部分：状态、错误与二次取件 id。"""

    body: object
    status: ProviderJobStatus
    provider_status: str | None
    error: str | None
    result_id: str | None


def _failure_reason(state: JobState) -> str:
    """供应商判负时给用户看的理由：优先取定义读出的错误信息，没有就报出供应商的原样状态。

    状态映射会把 ``failed`` / ``cancelled`` 之类折进同一个 ``failed`` 档位，只报「供应商判负」
    分不清是供应商拒绝还是任务被取消。
    """
    if state.error:
        return state.error
    if state.provider_status:
        return f"provider reported failure (status: {state.provider_status})"
    return "provider reported failure"


@dataclass(frozen=True)
class ProviderState(JobState):
    """视频定义的判读结果：在 :class:`JobState` 之上加产物地址与计费时长。"""

    video_url: str | None
    duration_seconds: int | None


@contextmanager
def response_extract_guard() -> Generator[None]:
    """把按 ``extract`` 读响应时的求值失败收成稳定错误码，供各媒体类型的判读函数共用。"""
    try:
        yield
    except JsonPathEvaluationError as exc:
        raise DeclarativeRuntimeError("declarative_response_extract_failed", detail=exc.message) from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise DeclarativeRuntimeError("declarative_response_extract_failed", detail=str(exc)) from exc


def extract_job_status(
    body: object,
    extract: Mapping[str, Any],
    *,
    status_map: Mapping[str, str] | None = None,
    status: ProviderJobStatus | None = None,
) -> tuple[ProviderJobStatus, str | None]:
    """按 ``extract`` 的 ``status`` / ``failure`` 读任务状态：命中 ``failure`` 一律判失败。

    返回状态档位与供应商原样状态串；原样状态串只在档位由它映射而来时给出。``status`` 给定时
    （二次取件节只在轮询判成功之后才发得出去）不再读状态路径。
    """
    failure = extract_value(extract["failure"], body) if "failure" in extract else None
    if status is not None:
        return (ProviderJobStatus.FAILED if failure is not None else status), None
    raw = extract_value(extract.get("status"), body)
    mapped = map_status(raw, status_map)
    if failure is not None:
        return ProviderJobStatus.FAILED, None
    return mapped, text_or_none(raw)


def extract_provider_state(
    body: object,
    extract: Mapping[str, Any],
    *,
    status_map: Mapping[str, str] | None = None,
    status: ProviderJobStatus | None = None,
) -> ProviderState:
    """按视频定义的一节 ``extract`` 读一份响应体。运行时与验证响应共用的唯一判读实现。

    验证响应之所以能替代真花钱的调用，全靠它给出的判定与运行时逐字一致；两处各读一遍
    ``extract``，只要有一处对 ``failure`` 或状态回落的处理稍有出入，验证就会在用户最信任它的
    场合给出反的结论。
    """
    with response_extract_guard():
        job_status, provider_status = extract_job_status(body, extract, status_map=status_map, status=status)
        return ProviderState(
            body=body,
            status=job_status,
            provider_status=provider_status,
            video_url=extract_text(extract.get("video_url"), body),
            error=extract_text(extract.get("error"), body),
            result_id=extract_text(extract.get("result_id"), body),
            duration_seconds=extract_duration((extract.get("usage") or {}).get("duration_seconds"), body),
        )


def text_or_none(value: object | None) -> str | None:
    """把取到的值收成文案：空白与缺席一律 ``None``。"""
    if value is None:
        return None
    return str(value).strip() or None


def extract_text(spec: object | None, body: object) -> str | None:
    """按一条提取规则取字符串；无命中或空白一律 ``None``。"""
    if spec is None:
        return None
    return text_or_none(extract_value(spec, body))


def extract_duration(spec: object | None, body: object) -> int | None:
    """按 ``usage.duration_seconds`` 取计费时长：half-up 取整后越界即视为未回报。"""
    if spec is None:
        return None
    raw = extract_value(spec, body)
    try:
        value = int(Decimal(str(raw)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except JsonPathEvaluationError:
        raise
    except (InvalidOperation, TypeError, ValueError):
        return None
    return value if 0 < value <= MAX_BILLED_DURATION_SECONDS else None


class StateReader[StateT: JobState](Protocol):
    """按一节 ``extract`` 读响应体的判读函数，签名同 :func:`extract_provider_state`。"""

    def __call__(
        self,
        body: object,
        extract: Mapping[str, Any],
        *,
        status_map: Mapping[str, str] | None = None,
        status: ProviderJobStatus | None = None,
    ) -> StateT: ...


Origin = tuple[str, str, int | None]
AssetPaths = Path | list[Path] | None


@dataclass(frozen=True)
class JobCall:
    """一次生成调用交给引擎的媒体无关部分：轮询预算与响应留痕。"""

    poll_timeout_seconds: float
    on_provider_response: Callable[[ProviderResponseStage, object], Awaitable[None]] | None
    label: str | None
    on_provider_resubmit_unsafe: Callable[[], None] | None = None


@dataclass(frozen=True)
class JobOutcome[StateT: JobState]:
    """供应商判成功后的读数。

    ``result_state`` 是二次取件节的判读，定义没有 ``result`` 节时为 ``None``；``trusted_origins``
    是本次调用带凭证访问过的请求源，产物下载据此决定是否附带凭证。
    """

    poll_state: StateT
    result_state: StateT | None
    trusted_origins: frozenset[Origin]


class DeclarativeJobEngine[StateT: JobState]:
    """声明式定义的提交、轮询、状态映射、二次取件与产物下载，与媒体类型无关。

    媒体专属的部分由组装方给出：模板变量与素材、判读响应的 ``read_state``（产物字段）、产物
    体积上限与结果对象。错误一律收成 :class:`DeclarativeRuntimeError` 的稳定错误码。
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        definition: Mapping[str, Any],
        provider: str,
        read_state: StateReader[StateT],
        log_label: str,
        path_overrides: PathOverrides = NO_PATH_OVERRIDES,
        prefer_image_url: bool = False,
        external_image_session_factory: AsyncSessionFactory | None = None,
        external_image_data_root: Path | None = None,
    ) -> None:
        self._api_key = api_key
        self._raw_base_url = raw_base_url(base_url)
        self._base_url = normalize_declarative_base_url(base_url, definition)
        self._source_definition = definition
        self._model = model
        self._definition = apply_path_overrides(definition, path_overrides)
        self._provider = provider
        self._read_state = read_state
        self._log_label = log_label
        self._prefer_image_url = prefer_image_url
        self._external_image_session_factory = external_image_session_factory
        self._external_image_data_root = external_image_data_root

    @property
    def external_image_session_factory(self) -> AsyncSessionFactory | None:
        return self._external_image_session_factory

    @property
    def base_url(self) -> str:
        """供应商配置的域名（补协议、去尾斜杠，未归一化），提交后随任务落库供续跑回放。"""
        return self._raw_base_url

    @property
    def prefer_image_url(self) -> bool:
        """模型级图片 URL 偏好开关（供 ``#4215`` 将 ``data_uri`` 图片槽位覆写为外部图片 URL）。"""
        return self._prefer_image_url

    def image_input_uses_url(self, slot: str) -> bool:
        """指定图片输入槽位在当前定义与模型偏好下是否存在需要外部图片 URL 的声明。"""
        return definition_image_slot_uses_url(
            self._definition,
            slot,
            prefer_image_url=self._prefer_image_url,
        )

    def image_input_skips_inline_compression(self, slot: str) -> bool:
        """指定图片输入槽位的全部绑定是否均走外部 URL（混合 url + base64 绑定时不跳过内联压缩）。"""
        return definition_image_slot_only_uses_url(
            self._definition,
            slot,
            prefer_image_url=self._prefer_image_url,
        )

    async def prepare_request_context(
        self,
        variables: Mapping[str, object],
        assets: Mapping[str, AssetPaths],
        *,
        reference_image_asset_uris: Sequence[str | None] | None = None,
        submitted_base_url: str | None = None,
        require_declared_inputs: bool = False,
        task_id: str | None = None,
    ) -> tuple[dict[str, object], PreparedDeclarativeInputs]:
        """异步构造提交期模板上下文：走 URL 的槽位跳过本地读字节并签发外部取图租约。"""
        try:
            prepared = await prepare_declarative_inputs(
                self._definition,
                assets,
                provider=self._provider,
                model=self._model,
                prefer_image_url=self._prefer_image_url,
                reference_image_asset_uris=reference_image_asset_uris,
                require_declared_inputs=require_declared_inputs,
                task_id=task_id,
                session_factory=self._external_image_session_factory,
                data_root=self._external_image_data_root,
            )
            context = build_context(
                {
                    "api_key": self._api_key,
                    "base_url": (
                        normalize_declarative_base_url(submitted_base_url, self._source_definition)
                        if submitted_base_url
                        else self._base_url
                    ),
                    OVERRIDE_BASE_URL: raw_base_url(submitted_base_url) if submitted_base_url else self._raw_base_url,
                    "model": self._model,
                    **variables,
                },
                prepared.encoded,
                self._definition.get("defaults"),
                media_type=definition_media_type(self._definition),
            )
            return context, prepared
        except TemplateRenderError as exc:
            raise DeclarativeRuntimeError("declarative_template_render_failed", detail=exc.message) from exc
        except (OSError, ValueError) as exc:
            raise DeclarativeRuntimeError("declarative_template_render_failed", detail=str(exc)) from exc

    def request_context(
        self,
        variables: Mapping[str, object],
        assets: Mapping[str, AssetPaths],
        *,
        submitted_base_url: str | None = None,
        require_declared_inputs: bool = False,
    ) -> dict[str, object]:
        """构造模板上下文：凭证、域名与模型之外的变量和素材由组装方按媒体类型给出。

        ``require_declared_inputs`` 只在提交路径为真：素材是提交的输入，续跑的请求本就不带
        素材（校验器也禁止 poll / result 模板引用 inputs），在续跑上查必需项会把每一笔
        「必需图输入」端点的已付费任务判死在第一次轮询之前。
        """
        declarations = self._definition.get("inputs") or {}
        if require_declared_inputs:
            declared_sources = {declaration["source"] for declaration in declarations.values()}
            if assets.get("reference_images") and "reference_images" not in declared_sources:
                if definition_media_type(self._definition) == "image":
                    raise ImageCapabilityError(
                        "image_capability_missing_i2i", provider=self._provider, model=self._model
                    )
                raise VideoCapabilityError("video_reference_images_unsupported", model=self._model)
            if assets.get("start_image") is not None and "start_image" not in declared_sources:
                raise VideoCapabilityError("video_first_frame_unsupported", provider=self._provider, model=self._model)
            if assets.get("end_image") is not None and "end_image" not in declared_sources:
                raise VideoCapabilityError("video_last_frame_unsupported", provider=self._provider, model=self._model)
        try:
            references = assets.get("reference_images")
            paths = references if isinstance(references, list) else []
            if definition_media_type(self._definition) == "image":
                images = {image.path: image for image in read_reference_images(paths, self._model)}
            else:
                start = assets.get("start_image")
                end = assets.get("end_image")
                images = read_video_image_slots(
                    Path(start) if isinstance(start, (str, Path)) else None,
                    Path(end) if isinstance(end, (str, Path)) else None,
                    paths,
                    self._model,
                )
            loaded = {}
            for name, value in assets.items():
                if name == "reference_audio_files":
                    loaded[name] = self._audio_assets(value if isinstance(value, list) else [])
                elif isinstance(value, list):
                    loaded[name] = [
                        AssetData(images[Path(path)].mime, images[Path(path)].content) for path in value
                    ] or None
                elif value is not None:
                    loaded[name] = AssetData(images[Path(value)].mime, images[Path(value)].content)
                else:
                    loaded[name] = None
            encoded = encode_inputs(declarations, loaded)
            missing = (
                [name for name, value in encoded.items() if declarations[name].get("required") and not value]
                if require_declared_inputs
                else []
            )
            if missing:
                raise DeclarativeRuntimeError(
                    "declarative_template_render_failed",
                    detail=f"required inputs are missing: {', '.join(sorted(missing))}",
                )
            return build_context(
                {
                    "api_key": self._api_key,
                    "base_url": (
                        normalize_declarative_base_url(submitted_base_url, self._source_definition)
                        if submitted_base_url
                        else self._base_url
                    ),
                    OVERRIDE_BASE_URL: raw_base_url(submitted_base_url) if submitted_base_url else self._raw_base_url,
                    "model": self._model,
                    **variables,
                },
                encoded,
                self._definition.get("defaults"),
                media_type=definition_media_type(self._definition),
            )
        except TemplateRenderError as exc:
            raise DeclarativeRuntimeError("declarative_template_render_failed", detail=exc.message) from exc
        except OSError as exc:
            raise DeclarativeRuntimeError("declarative_template_render_failed", detail=str(exc)) from exc

    @staticmethod
    def _audio_assets(paths: list[Path]) -> list[AssetData] | None:
        return [
            AssetData(mimetypes.guess_type(path.name)[0] or "application/octet-stream", path.read_bytes())
            for path in paths
        ] or None

    def _render(self, section: Mapping[str, Any], context: Mapping[str, object]):
        try:
            return render_request(
                section,
                context,
                enum_maps=self._definition.get("enum_maps"),
                auth=self._definition.get("auth"),
            )
        except TemplateRenderError as exc:
            raise DeclarativeRuntimeError("declarative_template_render_failed", detail=exc.message) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise DeclarativeRuntimeError("declarative_template_render_failed", detail=str(exc)) from exc

    def _endpoint_origin(self, section: Mapping[str, Any], context: Mapping[str, object]) -> Origin:
        """该节渲染出的请求地址的源——凭证实际发往的那个。

        取的是渲染结果而不是响应上的 URL：后者是跟随重定向之后的终点，跨源跳转时凭证早已
        被卸掉，把它当可信源等于把凭证发给一个从没验证过的第三方主机。
        """
        return url_origin(self._render(section, context).url)

    async def _send(
        self,
        client: httpx2.AsyncClient,
        section: Mapping[str, Any],
        context: Mapping[str, object],
    ) -> httpx2.Response:
        response = await self._send_without_status(client, section, context)
        try:
            response.raise_for_status()
        except httpx2.HTTPStatusError as exc:
            raise redacted_status_error(exc) from None
        return response

    async def submit(self, client: httpx2.AsyncClient, context: Mapping[str, object], call: JobCall) -> str:
        """发提交请求并取供应商任务 id。"""
        section = self._definition["submit"]

        async def post() -> httpx2.Response:
            response = await self._send_without_status(client, section, context)
            if response.status_code >= 400:
                await self._record_response(response, call, "submit")
            return response

        response = await submit_post(post, provider=self._provider, on_resubmit_unsafe=call.on_provider_resubmit_unsafe)
        body = await self._response_body(response, call, "submit")
        try:
            job_id = extract_value(section["extract"]["task_id"], body)
            error = extract_text(section["extract"].get("error"), body)
        except JsonPathEvaluationError as exc:
            raise DeclarativeRuntimeError("declarative_response_extract_failed", detail=exc.message) from exc
        except (TypeError, ValueError) as exc:
            raise DeclarativeRuntimeError("declarative_response_extract_failed", detail=str(exc)) from exc
        task_id = str(job_id).strip() if job_id is not None and not isinstance(job_id, (list, dict)) else ""
        if not task_id:
            raise DeclarativeRuntimeError(
                "declarative_response_extract_failed",
                detail=error or "submit response did not contain a provider task id",
            )
        return task_id

    async def _send_without_status(
        self,
        client: httpx2.AsyncClient,
        section: Mapping[str, Any],
        context: Mapping[str, object],
    ) -> httpx2.Response:
        rendered = self._render(section, context)
        logger.info(
            "%s: %s",
            self._log_label,
            format_kwargs_for_log(
                {
                    "method": rendered.method,
                    "url": _url_without_auth_query(rendered),
                    "headers": _headers_with_auth_masked(rendered.headers, self._definition.get("auth")),
                    "body": _body_for_log(rendered.body, _asset_payloads(context)),
                }
            ),
        )
        return await request_with_scoped_credentials(
            client,
            rendered.method,
            rendered.url,
            headers=rendered.headers,
            json=rendered.body if rendered.body is not None else None,
            auth_query=rendered.auth_query,
        )

    async def poll(
        self,
        client: httpx2.AsyncClient,
        job_id: str,
        call: JobCall,
        *,
        context: Mapping[str, object],
        is_resume: bool,
    ) -> JobOutcome[StateT]:
        """轮询到供应商判成功，定义有 ``result`` 节时再二次取件。

        供应商判失败抛 ``poll_with_retry`` 的终态错误；续跑期轮询端点 404 抛
        :class:`ResumeExpiredError`。产物字段是否齐全由组装方判定。
        """
        poll_context = {**context, "task_id": job_id}
        trusted_origins = {
            url_origin(self._render({"method": "GET", "url": self._definition["submit"]["url"]}, context).url)
        }

        async def fetch(
            section: Mapping[str, Any],
            section_context: Mapping[str, object],
            *,
            stage: ProviderResponseStage,
            expire_on_404: bool,
        ) -> object:
            """取件一次，失败响应一律留痕。

            只有轮询端点的 404 意味着「远端任务没了」：那是任务本身的地址。result 端点的
            404 说的是产物还没就绪，续跑期把它判成过期会永久丢掉一条已经成功的付费任务，
            它该留给取件预算去重试。
            """
            try:
                response = await self._send(client, section, section_context)
            except httpx2.HTTPStatusError as exc:
                await self._record_response(exc.response, call, stage)
                if expire_on_404 and is_resume and exc.response.status_code == 404:
                    raise ResumeExpiredError(job_id=job_id, provider=self._provider) from exc
                raise
            trusted_origins.add(self._endpoint_origin(section, section_context))
            return await self._response_body(response, call, stage)

        async def poll_once() -> StateT:
            return self._extract_state(
                await fetch(
                    self._definition["poll"],
                    poll_context,
                    stage="poll",
                    expire_on_404=bool(self._definition["poll"].get("expire_on_404", True)),
                ),
                self._definition["poll"]["extract"],
            )

        final = await poll_with_retry(
            poll_fn=poll_once,
            is_done=lambda state: state.status is ProviderJobStatus.SUCCEEDED,
            is_failed=lambda state: _failure_reason(state) if state.status is ProviderJobStatus.FAILED else None,
            max_wait=call.poll_timeout_seconds,
            retry_if=should_retry_poll,
            label=self._provider,
        )
        if "result" not in self._definition:
            return JobOutcome(poll_state=final, result_state=None, trusted_origins=frozenset(trusted_origins))
        result_context = {**poll_context, "result_id": final.result_id}

        async def fetch_result() -> object:
            return await fetch(self._definition["result"], result_context, stage="result", expire_on_404=False)

        try:
            result_body = await with_artifact_retry(
                fetch_result,
                label=f"{self._provider} result",
                retry_if=should_retry_poll,
                max_wait=call.poll_timeout_seconds,
            )
        except (ResumeExpiredError, DeclarativeRuntimeError, NonRetryableError):
            raise
        except Exception as exc:
            raise DeclarativeRuntimeError("artifact_download_failed", detail=str(exc)) from exc
        result_state = self._extract_state(
            result_body,
            self._definition["result"]["extract"],
            status=ProviderJobStatus.SUCCEEDED,
        )
        return JobOutcome(poll_state=final, result_state=result_state, trusted_origins=frozenset(trusted_origins))

    def _extract_state(
        self,
        body: object,
        extract: Mapping[str, Any],
        *,
        status: ProviderJobStatus | None = None,
    ) -> StateT:
        return self._read_state(body, extract, status_map=self._definition.get("status_map"), status=status)

    @staticmethod
    async def _response_body(response: httpx2.Response, call: JobCall, stage: ProviderResponseStage) -> object:
        try:
            body = response.json()
        except ValueError as exc:
            await _notify(call, stage, response.text)
            raise DeclarativeRuntimeError(
                "declarative_response_extract_failed", detail="provider response was not valid JSON"
            ) from exc
        await _notify(call, stage, body)
        return body

    @staticmethod
    async def _record_response(response: httpx2.Response, call: JobCall, stage: ProviderResponseStage) -> None:
        """留痕失败响应；非 JSON 体存截断后的原文，不因此让任务多失败一种方式。"""
        try:
            body: object = response.json()
        except ValueError:
            body = response.text
        await _notify(call, stage, body)

    async def download(
        self,
        client: httpx2.AsyncClient,
        url: str,
        output_path: Path,
        context: Mapping[str, object],
        *,
        max_bytes: int,
        max_wait: float,
        trusted_origins: Collection[Origin],
    ) -> None:
        """把产物地址下载到 ``output_path``，体积超过 ``max_bytes`` 即中止。"""
        credential_origin = url_origin(url)
        rendered = (
            self._render({"method": "GET", "url": url}, context) if credential_origin in trusted_origins else None
        )

        async def download_once() -> None:
            await stream_to_file(
                client,
                rendered.url if rendered is not None else url,
                output_path,
                max_bytes=max_bytes,
                headers=rendered.headers if rendered is not None else None,
                credential_origin=credential_origin if rendered is not None else None,
                auth_query=rendered.auth_query if rendered is not None else None,
            )

        try:
            await with_artifact_retry(
                download_once,
                label=f"{self._provider} artifact download",
                max_wait=max_wait,
            )
        except NonRetryableError:
            raise
        except Exception as exc:
            raise DeclarativeRuntimeError("artifact_download_failed", detail=str(exc)) from exc
        await faststart_video_artifact(output_path)


async def _notify(call: JobCall, stage: ProviderResponseStage, body: object) -> None:
    await notify_provider_response_to(call.on_provider_response, stage, body, label=call.label)


class DeclarativeVideoBackend(ProviderJobIdPersistenceMixin):
    """声明式视频定义的调用通道：在 :class:`DeclarativeJobEngine` 上组装视频的请求与产物语义。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        definition: Mapping[str, Any],
        provider: str,
        path_overrides: PathOverrides = NO_PATH_OVERRIDES,
        prefer_image_url: bool = False,
        external_image_session_factory: AsyncSessionFactory | None = None,
        external_image_data_root: Path | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._path_overrides = path_overrides
        self._prefer_image_url = prefer_image_url
        self._external_image_session_factory = external_image_session_factory
        self._external_image_data_root = external_image_data_root
        self._engine = DeclarativeJobEngine(
            api_key=api_key,
            base_url=base_url,
            model=model,
            definition=definition,
            provider=provider,
            read_state=extract_provider_state,
            log_label="声明式视频请求",
            path_overrides=path_overrides,
            prefer_image_url=prefer_image_url,
            external_image_session_factory=external_image_session_factory,
            external_image_data_root=external_image_data_root,
        )
        self._model = model
        self._definition = definition
        self._provider = provider

    @property
    def external_image_session_factory(self) -> AsyncSessionFactory | None:
        return self._external_image_session_factory

    def with_prefer_image_url(self, prefer_image_url: bool) -> DeclarativeVideoBackend:
        """返回应用了模型级图片 URL 偏好的新实例（供 ``#4215`` 注入供应商模型偏好）。"""
        return DeclarativeVideoBackend(
            api_key=self._api_key,
            base_url=self._base_url,
            model=self._model,
            definition=self._definition,
            provider=self._provider,
            path_overrides=self._path_overrides,
            prefer_image_url=prefer_image_url,
            external_image_session_factory=self._external_image_session_factory,
            external_image_data_root=self._external_image_data_root,
        )

    def image_input_uses_url(self, slot: str) -> bool:
        return self._engine.image_input_uses_url(slot)

    def image_input_skips_inline_compression(self, slot: str) -> bool:
        return self._engine.image_input_skips_inline_compression(slot)

    @property
    def name(self) -> str:
        return self._provider

    @property
    def model(self) -> str:
        return self._model

    @property
    def video_capabilities(self) -> VideoCapabilities:
        from lib.custom_provider.capabilities import video_capabilities_from_definition

        return video_capabilities_from_definition(self._definition)

    def metered_usage(
        self,
        model: str,
        request: VideoGenerationRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | None = None,
    ) -> Usage:
        """这次请求的计量，见 :func:`declarative_video_usage`；按定义计量，与模型和条目无关。"""
        del model, entry
        return declarative_video_usage(self._definition, request, result)

    async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        context, prepared_inputs = await self._prepare_request_context(request, require_declared_inputs=True)
        submit_ambiguous = False

        def mark_ambiguous() -> None:
            nonlocal submit_ambiguous
            submit_ambiguous = True

        submitted = False
        outcome_recorded = False
        try:
            async with artifact_http_client(timeout=_HTTP_TIMEOUT_SECONDS, follow_redirects=True) as client:
                with on_submit_attempt_ambiguous(mark_ambiguous):
                    job_id = await self._engine.submit(client, context, _job_call(request))
                submitted = True
                await self._persist_provider_job_id(
                    request, job_id, provider=self._provider, endpoint=self._engine.base_url
                )
                result = await self._poll_download(client, job_id, request, context=context, is_resume=False)
                await finalize_declarative_leases(
                    prepared_inputs, outcome="ambiguous" if submit_ambiguous else "settled"
                )
                outcome_recorded = True
                return result
        except asyncio.CancelledError:
            await finalize_declarative_leases(prepared_inputs, outcome="ambiguous")
            outcome_recorded = True
            raise
        except Exception as exc:
            if not outcome_recorded:
                if submit_ambiguous:
                    outcome = "ambiguous"
                elif submitted:
                    is_terminal = isinstance(exc, DeclarativeRuntimeError) and exc.code in {
                        "declarative_job_failed",
                        "artifact_download_failed",
                    }
                    outcome = "settled" if is_terminal else "ambiguous"
                else:
                    outcome = "rejected" if is_definite_external_submit_rejection(exc) else "ambiguous"
                await finalize_declarative_leases(prepared_inputs, outcome=outcome)
            raise

    async def resume_video(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
        context = await asyncio.to_thread(self._request_context, request)
        async with artifact_http_client(timeout=_HTTP_TIMEOUT_SECONDS, follow_redirects=True) as client:
            return await self._poll_download(client, job_id, request, context=context, is_resume=True)

    async def _prepare_request_context(
        self, request: VideoGenerationRequest, *, require_declared_inputs: bool = False
    ) -> tuple[dict[str, object], PreparedDeclarativeInputs]:
        return await self._engine.prepare_request_context(
            {
                "prompt": request.prompt,
                "duration": request.duration_seconds,
                "duration_seconds": request.duration_seconds,
                "aspect_ratio": request.aspect_ratio,
                "resolution": request.resolution,
                "generate_audio": request.generate_audio,
                "seed": request.seed,
            },
            {
                "start_image": request.start_image,
                "end_image": request.end_image,
                "reference_images": request.reference_images,
                "reference_audio_files": request.reference_audio_files,
            },
            reference_image_asset_uris=request.reference_image_asset_uris,
            submitted_base_url=request.submitted_base_url,
            require_declared_inputs=require_declared_inputs,
            task_id=request.task_id,
        )

    def _request_context(
        self, request: VideoGenerationRequest, *, require_declared_inputs: bool = False
    ) -> dict[str, object]:
        return self._engine.request_context(
            {
                "prompt": request.prompt,
                "duration": request.duration_seconds,
                "duration_seconds": request.duration_seconds,
                "aspect_ratio": request.aspect_ratio,
                "resolution": request.resolution,
                "generate_audio": request.generate_audio,
                "seed": request.seed,
            },
            {
                "start_image": request.start_image,
                "end_image": request.end_image,
                "reference_images": request.reference_images,
                "reference_audio_files": request.reference_audio_files,
            },
            submitted_base_url=request.submitted_base_url,
            require_declared_inputs=require_declared_inputs,
        )

    async def _poll_download(
        self,
        client: httpx2.AsyncClient,
        job_id: str,
        request: VideoGenerationRequest,
        *,
        context: Mapping[str, object],
        is_resume: bool,
    ) -> VideoGenerationResult:
        outcome = await self._engine.poll(client, job_id, _job_call(request), context=context, is_resume=is_resume)
        final = outcome.poll_state
        video_url = final.video_url
        duration = final.duration_seconds
        if outcome.result_state is not None:
            video_url = outcome.result_state.video_url
            duration = outcome.result_state.duration_seconds or duration
            final = outcome.result_state
        if not video_url:
            raise DeclarativeRuntimeError(
                "declarative_response_extract_failed",
                detail=final.error or "provider reported success but no video URL matched the definition",
            )
        await self._engine.download(
            client,
            video_url,
            request.output_path,
            context,
            max_bytes=VIDEO_ARTIFACT_MAX_BYTES,
            max_wait=request.poll_timeout_seconds,
            trusted_origins=outcome.trusted_origins,
        )
        return VideoGenerationResult(
            video_path=request.output_path,
            provider=self._provider,
            model=self._model,
            duration_seconds=duration or request.duration_seconds,
            video_uri=video_url,
            task_id=job_id,
            generate_audio=(request.video_capabilities or self.video_capabilities)
            .audio_track_for_route("r2v" if request.reference_images else "i2v")
            .output_audio(request.generate_audio),
        )


def declarative_video_usage(
    definition: Mapping[str, Any], request: VideoGenerationRequest, result: VideoGenerationResult | None = None
) -> Usage:
    """声明式视频定义的一次请求的计量（见 :mod:`lib.backends.video_backends.metering`）。

    分辨率取请求档位，请求没给时取定义的 ``defaults.resolution``（与模板上下文同一个补缺规则）；是否有声按定义
    声明的音轨形态判定，开关可控时取请求值。
    """
    from lib.custom_provider.capabilities import video_capabilities_from_definition

    defaults = definition.get("defaults")
    default_resolution = defaults.get("resolution") if isinstance(defaults, Mapping) else None
    resolution = request.resolution or (default_resolution if isinstance(default_resolution, str) else None)
    caps = request.video_capabilities or video_capabilities_from_definition(definition)
    audio = caps.audio_track_for_route("r2v" if request.reference_images else "i2v").output_audio(
        request.generate_audio
    )
    return video_usage(request, result, seconds=request.duration_seconds, resolution=resolution, audio=audio)


def _job_call(request: VideoGenerationRequest) -> JobCall:
    return JobCall(
        poll_timeout_seconds=request.poll_timeout_seconds,
        on_provider_response=request.on_provider_response,
        label=request.task_id,
        on_provider_resubmit_unsafe=request.on_provider_resubmit_unsafe,
    )
