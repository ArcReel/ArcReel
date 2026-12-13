"""从 v22 的原件与文本指纹取证，不以当前整本覆盖本集原文。"""

import hashlib
import re
from pathlib import Path
from typing import TYPE_CHECKING

from lib.episode.episode_paths import episode_source_path
from lib.episode.episode_sources import WHOLE_SOURCE_FILES_KEY, is_whole_source_file_path, record_source_remaining
from lib.episode.source_kinds import is_source_kind
from lib.episode.source_text import SOURCE_TEXT_SUFFIXES, is_episode_filename, normalize_source_text
from lib.infra.json_io import atomic_write_bytes
from lib.infra.project_write_journal import track_write
from lib.project.project_migration_report import MigrationAdjustment
from lib.project.project_migrations.backups import (
    allocate_kept_copy_path,
    ensure_versioned_backup,
    set_aside_as_kept_copy,
)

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


def _whole_files(original: dict, names: set[str]) -> dict[str, dict]:
    """保留 v22 清单顺序与原路径用于取证。仅为 v23 新保留的名字分配新路径。"""
    raw = original.get(WHOLE_SOURCE_FILES_KEY)
    files: dict[str, dict] = {}
    for item in raw if isinstance(raw, list) else []:
        rel = item.get("source_file") if isinstance(item, dict) else None
        if not isinstance(rel, str) or not rel.startswith("source/"):
            continue
        name = rel.removeprefix("source/")
        # v0.40.0 的保留名正则区分大小写。
        if is_whole_source_file_path(rel) or (
            is_episode_filename(name) and not re.fullmatch(r"episode_[0-9]+\.txt", name)
        ):
            files.setdefault(rel, item.copy())

    occupied = {name.casefold() for name in names} | {Path(rel).name.casefold() for rel in files}
    index = 1
    for rel, item in files.items():
        if is_whole_source_file_path(rel):
            continue
        while f"whole-{index}.txt" in occupied:
            index += 1
        item["source_file"] = f"source/whole-{index}.txt"
        index += 1
    return files


def _disk_path(path: Path, names: set[str]) -> Path:
    """旧上传可用不同大小写重复登记同一目录项。区分大小写的卷上两份独立文件不能合并。"""
    if path.name not in names and path.is_file():
        for name in names:
            if name.casefold() == path.name.casefold() and path.samefile(path.with_name(name)):
                return path.with_name(name)
    return path


def _selected_files(paths: dict[str, Path], last: str | None) -> set[str]:
    """同一目录项只续切一次。优先保留终点所在的登记，避免重切中间文件。"""
    selected: dict[Path, str] = {}
    if last is not None:
        selected[paths[last]] = last
    for rel, path in paths.items():
        selected.setdefault(path, rel)
    return set(selected.values())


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
    names = {p.name for p in source.iterdir()} if source.is_dir() else set()
    files = _whole_files(original, names)
    order = list(files)
    fingerprints = original.get("source_fingerprints")
    if not isinstance(fingerprints, dict):
        fingerprints = {}
    proven: dict[str, str] = {}
    legacy_snapshots: dict[str, str] = {}
    keep: dict[Path, int | None] = {}
    writes: dict[Path, bytes] = {}
    paths: dict[str, Path] = {}
    has_brief = original.get("content_mode") == "ad" and (original.get("brief") or "").strip()
    for rel in order:
        path = upgrade.root / rel
        live = _read(path)
        paths[rel] = _disk_path(path, names)
        snapshot = snapshots / path.name
        old = _read(snapshot)
        for text in (live, old):
            if text is not None and hashlib.sha256(text.encode()).hexdigest() == fingerprints.get(rel):
                proven[rel] = text
                break
        if old is not None and rel not in fingerprints:
            legacy_snapshots[rel] = old
        if old is not None and old != live:
            keep[snapshot] = None
        if path.is_file() and rel in fingerprints and live != proven.get(rel):
            keep[paths[rel]] = None

    active = set(paths.values())
    moved = {
        path
        for rel, path in paths.items()
        if files[rel]["source_file"] != rel and path.name == Path(rel).name and path.is_file() and not has_brief
    }
    candidates = proven | legacy_snapshots
    cursor: tuple[int, int] | None = None
    basis: str | None = None
    fields = {}
    missing = []
    for entry in original.get("episodes", []):
        number = entry["episode"]
        path = episode_source_path(upgrade.root, number)
        active.add(path)
        # 非空广告简报由 prepare_ads 独占该路径，避免两步分别写入或重复留底。
        if has_brief:
            continue
        # 只有旧整本的目录项时，不把它当成已存在的集稿。
        alias = _disk_path(path, names) in moved
        local = None if alias else _read(path)
        exists = not alias and path.exists()
        span = entry.get("source_range")
        cut = entry.get("source_origin") == "whole_source" or isinstance(span, dict)
        span = span if isinstance(span, dict) else {}
        segment = _slice(span, order, proven)
        first = span.get("source_file")
        last = span.get("end_file", first)
        end = span.get("end")
        if last in order and type(end) is int and end >= 0:
            position = (order.index(last), end)
            if cursor is None or position > cursor:
                cursor = position
                basis = proven.get(last)
                # v0.40.0 升级存量项目时可能直接用当时的活动文件补快照，没有指纹。
                # 须由现存集稿核实完整切片，只认可该终点，不据此补写缺失的集。
                if last in legacy_snapshots and local and local == _slice(span, order, candidates):
                    basis = legacy_snapshots[last]
                    segment = local
        kind = files[first].get("source_kind") if first in order else entry.get("source_kind")
        if local is not None:
            if entry.get("source_origin") == "none" and not cut:
                keep[path] = number
                continue
            if (cut and segment != local) or (not cut and entry.get("source_origin") != "own"):
                keep[path] = number
        elif not exists and segment is not None:
            writes[path] = segment.encode()
        elif exists or cut or entry.get("source_origin") == "own":
            if exists and path.is_file():
                keep[path] = number
            missing.append((number, path))
        else:
            continue
        fields[number] = (
            {"source_origin": "own", "source_kind": kind if is_source_kind(kind) else "novel"}
            if local is not None or path in writes
            else {"source_origin": "none"}
        )

    if cursor is not None:
        index, end = cursor
        rel = order[index]
        target = upgrade.root / files[rel]["source_file"]
        path = paths[rel]
        live = _read(path)
        if basis is None or end > len(basis):
            # 无法定位边界时，现存文件只供参考。缺件保留在原位，恢复后从头读取。
            cursor = (index, len(live or ""))
            missing.append((None, upgrade.root / rel))
            if path.is_file():
                keep.setdefault(path, None)
        elif live != basis:
            # 偏移只适用于切分时的版本。分歧的活动文件先留底，再用已核实的快照续切。
            if path.is_file():
                keep.setdefault(path, None)
            writes[target] = basis.encode()

    manifest = []
    selected = _selected_files(paths, order[cursor[0]] if cursor else None)
    for rel, path in paths.items():
        if rel not in selected:
            if path.is_file():
                keep.setdefault(path, None)
            continue
        item = files[rel]
        manifest.append(item)
        if item["source_file"] != rel and path.is_file():
            keep.setdefault(path, None)
            target = upgrade.root / item["source_file"]
            if target not in writes:
                writes[target] = path.read_bytes()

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
            if path in moved:
                backup = allocate_kept_copy_path(path, 22)
                track_write(path, backup)
                path.replace(backup)
            else:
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
        for path, contents in writes.items():
            ensure_versioned_backup(path, 22)
            atomic_write_bytes(path, contents)
        if [item["source_file"] for item in manifest] != order:
            project[WHOLE_SOURCE_FILES_KEY] = manifest
        for entry in project.get("episodes", []):
            entry.pop("source_range", None)
            entry.pop("ledger_status", None)
            entry.update(fields.get(entry["episode"], {}))
        if cursor is not None:
            project["split_position"] = {"source_file": files[order[cursor[0]]]["source_file"], "offset": cursor[1]}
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
