"""声明式图片定义的调用通道：在 :class:`DeclarativeJobEngine` 上组装图片的请求与产物语义。

与视频通道共用提交、轮询、状态映射、二次取件与产物下载；图片一侧只多出自己的模板变量、
能力声明与产物字段：产物可以是地址，也可以是响应体里内联的 base64。

图片没有续跑协议：服务重启时在途的图片任务由重启恢复记为重启丢失，所以这里不落供应商任务 id；
产物没能取回时也接不回原任务，只能重新生成。
"""

import asyncio
import base64
import binascii
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2

from arcreel_market_core.video_backend_contract import ProviderJobStatus
from lib.backends.artifact_download_guard import IMAGE_ARTIFACT_MAX_BYTES, artifact_http_client
from lib.backends.backend_runtime import ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS
from lib.backends.container_sniff import CONTAINER_HEAD_BYTES, sniff_container
from lib.backends.external_image_inputs import is_definite_external_submit_rejection, on_submit_attempt_ambiguous
from lib.backends.http_status_errors import ProviderTaskFailedError
from lib.backends.image_backends.base import ImageCapability, ImageGenerationRequest, ImageGenerationResult
from lib.custom_provider.declarative_backend import (
    DeclarativeJobEngine,
    DeclarativeRuntimeError,
    JobCall,
    JobState,
    extract_job_status,
    extract_text,
    response_extract_guard,
)
from lib.custom_provider.declarative_image_inputs import finalize_declarative_leases
from lib.custom_provider.path_overrides import NO_PATH_OVERRIDES, PathOverrides
from lib.db.engine import AsyncSessionFactory
from lib.infra.async_thread import run_noninterruptible_sync

_HTTP_TIMEOUT_SECONDS = 60

IMAGE_POLL_TIMEOUT_SECONDS = 1800

IMAGE_SAVE_FAILED_CODE = "declarative_image_save_failed"

_IMAGE_CAPABILITY_BY_FIELD: Mapping[str, ImageCapability] = {
    "text_to_image": ImageCapability.TEXT_TO_IMAGE,
    "image_to_image": ImageCapability.IMAGE_TO_IMAGE,
}


def definition_reference_limit(definition: Mapping[str, Any]) -> int | None:
    """定义声明的参考图上限（通道事实）；未声明或不是正数时为 ``None``，即通道不限张数。

    定义里的 ``max_reference_images: 0`` 沿用协议约定，表示不声明上限。校验器保证声明了图生图就有正数上限。
    """
    value = (definition.get("capabilities") or {}).get("max_reference_images")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def image_capabilities_from_definition(definition: Mapping[str, Any]) -> frozenset[ImageCapability]:
    """图片定义显式声明的图片能力。端点投影与 backend 共读这一份，两处不会给出不同的能力。"""
    declared: Mapping[str, Any] = definition.get("capabilities") or {}
    return frozenset(
        capability for name, capability in _IMAGE_CAPABILITY_BY_FIELD.items() if declared.get(name) is True
    )


@dataclass(frozen=True)
class ImageJobState(JobState):
    """图片定义的判读结果：在 :class:`JobState` 之上加产物地址与内联的 base64 产物。"""

    image_url: str | None
    image_b64: str | None


_DATA_URI_PREFIX = re.compile(r"^data:image/[\w.+-]+;base64,", re.IGNORECASE)

_INLINE_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})


def decode_image_b64(text: str) -> bytes:
    """把 ``image_b64`` 取到的原文解成图片字节，裸 base64 与 ``data:image/...;base64,`` 都认。

    Raises:
        ValueError: 不是合法的 base64，解出来为空，超出图片产物的体积上限，或文件头不是 PNG / JPEG / WebP。
    """
    payload = "".join(_DATA_URI_PREFIX.sub("", text.strip(), count=1).split())
    if len(payload) // 4 * 3 > IMAGE_ARTIFACT_MAX_BYTES:
        raise ValueError(f"inline image exceeds {IMAGE_ARTIFACT_MAX_BYTES} bytes")
    try:
        image = base64.b64decode(payload + "=" * (-len(payload) % 4), validate=True)
    except binascii.Error as exc:
        raise ValueError("image_b64 is not valid base64") from exc
    if not image:
        raise ValueError("image_b64 decoded to an empty image")
    if sniff_container(image[:CONTAINER_HEAD_BYTES]) not in _INLINE_IMAGE_MIMES:
        raise ValueError("image_b64 decoded to bytes that are not a PNG, JPEG or WebP image")
    return image


def extract_image_state(
    body: object,
    extract: Mapping[str, Any],
    *,
    status_map: Mapping[str, str] | None = None,
    status: ProviderJobStatus | None = None,
) -> ImageJobState:
    """按图片定义的一节 ``extract`` 读一份响应体。运行时与验证响应共用的唯一判读实现。"""
    with response_extract_guard():
        job_status, provider_status = extract_job_status(body, extract, status_map=status_map, status=status)
        return ImageJobState(
            body=body,
            status=job_status,
            provider_status=provider_status,
            image_url=extract_text(extract.get("image_url"), body),
            image_b64=extract_text(extract.get("image_b64"), body),
            error=extract_text(extract.get("error"), body),
            result_id=extract_text(extract.get("result_id"), body),
        )


class DeclarativeImageBackend:
    """声明式图片定义的调用通道，实现 ``lib.backends.image_backends.base.ImageBackend`` 协议。"""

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
            read_state=extract_image_state,
            log_label="声明式图片请求",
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

    def with_prefer_image_url(self, prefer_image_url: bool) -> DeclarativeImageBackend:
        """返回应用了模型级图片 URL 偏好的新实例（供 ``#4215`` 注入供应商模型偏好）。"""
        return DeclarativeImageBackend(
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
    def capabilities(self) -> set[ImageCapability]:
        return set(image_capabilities_from_definition(self._definition))

    async def reference_image_limit(self) -> int | None:
        return self._reference_limit

    @property
    def _reference_limit(self) -> int | None:
        return definition_reference_limit(self._definition)

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        references = request.reference_images
        context, prepared_inputs = await self._engine.prepare_request_context(
            {
                "prompt": request.prompt,
                "aspect_ratio": request.aspect_ratio,
                "resolution": request.image_size,
                "seed": request.seed,
            },
            {"reference_images": [Path(ref.path) for ref in references]},
            require_declared_inputs=True,
            task_id=request.task_id,
        )
        call = JobCall(
            poll_timeout_seconds=IMAGE_POLL_TIMEOUT_SECONDS,
            on_provider_response=request.on_provider_response,
            label=None,
        )
        submit_ambiguous = False

        def mark_ambiguous() -> None:
            nonlocal submit_ambiguous
            submit_ambiguous = True

        submitted = False
        outcome_recorded = False
        try:
            async with artifact_http_client(timeout=_HTTP_TIMEOUT_SECONDS, follow_redirects=True) as client:
                with on_submit_attempt_ambiguous(mark_ambiguous):
                    job_id = await self._engine.submit(client, context, call)
                submitted = True
                try:
                    result = await self._collect(client, job_id, call, context, request)
                except DeclarativeRuntimeError as exc:
                    if exc.code != "artifact_download_failed":
                        raise
                    raise DeclarativeRuntimeError(IMAGE_SAVE_FAILED_CODE, detail=str(exc)) from exc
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
                    is_terminal = isinstance(exc, ProviderTaskFailedError) or (
                        isinstance(exc, DeclarativeRuntimeError)
                        and exc.code in {"artifact_download_failed", IMAGE_SAVE_FAILED_CODE}
                    )
                    outcome = "settled" if is_terminal else "ambiguous"
                else:
                    outcome = "rejected" if is_definite_external_submit_rejection(exc) else "ambiguous"
                await finalize_declarative_leases(prepared_inputs, outcome=outcome)
            raise

    async def _collect(
        self,
        client: httpx2.AsyncClient,
        job_id: str,
        call: JobCall,
        context: Mapping[str, object],
        request: ImageGenerationRequest,
    ) -> ImageGenerationResult:
        outcome = await self._engine.poll(client, job_id, call, context=context, is_resume=False)
        final = outcome.result_state or outcome.poll_state
        if not final.image_url:
            await _write_inline_image(final, request.output_path)
            return self._result(request, image_uri=None)
        await self._engine.download(
            client,
            final.image_url,
            request.output_path,
            context,
            max_bytes=IMAGE_ARTIFACT_MAX_BYTES,
            max_wait=ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS,
            trusted_origins=outcome.trusted_origins,
        )
        return self._result(request, image_uri=final.image_url)

    def _result(self, request: ImageGenerationRequest, *, image_uri: str | None) -> ImageGenerationResult:
        return ImageGenerationResult(
            image_path=request.output_path,
            provider=self._provider,
            model=self._model,
            image_uri=image_uri,
            seed=request.seed,
        )


async def _write_inline_image(state: ImageJobState, output_path: Path) -> None:
    """URL 没取到时落盘 base64 产物；两者都没有或解不出图片即判取件失败。"""
    if not state.image_b64:
        raise DeclarativeRuntimeError(
            "declarative_response_extract_failed",
            detail=state.error or "provider reported success but no image matched the definition",
        )
    encoded = state.image_b64

    def decode_and_save() -> None:
        image = decode_image_b64(encoded)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(image)

    try:
        await run_noninterruptible_sync(decode_and_save)
    except ValueError as exc:
        raise DeclarativeRuntimeError("declarative_response_extract_failed", detail=str(exc)) from exc
    except OSError as exc:
        raise DeclarativeRuntimeError(IMAGE_SAVE_FAILED_CODE, detail=str(exc)) from exc
