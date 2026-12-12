"""单动作、批量与导出补片共用的 HTTP 入口。"""

from typing import Any

from fastapi import APIRouter

from lib.config.resolver import ConfigResolver
from lib.db import async_session_factory
from lib.generation.generation_queue import get_generation_queue
from lib.infra.api_errors import ApiError
from lib.project.project_manager import get_project_manager
from server.http.auth import CurrentUser
from server.services.media.batch_submission import generation_structured
from server.services.media.generation import GenerationRequest, estimate_generation, submit_generation
from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest

router = APIRouter(prefix="/projects/{project_name}/generation")


async def _run(project_name: str, user_id: str, request: GenerationRequest, *, preview: bool) -> dict[str, Any]:
    projects = get_project_manager()
    services = Services(projects, ConfigResolver(async_session_factory), get_generation_queue(), async_session_factory)
    handler = estimate_generation if preview else submit_generation
    result = await handler(
        ToolRequest(request),
        ProjectScope(project_name, projects.data_root),
        CallerContext(user_id, "webui"),
        services,
    )
    if problem := result.problem:
        status = (
            404
            if problem.code.endswith("_not_found")
            else 409
            if problem.code == "video_route_is_reference_video"
            else 400
        )
        raise ApiError(problem.code, status_code=status, **(problem.params or {}))
    assert result.value is not None
    return generation_structured(result.value)


@router.post("/estimate")
async def estimate(project_name: str, request: GenerationRequest, user: CurrentUser):
    return await _run(project_name, user.id, request, preview=True)


@router.post("/submit")
async def submit(project_name: str, request: GenerationRequest, user: CurrentUser):
    return await _run(project_name, user.id, request, preview=False)
