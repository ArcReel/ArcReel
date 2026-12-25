"""集页面之外的条目指称：给任务与调用记录附上条目所属集的标题与播出位置，以及条目本身的当前位置。

任务与调用记录只存条目 ID（``E3S01``），条目 ID 只分配不复用，对创作者没有意义；界面凭这里附上的
结构拼出「标题 · 5」，并配上缩略图与正文摘录。分镜与视频单元的位置是它在本集条目数组里的当前
序号（从 1 起），按剧本现算；条目已不在剧本里时为 None，界面显示「已删除」。记录可能跨项目，
每个项目的账本、每集的剧本各只读一次。
"""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from lib.episode.episode_ids import item_id_episode, item_id_within_episode
from lib.episode.source_text import parse_positive_episode_num
from lib.i18n import _
from lib.project.project_manager import ProjectManager
from lib.script.item_excerpt import _ITEM_ARRAYS, item_excerpt
from server.services.project.episode_display import present_episode_diagnostics


class _Episode(NamedTuple):
    position: int
    title: str
    script_file: str | None


@dataclass
class _Ledger:
    project: Mapping[str, Any]
    by_id: dict[int, _Episode] = field(default_factory=dict)
    by_script: dict[str, int | None] = field(default_factory=dict)


type _ScriptItems = dict[str, tuple[int, Mapping[str, Any]]]


def with_episode_item_refs(
    items: Iterable[Mapping[str, Any]],
    *,
    id_field: str,
    ref_field: str,
    projects: ProjectManager,
    translate: Callable[..., str] = _,
) -> list[dict[str, Any]]:
    """返回附上 ``ref_field`` 的副本；项目读不到、ID 不带集前缀或集已不在账本里时为 None。"""

    ledgers: dict[str, _Ledger] = {}
    scripts: dict[tuple[str, str], _ScriptItems] = {}
    enriched: list[dict[str, Any]] = []
    for item in items:
        project_name = item.get("project_name")
        if not isinstance(project_name, str) or not project_name:
            enriched.append({**item, ref_field: None})
            continue
        if project_name not in ledgers:
            ledgers[project_name] = _load_ledger(projects, project_name)
        ledger = ledgers[project_name]
        raw_id = item.get(id_field)
        item_id = raw_id if isinstance(raw_id, str) else ""
        episode_id = item_id_episode(item_id) if ledger.by_id else None
        episode = ledger.by_id.get(episode_id) if episode_id is not None else None
        ref = None
        positioned = False
        if episode is not None:
            positioned = bool(_POSITIONED_ITEM_ID.match(item_id))
            script_file = episode.script_file if positioned else None
            ref = {
                "episode_title": episode.title,
                "episode_position": episode.position,
                "item_id": item_id_within_episode(item_id),
                **_item_facts(projects, project_name, script_file, item_id, scripts),
            }
        item = present_episode_diagnostics(dict(item), ledger.project, translate)
        if ref and positioned:
            item = {**item, "episode": episode_id, "item_id": item_id, "position": ref["item_position"]}
        elif item.get("episode") is None:
            script_file = item.get("script_file")
            if isinstance(script_file, str) and script_file:
                fallback = ledger.by_script.get(script_file.removeprefix("scripts/"))
                if fallback is not None:
                    item = {**item, "episode": fallback}
        enriched.append({**item, ref_field: ref})
    return enriched


_POSITIONED_ITEM_ID = re.compile(r"^E\d+[SU]\d")
_NO_FACTS: dict[str, Any] = {"item_position": None, "item_excerpt": "", "item_thumbnail": None}


def _item_facts(
    projects: ProjectManager,
    project_name: str,
    script_file: str | None,
    item_id: str,
    cache: dict[tuple[str, str], _ScriptItems],
) -> dict[str, Any]:
    if not script_file:
        return _NO_FACTS
    key = (project_name, script_file)
    if key not in cache:
        cache[key] = _load_script_items(projects, project_name, script_file)
    found = cache[key].get(item_id)
    if found is None:
        return _NO_FACTS
    position, item = found
    return {"item_position": position, "item_excerpt": item_excerpt(item), "item_thumbnail": _thumbnail(item)}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _thumbnail(item: Mapping[str, Any]) -> str | None:
    assets = item.get("generated_assets")
    if not isinstance(assets, Mapping):
        return None
    return _text(assets.get("video_thumbnail")) or _text(assets.get("storyboard_image")) or None


def _load_script_items(projects: ProjectManager, project_name: str, script_file: str) -> _ScriptItems:
    try:
        script = projects.load_script_readonly(project_name, script_file) or {}
    except OSError, ValueError:
        return {}
    index: _ScriptItems = {}
    for array_key, id_field in _ITEM_ARRAYS:
        items = script.get(array_key)
        if not isinstance(items, list):
            continue
        for position, item in enumerate(items, start=1):
            if isinstance(item, Mapping) and isinstance(item_id := item.get(id_field), str):
                index.setdefault(item_id, (position, item))
    return index


def _load_ledger(projects: ProjectManager, project_name: str) -> _Ledger:
    try:
        project = projects.load_project(project_name) or {}
    except OSError, ValueError:
        return _Ledger({})
    ledger = _Ledger(project)
    entries = project.get("episodes")
    if not isinstance(entries, list):
        return ledger
    position = 0
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        episode_id = parse_positive_episode_num(entry.get("episode"))
        script_file = entry.get("script_file")
        if isinstance(script_file, str):
            ledger.by_script.setdefault(script_file.removeprefix("scripts/"), episode_id)
        else:
            script_file = None
        if episode_id is not None:
            position += 1
            ledger.by_id.setdefault(episode_id, _Episode(position, _text(entry.get("title")), script_file))
    return ledger


__all__ = ["with_episode_item_refs"]
