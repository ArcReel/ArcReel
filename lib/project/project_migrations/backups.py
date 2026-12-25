"""Versioned backups a migration step writes before touching one of its inputs.

Backup names are ``<file>.bak.v<from_version>-<timestamp>``; the runner's
cleanup recognises exactly this shape. Kept copies (``<file>.kept.v<N>-<number>``)
hold the side a legacy-shape normalization set aside and are never cleaned up. A backup whose content already exists
for the same starting version is not written again, so a migration that keeps
failing on an unchanged project leaves one backup, not one per attempt.
"""

import os
import re
import time
from collections.abc import Collection, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from lib.infra.json_io import atomic_write_bytes

_BACKUP_RE = re.compile(r"\.bak\.v\d+-\d+$")
_KEPT_COPY_RE = re.compile(r"\.kept\.v\d+-\d+$")
_archive_import = ContextVar("archive_import", default=False)


def is_versioned_backup_name(name: str) -> bool:
    """Recognize the version and timestamp suffix used for migration backups."""
    return _BACKUP_RE.search(name) is not None


def is_kept_copy_name(name: str) -> bool:
    return _KEPT_COPY_RE.search(name) is not None


def is_migration_copy_name(name: str) -> bool:
    """Recognize either a versioned migration backup or a kept conflict copy."""
    return is_versioned_backup_name(name) or is_kept_copy_name(name)


def is_kept_copy_for(name: str, base_name: str, from_version: int) -> bool:
    """Return whether ``name`` is a kept copy generated for ``base_name`` at ``from_version``."""
    prefix = f"{base_name}.kept.v{from_version}-"
    return name.startswith(prefix) and name.removeprefix(prefix).isdigit()


def versioned_backup_name(base_name: str, from_version: int, ts: int) -> str:
    """例如 project.json → project.json.bak.v0-1712345678。"""

    return f"{base_name}.bak.v{from_version}-{ts}"


def parse_versioned_backup_name(name: str) -> tuple[str, str] | None:
    """Split ``<base>.bak.v<version>-<digits>`` into ``(base, version_str)``."""
    if ".bak.v" not in name:
        return None
    base, _, tail = name.rpartition(".bak.v")
    ver_str, dash, ts_str = tail.partition("-")
    if not dash or not ver_str or not ts_str.isdigit():
        return None
    return base, ver_str


def scan_versioned_backup_entries(
    directory: Path,
    allowed_by_base: Mapping[str, Collection[str]],
) -> list[tuple[os.DirEntry[str], str, str]]:
    """Single-pass ``os.scandir`` returning ``(entry, base_name, version_str)`` for matching backups."""
    if not allowed_by_base:
        return []
    matched: list[tuple[os.DirEntry[str], str, str]] = []
    try:
        with os.scandir(directory) as it:
            for entry in it:
                name = entry.name
                if ".bak.v" not in name:
                    continue
                parsed = parse_versioned_backup_name(name)
                if parsed is None:
                    continue
                base, ver_str = parsed
                allowed = allowed_by_base.get(base)
                if allowed is not None and ver_str in allowed:
                    matched.append((entry, base, ver_str))
    except OSError:
        return []
    return matched


def versioned_backup_candidates(source: Path, versions: tuple[int, ...]) -> list[Path]:
    """Enumerate only backup names emitted for one migration-owned source."""
    if not versions:
        return []
    allowed_versions = frozenset(str(version) for version in versions)
    parent = source.parent
    entries = scan_versioned_backup_entries(parent, {source.name: allowed_versions})
    if not entries:
        return []
    by_version: dict[str, list[Path]] = {}
    for entry, _, ver_str in entries:
        by_version.setdefault(ver_str, []).append(parent / entry.name)
    candidates: list[Path] = []
    for version in versions:
        matched = by_version.get(str(version))
        if matched:
            candidates.extend(matched)
    return candidates


def ensure_versioned_backup(source: Path, from_version: int) -> Path | None:
    """Back up ``source`` for a step starting at ``from_version`` unless an identical backup exists.

    Returns the backup that now holds the content (existing or new); ``None``
    when ``source`` does not exist.
    """

    if not source.is_file():
        return None
    content = source.read_bytes()
    for candidate in versioned_backup_candidates(source, (from_version,)):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            if candidate.read_bytes() == content:
                return candidate
        except OSError:
            continue
    ts = int(time.time())
    backup = source.with_name(versioned_backup_name(source.name, from_version, ts))
    while backup.exists():
        ts += 1
        backup = source.with_name(versioned_backup_name(source.name, from_version, ts))
    atomic_write_bytes(backup, content)
    return backup


@contextmanager
def archive_kept_copy_names() -> Generator[None]:
    """ZIP 预览和确认分别在空暂存区升级。两次按包内已有文件取号，不能依赖导入时间。"""
    token = _archive_import.set(True)
    try:
        yield
    finally:
        _archive_import.reset(token)


def kept_copy_name(base_name: str, from_version: int, number: int) -> str:
    """例如 script_plan_segments.json → script_plan_segments.json.kept.v9-1712345678。"""

    return f"{base_name}.kept.v{from_version}-{number}"


def allocate_kept_copy_path(source: Path, from_version: int) -> Path:
    """Pick a non-existing kept-copy path beside ``source`` for ``from_version``."""
    number = 1 if _archive_import.get() else int(time.time())
    target = source.with_name(kept_copy_name(source.name, from_version, number))
    while target.exists() or target.is_symlink():
        number += 1
        target = source.with_name(kept_copy_name(source.name, from_version, number))
    return target


def set_aside_as_kept_copy(source: Path, from_version: int, *, copy: bool = False) -> Path:
    """Move (or copy) ``source`` to a kept copy beside it and return the copy's path.

    A kept copy holds the side a legacy-shape normalization did not keep. Unlike
    versioned backups it is never cleaned up: it is the user's content, and the
    migration report names it. No reader picks it up under its new name.
    """

    target = allocate_kept_copy_path(source, from_version)
    if copy:
        atomic_write_bytes(target, source.read_bytes())
    else:
        source.replace(target)
    return target


__all__ = [
    "allocate_kept_copy_path",
    "archive_kept_copy_names",
    "ensure_versioned_backup",
    "is_kept_copy_for",
    "is_kept_copy_name",
    "is_migration_copy_name",
    "is_versioned_backup_name",
    "kept_copy_name",
    "parse_versioned_backup_name",
    "scan_versioned_backup_entries",
    "set_aside_as_kept_copy",
    "versioned_backup_candidates",
    "versioned_backup_name",
]
