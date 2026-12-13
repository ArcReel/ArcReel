"""宫格生成、切分、上传与还原共用项目生成方式约束。"""

from typing import Any

from lib.infra.api_errors import BadRequestError


def ensure_grid_writable(project: dict[str, Any]) -> None:
    if project.get("content_mode") == "ad":
        raise BadRequestError("ad_grid_not_supported")
    if project.get("generation_mode") != "storyboard":
        raise BadRequestError("video_route_is_reference_video")
