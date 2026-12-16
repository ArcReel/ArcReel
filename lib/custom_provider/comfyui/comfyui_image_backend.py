"""ComfyUI 端点的图像调用通道。

与视频通道（:mod:`.comfyui_backend`）共用同一个客户端（:mod:`.comfyui_client`）、同一个请求体
构造层（:mod:`.request_builder`）与同一份执行层（:mod:`.comfyui_execution`）。本模块只剩图像这一侧独有的三件事：参考图的上传、``bindings``
推出的能力集与参考图上限、把取回的产物装成 ``ImageGenerationResult``。

与视频通道的两处实质差别：

* **不续跑。** ``ImageBackend`` 协议没有 ``resume`` 这一格，``prompt_id`` 也就无处持久化
  （``ImageGenerationRequest`` 不带 ``task_id``）。进程在轮询中途重启时，worker 的孤儿处置把
  image 任务一律标 ``restart_lost_image``——提交本身已经发生过，重新提交等于让用户的显卡把同一
  张图再跑一遍。取消与超时仍然叫停远端：那一格不需要持久化，``prompt_id`` 就在手里。
* **多产物只进日志。** ``batch_size > 1`` 的 workflow 一次出多张，本通道取第一张；
  ``ImageGenerationResult`` 没有 ``result.warnings`` 那样的提示位（视频通道有），故这句提示只落
  日志。导入期的绑定推断另有一条 ``batch_size_above_one`` 的界面提示，用户在保存端点之前就看得到。
"""

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar
from uuid import uuid4

import httpx2

from arcreel_market_core.comfyui.bindings import CONTROL_BINDING_KEYS, targets_of
from arcreel_market_core.video_backend_contract import ProviderResponseStage
from lib.backends.artifact_download_guard import artifact_http_client
from lib.backends.backend_runtime import ReferenceImageData, notify_provider_response_to, read_reference_images
from lib.backends.external_image_inputs import UrlImageInputMixin
from lib.backends.image_backends.base import (
    ImageCapability,
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageGenerationResult,
)
from lib.backends.input_limits import excess_image_names
from lib.custom_provider.comfyui.capabilities import takes_reference_images
from lib.custom_provider.comfyui.comfyui_client import ComfyuiClient, client_id_for, upload_filename
from lib.custom_provider.comfyui.comfyui_execution import HTTP_TIMEOUT_SECONDS, ComfyuiExecution
from lib.custom_provider.comfyui.director_controls import FrozenDirectorControls, freeze_director_controls
from lib.custom_provider.comfyui.request_builder import MediaInputs, build_workflow

logger = logging.getLogger(__name__)

MEDIA_TYPE = "image"

IMAGE_POLL_TIMEOUT_SECONDS = 1800


class ComfyuiImageBackend(UrlImageInputMixin):
    """把一份 ComfyUI 端点定义跑成一张图（本地节点上传图片字节，不支持外部图片 URL）。

    实现 ``lib.backends.image_backends.base.ImageBackend`` 协议。一次生成的四段与视频通道同构：上传参考图
    换回服务端认的引用名 → 在底稿深拷贝上构造实发 workflow → ``POST /prompt`` 拿 ``prompt_id`` →
    轮询 ``/history`` 到终态后按 ``output`` 绑定取产物下载入库。
    """

    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset()

    def __init__(
        self,
        *,
        provider_id: str,
        model: str,
        base_url: str,
        api_key: str,
        definition: Mapping[str, Any],
        job_label: str | None = None,
    ) -> None:
        """``job_label`` 进上传文件名与 ``client_id``，让用户在 ComfyUI 的队列界面上认出是谁发的。

        图像请求不带 ``task_id``（``ImageGenerationRequest`` 没有这一维），故这里没有 worker 路径
        与非 worker 路径之分：调用方给了标签就用它，没给就回落到一串随机 hex——认不出是谁发的，
        但不会与别的调用方撞名、覆盖掉对方的上传。
        """
        self._provider = provider_id
        self._model = model
        self._definition = definition
        self._job_label = job_label
        self._client = ComfyuiClient(base_url=base_url, api_key=api_key, definition=definition)
        self._execution = ComfyuiExecution(client=self._client, definition=definition, media_type=MEDIA_TYPE)

    @property
    def name(self) -> str:
        return self._provider

    @property
    def model(self) -> str:
        return self._model

    @property
    def capabilities(self) -> set[ImageCapability]:
        """这份 workflow 的绑定表说它能做什么。

        端点投影（``endpoints.comfyui_endpoint_spec``）与这里共用 :func:`binding_image_capabilities`
        一份实现：投影那一份决定这个模型行进哪个桶，这一份是 ``media_generator`` 发请求之前的兜底
        闸门，两者说的必须是同一件事——否则一个进得了 i2i 桶的端点会在闸门上被自己挡掉。
        """
        return set(binding_image_capabilities(self._definition))

    async def reference_image_limit(self) -> int | None:
        return binding_reference_limit(self._definition)

    @property
    def _reference_slots(self) -> int:
        return len(targets_of((self._definition.get("bindings") or {}).get("reference_images")))

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        count = len(request.reference_images)
        if count > self._reference_slots:
            raise ImageCapabilityError(
                "image_reference_images_exceeded",
                names=excess_image_names(self._reference_slots, count, (ref.path for ref in request.reference_images)),
                model=self._model,
                limit=self._reference_slots,
                count=count,
            )
        bindings = self._definition["bindings"]
        controls = FrozenDirectorControls(())
        if any(key in bindings or getattr(request, key) is not None for key in CONTROL_BINDING_KEYS):
            controls = await asyncio.to_thread(freeze_director_controls, self._definition, request)
        if controls.images or bindings.get("aspect_ratio"):
            await asyncio.to_thread(
                build_workflow,
                self._definition,
                prompt=request.prompt,
                aspect_ratio=request.aspect_ratio,
                resolution=request.image_size,
                media=MediaInputs(
                    reference_images=tuple(str(path) for path in request.reference_images),
                    **{image.key: f"{image.key}.png" for image in controls.images},
                ),
                seed=request.seed,
            )
        job_label = self._job_label or uuid4().hex
        async with artifact_http_client(timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=True) as http:
            media = await self._upload_media(http, request, controls, job_label=job_label)
            built = await asyncio.to_thread(
                build_workflow,
                self._definition,
                prompt=request.prompt,
                aspect_ratio=request.aspect_ratio,
                resolution=request.image_size,
                media=media,
                seed=request.seed,
            )

            async def record(stage: ProviderResponseStage, body: object) -> None:
                await notify_provider_response_to(request.on_provider_response, stage, body)

            prompt_id = await self._client.submit_prompt(
                http,
                built.workflow,
                client_id=client_id_for(job_label),
                record=record,
            )
            picked = await self._execution.fetch_artifact(
                http,
                prompt_id,
                output_path=request.output_path,
                poll_timeout_seconds=IMAGE_POLL_TIMEOUT_SECONDS,
                record=record,
            )
            return ImageGenerationResult(
                image_path=request.output_path,
                provider=self._provider,
                model=self._model,
                image_uri=self._execution.view_url(picked.artifact),
                seed=built.seed,
            )

    async def _upload_media(
        self,
        http: httpx2.AsyncClient,
        request: ImageGenerationRequest,
        controls: FrozenDirectorControls,
        *,
        job_label: str,
    ) -> MediaInputs:
        """按编号上传外观参考图，按语义键分别上传冻结控制图。"""
        references: list[str] = []
        images = await asyncio.to_thread(
            read_reference_images, [ref.path for ref in request.reference_images], self.model
        )
        for index, image in enumerate(images):
            path = image.path
            references.append(
                await self._client.upload_media(
                    http, path, image=image, filename=upload_filename(job_label, "reference_images", path, index)
                )
            )
        control_names: dict[str, str] = {}
        for control in controls.images:
            path = Path(f"{control.key}.png")
            control_names[control.key] = await self._client.upload_media(
                http,
                path,
                image=ReferenceImageData(path, control.content, "image/png"),
                filename=upload_filename(job_label, f"{control.key}-{control.sha256}", path),
            )
        return MediaInputs(reference_images=tuple(references), **control_names)


def binding_reference_limit(definition: Mapping[str, Any]) -> int | None:
    """这份 workflow 的参考图上限：参考图格子数就是它能收几张；没有格子时为 ``None``。

    编排层和调用通道都按槽位数拒绝超量输入。没有格子时
    这份 workflow 不实现图生图（:func:`binding_image_capabilities`），上限的生效值为不支持，与数量无关。
    """
    slots = len(targets_of((definition.get("bindings") or {}).get("reference_images")))
    return slots or None


def binding_image_capabilities(definition: Mapping[str, Any]) -> frozenset[ImageCapability]:
    """把一份图像端点定义的绑定表装进 backend 层的能力类型。

    有参考图格子即仅图生图，没有即仅文生图，两者互斥（``docs/adr/0082``）。判据本身在 ``comfyui``
    子包里（它只认绑定表与 workflow）；装箱落在本模块，因为子包受「不依赖声明式运行时」的 forbidden
    契约约束，够不到 ``ImageCapability``。落点与视频那一侧的 ``binding_video_capabilities`` 同形。
    """
    if takes_reference_images(definition):
        return frozenset({ImageCapability.IMAGE_TO_IMAGE})
    return frozenset({ImageCapability.TEXT_TO_IMAGE})
