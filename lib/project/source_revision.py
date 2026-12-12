"""Deterministic revisions for the source text covered by asset analysis."""

import hashlib
import stat
import unicodedata
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from lib.episode.episode_ledger import (
    SOURCE_TEXT_SUFFIXES,
    SourceDoc,
    normalize_source_text,
    parse_positive_episode_num,
)
from lib.episode.episode_paths import episode_source_relpath
from lib.episode.episode_sources import SourceOrigin, episode_source_origin, whole_source_files
from lib.episode.source_kinds import project_overview_source_kind
from lib.infra.content_digest import prefixed_canonical_json_digest


def _registered_source_paths(project: Mapping[str, Any]) -> list[str]:
    """项目登记的全部源文：整本源文清单里的文件，加上自带原文的集的集文件。

    切出集的集文件是派生物、无原文的集没有集文件，``source/`` 里未登记的文件也不算。
    """
    paths = whole_source_files(project)
    raw_episodes = project.get("episodes")
    for entry in raw_episodes if isinstance(raw_episodes, list) else []:
        if not isinstance(entry, Mapping) or episode_source_origin(entry) is not SourceOrigin.OWN:
            continue
        episode = parse_positive_episode_num(entry.get("episode"))
        if episode is not None and episode_source_relpath(episode) not in paths:
            paths.append(episode_source_relpath(episode))
    return paths


def _derived_episode_paths(project: Mapping[str, Any]) -> set[str]:
    """切出集的集文件路径：它们由账本派生，不是源文。"""
    raw_episodes = project.get("episodes")
    derived: set[str] = set()
    for entry in raw_episodes if isinstance(raw_episodes, list) else []:
        if not isinstance(entry, Mapping) or episode_source_origin(entry) is not SourceOrigin.WHOLE_SOURCE:
            continue
        episode = parse_positive_episode_num(entry.get("episode"))
        if episode is not None:
            derived.add(episode_source_relpath(episode))
    return derived


class SourceScope(BaseModel):
    """一次源文修订计算覆盖的源文范围。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["all", "files"] = Field(description="all 为全部源文；files 为 files 列出的源文件")
    files: list[str] = Field(
        default_factory=list, description="kind=files 时的源文件路径（至少一个）；kind=all 时须为空"
    )

    @model_validator(mode="after")
    def _validate_shape(self) -> SourceScope:
        if self.kind == "all" and self.files:
            raise ValueError("all scope must not name individual files")
        if self.kind == "files" and not self.files:
            raise ValueError("files scope must name at least one file")
        return self


class SourceRevisionBlocker(BaseModel):
    """A source condition that prevents a trustworthy revision."""

    code: str
    path: str
    reason: str


class SourceFileRead(BaseModel):
    """One source file as it was read while computing the revision.

    ``name`` is the on-disk directory entry, kept un-normalized so consumers can
    rebuild the very same relative path other source readers use; ``rel_path`` is
    the NFC-normalized project-relative path that ``SourceRevisionResult.files``
    reports. ``text`` is the decoded content, not yet line-ending normalized.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    rel_path: str
    text: str


class SourceRevisionResult(BaseModel):
    """Revision calculation result; blockers and a revision are mutually exclusive."""

    scope: SourceScope | None
    revision: str | None
    files: list[str] = Field(default_factory=list)
    blockers: list[SourceRevisionBlocker] = Field(default_factory=list)
    documents: list[SourceFileRead] = Field(default_factory=list, exclude=True, repr=False)


def planning_docs(project: Mapping[str, Any], source: SourceRevisionResult | None) -> tuple[SourceDoc, ...]:
    """把修订号计算那一次读取的原文转成整本源文：按项目登记的文件清单顺序，账本坐标系里的规范化全文。

    源文在一次状态查询里只读一遍：``compute_source_revision`` 已经把每份源文读进内存，
    分集排布所需的归一化全文由那一次读取派生，不再回磁盘重读。
    """

    if source is None or source.blockers:
        return ()
    by_rel = {unicodedata.normalize("NFC", f"source/{document.name}"): document for document in source.documents}
    docs: list[SourceDoc] = []
    for rel in whole_source_files(project):
        document = by_rel.get(unicodedata.normalize("NFC", rel))
        if document is not None:
            docs.append(SourceDoc(rel_path=rel, text=normalize_source_text(document.text)))
    return tuple(docs)


def _blocked(
    scope: SourceScope | None,
    code: str,
    path: str,
    reason: str,
    *,
    files: list[str] | None = None,
) -> SourceRevisionResult:
    return SourceRevisionResult(
        scope=scope,
        revision=None,
        files=files or [],
        blockers=[SourceRevisionBlocker(code=code, path=path, reason=reason)],
    )


def _canonical_relative_path(value: str) -> str | None:
    if not value or "\\" in value or "\x00" in value:
        return None
    pure = PurePosixPath(value)
    if pure.is_absolute() or ".." in pure.parts:
        return None
    normalized = unicodedata.normalize("NFC", pure.as_posix())
    if normalized in {"", "."}:
        return None
    return normalized


def _all_source_paths(
    project_dir: Path, project: Mapping[str, Any], scope: SourceScope
) -> tuple[list[tuple[str, Path]], SourceRevisionResult | None]:
    source_dir = project_dir / "source"
    if source_dir.is_symlink():
        return [], _blocked(scope, "source_symlink", "source", "source directory must not be a symbolic link")
    if not source_dir.exists():
        return [], None
    if not source_dir.is_dir():
        return [], _blocked(scope, "source_not_directory", "source", "source path is not a directory")

    paths: list[tuple[str, Path]] = []
    for rel in _registered_source_paths(project):
        path = project_dir.joinpath(*PurePosixPath(rel).parts)
        if path.exists() or path.is_symlink():
            paths.append((unicodedata.normalize("NFC", rel), path))
    paths.sort(key=lambda item: item[1])
    return paths, None


def _scoped_source_paths(
    project_dir: Path, project: Mapping[str, Any], scope: SourceScope
) -> tuple[list[tuple[str, Path]], SourceRevisionResult | None]:
    source_dir = project_dir / "source"
    if source_dir.is_symlink():
        return [], _blocked(scope, "source_symlink", "source", "source directory must not be a symbolic link")
    if source_dir.exists() and not source_dir.is_dir():
        return [], _blocked(scope, "source_not_directory", "source", "source path is not a directory")
    try:
        entries = list(source_dir.iterdir()) if source_dir.exists() else []
    except OSError as exc:
        return [], _blocked(scope, "source_unreadable", "source", f"source directory cannot be read: {exc}")
    derived_paths = _derived_episode_paths(project)
    by_canonical_path: dict[str, list[Path]] = {}
    for entry in entries:
        rel = unicodedata.normalize("NFC", f"source/{entry.name}")
        by_canonical_path.setdefault(rel, []).append(entry)

    paths: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for requested in scope.files:
        rel = _canonical_relative_path(requested)
        if rel is None:
            return [], _blocked(scope, "source_path_escape", str(requested), "source path must be project-relative")
        pure = PurePosixPath(rel)
        if len(pure.parts) != 2 or pure.parts[0] != "source" or pure.suffix.lower() not in SOURCE_TEXT_SUFFIXES:
            return [], _blocked(scope, "invalid_source_scope", rel, "scoped files must be source text files")
        if rel in derived_paths:
            return [], _blocked(scope, "invalid_source_scope", rel, "derived episode files are not source text")
        if rel in seen:
            continue
        seen.add(rel)
        candidates = by_canonical_path.get(rel, [])
        if len(candidates) > 1:
            return [], _blocked(scope, "source_path_collision", rel, "source paths collide after Unicode normalization")
        path = candidates[0] if candidates else project_dir.joinpath(*pure.parts)
        paths.append((rel, path))
    paths.sort(key=lambda item: item[0])
    return paths, None


def _read_sources(
    project_dir: Path,
    scope: SourceScope,
    paths: list[tuple[str, Path]],
) -> tuple[list[tuple[SourceFileRead, str]], SourceRevisionResult | None]:
    """Read each source file exactly once, returning its text alongside its digest."""

    project_real = project_dir.resolve()
    reads: list[tuple[SourceFileRead, str]] = []
    canonical_paths: set[str] = set()
    for rel, path in paths:
        if rel in canonical_paths:
            return [], _blocked(scope, "source_path_collision", rel, "source paths collide after Unicode normalization")
        canonical_paths.add(rel)
        if path.is_symlink():
            return [], _blocked(scope, "source_symlink", rel, "source file must not be a symbolic link")
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(project_real)
        except FileNotFoundError:
            return [], _blocked(scope, "source_missing", rel, "source file does not exist")
        except OSError, ValueError:
            return [], _blocked(scope, "source_path_escape", rel, "source file resolves outside the project")
        try:
            mode = path.stat().st_mode
        except OSError as exc:
            return [], _blocked(scope, "source_unreadable", rel, f"source metadata cannot be read: {exc}")
        if not stat.S_ISREG(mode):
            return [], _blocked(scope, "source_not_file", rel, "source path is not a regular file")
        if mode & (stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH) == 0:
            return [], _blocked(scope, "source_unreadable", rel, "source file has no read permission")
        try:
            content = path.read_bytes()
        except OSError as exc:
            return [], _blocked(scope, "source_unreadable", rel, f"source file cannot be read: {exc}")
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            return [], _blocked(scope, "source_unreadable", rel, "source file is not valid UTF-8")
        reads.append((SourceFileRead(name=path.name, rel_path=rel, text=text), hashlib.sha256(content).hexdigest()))
    return reads, None


def compute_source_revision(
    project_dir: Path,
    project: Mapping[str, Any],
    scope: SourceScope | Mapping[str, Any],
) -> SourceRevisionResult:
    """Compute a revision from canonical paths, raw bytes, and source semantics.

    Invalid or unsafe input is represented as a blocker so status consumers can
    remain available and explain how to recover instead of silently omitting it.
    """

    try:
        parsed_scope = scope if isinstance(scope, SourceScope) else SourceScope.model_validate(scope)
    except ValidationError as exc:
        return _blocked(None, "invalid_source_scope", "scope", str(exc))

    if parsed_scope.kind == "all":
        paths, error = _all_source_paths(project_dir, project, parsed_scope)
    else:
        paths, error = _scoped_source_paths(project_dir, project, parsed_scope)
    if error is not None:
        return error

    reads, error = _read_sources(project_dir, parsed_scope, paths)
    if error is not None:
        return error

    canonical_fingerprints = sorted(reads, key=lambda item: item[0].rel_path)
    payload = {
        "files": [{"path": read.rel_path, "sha256": digest} for read, digest in canonical_fingerprints],
        "source_kind": project_overview_source_kind(project),
        "source_language": project.get("source_language"),
    }
    revision = prefixed_canonical_json_digest(payload)
    canonical_scope = (
        parsed_scope if parsed_scope.kind == "all" else SourceScope(kind="files", files=[rel for rel, _path in paths])
    )
    return SourceRevisionResult(
        scope=canonical_scope,
        revision=revision,
        files=[rel for rel, _path in paths],
        documents=[read for read, _digest in reads],
    )


__all__ = [
    "SourceFileRead",
    "SourceRevisionBlocker",
    "SourceRevisionResult",
    "SourceScope",
    "compute_source_revision",
    "planning_docs",
]
