"""新建分集与调整播出顺序。"""

from typing import TYPE_CHECKING, Any

from lib.episode.episode_ids import allocate_episode_ids, ledger_episode_ids
from lib.episode.episode_paths import episode_script_relpath
from lib.episode.episode_source_commands import write_episode_source_file
from lib.episode.episode_sources import SOURCE_ORIGIN_FIELD, SourceOrigin
from lib.episode.source_kinds import SourceKind, record_episode_kind
from lib.episode.source_text import normalize_source_text, parse_positive_episode_num

if TYPE_CHECKING:
    from lib.project.project_manager import ProjectManager


class EpisodeManagementError(ValueError):
    """集管理被拒；``code`` 是稳定的原因码，入口据此映射状态码与文案。账本不被改动。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _ledger(project: dict[str, Any]) -> list[dict[str, Any]]:
    raw = project.get("episodes")
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(entry, dict) for entry in raw):
        raise EpisodeManagementError("ledger_invalid", "分集账本的形状异常")
    return raw


def _index_of(entries: list[dict[str, Any]], episode: int) -> int:
    index = next(
        (i for i, entry in enumerate(entries) if parse_positive_episode_num(entry.get("episode")) == episode), None
    )
    if index is None:
        raise EpisodeManagementError("episode_not_found", f"集（id={episode}）不在账本中")
    return index


def create_episode(
    pm: ProjectManager,
    project_name: str,
    *,
    if_empty: bool = False,
    after: int | None = None,
    title: str = "",
    hook: str = "",
    source_text: str | None = None,
    source_kind: SourceKind | None = None,
) -> int:
    """新建一集，返回新集 ID。``after`` 是插在哪一集之后，None 时放在播出顺序末尾。

    ``if_empty`` 用于项目起稿：已有分集时返回最早创建的现存集，不受播出调序影响，也不改写内容。
    ``source_text`` 去掉首尾空白后非空时写成集原文，这一集是自带原文的集，同时记 ``source_kind``
    （缺省为小说）；否则是无原文的集，没有类型。
    """
    text = normalize_source_text(source_text) if source_text is not None else ""
    project_dir = pm.get_project_path(project_name)
    with pm.locked_source_registration(project_name) as (_source_dir, project, undo):
        if project.get("content_mode") == "ad":
            raise EpisodeManagementError("ad_episode_locked", "广告/短片项目只有一集，不能新建或删除集")
        entries = _ledger(project)
        if if_empty and entries:
            ids = ledger_episode_ids(project)
            if not ids:
                raise EpisodeManagementError("ledger_invalid", "分集账本缺少有效集号")
            return min(ids)
        insert_at = len(entries) if after is None else _index_of(entries, after) + 1
        (episode,) = allocate_episode_ids(project, 1)
        origin = SourceOrigin.NONE
        if text.strip():
            write_episode_source_file(project_dir, episode, text, archive_existing=True, undo=undo)
            origin = SourceOrigin.OWN
        entry: dict[str, Any] = {
            "episode": episode,
            "title": title.strip(),
            "script_file": episode_script_relpath(episode),
            SOURCE_ORIGIN_FIELD: origin.value,
        }
        if hook.strip():
            entry["hook"] = hook.strip()
        if origin is SourceOrigin.OWN:
            record_episode_kind(project, entry, source_kind)
        project["episodes"] = [*entries[:insert_at], entry, *entries[insert_at:]]
    return episode


def move_episode(pm: ProjectManager, project_name: str, episode: int, *, after: int | None) -> None:
    """把这一集移到指定集之后。after 为 None 时移到最前。"""

    def _mutate(project: dict[str, Any]) -> None:
        entries = list(_ledger(project))
        if after == episode:
            _index_of(entries, episode)
            return
        moving = entries.pop(_index_of(entries, episode))
        insert_at = 0 if after is None else _index_of(entries, after) + 1
        entries.insert(insert_at, moving)
        project["episodes"] = entries

    pm.update_project(project_name, _mutate)


__all__ = ["EpisodeManagementError", "create_episode", "move_episode"]
