"""按项目的创作类型与生成方式构建空白正式脚本。"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from lib.episode.episode_ids import episode_title
from lib.script.script_skeleton import resolve_declared_kind

BLANK_SCRIPT_GENERATOR = "blank"


def episode_ledger_entry(project: Mapping[str, Any], episode: int) -> dict[str, Any]:
    """按集号取 project.json episodes 条目；缺失返回空 dict。"""

    episodes = project.get("episodes")
    return next(
        (entry for entry in episodes or [] if isinstance(entry, dict) and entry.get("episode") == episode),
        {},
    )


def ledger_outline(entry: Mapping[str, Any]) -> dict[str, Any]:
    """账本条目的 outline 字段归一化为 dict（缺失/形状异常返回空 dict）。"""

    raw_outline = entry.get("outline")
    return raw_outline if isinstance(raw_outline, dict) else {}


def finish_script_document(
    script_data: dict[str, Any], *, project: Mapping[str, Any], episode: int, generator: str
) -> dict[str, Any]:
    """补项目级字段、账本钩子、小说信息与 metadata，剥离废弃字段。"""

    content_mode = project.get("content_mode", "narration")
    if content_mode != "ad" and project.get("generation_mode") == "reference_video":
        script_data["content_mode"] = content_mode
    else:
        script_data.setdefault("content_mode", content_mode)

    if content_mode != "ad":
        entry = episode_ledger_entry(project, int(episode))
        script_data["hook"] = entry.get("hook")
        script_data["next_episode_teaser"] = ledger_outline(entry).get("next_episode_teaser")

    novel = script_data.get("novel")
    if not isinstance(novel, dict) or not novel.get("title") or not novel.get("chapter"):
        script_data["novel"] = {
            "title": project.get("title", ""),
            "chapter": episode_title(project, int(episode)),
        }
    novel = script_data.get("novel")
    if isinstance(novel, dict):
        novel.pop("source_file", None)

    script_data.pop("generation_mode", None)

    now = datetime.now(UTC).isoformat()
    script_data.setdefault("metadata", {})
    script_data["metadata"]["created_at"] = now
    script_data["metadata"]["updated_at"] = now
    script_data["metadata"]["generator"] = generator

    script_data["metadata"].pop("total_scenes", None)
    script_data["metadata"].pop("estimated_duration_seconds", None)
    script_data.pop("duration_seconds", None)
    script_data.pop("characters_in_episode", None)
    script_data.pop("clues_in_episode", None)

    return script_data


def build_blank_script(project: Mapping[str, Any], episode: int) -> dict[str, Any]:
    """「从空白开始」的整集正式剧本：按项目两轴定骨架，条目数组为空，不写盘。

    标题取分集账本标题，账本标题为空时留空。
    """
    items_key = resolve_declared_kind(project.get("content_mode"), project.get("generation_mode"))
    script_data: dict[str, Any] = {"title": episode_title(project, episode), items_key: []}
    script_data["episode"] = episode
    return finish_script_document(script_data, project=project, episode=episode, generator=BLANK_SCRIPT_GENERATOR)


__all__ = [
    "BLANK_SCRIPT_GENERATOR",
    "build_blank_script",
    "episode_ledger_entry",
    "finish_script_document",
    "ledger_outline",
]
