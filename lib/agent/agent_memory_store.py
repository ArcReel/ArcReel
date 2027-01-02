"""Dual-scope LLM Wiki Markdown memory storage service.

Supports both user memory (``<data_root>/users/<user_id>/memory/``) and project memory
(``<project_dir>/.arcreel/memory/``) as pure Markdown truth sources:
- ``index.md`` (primary L0 one-line catalog, backward-compatible with legacy ``MEMORY.md``)
- ``log.md`` (append-only change and lint log)
- Topic ``*.md`` pages with lightweight YAML frontmatter and ``[[wiki-links]]`` cross-links.

Project memory deletions move files to project trash (ADR 0024); user memory deletions
remove files directly.
"""

import os
import re
import shutil
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import portalocker
import yaml

from lib.agent.agent_memory_index import (
    INDEX_FILENAME,
    LEGACY_INDEX_FILENAME,
    WIKI_INDEX_FILENAME,
    WIKI_LOG_FILENAME,
    memory_index_stats,
)
from lib.agent.agent_memory_paths import project_memory_dir
from lib.agent.profile_frontmatter import safe_load_yaml
from lib.artifacts.formal_write import project_metadata_lock
from lib.infra.api_errors import BadRequestError, NotFoundError
from lib.infra.path_safety import PathTraversalError, safe_join, try_safe_join
from lib.project import project_trash
from lib.project.project_activity import record_project_activity

MEMORY_TYPES = frozenset({"user", "feedback", "project", "reference"})

FILENAME_MAX_LENGTH = 100

_FILENAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._() -]*\.md$"
_WIKI_LINK_RE = re.compile(r"\[\[([^\[\]|#\n]+?)(?:#[^\[\]|\n]*)?(?:\|[^\[\]\n]*)?\]\]")


def is_valid_memory_filename(filename: str) -> bool:
    """``filename`` 是否为合法的顶层记忆文件名。"""
    return len(filename) <= FILENAME_MAX_LENGTH and re.fullmatch(_FILENAME_PATTERN, filename) is not None


def _wiki_target(match: re.Match[str]) -> str:
    raw = match.group(1).strip()
    return (raw[:-3] if raw.lower().endswith(".md") else raw).strip()


def extract_wiki_links(text: str) -> list[str]:
    """Extract unique ``[[target]]`` / ``[[target|alias]]`` wiki-link targets in order of appearance."""
    seen: set[str] = set()
    links: list[str] = []
    for match in _WIKI_LINK_RE.finditer(text):
        target = _wiki_target(match)
        if not target:
            continue
        key = target.lower()
        if key not in seen:
            seen.add(key)
            links.append(target)
    return links


def strip_memory_frontmatter(text: str) -> str:
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        try:
            end = lines.index("---", 1)
            return "\n".join(lines[end + 1 :])
        except ValueError:
            pass
    return text


def parse_memory_frontmatter(raw: bytes) -> dict[str, Any] | None:
    """解析记忆文件的 YAML frontmatter，返回 ``{name, description, type}``。"""
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None

    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    try:
        end = lines.index("---", 1)
    except ValueError:
        return None
    try:
        loaded: Any = safe_load_yaml("\n".join(lines[1:end]))
    except yaml.YAMLError, ValueError:
        return None
    if not isinstance(loaded, dict):
        return None

    memory_type = loaded.get("type")
    if not isinstance(memory_type, str) or memory_type not in MEMORY_TYPES:
        return None
    return {
        "name": _optional_text(loaded.get("name")),
        "description": _optional_text(loaded.get("description")),
        "type": memory_type,
    }


def _optional_text(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


@dataclass(frozen=True)
class AgentMemoryStore:
    """一个记忆目录的读写门面。``directory`` 由 ``lib.agent.agent_memory_paths`` 派生。"""

    directory: Path
    project_dir: Path | None = None

    @classmethod
    def for_project(cls, project_dir: Path) -> AgentMemoryStore:
        """项目记忆的读写门面。"""
        return cls(project_memory_dir(project_dir), project_dir=project_dir)

    def overview(self) -> dict[str, Any]:
        """列表响应：目录路径、主索引（index.md 优先，兼容 MEMORY.md）、log.md 状态与主题页面。"""
        paths = self._visible_paths()
        names = {path.name for path in paths}
        active_index = (
            WIKI_INDEX_FILENAME
            if WIKI_INDEX_FILENAME in names
            else LEGACY_INDEX_FILENAME
            if LEGACY_INDEX_FILENAME in names
            else None
        )
        index: dict[str, Any] = {
            "exists": False,
            "filename": active_index or WIKI_INDEX_FILENAME,
            "line_count": 0,
            "byte_size": 0,
            "over_limit": False,
        }
        log: dict[str, Any] = {
            "exists": False,
            "filename": WIKI_LOG_FILENAME,
            "line_count": 0,
            "byte_size": 0,
            "modified_at": None,
        }
        files: list[dict[str, Any]] = []
        for path in paths:
            if path.name == active_index:
                index = _index_stats(path)
                continue
            if path.name == WIKI_LOG_FILENAME:
                log = _log_stats(path)
                continue
            stat = _stat_or_none(path)
            if stat is None:
                continue
            raw = _read_bytes_or_empty(path)
            text = _decode_utf8_or_empty(raw)
            files.append(
                {
                    "name": path.name,
                    "size": stat.st_size,
                    "modified_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
                    "frontmatter": parse_memory_frontmatter(raw),
                    "links": extract_wiki_links(text),
                }
            )
        return {"path": str(self.directory), "index": index, "log": log, "files": files}

    def read(self, filename: str) -> bytes:
        """读取单个记忆文件的原始字节。"""
        path = self._resolve(filename)
        if not path.is_file():
            raise NotFoundError("memory_file_not_found", filename=filename)
        try:
            return path.read_bytes()
        except OSError as exc:
            raise NotFoundError("memory_file_not_found", filename=filename) from exc

    @contextmanager
    def mutation_lock(self) -> Generator[None]:
        if self.project_dir is not None:
            with project_metadata_lock(self.project_dir):
                yield
        else:
            with portalocker.Lock(self.directory.with_name(f".{self.directory.name}.lock"), flags=portalocker.LOCK_EX):
                yield

    def clear_locked(self) -> None:
        """由持有 mutation_lock 的调用方清空旧文件，避免嵌套获取用户记忆文件锁。"""
        if self.project_dir is not None and self.directory.is_dir() and not self.directory.is_symlink():
            files = [
                self._project_rel(self.project_dir, path.relative_to(self.directory).as_posix())
                for path in sorted(self.directory.rglob("*"))
                if path.is_file() and not path.is_symlink()
            ]
            if files:
                obj = {"kind": "memory", "path": self.directory.relative_to(self.project_dir).as_posix()}
                project_trash.record_deletion(self.project_dir, obj, files)
        if self.project_dir is None:
            with suppress(FileNotFoundError):
                shutil.rmtree(self.directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.record_activity()

    def _project_rel(self, project_dir: Path, name: str) -> str:
        return f"{self.directory.relative_to(project_dir).as_posix()}/{name}"

    def record_activity(self) -> None:
        if self.project_dir is not None:
            record_project_activity(self.project_dir)

    def _visible_paths(self) -> list[Path]:
        try:
            names = sorted(entry.name for entry in self.directory.iterdir())
        except OSError:
            return []
        resolved: list[Path] = []
        for name in names:
            if not is_valid_memory_filename(name):
                continue
            path = try_safe_join(self.directory, name, require_file=True)
            if path is not None:
                resolved.append(path)
        return resolved

    def _resolve(self, filename: str) -> Path:
        if not is_valid_memory_filename(filename):
            raise BadRequestError("memory_invalid_filename", filename=filename)
        try:
            return safe_join(self.directory, filename)
        except PathTraversalError as exc:
            raise BadRequestError("memory_invalid_filename", filename=filename) from exc


def _index_stats(path: Path) -> dict[str, Any]:
    stats = memory_index_stats(_read_text_or_empty(path))
    return {
        "exists": True,
        "filename": path.name,
        "line_count": stats.line_count,
        "byte_size": stats.byte_size,
        "over_limit": stats.over_limit,
    }


def _log_stats(path: Path) -> dict[str, Any]:
    stats = memory_index_stats(_read_text_or_empty(path))
    stat = _stat_or_none(path)
    return {
        "exists": True,
        "filename": path.name,
        "line_count": stats.line_count,
        "byte_size": stats.byte_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat() if stat is not None else None,
    }


def _stat_or_none(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def _read_bytes_or_empty(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _decode_utf8_or_empty(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _read_text_or_empty(path: Path) -> str:
    return _decode_utf8_or_empty(_read_bytes_or_empty(path))


__all__ = [
    "FILENAME_MAX_LENGTH",
    "INDEX_FILENAME",
    "LEGACY_INDEX_FILENAME",
    "MEMORY_TYPES",
    "WIKI_INDEX_FILENAME",
    "WIKI_LOG_FILENAME",
    "AgentMemoryStore",
    "extract_wiki_links",
    "is_valid_memory_filename",
    "parse_memory_frontmatter",
    "strip_memory_frontmatter",
]
