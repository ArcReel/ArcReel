"""把镜头选择投影到现有模型槽位。只对本次请求生效，不改变项目或脚本。"""

from collections.abc import Mapping, Sequence
from typing import Any

from lib.script.script_editor import resolve_items


def shot_project(project: dict[str, Any], item: Mapping[str, Any]) -> dict[str, Any]:
    image, video = item.get("image_model"), item.get("video_model")
    if image:
        project = dict(project, image_provider_t2i=image, image_provider_i2i=image)
    if video:
        project = dict(project, video_provider_t2v=video, video_provider_i2v=video, video_provider_r2v=video)
    return project


def image_project(project: dict, script: dict, ids: Sequence[str]) -> dict:
    """重新读取联合图的全部成员，避免排队后改模型时静默套用首镜设置。"""
    items, key, _ = resolve_items(script)
    by_id = {item[key]: item for item in items}
    models = {by_id[unit].get("image_model") for unit in ids}
    if len(models) != 1:
        raise ValueError("联合图中的镜头使用了不同的图像模型，请重新分组")
    return shot_project(project, {"image_model": models.pop()})
