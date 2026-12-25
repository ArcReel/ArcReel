"""Portable skill folders and skills-lock.json provenance."""

import contextlib
import hashlib
import ntpath
import os
import re
import tempfile
import threading
from collections.abc import Generator
from dataclasses import dataclass
from functools import cached_property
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

_global_skills_generation_lock = threading.Lock()
_global_skills_generation = 0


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


def valid_name(name: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name)) and not ntpath.isreserved(name)


def checked_path(root: Path, *parts: str) -> Path:
    path = root
    for item in (root, *parts):
        if isinstance(item, str):
            if item in {"", ".", ".."} or any(c in item for c in "/\\:\0") or ntpath.isreserved(item):
                raise ValueError("Invalid skill path")
            path /= item
        if path.is_symlink() or path.is_junction():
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
                if name in {"", ".", ".."} or any(c in name for c in "/\\:\0") or ntpath.isreserved(name):
                    raise ValueError("Invalid skill path")
                if entry.is_symlink() or entry.is_junction():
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

    def metadata(self) -> ProfileMetadata:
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


def load_shared_skill_sources(profile: Path, mapping: dict[str, str], global_root: Path) -> SharedSkillSources:
    """Read and hash built-in + global skills once for reuse across many projects."""
    builtins: dict[str, Files] = {}
    for rel, source in mapping.items():
        if rel.startswith(SKILL_PREFIX):
            name, _, child = rel.removeprefix(SKILL_PREFIX).partition("/")
            if child and valid_name(name) and not any(map(ignored, child.split("/"))):
                builtins.setdefault(name, {})[child] = (profile / source).read_bytes()
    skills: dict[tuple[Scope, str], Skill] = {}
    for name, files in sorted(builtins.items()):
        skill = Skill(name, files, "builtin", {})
        _ = skill.digest
        skills["builtin", name] = skill
    lock = read_lock(global_root)
    global_disabled = frozenset(lock.get("disabled", []))
    if global_root.exists():
        for directory in sorted(global_root.iterdir()):
            if not valid_name(directory.name) or not directory.is_dir():
                continue
            files = read_folder(directory)
            if "SKILL.md" in files:
                skill = Skill(directory.name, files, "global", lock["skills"].get(directory.name, {}))
                _ = skill.digest
                skills["global", directory.name] = skill
    return SharedSkillSources(skills=skills, global_disabled=global_disabled)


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
        if root.exists():
            for directory in sorted(root.iterdir()):
                if not valid_name(directory.name) or not directory.is_dir():
                    continue
                files = read_folder(directory)
                if "SKILL.md" in files:
                    skill = Skill(directory.name, files, "project", lock["skills"].get(directory.name, {}))
                    skills["project", directory.name] = skill
    return Catalog(skills, disabled, global_disabled)


def portable_skill_path(parts: tuple[str, ...]) -> bool:
    return parts[:2] == (ARCREEL_DIRNAME, "skills") and not any(
        ignored(part) or part.startswith(".project.") for part in parts[2:]
    )
