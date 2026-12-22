"""脚本修订。调用者持脚本锁与项目锁，正文只带本次写入的编号。"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lib.project.project_change_hints import current_origin, get_project_change_source
from lib.project.revision_store import Revision, RevisionAuthor, RevisionInfo, RevisionStore, RevisionSummary
from lib.script.script_editor import resolve_items


def script_revision(script: Mapping[str, Any]) -> int:
    metadata = script.get("metadata")
    number = metadata.get("revision") if isinstance(metadata, dict) else None
    # 升级前的正式稿是第一版。首次改写才在同一事务中保存其快照，读取不落盘。
    return number if type(number) is int and number > 0 else 1


def shot_map(script: dict[str, Any]) -> dict[str, dict[str, Any]]:
    items, key, _ = resolve_items(script)
    return {row[key]: row for row in items if isinstance(row, dict) and isinstance(row.get(key), str)}


@dataclass(frozen=True)
class WritingBasis:
    """缺口依赖稿上顺序、镜号、摘录、原文区间与断点。提示词和备注仍按实际操作的镜头检查冲突。"""

    kind: str
    excerpt_field: str
    excerpts: tuple[tuple[str, str, dict[str, int] | None], ...]
    checkpoint: dict

    @classmethod
    def capture(cls, script: dict) -> WritingBasis:
        rows, key, kind = resolve_items(script)
        field = "novel_text" if kind == "segments" else "source_text"
        return cls(
            kind,
            field,
            tuple((row[key], (row.get(field) or "").strip(), row.get("source_anchor")) for row in rows),
            script.get("metadata", {}).get("writing", {}),
        )


@dataclass(frozen=True)
class WritingProgress:
    """与正式稿同一次提交。镜号由编辑器分配后补入，绝不单独推进。"""

    basis: WritingBasis
    source_revision: str
    position: int
    written_ids: tuple[str, ...]
    count: int
    redo: bool = False
    create: bool = False
    completed_source_digest: str | None = None


@dataclass
class ScriptChange:
    summary: str = "edit"
    changed_ids: list[str] = field(default_factory=list)
    anchors: set[str | None] = field(default_factory=set)
    moved_ids: set[str] = field(default_factory=set)
    restored_from: int | None = None
    restored_source_digests: dict[str, str | None] = field(default_factory=dict)
    generation_id: str | None = None
    writing_base: int | None = None

    def conflicts(self, later: list[RevisionInfo]) -> bool:
        touched = set(self.changed_ids) | self.anchors
        return any(touched.intersection(row.changed_ids) or self.anchors.intersection(row.anchors) for row in later)


def record_script_change(project_dir: Path, before: dict | None, script: dict, change: ScriptChange | None) -> None:
    episode = script.get("episode")
    if type(episode) is not int or episode < 1:
        return
    store = RevisionStore(project_dir, "script", str(episode))
    entries = store.history()
    previous = shot_map(before) if before else {}
    current = shot_map(script)
    if before and not entries:
        store.import_revision(
            Revision(
                number=script_revision(before),
                author=RevisionAuthor(kind="creator"),
                summary="initial",
                changed_ids=tuple(previous),
                content=before,
            )
        )
    script["metadata"]["revision"] = (entries[-1].number if entries else script_revision(before) if before else 0) + 1
    if change is None:
        change = ScriptChange(summary="edit" if before else "initial")
        change.changed_ids = [key for key in previous | current if previous.get(key) != current.get(key)]
        common = previous.keys() & current.keys()
        if [key for key in previous if key in common] != [key for key in current if key in common]:
            change.moved_ids.update(common)
            change.changed_ids.extend(common.difference(change.changed_ids))
        predecessor = None
        for key in current:
            if key not in previous or key in change.moved_ids:
                change.anchors.add(predecessor)
            predecessor = key
    origin = current_origin(get_project_change_source())
    author = RevisionAuthor(
        kind="external_agent"
        if origin.kind == "mcp"
        else "arcreel_agent"
        if origin.kind in ("agent", "worker")
        else "creator"
    )
    store.append(
        script,
        author=author,
        summary=change.summary,
        changed_ids=change.changed_ids,
        anchors=sorted(change.anchors, key=lambda a: a or ""),
        moved_ids=sorted(change.moved_ids),
        restored_from=change.restored_from,
        generation_id=change.generation_id,
        writing_base=change.writing_base,
    )


class HistoryConflict(ValueError):
    """已不能证明目标修订以后的变化与本次写入无关。"""


def changes_since(entries: tuple[RevisionInfo, ...], base: int, latest: int) -> list[RevisionInfo]:
    later = [entry for entry in entries if entry.number > base]
    if len(later) != latest - base or (later and not any(entry.number == base for entry in entries)):
        raise HistoryConflict
    return later


def apply_history(
    store: RevisionStore,
    entries: tuple[RevisionInfo, ...],
    candidate: dict,
    change: ScriptChange,
    *,
    action: str,
    number: int,
    base: int,
) -> None:
    """整版恢复要求最新稿。撤销逆序还原所选批次，只重排曾移动、删除的镜头。"""
    if number > base:
        raise HistoryConflict
    target = store.read(number)
    items, key, kind = resolve_items(candidate)
    if target.content.get("episode") != candidate["episode"] or kind not in target.content:
        raise HistoryConflict
    change.summary = action
    if action == "restore":
        if base != script_revision(candidate):
            raise HistoryConflict
        before = shot_map(candidate)
        candidate.clear()
        candidate.update(target.content)
        after = shot_map(candidate)
        change.restored_from = number
        change.restored_source_digests = dict.fromkeys(
            after, candidate.get("metadata", {}).get("revision_source_digest")
        )
        change.changed_ids.extend(i for i in before | after if before.get(i) != after.get(i))
        if list(before) != list(after):
            for entry in entries:
                if entry.number > number:
                    change.moved_ids.update(entry.moved_ids)
            if len([e for e in entries if e.number > number]) != base - number:
                change.moved_ids.update(before.keys() & after.keys())
            change.changed_ids.extend(change.moved_ids.difference(change.changed_ids))
            predecessor = None
            for identity in after:
                if identity not in before or identity in change.moved_ids:
                    change.anchors.add(predecessor)
                predecessor = identity
        return

    selected = [target.number]
    if action == "undo_generation":
        if not target.generation_id:
            raise HistoryConflict
        selected = [e.number for e in entries if e.generation_id == target.generation_id]
        if selected[-1] > base or selected[0] != target.generation_start:
            raise HistoryConflict
    for n in reversed(selected):
        row = store.read(n)
        # 从无稿开始的首批只有新增镜头，没有第 0 版快照。
        prior: dict[str, Any] = {kind: []} if n == 1 and row.writing_base == 0 else dict(store.read(n - 1).content)
        previous = shot_map(prior)
        checkpoint = candidate.get("metadata", {}).get("writing")
        # 仅撤销较早的一批时，后续镜头仍然有效，不应让续写从头开始。
        if checkpoint and checkpoint["revision"] == n and checkpoint["generation_id"] == row.generation_id:
            if old := prior.get("metadata", {}).get("writing"):
                candidate["metadata"]["writing"] = old
            else:
                candidate["metadata"].pop("writing")
        touched = {str(i) for i in row.changed_ids}
        # 同一生成组可跨多个快照，逆序撤销时以每镜最终恢复的那一版为准。
        change.restored_source_digests.update(
            dict.fromkeys(touched, prior.get("metadata", {}).get("revision_source_digest"))
        )
        inverse = ScriptChange(changed_ids=list(touched))
        after = shot_map(dict(row.content))
        reposition = set(row.moved_ids) | (previous.keys() - after.keys())
        change.moved_ids.update(row.moved_ids)
        retained = [
            item
            for item in items
            if item[key] not in touched or (item[key] in previous and item[key] not in reposition)
        ]
        items[:] = [previous[item[key]] if item[key] in touched else item for item in retained]
        predecessor = None
        for identity, item in previous.items():
            if identity in reposition:
                inverse.anchors.add(predecessor)
                position = (
                    0
                    if predecessor is None
                    else next((i + 1 for i, entry in enumerate(items) if entry[key] == predecessor), -1)
                )
                if position == -1:
                    raise HistoryConflict
                items.insert(position, item)
            predecessor = identity
        later = changes_since(entries, n, entries[-1].number)
        if inverse.conflicts([e for e in later if e.number not in selected]):
            raise HistoryConflict
        change.anchors.update(inverse.anchors)
        change.changed_ids.extend(i for i in row.changed_ids if isinstance(i, str) and i not in change.changed_ids)


def public_history(entries: tuple[RevisionInfo, ...]) -> tuple[RevisionSummary, ...]:
    """任务占用标识只供项目内保留决策使用。"""
    return tuple(RevisionSummary.model_validate(e.model_dump()) for e in entries)


class ScriptRevisionNotFound(Exception):
    """脚本存在，但指定修订不存在或已清理。"""


def read_history(
    project_dir: Path, script: dict, number: int | None = None
) -> tuple[dict, tuple[RevisionSummary, ...]]:
    """历史列表与当前正文来自同一加锁读取。旧项目未改稿时也能查看第一版。"""
    store = RevisionStore(project_dir, "script", str(script["episode"]))
    history = store.history()
    if not history:
        history = (
            RevisionInfo(
                number=script_revision(script),
                author=RevisionAuthor(kind="creator"),
                summary="initial",
                changed_ids=tuple(shot_map(script)),
            ),
        )
    if number is not None and number != script_revision(script):
        try:
            script = dict(store.read(number).content)
        except (KeyError, FileNotFoundError) as exc:
            raise ScriptRevisionNotFound(number) from exc
    return script, public_history(history)
