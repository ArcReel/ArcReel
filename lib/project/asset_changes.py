"""项目资产变更的字段和身份，供提交时发布与磁盘补扫共用。"""

from collections.abc import Mapping
from typing import Any

from lib.project.asset_derivatives import derivative_artifact_id, derivative_table
from lib.project.asset_types import DERIVATIVES_FIELD
from lib.project.project_change_hints import ProjectChangeBatch, build_change_label, changed_fields


def asset_body(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in entry.items() if key != DERIVATIVES_FIELD}


def asset_derivatives(owner: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    return {derivative_artifact_id(owner, name): value for name, value in sorted(derivative_table(entry).items())}


def diff_asset_entries(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    asset_type: str,
    derivative: bool = False,
) -> list[ProjectChangeBatch]:
    """写入和补扫共用资产身份、字段和通知级别，造型表按「本体/造型」寻址。"""
    label_key = f"named_entity_{asset_type}" + ("_derivative" if derivative else "")

    def change(name: str, action: str) -> ProjectChangeBatch:
        return {
            "entity_type": asset_type,
            "action": action,
            "entity_id": name,
            **build_change_label(label_key, id=name),
            "important": action != "deleted",
        }

    changes = [change(name, "created") for name in sorted(current.keys() - previous.keys())]
    changes.extend(change(name, "deleted") for name in sorted(previous.keys() - current.keys()))
    changes.extend(
        {**change(name, "updated"), "fields": changed_fields(previous[name], current[name])}
        for name in sorted(previous.keys() & current.keys())
        if previous[name] != current[name]
    )
    return changes
