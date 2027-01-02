"""Portable skill folders and skills-lock.json provenance."""

import contextlib
import hashlib
import ntpath
import os
import re
import stat
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Generator
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any, Literal, TypedDict

import portalocker
import yaml

from arcreel_market_core.market.skill_paths import ignored as ignored
from lib.agent.agent_memory_paths import ARCREEL_DIRNAME
from lib.agent.profile_frontmatter import ProfileMetadata, parse_skill_text, split_skill_text
from lib.infra.json_io import atomic_write_json, load_json

type Scope = Literal["builtin", "global", "project", "unmanaged"]
type SourceType = Literal["github", "zip", "local", "market"]
type Files = dict[str, bytes]

SKILL_PREFIX = ".agents/skills/"
LOCK = "skills-lock.json"
SKILL_MANAGEMENT_LOCK = "skill-management.lock"
MAX_BYTES = 32 * 1024 * 1024
MAX_FILES = 4096

_IS_NT = os.name == "nt"
_FOLDER_CACHE_MAX_ENTRIES = 4096
_FOLDER_CACHE_MAX_BYTES = 64 * 1024 * 1024
_FOLDER_CACHE_MAX_SINGLE_BYTES = 2 * 1024 * 1024
_SHARED_SOURCES_CACHE_MAX_ENTRIES = 16

_global_skills_generation_lock = threading.Lock()
_global_skills_generation = 0

type _FolderFingerprint = tuple[tuple[Any, ...], ...]
_folder_cache_lock = threading.Lock()
_folder_cache: OrderedDict[str, tuple[_FolderFingerprint, Files, str, int]] = OrderedDict()
_folder_cache_bytes = 0

_shared_sources_cache_lock = threading.Lock()
_shared_sources_cache: OrderedDict[
    tuple[str, str, tuple[tuple[str, str], ...]],
    tuple[tuple[Any, ...], SharedSkillSources],
] = OrderedDict()


def clear_skill_caches() -> None:
    """Clear process-local stat-validated skill folder and shared source caches."""
    global _folder_cache_bytes
    with _folder_cache_lock:
        _folder_cache.clear()
        _folder_cache_bytes = 0
    with _shared_sources_cache_lock:
        _shared_sources_cache.clear()


def _invalidate_folder_cache(root: Path) -> None:
    global _folder_cache_bytes
    key = os.fspath(root)
    with _folder_cache_lock:
        removed = _folder_cache.pop(key, None)
        if removed is not None:
            _folder_cache_bytes -= removed[3]


def get_global_skills_generation() -> int:
    """Return the monotonic process-local generation bumped on SkillManager mutations."""
    with _global_skills_generation_lock:
        return _global_skills_generation


def bump_global_skills_generation() -> int:
    """Invalidate shared skill caches after a skill mutation."""
    global _global_skills_generation
    with _global_skills_generation_lock:
        _global_skills_generation += 1
        return _global_skills_generation


@contextlib.contextmanager
def skill_management_lock(runtime_dir: Path, *, timeout: float = 10.0) -> Generator[None]:
    """Serialize SkillManager mutations with batched startup profile syncs across threads/processes."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(runtime_dir / SKILL_MANAGEMENT_LOCK, mode="a", timeout=timeout):
        yield


def global_skills_lock_mtime_ns(global_root: Path) -> int | None:
    """Return ``skills-lock.json`` mtime_ns under ``global_root``, or ``None`` if absent."""
    try:
        return (global_root / LOCK).stat().st_mtime_ns
    except OSError:
        return None


class SkillLockEntry(TypedDict, total=False):
    source: str
    sourceType: SourceType
    computedHash: str
    ownHash: str
    subpath: str
    skillPath: str
    commit: str
    ref: str
    slug: str
    skillVersion: str
    installedAt: str
    updatedAt: str


@lru_cache(maxsize=4096)
def _is_reserved_name(name: str) -> bool:
    return ntpath.isreserved(name)


@lru_cache(maxsize=4096)
def _is_invalid_entry_name(name: str) -> bool:
    return (
        name in {"", ".", ".."} or "/" in name or "\\" in name or ":" in name or "\0" in name or _is_reserved_name(name)
    )


@lru_cache(maxsize=4096)
def valid_name(name: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name)) and not _is_reserved_name(name)


def _is_symlink_or_junction(path: Path) -> bool:
    return path.is_symlink() or (_IS_NT and path.is_junction())


def checked_path(root: Path, *parts: str) -> Path:
    path = root
    for item in (root, *parts):
        if isinstance(item, str):
            if _is_invalid_entry_name(item):
                raise ValueError("Invalid skill path")
            path /= item
        if _is_symlink_or_junction(path):
            raise ValueError("Skill links are not allowed")
    return path


def project_skills_dir(project: Path) -> Path:
    return checked_path(project, ARCREEL_DIRNAME, "skills")


def read_lock(root: Path) -> dict[str, Any]:
    try:
        data = load_json(checked_path(root, LOCK))
    except FileNotFoundError:
        return {"version": 2, "skills": {}}
    if (
        not isinstance(data, dict)
        or data.get("version") not in (1, 2)
        or not isinstance(data.get("skills"), dict)
        or not all(
            isinstance(item, dict)
            and all(
                isinstance(item.get(key, ""), str)
                for key in ("source", "sourceType", "ref", "computedHash", "ownHash", "slug", "skillVersion")
            )
            for item in data["skills"].values()
        )
        or not isinstance(data.get("disabled", []), list)
        or not all(isinstance(key, str) for key in data.get("disabled", []))
    ):
        raise ValueError("Invalid skills-lock.json")
    return data


def save_lock(root: Path, data: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    atomic_write_json(checked_path(root, LOCK), {**data, "version": 2})


def read_folder(root: Path) -> Files:
    checked_path(root)
    files: Files = {}
    total = 0

    def visit(directory: Path, prefix: str) -> None:
        nonlocal total
        with os.scandir(directory) as it:
            for entry in it:
                name = entry.name
                if ignored(name):
                    continue
                if _is_invalid_entry_name(name):
                    raise ValueError("Invalid skill path")
                if entry.is_symlink() or (_IS_NT and entry.is_junction()):
                    raise ValueError("Skill links are not allowed")
                rel = f"{prefix}{name}"
                if entry.is_dir(follow_symlinks=False):
                    visit(Path(entry.path), f"{rel}/")
                    continue
                if not entry.is_file(follow_symlinks=False) or len(files) >= MAX_FILES:
                    raise ValueError("Invalid skill size")
                if entry.stat(follow_symlinks=False).st_size + total > MAX_BYTES:
                    raise ValueError("Invalid skill size")
                with open(entry.path, "rb") as handle:
                    content = handle.read()
                total += len(content)
                files[rel] = content

    visit(root, "")
    return files


def _folder_tree_fingerprint(root_str: str, *, root_st: os.stat_result | None = None) -> _FolderFingerprint | None:
    """Compute a stat fingerprint of every non-ignored entry under ``root_str``, or ``None`` if unsafe/unreadable."""
    if root_st is None:
        try:
            root_st = os.lstat(root_str)
        except OSError:
            return None
    if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
        return None
    if _IS_NT and Path(root_str).is_junction():
        return None
    entries: list[tuple[Any, ...]] = [("", root_st.st_mtime_ns, root_st.st_ino)]
    stack: list[tuple[str, str]] = [(root_str, "")]
    file_count = 0
    total_size = 0
    try:
        while stack:
            cur, prefix = stack.pop()
            with os.scandir(cur) as it:
                for entry in it:
                    name = entry.name
                    if ignored(name):
                        continue
                    if _is_invalid_entry_name(name):
                        return None
                    st = entry.stat(follow_symlinks=False)
                    mode = st.st_mode
                    if stat.S_ISLNK(mode) or (_IS_NT and entry.is_junction()):
                        return None
                    rel = f"{prefix}{name}"
                    if stat.S_ISDIR(mode):
                        entries.append((f"{rel}/", st.st_mtime_ns, st.st_ino))
                        stack.append((entry.path, f"{rel}/"))
                    elif stat.S_ISREG(mode):
                        file_count += 1
                        total_size += st.st_size
                        if file_count > MAX_FILES or total_size > MAX_BYTES:
                            return None
                        entries.append((rel, st.st_mtime_ns, st.st_size, st.st_ino))
                    else:
                        return None
    except OSError:
        return None
    entries.sort()
    return tuple(entries)


def _read_folder_and_fingerprint(root: Path, root_str: str) -> tuple[Files, _FolderFingerprint | None]:
    """Read a folder and collect its stat fingerprint in a single ``os.scandir`` pass."""
    try:
        root_st = os.lstat(root_str)
    except OSError:
        return read_folder(root), None
    if stat.S_ISLNK(root_st.st_mode) or (_IS_NT and root.is_junction()):
        raise ValueError("Skill links are not allowed")
    if not stat.S_ISDIR(root_st.st_mode):
        return read_folder(root), None

    files: Files = {}
    entries: list[tuple[Any, ...]] = [("", root_st.st_mtime_ns, root_st.st_ino)]
    total = 0

    def visit(dir_str: str, prefix: str) -> None:
        nonlocal total
        with os.scandir(dir_str) as it:
            for entry in it:
                name = entry.name
                if ignored(name):
                    continue
                if _is_invalid_entry_name(name):
                    raise ValueError("Invalid skill path")
                st = entry.stat(follow_symlinks=False)
                mode = st.st_mode
                if stat.S_ISLNK(mode) or (_IS_NT and entry.is_junction()):
                    raise ValueError("Skill links are not allowed")
                rel = f"{prefix}{name}"
                if stat.S_ISDIR(mode):
                    entries.append((f"{rel}/", st.st_mtime_ns, st.st_ino))
                    visit(entry.path, f"{rel}/")
                    continue
                if not stat.S_ISREG(mode) or len(files) >= MAX_FILES:
                    raise ValueError("Invalid skill size")
                if st.st_size + total > MAX_BYTES:
                    raise ValueError("Invalid skill size")
                with open(entry.path, "rb") as handle:
                    content = handle.read()
                total += len(content)
                files[rel] = content
                entries.append((rel, st.st_mtime_ns, len(content), st.st_ino))

    visit(root_str, "")
    entries.sort()
    return files, tuple(entries)


def read_folder_with_hash(
    root: Path,
    *,
    root_checked: bool = False,
    root_st: os.stat_result | None = None,
) -> tuple[Files, str]:
    """Read a skill folder and compute its ``own_hash``, using a stat-validated bounded LRU cache."""
    if not root_checked:
        checked_path(root)
    key = os.fspath(root)
    with _folder_cache_lock:
        cached = _folder_cache.get(key)
    if cached is not None:
        fingerprint = _folder_tree_fingerprint(key, root_st=root_st)
        if fingerprint is not None and cached[0] == fingerprint:
            with _folder_cache_lock:
                if key in _folder_cache:
                    _folder_cache.move_to_end(key)
            return dict(cached[1]), cached[2]

    files, fingerprint = _read_folder_and_fingerprint(root, key)
    digest = own_hash(files)
    if fingerprint is not None:
        size = sum(len(content) for content in files.values())
        if size <= _FOLDER_CACHE_MAX_SINGLE_BYTES:
            global _folder_cache_bytes
            with _folder_cache_lock:
                prev = _folder_cache.pop(key, None)
                if prev is not None:
                    _folder_cache_bytes -= prev[3]
                _folder_cache[key] = (fingerprint, files, digest, size)
                _folder_cache_bytes += size
                while len(_folder_cache) > _FOLDER_CACHE_MAX_ENTRIES or _folder_cache_bytes > _FOLDER_CACHE_MAX_BYTES:
                    _, evicted = _folder_cache.popitem(last=False)
                    _folder_cache_bytes -= evicted[3]
    return dict(files), digest


def own_hash(files: Files) -> str:
    digest = hashlib.sha256()
    for rel in sorted(files, key=str.encode):
        if any(ignored(part) for part in rel.split("/")):
            continue
        content = files[rel]
        if b"\0" not in content:
            content = content.replace(b"\r\n", b"\n")
        digest.update(rel.encode() + b"\0" + str(len(content)).encode() + b"\0")
        digest.update(content)
    return digest.hexdigest()


def replace_folder(root: Path, files: Files) -> None:
    checked_path(root)
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp) / "new"
        previous = Path(tmp) / "old"
        for rel, data in files.items():
            target = checked_path(stage, *rel.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        if root.exists():
            root.rename(previous)
        try:
            if files:
                stage.rename(root)
        except OSError:
            if previous.exists():
                previous.rename(root)
            raise
    _invalidate_folder_cache(root)


@dataclass(frozen=True)
class FilePreview:
    path: str
    size: int
    sha256: str
    content: str | None


def file_previews(files: Files) -> list[FilePreview]:
    remaining = 1024 * 1024
    result = []
    for path in sorted(files, key=lambda p: (p != "SKILL.md", p)):
        data = files[path]
        text = None
        limit = (512 if path == "SKILL.md" else 128) * 1024
        if len(data) <= min(remaining, limit) and b"\0" not in data:
            try:
                text = data.decode("utf-8-sig")
                remaining -= len(data)
            except UnicodeDecodeError:
                pass
        result.append(FilePreview(path, len(data), hashlib.sha256(data).hexdigest(), text))
    return result


@dataclass(frozen=True)
class Skill:
    name: str
    files: Files
    scope: Scope
    entry: SkillLockEntry

    @cached_property
    def digest(self) -> str:
        return own_hash(self.files)

    @property
    def modified(self) -> bool:
        baseline = self.entry.get("ownHash") or self.entry.get("computedHash")
        return bool(baseline and baseline != self.digest)

    @cached_property
    def _cached_metadata(self) -> ProfileMetadata:
        data = self.files.get("SKILL.md", b"")
        if len(data) > 512 * 1024:
            raise ValueError("SKILL.md too large")
        text = data.decode("utf-8-sig")
        if self.scope == "unmanaged" and data and not text.lstrip().startswith("---"):
            description = next(
                (line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")), ""
            )
            return ProfileMetadata(self.name, description)
        metadata = parse_skill_text(text)
        if not valid_name(metadata.name) or metadata.name != self.name:
            raise ValueError("Invalid skill name")
        return metadata

    def metadata(self) -> ProfileMetadata:
        return self._cached_metadata

    def with_frontmatter(
        self,
        *,
        name: str,
        title: str = "",
        description: str = "",
        author: str = "",
        icon: str | None = None,
        fork: bool = False,
    ) -> Skill:
        if "SKILL.md" not in self.files:
            raise ValueError("Missing SKILL.md")
        text = self.files["SKILL.md"].decode("utf-8-sig")
        if self.scope == "unmanaged" and not text.lstrip().startswith("---"):
            meta = self.metadata()
            header: dict[str, Any] = {"description": meta.description or meta.name}
            body = text
        else:
            header, body = split_skill_text(text)
        if not isinstance(header.get("metadata"), dict):
            header["metadata"] = {}
        metadata = header["metadata"]
        header["name"] = name
        if icon is not None:
            metadata.pop("icon", None)
            if icon.strip():
                header["icon"] = icon.strip()
            else:
                header.pop("icon", None)
        if title:
            metadata["title"] = title
        if fork:
            metadata["forked_from"] = f"{self.entry.get('source') or self.scope}:{self.name}"
        else:
            header["description"] = description or header.get("description")
            header["author"] = metadata["author"] = (
                author or metadata.get("author") or header.get("author") or "Anonymous"
            )
            header["version"] = header.get("version") or metadata.get("version") or "1.0.0"
        text = "---\n" + yaml.safe_dump(header, allow_unicode=True, sort_keys=False) + "---\n" + body
        return Skill(
            name, {**self.files, "SKILL.md": text.encode()}, self.scope, {"sourceType": "local", "source": name}
        )

    def describe(self, *, detail: bool = False) -> dict[str, Any]:
        meta = self.metadata()
        result: dict[str, Any] = {
            "name": self.name,
            "description": meta.description,
            "scope": self.scope,
            "source_type": self.entry.get("sourceType", "builtin" if self.scope == "builtin" else "local"),
            "source": self.entry.get("source"),
            "ref": self.entry.get("ref"),
            "modified": self.modified,
            "user_invocable": meta.user_invocable,
            "has_scripts": any("scripts" in path.split("/")[:-1] for path in self.files),
            "computed_hash": self.digest,
        }
        if meta.icon:
            result["icon"] = meta.icon
        if meta.author:
            result["author"] = meta.author
        if meta.title:
            result["title"] = meta.title
        if meta.short_description:
            result["short_description"] = meta.short_description
        if detail:
            result.update(files=file_previews(self.files), content=self.files["SKILL.md"].decode("utf-8-sig"))
        return result


@dataclass
class Catalog:
    skills: dict[tuple[Scope, str], Skill]
    disabled: set[str]
    global_disabled: set[str]

    def enabled(self, skill: Skill) -> bool:
        return f"{skill.scope}:{skill.name}" not in self.disabled

    def effective(self) -> dict[str, Skill]:
        return {s.name: s for s in self.skills.values() if self.enabled(s)}


@dataclass(frozen=True)
class SharedSkillSources:
    """Preloaded built-in + global skill entries (with eagerly hashed digests) shared across projects."""

    skills: dict[tuple[Scope, str], Skill]
    global_disabled: frozenset[str]


def skill_with_digest(
    name: str,
    files: Files,
    scope: Scope,
    entry: SkillLockEntry,
    digest: str,
) -> Skill:
    """Construct a ``Skill`` with its ``own_hash`` digest pre-populated."""
    skill = Skill(name, files, scope, entry)
    skill.__dict__["digest"] = digest
    return skill


def _folder_skills(root: Path, scope: Scope, lock: dict[str, Any]) -> Generator[Skill]:
    if not root.exists():
        return
    for directory in sorted(root.iterdir()):
        if not valid_name(directory.name) or not directory.is_dir():
            continue
        files, digest = read_folder_with_hash(directory)
        if "SKILL.md" in files:
            yield skill_with_digest(directory.name, files, scope, lock["skills"].get(directory.name, {}), digest)


def _global_skills_fingerprint(global_root: Path) -> tuple[Any, ...] | None:
    """Compute a stat fingerprint covering ``skills-lock.json`` and every valid skill folder under ``global_root``."""
    root_str = os.fspath(global_root)
    try:
        root_st = os.lstat(root_str)
    except FileNotFoundError:
        return ("missing",)
    except OSError:
        return None
    if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
        return None
    if _IS_NT and global_root.is_junction():
        return None
    lock_path = global_root / LOCK
    try:
        lock_st = os.lstat(lock_path)
        if stat.S_ISLNK(lock_st.st_mode):
            return None
        lock_fp: tuple[int, int, int] | None = (lock_st.st_mtime_ns, lock_st.st_size, lock_st.st_ino)
    except FileNotFoundError:
        lock_fp = None
    except OSError:
        return None
    skill_fps: list[tuple[str, _FolderFingerprint]] = []
    try:
        with os.scandir(root_str) as it:
            for entry in it:
                name = entry.name
                if not valid_name(name):
                    continue
                st = entry.stat(follow_symlinks=False)
                mode = st.st_mode
                if stat.S_ISLNK(mode) or (_IS_NT and entry.is_junction()):
                    return None
                if not stat.S_ISDIR(mode):
                    continue
                sub_fp = _folder_tree_fingerprint(entry.path, root_st=st)
                if sub_fp is None:
                    return None
                skill_fps.append((name, sub_fp))
    except OSError:
        return None
    skill_fps.sort()
    return ("dir", root_st.st_mtime_ns, root_st.st_ino, lock_fp, tuple(skill_fps))


def _builtin_skills_fingerprint(
    profile: Path,
    builtin_items: list[tuple[str, str]],
) -> tuple[tuple[str, str, int, int, int], ...] | None:
    fps: list[tuple[str, str, int, int, int]] = []
    for rel, source in builtin_items:
        try:
            st = os.lstat(profile / source)
        except OSError:
            return None
        fps.append((rel, source, st.st_mtime_ns, st.st_size, st.st_ino))
    return tuple(fps)


def load_shared_skill_sources(profile: Path, mapping: dict[str, str], global_root: Path) -> SharedSkillSources:
    """Read and hash built-in + global skills once for reuse across many projects."""
    builtin_items: list[tuple[str, str]] = []
    for rel, source in mapping.items():
        if rel.startswith(SKILL_PREFIX):
            name, _, child = rel.removeprefix(SKILL_PREFIX).partition("/")
            if child and valid_name(name) and not any(map(ignored, child.split("/"))):
                builtin_items.append((rel, source))
    builtin_items.sort()

    cache_key = (os.path.realpath(os.fspath(profile)), os.path.realpath(os.fspath(global_root)), tuple(builtin_items))
    builtin_fp = _builtin_skills_fingerprint(profile, builtin_items)
    global_fp = _global_skills_fingerprint(global_root)
    full_fp: tuple[Any, ...] | None = None
    if builtin_fp is not None and global_fp is not None:
        full_fp = (
            get_global_skills_generation(),
            global_skills_lock_mtime_ns(global_root),
            builtin_fp,
            global_fp,
        )
        with _shared_sources_cache_lock:
            cached = _shared_sources_cache.get(cache_key)
            if cached is not None and cached[0] == full_fp:
                _shared_sources_cache.move_to_end(cache_key)
                return cached[1]

    builtins: dict[str, Files] = {}
    for rel, source in builtin_items:
        name, _, child = rel.removeprefix(SKILL_PREFIX).partition("/")
        builtins.setdefault(name, {})[child] = (profile / source).read_bytes()
    skills: dict[tuple[Scope, str], Skill] = {}
    for name, files in sorted(builtins.items()):
        skill = Skill(name, files, "builtin", {})
        _ = skill.digest
        skills["builtin", name] = skill
    lock = read_lock(global_root)
    global_disabled = frozenset(lock.get("disabled", []))
    for skill in _folder_skills(global_root, "global", lock):
        _ = skill.digest
        skills["global", skill.name] = skill
    sources = SharedSkillSources(skills=skills, global_disabled=global_disabled)

    if full_fp is not None:
        with _shared_sources_cache_lock:
            _shared_sources_cache[cache_key] = (full_fp, sources)
            _shared_sources_cache.move_to_end(cache_key)
            while len(_shared_sources_cache) > _SHARED_SOURCES_CACHE_MAX_ENTRIES:
                _shared_sources_cache.popitem(last=False)
    return sources


def catalog(
    profile: Path,
    mapping: dict[str, str],
    global_root: Path,
    project: Path | None,
    *,
    shared: SharedSkillSources | None = None,
) -> Catalog:
    if shared is None:
        shared = load_shared_skill_sources(profile, mapping, global_root)
    skills: dict[tuple[Scope, str], Skill] = dict(shared.skills)
    global_disabled = set(shared.global_disabled)
    disabled = set(global_disabled)
    if project:
        root = project_skills_dir(project)
        lock = read_lock(root)
        disabled.update(lock.get("disabled", []))
        for skill in _folder_skills(root, "project", lock):
            skills["project", skill.name] = skill
    return Catalog(skills, disabled, global_disabled)


def portable_skill_path(parts: tuple[str, ...]) -> bool:
    return parts[:2] == (ARCREEL_DIRNAME, "skills") and not any(
        ignored(part) or part.startswith(".project.") for part in parts[2:]
    )
