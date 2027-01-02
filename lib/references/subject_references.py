"""Ordered per-look references shared by storyboard, grid and reference video."""

from typing import Annotated

from pydantic import BeforeValidator, Field

from lib.project.asset_types import ASSET_SPECS, asset_name_comparison_key, validate_asset_name

PRIMARY_VIEW_SLOT = "front"
VALID_SHOT_VIEW_SLOTS = (PRIMARY_VIEW_SLOT, *ASSET_SPECS["character"].view_slots)
MAX_VIEWS_PER_SUBJECT_PER_SHOT = 2
VIEW_LABELS = {"front": "正面", "closeup": "正脸特写", "side": "侧面", "back": "背面"}


def normalize_reference_views(value: object) -> dict[str, list[str]]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("reference_views must be a character-to-views map")
    result: dict[str, list[str]] = {}
    for raw_name, slots in value.items():
        if not isinstance(raw_name, str):
            raise ValueError("reference_views requires character names")
        name = asset_name_comparison_key(raw_name)
        if name in result or name.count("/") > 1:
            raise ValueError(f"invalid or duplicate reference_views key: {name}")
        for part in name.split("/"):
            validate_asset_name(part)
        if (
            not isinstance(slots, list)
            or not 1 <= len(slots) <= MAX_VIEWS_PER_SUBJECT_PER_SHOT
            or any(slot not in VALID_SHOT_VIEW_SLOTS for slot in slots)
            or len(set(slots)) != len(slots)
        ):
            raise ValueError(
                f"reference_views[{name}] requires 1–2 distinct views from {', '.join(VALID_SHOT_VIEW_SLOTS)}"
            )
        result[name] = slots
    return result


ReferenceViews = Annotated[
    dict[str, list[str]],
    BeforeValidator(normalize_reference_views),
    Field(
        description="角色名或角色名/造型名对应的有序参考视图，每项 1–2 个不同的 front、closeup、side、back。省略默认 front。"
    ),
]
