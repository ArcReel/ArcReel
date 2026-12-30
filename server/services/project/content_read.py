"""项目只读内容读取服务：项目配置、单集剧本与受白名单约束的业务文本文件。"""

import asyncio
import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from lib.episode.episode_sources import whole_source_files
from lib.infra.api_errors import ConflictError
from lib.infra.content_digest import prefixed, prefixed_canonical_json_digest
from lib.infra.path_safety import safe_join
from lib.infra.schema_guards import is_str
from lib.project.asset_types import ASSET_SPECS
from lib.project.pending_items import PendingItemsReader
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_guard import project_migration_failure
from lib.project.revision_store import RevisionSummary
from lib.script.script_history import ScriptRevisionNotFound, read_history, script_revision
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    migration_gate,
    migration_tool_problem,
)


class ListProjectFilesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: Literal["all", "source"] = Field(
        default="all",
        description="列出范围：all 列出全部业务文本文件（project.json、source/、scripts/），source 仅列出 source/ 源文",
    )


class EpisodeScriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    history: bool = False
    revision: int | None = Field(default=None, ge=1, strict=True)
    script: str = Field(description="剧本纯文件名（不含目录），如 episode_1.json")


class ProjectFileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str = Field(
        description="业务文件的项目相对路径（如 project.json、source/episode_1.txt、scripts/episode_1.json）；取自 list_project_files"
    )


class ProjectContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    section: Literal["all", "project", "assets", "pending_items"] = Field(
        default="all", description="默认全部。project 查项目和分集，assets 查资产，pending_items 只读待处理清单。"
    )
    detail: Literal["summary", "full"] = Field(
        default="summary",
        description="默认只列项目要点与各类资产名。full 返回完整项目配置与分集或所选资产的详细字段（含角色造型与场景变体）。",
    )


class EpisodeScriptContent(BaseModel):
    history: tuple[RevisionSummary, ...] = ()
    revision: int
    script_filename: str
    script: dict[str, Any]


class ProjectFileEntry(BaseModel):
    path: str
    size: int
    etag: str


class ProjectFilesContent(BaseModel):
    scope: Literal["all", "source"] = "all"
    content_digest: str
    files: list[ProjectFileEntry]


class ProjectFileContent(BaseModel):
    content_digest: str
    etag: str
    path: str
    content: Any


BUSINESS_FILE_MAX_BYTES = 50 * 1024 * 1024


def _business_path_parts(value: str) -> tuple[str, ...]:
    if not is_str(value) or not value or "\\" in value or "\x00" in value:
        raise ValueError("path 必须是项目内业务文件的 POSIX 相对路径")
    pure = PurePosixPath(value)
    parts = pure.parts
    if pure.is_absolute() or ".." in parts or any(part.startswith(".") for part in parts):
        raise ValueError("path 不在业务文件白名单内")
    allowed = (
        parts == ("project.json",)
        or (len(parts) == 2 and parts[0] == "source" and pure.suffix.lower() in {".txt", ".md"})
        or (len(parts) == 2 and parts[0] == "scripts" and pure.suffix.lower() == ".json")
    )
    if not allowed:
        raise ValueError("path 不在业务文件白名单内")
    return parts


def _resolve_business_file(project_dir: Path, relative: str) -> Path:
    parts = _business_path_parts(relative)
    lexical = project_dir
    for part in parts:
        lexical /= part
        if lexical.is_symlink():
            raise ValueError("symbolic links are not allowed")
    return safe_join(project_dir, *parts, require_file=True)


class _BusinessFileTooLargeError(ValueError):
    pass


def _read_business_file(project_dir: Path, relative: str) -> tuple[bytes, Path]:
    parts = _business_path_parts(relative)
    path = project_dir.joinpath(*parts)
    if os.open not in os.supports_dir_fd:
        resolved = _resolve_business_file(project_dir, relative)
        with resolved.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            current = os.lstat(resolved)
            if not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode):
                raise ValueError("path 必须指向普通文件")
            if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
                raise ValueError("path 在安全校验后发生变化")
            raw = handle.read(BUSINESS_FILE_MAX_BYTES + 1)
    else:
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW  # noqa: TID251 -- 仅在支持 dir_fd 的 POSIX 分支执行，常量必然存在
        directory_fd = os.open(project_dir, directory_flags)
        try:
            for part in parts[:-1]:
                child_fd = os.open(part, directory_flags, dir_fd=directory_fd)
                os.close(directory_fd)
                directory_fd = child_fd
            file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory_fd)  # noqa: TID251 -- 仅在支持 dir_fd 的 POSIX 分支执行，常量必然存在
            try:
                if not stat.S_ISREG(os.fstat(file_fd).st_mode):
                    raise ValueError("path 必须指向普通文件")
                with os.fdopen(file_fd, "rb", closefd=False) as handle:
                    raw = handle.read(BUSINESS_FILE_MAX_BYTES + 1)
            finally:
                os.close(file_fd)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise ValueError("path 必须指向无 symlink 的普通文件") from exc
        finally:
            os.close(directory_fd)
    if len(raw) > BUSINESS_FILE_MAX_BYTES:
        raise _BusinessFileTooLargeError(f"文件超过 {BUSINESS_FILE_MAX_BYTES} 字节读取上限")
    return raw, path


def decode_business_file(project_dir: Path, relative: str) -> tuple[Any, str, str, int]:
    raw, path = _read_business_file(project_dir, relative)
    etag = prefixed(hashlib.sha256(raw).hexdigest())
    text = raw.decode("utf-8")
    if path.suffix.lower() == ".json":
        content = json.loads(text)
        digest = prefixed_canonical_json_digest(content)
    else:
        content = text
        digest = etag
    return content, digest, etag, len(raw)


def _business_file_entries(
    project_dir: Path,
    *,
    source_only: bool = False,
) -> list[ProjectFileEntry]:
    candidates = [] if source_only else [project_dir / "project.json"]
    for dirname in ("source",) if source_only else ("source", "scripts"):
        directory = project_dir / dirname
        if directory.is_dir() and not directory.is_symlink():
            candidates.extend(directory.iterdir())
    entries: list[ProjectFileEntry] = []
    for candidate in candidates:
        try:
            relative = candidate.relative_to(project_dir).as_posix()
            raw, _path = _read_business_file(project_dir, relative)
            etag = prefixed(hashlib.sha256(raw).hexdigest())
            size = len(raw)
        except FileNotFoundError, OSError, TypeError, ValueError:
            continue
        entries.append(ProjectFileEntry(path=relative, size=size, etag=etag))
    return sorted(entries, key=lambda entry: entry.path)


def file_problem(name: str, exc: BaseException) -> ToolProblem:
    if isinstance(exc, FileNotFoundError):
        return ToolProblem(
            "file_not_found",
            f"{name} 目标文件不存在；请先调用 list_project_files 确认当前项目内的可用路径",
            action="list_project_files",
        )
    if isinstance(exc, (json.JSONDecodeError, UnicodeError)):
        return ToolProblem("invalid_content", f"{name} 文件不是有效的 UTF-8 JSON/文本", action="check_file_encoding")
    if isinstance(exc, _BusinessFileTooLargeError):
        return ToolProblem("file_too_large", str(exc), action="split_or_reduce_file")
    if isinstance(exc, (TypeError, ValueError)):
        return ToolProblem(
            "unsafe_path",
            f"{exc}；仅允许读取 list_project_files 范围内的项目业务文本文件（project.json、source/、scripts/）",
            action="list_project_files",
        )
    return ToolProblem("internal_error", f"{name} 失败: {exc}")


def _project_context(name: str, projects: ProjectManager, request: ProjectContextRequest) -> dict[str, Any]:
    project = projects.load_project(name)
    result: dict[str, Any] = {}
    full = request.detail == "full"
    if request.section in ("all", "project"):
        if full:
            result["project"] = project
            result["content_digest"] = prefixed_canonical_json_digest(project)
        else:
            keys = ("title", "content_mode", "generation_mode", "aspect_ratio", "target_duration", "style")
            overview = {key: project[key] for key in keys if key in project}
            overview["whole_source_files"] = whole_source_files(project)
            overview["episodes"] = [
                {
                    key: entry[key]
                    for key in ("episode", "title", "script_file", "source_origin", "source_kind")
                    if key in entry
                }
                for entry in project.get("episodes", [])
                if isinstance(entry, dict)
            ]
            result["project"] = overview
    if request.section == "assets" or (request.section == "all" and not full):
        assets = {spec.bucket_key: project.get(spec.bucket_key, {}) for spec in ASSET_SPECS.values()}
        result["assets"] = assets if full else {key: list(entries) for key, entries in assets.items()}
    if request.section in ("all", "pending_items"):
        result["pending_items"] = PendingItemsReader(projects).for_project(name, project)
    return result


async def get_project_context(
    request: ToolRequest[ProjectContextRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    try:
        content = await asyncio.to_thread(_project_context, scope.project_name, services.projects, request.value)
    except ConflictError as exc:
        problem = await migration_gate(scope, services)
        return ToolOutcome(problem=problem or ToolProblem(exc.key, str(exc), params=dict(exc.params)))
    except FileNotFoundError as exc:
        return ToolOutcome(problem=ToolProblem("project_not_found", f"项目未找到或缺 project.json: {exc}"))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"get_project_context 失败: {exc}"))
    return ToolOutcome(value=content)


async def get_episode_script(
    request: ToolRequest[EpisodeScriptRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[EpisodeScriptContent]:
    """读一集剧本并签发 revision；迁移失败的项目不签发 revision，返回完整的迁移 problem。"""
    filename = request.value.script
    if not filename or "/" in filename or "\\" in filename or filename in {".", ".."}:
        return ToolOutcome(
            problem=ToolProblem(
                "invalid_request",
                "script 必须是纯文件名（如 episode_1.json，不要带 scripts/ 前缀）；可用 get_project_context 查看各集 script_file",
                action="get_project_context",
            )
        )
    try:
        failure = await asyncio.to_thread(project_migration_failure, scope.project_name, services.projects)
        if failure is not None:
            return ToolOutcome(problem=migration_tool_problem(failure))

        def read():
            pm = services.projects
            with pm.script_lock(scope.project_name, filename):
                script = pm.load_script_readonly(scope.project_name, filename)
                if request.value.history or request.value.revision is not None:
                    return read_history(pm.get_project_path(scope.project_name), script, request.value.revision)
                return script, ()

        script, history = await asyncio.to_thread(read)
    except ScriptRevisionNotFound:
        return ToolOutcome(
            problem=ToolProblem(
                "script_revision_not_found",
                f"找不到脚本修订 {request.value.revision}。请省略 revision 并传入 history=true 查看可用修订。",
                action="get_episode_script",
            )
        )
    except FileNotFoundError:
        return ToolOutcome(
            problem=ToolProblem(
                "file_not_found",
                f"剧本文件 {filename!r} 不存在；请先用 get_project_context 核对各集 script_file，或用 manage_episode 新建空白分集脚本。",
                action="get_project_context",
            )
        )
    except (TypeError, ValueError) as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"get_episode_script 失败: {exc}"))
    return ToolOutcome(
        value=EpisodeScriptContent(
            revision=request.value.revision or script_revision(script),
            history=history if request.value.history else (),
            script_filename=filename,
            script=script,
        )
    )


async def list_project_files(
    request: ToolRequest[ListProjectFilesRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ProjectFilesContent]:
    scope_kind = request.value.scope
    try:
        files = await asyncio.to_thread(
            lambda: _business_file_entries(
                services.projects.get_project_path(scope.project_name),
                source_only=scope_kind == "source",
            )
        )
        digest = prefixed_canonical_json_digest([entry.model_dump() for entry in files])
        return ToolOutcome(value=ProjectFilesContent(scope=scope_kind, content_digest=digest, files=files))
    except Exception as exc:
        return ToolOutcome(problem=file_problem("list_project_files", exc))


async def read_project_file(
    request: ToolRequest[ProjectFileRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ProjectFileContent]:
    path = request.value.path
    try:
        content, digest, etag, _size = await asyncio.to_thread(
            lambda: decode_business_file(services.projects.get_project_path(scope.project_name), path)
        )
        return ToolOutcome(value=ProjectFileContent(content_digest=digest, etag=etag, path=path, content=content))
    except Exception as exc:
        return ToolOutcome(problem=file_problem("read_project_file", exc))


__all__ = [
    "BUSINESS_FILE_MAX_BYTES",
    "EpisodeScriptContent",
    "EpisodeScriptRequest",
    "ListProjectFilesRequest",
    "ProjectContextRequest",
    "ProjectFileContent",
    "ProjectFileEntry",
    "ProjectFileRequest",
    "ProjectFilesContent",
    "decode_business_file",
    "file_problem",
    "get_episode_script",
    "get_project_context",
    "list_project_files",
    "read_project_file",
]
