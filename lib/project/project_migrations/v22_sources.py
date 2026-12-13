"""从 v22 的原件与文本指纹取证，不以当前整本覆盖本集原文。"""

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

from lib.episode.episode_paths import episode_source_path
from lib.episode.episode_sources import record_source_remaining, whole_source_files
from lib.episode.source_kinds import is_source_kind, whole_source_file_kind
from lib.episode.source_text import SOURCE_TEXT_SUFFIXES, normalize_source_text
from lib.infra.json_io import atomic_write_bytes
from lib.infra.project_write_journal import track_write
from lib.project.project_migration_report import MigrationAdjustment
from lib.project.project_migrations.backups import ensure_versioned_backup, set_aside_as_kept_copy

if TYPE_CHECKING:
    from lib.project.project_migrations.v22_to_v23 import Apply, Upgrade


def _read(path: Path) -> str | None:
    if path.is_symlink() or path.is_junction():
        raise ValueError("unexpected source link")
    if not path.is_file():
        return None
    try:
        return normalize_source_text(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        return None


def _slice(span: dict, order: list[str], proven: dict[str, str]) -> str | None:
    first = span.get("source_file")
    last = span.get("end_file", first)
    start, end = span.get("start"), span.get("end")
    if first not in order or last not in order or type(start) is not int or type(end) is not int:
        return None
    parts = []
    for rel in order[order.index(first) : order.index(last) + 1]:
        if rel not in proven:
            return None
        text = proven[rel]
        lo = start if rel == first else 0
        hi = end if rel == last else len(text)
        if not 0 <= lo <= hi <= len(text):
            return None
        parts.append(text[lo:hi])
    return "".join(parts) or None


def prepare_episode_sources(upgrade: Upgrade) -> Apply:
    original = upgrade.original
    source = upgrade.root / "source"
    snapshots = source / "snapshots"
    if any(p.is_symlink() or p.is_junction() for p in (source, snapshots)):
        raise ValueError("unexpected source directory link")
    order = whole_source_files(original)
    fingerprints = original.get("source_fingerprints")
    if not isinstance(fingerprints, dict):
        fingerprints = {}
    proven: dict[str, str] = {}
    keep: dict[Path, int | None] = {}
    writes: dict[Path, str] = {}
    active = {upgrade.root / rel for rel in order}
    for rel in order:
        path = upgrade.root / rel
        live = _read(path)
        snapshot = snapshots / path.name
        old = _read(snapshot)
        for text in (live, old):
            if text is not None and hashlib.sha256(text.encode()).hexdigest() == fingerprints.get(rel):
                proven[rel] = text
                break
        if old is not None and old != live:
            keep[snapshot] = None
        if live is not None and rel in fingerprints and live != proven.get(rel):
            keep[path] = None

    cursor: tuple[int, int] | None = None
    fields = {}
    missing = []
    for entry in original.get("episodes", []):
        number = entry["episode"]
        path = episode_source_path(upgrade.root, number)
        active.add(path)
        # 非空广告简报由 prepare_ads 独占该路径，避免两步分别写入或重复留底。
        if original.get("content_mode") == "ad" and (original.get("brief") or "").strip():
            continue
        local = _read(path)
        span = entry.get("source_range")
        cut = entry.get("source_origin") == "whole_source" or isinstance(span, dict)
        span = span if isinstance(span, dict) else {}
        segment = _slice(span, order, proven)
        first = span.get("source_file")
        last = span.get("end_file", first)
        end = span.get("end")
        if last in order and type(end) is int and end >= 0:
            cursor = max(cursor or (0, 0), (order.index(last), end))
        kind = whole_source_file_kind(original, first) if first in order else entry.get("source_kind")
        if local is not None:
            if entry.get("source_origin") == "none" and not cut:
                keep[path] = number
                continue
            if (cut and segment != local) or (not cut and entry.get("source_origin") != "own"):
                keep[path] = number
        elif not path.exists() and segment is not None:
            writes[path] = segment
        elif path.exists() or cut or entry.get("source_origin") == "own":
            if path.is_file():
                keep[path] = number
            missing.append((number, path))
        else:
            continue
        fields[number] = (
            {"source_origin": "own", "source_kind": kind if is_source_kind(kind) else "novel"}
            if local is not None or path in writes
            else {"source_origin": "none"}
        )

    obsolete = []
    for folder in (source, snapshots):
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() not in SOURCE_TEXT_SUFFIXES or path.is_symlink() or not path.is_file():
                continue
            if folder == snapshots:
                obsolete.append(path)
            if folder == snapshots and f"source/{path.name}" in order and _read(path) is not None:
                continue
            if path not in active:
                keep[path] = None

    def apply():
        project = upgrade.project
        for path, episode in keep.items():
            backup = set_aside_as_kept_copy(path, 22, copy=True)
            upgrade.adjusted.append(
                MigrationAdjustment(
                    code="source_original_preserved",
                    episode=episode,
                    file=path.relative_to(upgrade.root).as_posix(),
                    backup=backup.relative_to(upgrade.root).as_posix(),
                )
            )
        for number, path in missing:
            upgrade.adjusted.append(
                MigrationAdjustment(
                    code="source_unresolved", episode=number, file=path.relative_to(upgrade.root).as_posix()
                )
            )
        for path, text in writes.items():
            atomic_write_bytes(path, text.encode())
        for entry in project.get("episodes", []):
            entry.pop("source_range", None)
            entry.pop("ledger_status", None)
            entry.update(fields.get(entry["episode"], {}))
        if cursor is not None:
            project["split_position"] = {"source_file": order[cursor[0]], "offset": cursor[1]}
        project.pop("source_fingerprints", None)
        project.pop("planning_cursor", None)
        if order or any(entry.get("source_origin") == "own" for entry in project.get("episodes", [])):
            project["story_initialized"] = True
        record_source_remaining(upgrade.root, project)
        for path in obsolete:
            ensure_versioned_backup(path, 22)
            track_write(path)
            path.unlink()  # hard-delete: derived -- 旧切分快照已备份，分歧件另存永久副本

    return apply
