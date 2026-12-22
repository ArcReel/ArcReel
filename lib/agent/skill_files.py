"""Portable skill folders and skills-lock.json provenance."""

import hashlib
import ntpath
import re
import tempfile
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Literal, TypedDict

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
MAX_BYTES = 32 * 1024 * 1024
MAX_FILES = 4096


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

    def visit(directory: Path) -> None:
        nonlocal total
        for path in directory.iterdir():
            if ignored(path.name):
                continue
            checked_path(directory, path.name)
            if path.is_dir():
                visit(path)
                continue
            if not path.is_file() or len(files) >= MAX_FILES or path.stat().st_size + total > MAX_BYTES:
                raise ValueError("Invalid skill size")
            content = path.read_bytes()
            total += len(content)
            files[path.relative_to(root).as_posix()] = content

    visit(root)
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


def catalog(profile: Path, mapping: dict[str, str], global_root: Path, project: Path | None) -> Catalog:
    builtins: dict[str, Files] = {}
    for rel, source in mapping.items():
        if rel.startswith(SKILL_PREFIX):
            name, _, child = rel.removeprefix(SKILL_PREFIX).partition("/")
            if child and valid_name(name) and not any(map(ignored, child.split("/"))):
                builtins.setdefault(name, {})[child] = (profile / source).read_bytes()
    skills: dict[tuple[Scope, str], Skill] = {
        ("builtin", name): Skill(name, files, "builtin", {}) for name, files in sorted(builtins.items())
    }
    disabled: set[str] = set()
    global_disabled: set[str] = set()
    roots: list[tuple[Scope, Path]] = [("global", global_root)]
    if project:
        roots.append(("project", project_skills_dir(project)))
    for scope, root in roots:
        lock = read_lock(root)
        disabled.update(lock.get("disabled", []))
        if scope == "global":
            global_disabled = disabled.copy()
        if not root.exists():
            continue
        for directory in sorted(root.iterdir()):
            if not valid_name(directory.name) or not directory.is_dir():
                continue
            files = read_folder(directory)
            if "SKILL.md" in files:
                skill = Skill(directory.name, files, scope, lock["skills"].get(directory.name, {}))
                skills[scope, directory.name] = skill
    return Catalog(skills, disabled, global_disabled)


def portable_skill_path(parts: tuple[str, ...]) -> bool:
    return parts[:2] == (ARCREEL_DIRNAME, "skills") and not any(
        ignored(part) or part.startswith(".project.") for part in parts[2:]
    )
