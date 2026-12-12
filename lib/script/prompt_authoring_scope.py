"""判断正式脚本条目的提示词是否已填。"""

from collections.abc import Mapping
from typing import Any

VISUAL_LAYER_FIELDS: dict[str, tuple[str, ...]] = {
    "segments": ("image_prompt", "video_prompt"),
    "scenes": ("image_prompt", "video_prompt"),
    "shots": ("image_prompt", "video_prompt"),
    "video_units": ("text",),
}


def visual_field_filled(value: Any) -> bool:
    """视觉层字段已有内容：非空白字符串，或非空的结构化提示词。"""
    return bool(value.strip() if isinstance(value, str) else value)


def visual_layer_complete(kind: str, item: Mapping[str, Any]) -> bool:
    """条目的视觉层字段都已写入内容。"""
    return all(visual_field_filled(item.get(field)) for field in VISUAL_LAYER_FIELDS[kind])
