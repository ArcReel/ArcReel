"""看图工具的声明：把资产图或分镜图以图片内容块交给 Agent 看。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolImage, ToolRisk
from server.services.media.image_review import (
    DEFAULT_IMAGES_PER_PAGE,
    MAX_IMAGE_EDGE,
    MAX_IMAGES_PER_CALL,
    InspectImagesRequest,
    InspectImagesResult,
    inspect_images,
    inspect_images_projection,
    inspect_images_summary,
)


def inspect_images_images(value: InspectImagesResult) -> list[ToolImage]:
    return [ToolImage(data=image.jpeg, mime_type="image/jpeg") for image in value.images if image.jpeg is not None]


INSPECT_IMAGES = ToolDeclaration(
    name="inspect_images",
    risk=ToolRisk.READ_ONLY,
    description=(
        f"查看资产图或分镜图（以缩放至长边 ≤{MAX_IMAGE_EDGE}px JPEG 图片块返回，默认每页 {DEFAULT_IMAGES_PER_PAGE} 张、单次上限 {MAX_IMAGES_PER_CALL} 张，支持 offset/limit 分页拉取）。"
        "一次调用仅看同一 resource_type，version 省略时取 current；返回各图 status、available_versions、登记提示词与 pagination。只读，不收费。"
    ),
    request_model=InspectImagesRequest,
    migration=BLOCKED,
    domain_key="inspect_images",
    handler=inspect_images,
    summary=inspect_images_summary,
    projection=inspect_images_projection,
    images=inspect_images_images,
)

IMAGE_REVIEW_TOOLS = (INSPECT_IMAGES,)

__all__ = ["IMAGE_REVIEW_TOOLS", "INSPECT_IMAGES"]
