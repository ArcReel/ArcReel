"""百炼异步图片端点的协议事实；按端点选择，不按模型名称推断。"""

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class AsyncImageContract:
    default_model: str
    default_resolution: str
    lowercase_resolution: bool
    resolutions: tuple[str, ...]
    aspect_ratios: tuple[str, ...]
    image_formats: tuple[str, ...]
    image_extensions: tuple[str, ...]
    max_references: int
    send_seed: bool
    max_input_ratio: float
    min_input_edge: int = 0
    max_image_bytes: int | None = None
    max_total_bytes: int | None = None
    report_input_count: bool = False


VIDU_IMAGE_CONTRACT = AsyncImageContract(
    default_model="vidu/viduq3.1-fast_reference2image",
    default_resolution="1K",
    lowercase_resolution=False,
    resolutions=(),
    aspect_ratios=(
        "auto",
        "1:1",
        "2:3",
        "3:2",
        "3:4",
        "4:3",
        "4:5",
        "5:4",
        "9:16",
        "16:9",
        "21:9",
        "1:4",
        "4:1",
        "1:8",
        "8:1",
    ),
    image_formats=("JPEG", "PNG", "WEBP"),
    image_extensions=(".jpg", ".jpeg", ".png", ".webp"),
    max_references=14,
    send_seed=True,
    max_input_ratio=4,
    max_total_bytes=50 * 1024 * 1024,
)

VIDU_I25_IMAGE_CONTRACT = replace(
    VIDU_IMAGE_CONTRACT,
    default_model="vidu/vidu-i2.5-fos_reference2image",
    aspect_ratios=(),
    max_references=16,
)

KLING_IMAGE_CONTRACT = AsyncImageContract(
    default_model="kling/kling-v4-image-generation",
    default_resolution="2k",
    lowercase_resolution=True,
    resolutions=("2k", "4k", "8k"),
    aspect_ratios=("auto", "9:16", "2:3", "3:4", "1:1", "4:3", "3:2", "16:9", "21:9"),
    image_formats=("JPEG", "PNG"),
    image_extensions=(".jpg", ".jpeg", ".png"),
    max_references=10,
    send_seed=False,
    max_input_ratio=2.5,
    min_input_edge=300,
    max_image_bytes=30 * 1024 * 1024,
    report_input_count=True,
)
