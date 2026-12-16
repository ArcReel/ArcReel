"""专用图像工作流的控制图：按绑定键冻结原始 PNG，依据与上传共用同一份字节。"""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from io import BytesIO
from typing import TYPE_CHECKING, Any

from PIL import Image

from arcreel_market_core.comfyui.bindings import CONTROL_BINDING_KEYS
from arcreel_market_core.comfyui.validator import validate_comfyui_definition
from lib.infra.image_utils import MAX_UPLOAD_PIXELS

from .capabilities import director_control_keys
from .failures import UPLOAD_FAILED, ComfyuiError

if TYPE_CHECKING:
    from lib.backends.image_backends.base import ImageGenerationRequest


@dataclass(frozen=True)
class FrozenControl:
    key: str
    content: bytes = field(repr=False)
    size: tuple[int, int]
    sha256: str


@dataclass(frozen=True)
class FrozenDirectorControls:
    images: tuple[FrozenControl, ...]

    def summary(self) -> dict[str, dict[str, str | int]]:
        """生成依据只记语义键和内容事实，不记随机任务名、上传路径或图片字节。"""
        return {
            image.key: {
                "sha256": image.sha256,
                "width": image.size[0],
                "height": image.size[1],
                "bytes": len(image.content),
            }
            for image in self.images
        }


def require_control_bindings(definition: Mapping[str, Any], supplied: Mapping[str, object]) -> None:
    """冻结和独立构图均拒绝缺图、额外输入和已失效的绑定。不改动普通工作流。"""
    bindings = definition.get("bindings") or {}
    if not supplied and not any(key in bindings for key in CONTROL_BINDING_KEYS):
        return
    diagnostics = validate_comfyui_definition(definition)
    if diagnostics.errors:
        issue = diagnostics.errors[0]
        raise ComfyuiError(UPLOAD_FAILED, detail=f"{issue.path}: {issue.code.value}")
    required = director_control_keys(definition)
    for key in CONTROL_BINDING_KEYS:
        if key in supplied and key not in required:
            raise ComfyuiError(UPLOAD_FAILED, detail=f"{key}: no compatible image binding")
        if key in required and key not in supplied:
            raise ComfyuiError(UPLOAD_FAILED, detail=f"{key}: missing PNG")


def _png_size(key: str, content: object) -> tuple[int, int]:
    if not isinstance(content, bytes):
        raise ComfyuiError(UPLOAD_FAILED, detail=f"{key}: expected PNG bytes")
    try:
        with Image.open(BytesIO(content), formats=("PNG",)) as image:
            if image.width * image.height > MAX_UPLOAD_PIXELS or getattr(image, "n_frames", 1) != 1:
                raise ComfyuiError(UPLOAD_FAILED, detail=f"{key}: expected a single PNG ≤ {MAX_UPLOAD_PIXELS} pixels")
            if key == "control_masks" and (image.mode not in ("RGB", "RGBA") or "transparency" in image.info):
                raise ComfyuiError(UPLOAD_FAILED, detail=f"{key}: expected a single RGB partition PNG")
            image.verify()
        # verify 只核对块与校验和；另行解码，避免把数据损坏的图发往 ComfyUI。
        with Image.open(BytesIO(content), formats=("PNG",)) as image:
            image.load()
            # Canvas PNGs may carry an opaque alpha channel even for an RGB label pass.
            if key == "control_masks" and image.mode == "RGBA" and image.getchannel("A").getextrema() != (255, 255):
                raise ComfyuiError(UPLOAD_FAILED, detail=f"{key}: partition PNG must be opaque")
            return image.size
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ComfyuiError(UPLOAD_FAILED, detail=f"{key}: invalid PNG") from exc


def freeze_director_controls(definition: Mapping[str, Any], request: ImageGenerationRequest) -> FrozenDirectorControls:
    """读取并核对所有控制图；包含 PNG 解码，异步调用方在线程中执行。"""
    supplied = {key: value for key in CONTROL_BINDING_KEYS if (value := getattr(request, key)) is not None}
    require_control_bindings(definition, supplied)
    images: list[FrozenControl] = []
    for key, content in supplied.items():
        size = _png_size(key, content)
        if images and size != images[0].size:
            raise ComfyuiError(UPLOAD_FAILED, detail=f"{key}: control PNG dimensions must match")
        images.append(FrozenControl(key, content, size, hashlib.sha256(content).hexdigest()))
    return FrozenDirectorControls(tuple(images))
