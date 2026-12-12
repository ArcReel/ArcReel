"""旧脚本规划的 Agent 读取、局部编辑与重建收尾。"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.episode.episode_paths import (
    REFERENCE_VIDEO_SCRIPT_PLAN_FILENAME,
    REFERENCE_VIDEO_SCRIPT_PLAN_LEGACY_FILENAME,
    SCRIPT_PLAN_FILENAMES,
    SCRIPT_PLAN_LEGACY_FILENAMES,
)
from lib.infra.async_thread import run_sync_transaction
from lib.infra.content_digest import prefixed
from lib.script.script_plan_files import script_plan_kind
from lib.script.script_plan_patch import PatchScriptPlanRequest, ScriptPlanPatchResult
from lib.script.script_review import ScriptPlanRebuildCompletionError, complete_stale_script_plan_rebuild
from server.services.project.content_read import decode_business_file, file_problem
from server.services.project.script_review import ScriptPlanContent, ScriptReviewError, ScriptReviewService
from server.services.runtime import (
    EPISODE_ID_DESCRIPTION,
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    migration_gate,
    unexpected_problem,
)


class ScriptPlanContentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_id: PositiveEpisode = Field(description=EPISODE_ID_DESCRIPTION)


def _get_script_plan_content_sync(project_dir: Path, project: dict[str, Any], episode: int) -> ScriptPlanContent:
    kind = script_plan_kind(project)
    if kind is None:
        raise FileNotFoundError
    names = (
        (REFERENCE_VIDEO_SCRIPT_PLAN_FILENAME, REFERENCE_VIDEO_SCRIPT_PLAN_LEGACY_FILENAME)
        if kind == "reference_video"
        else (SCRIPT_PLAN_FILENAMES[kind], *SCRIPT_PLAN_LEGACY_FILENAMES.get(kind, ()))
    )
    for name in names:
        relative = f"drafts/episode_{episode}/{name}"
        try:
            content, revision, etag, _size = decode_business_file(project_dir, relative)
        except FileNotFoundError:
            continue
        return ScriptPlanContent(revision=revision, etag=etag, episode=episode, path=relative, content=content)
    raise FileNotFoundError


async def get_script_plan_content(
    request: ToolRequest[ScriptPlanContentRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ScriptPlanContent]:
    episode = request.value.episode_id
    try:
        service = ScriptReviewService(services.projects, config_resolver=services.capabilities)
        result = await service.read_agent_content(
            scope.project_name,
            episode,
            lambda path, project: _get_script_plan_content_sync(path, project, episode),
        )
        if result is None:
            return ToolOutcome(problem=ToolProblem("script_plan_not_applicable", "当前项目没有 script_plan 中间态"))
        return ToolOutcome(value=result)
    except ScriptReviewError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, exc.message))
    except Exception as exc:
        return ToolOutcome(problem=file_problem("get_script_plan_content", exc))


async def patch_script_plan(
    request: ToolRequest[PatchScriptPlanRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ScriptPlanPatchResult]:
    service = ScriptReviewService(services.projects, config_resolver=services.capabilities)
    try:
        result = await service.patch_content(scope.project_name, request.value)
        return ToolOutcome(value=result)
    except ScriptReviewError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc), action="get_script_plan_content"))
    except Exception as exc:
        return ToolOutcome(problem=file_problem("patch_script_plan", exc))


class CompleteScriptPlanRebuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_id: int = Field(strict=True, ge=1, description=EPISODE_ID_DESCRIPTION)
    expected_stale_script_plan_revision: str | None = Field(
        description=(
            "重建基线，原样取自制作计划 next_action.args.expected_stale_script_plan_revision（可能为 null，"
            "null 也须显式传；带 sha256-v1: 前缀与裸 hex 两种写法等价）；与项目记录不一致时拒绝"
        )
    )


class CompleteScriptPlanRebuildResult(BaseModel):
    episode_id: int
    script_plan_revision: str


async def complete_script_plan_rebuild(
    request: ToolRequest[CompleteScriptPlanRebuildRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
    *,
    run_sync: Callable[..., Awaitable[Any]] = run_sync_transaction,
    complete: Callable[..., Any] = complete_stale_script_plan_rebuild,
) -> ToolOutcome[CompleteScriptPlanRebuildResult]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    value = request.value
    try:
        revision = await run_sync(
            complete,
            services.projects,
            scope.project_name,
            value.episode_id,
            value.expected_stale_script_plan_revision,
        )
    except ScriptPlanRebuildCompletionError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("complete_script_plan_rebuild", exc))
    return ToolOutcome(
        value=CompleteScriptPlanRebuildResult(episode_id=value.episode_id, script_plan_revision=prefixed(revision))
    )
