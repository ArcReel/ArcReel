"""百炼可灵常规视频生成协议。仅在提交前校验输入，取回已有任务不重新签发图片。"""

from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from arcreel_market_core.video_backend_contract import VideoCapabilityError, VideoGenerationRequest
from lib.backends.dashscope_shared import inspect_local_image_metadata
from lib.backends.external_image_inputs import external_image_extension_and_size
from lib.backends.input_limits import reference_image_name
from lib.capabilities.kernel import DraftProtocol, Endpoint


@dataclass(frozen=True)
class DashScopeKlingVideoContract:
    slots: frozenset[str]
    resolutions: tuple[str, ...] = ("720p",)
    mode: str | None = "std"
    ratios: tuple[str, ...] = ("21:9", "16:9", "9:16", "1:1")
    max_duration: int = 20
    max_english: int = 26000
    max_non_english: int = 11000
    standalone_last_frame: bool = False
    prompt_required_with_frames: bool = False
    ratio_with_first_frame: bool = False
    draft_protocol: DraftProtocol | None = None

    def describe(self) -> Endpoint:
        limits = {"max_prompt_chars": self.max_english}
        exclusive_inputs = ()
        if "reference_images" in self.slots:
            limits["max_reference_images"] = 10
            exclusive_inputs = tuple(frozenset({frame, "reference_images"}) for frame in ("first_frame", "last_frame"))
        return Endpoint(
            "video",
            self.slots,
            limits=limits,
            exclusive_inputs=exclusive_inputs,
            draft=self.draft_protocol,
        )

    def resolution(self, request: VideoGenerationRequest) -> str:
        raw = (request.resolution or "").strip()
        if not raw and request.draft and self.draft_protocol is not None and self.draft_protocol.draft_resolutions:
            return self.draft_protocol.draft_resolutions[0]
        return self.resolutions[0] if not raw else raw.lower()

    def parameters(self, request: VideoGenerationRequest, model: str) -> dict:
        resolution = self.resolution(request)
        if resolution not in self.resolutions:
            raise VideoCapabilityError(
                "video_resolution_not_supported",
                model=model,
                resolution=request.resolution,
                supported=", ".join(self.resolutions),
            )
        duration = request.duration_seconds
        if type(duration) is not int:
            raise VideoCapabilityError("video_duration_invalid", duration=duration)
        if not 3 <= duration <= self.max_duration:
            raise VideoCapabilityError(
                "video_duration_not_supported", duration=duration, supported=f"3–{self.max_duration}"
            )
        parameters: dict = {"duration": duration, "watermark": False}
        if self.mode is None:
            parameters["resolution"] = resolution
        else:
            parameters["mode"] = self.mode
        if request.aspect_ratio and (not request.start_image or self.ratio_with_first_frame):
            if request.aspect_ratio not in self.ratios:
                raise VideoCapabilityError(
                    "video_aspect_ratio_not_supported",
                    model=model,
                    aspect_ratio=request.aspect_ratio,
                    supported=", ".join(self.ratios),
                )
            parameters["aspect_ratio"] = request.aspect_ratio
        return parameters

    def validate_inputs(self, request: VideoGenerationRequest, model: str) -> None:
        if request.end_image and not request.start_image and not self.standalone_last_frame:
            raise VideoCapabilityError("video_end_image_requires_start_image", model=model)
        if request.reference_images and (request.start_image or request.end_image):
            raise VideoCapabilityError("video_reference_images_with_frames_unsupported", model=model)
        if not request.prompt.strip() and (self.prompt_required_with_frames or not request.start_image):
            raise VideoCapabilityError("prompt_text_empty")
        english = sum(char.isascii() for char in request.prompt)
        other = len(request.prompt) - english
        if english * self.max_non_english + other * self.max_english > self.max_english * self.max_non_english:
            raise VideoCapabilityError(
                "video_weighted_prompt_too_long", model=model, english=self.max_english, other=self.max_non_english
            )


def validate_kling_images(images: list[tuple[str, Path]], model: str) -> None:
    """签发第一张图片前检查所有本地图片。远端正式对象只校验已有的格式、大小元数据。"""
    for role, path in images:
        name = reference_image_name(path)
        try:
            metadata = inspect_local_image_metadata(path)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            if role == "refer":
                raise VideoCapabilityError("video_reference_images_unreadable", model=model, names=name) from exc
            code = "video_start_image_unreadable" if role == "first_frame" else "video_end_image_unreadable"
            raise VideoCapabilityError(code, model=model, name=name) from exc
        if metadata is None:
            extension, size = external_image_extension_and_size(path)
            fmt = extension.removeprefix(".").upper()
            if fmt and fmt not in {"JPG", "JPEG", "PNG"}:
                raise VideoCapabilityError(
                    "image_reference_image_format_unsupported", model=model, name=name, supported="JPG, JPEG, PNG"
                )
        else:
            fmt, width, height, size = metadata
            if fmt not in {"JPG", "JPEG", "PNG"}:
                raise VideoCapabilityError(
                    "image_reference_image_format_unsupported", model=model, name=name, supported="JPG, JPEG, PNG"
                )
            if min(width, height) < 300:
                raise VideoCapabilityError("image_reference_image_too_small", model=model, name=name, min_edge=300)
            if max(width, height) > 2.5 * min(width, height):
                raise VideoCapabilityError(
                    "image_reference_image_aspect_ratio_out_of_range",
                    model=model,
                    name=name,
                    min_ratio="2:5",
                    max_ratio="5:2",
                )
        if size is not None and size > 30 * 1024 * 1024:
            raise VideoCapabilityError("image_reference_image_size_exceeded", model=model, max_mb=30)
