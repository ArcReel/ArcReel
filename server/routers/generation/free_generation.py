"""Material generation preview and submission share one resolved request."""

from fastapi import APIRouter, Depends

from lib.generation.generation_queue import GenerationBatchNotFound, get_generation_queue
from lib.infra.api_errors import NotFoundError
from server.http.auth import CurrentUser, reject_embedded_agent

router = APIRouter(dependencies=[Depends(reject_embedded_agent)])


from server.services.media.free_generation import FreeRequest, resolve, submit


@router.post("/materials/global/generate/estimate")
async def estimate_global(body: FreeRequest):
    return (await resolve(body, None))[1]


@router.post("/materials/global/generate")
async def submit_global(body: FreeRequest, user: CurrentUser):
    return await submit(body, user.id, None)


@router.post("/projects/{project_name}/materials/generate/estimate")
async def estimate_project(project_name: str, body: FreeRequest):
    return (await resolve(body, project_name))[1]


@router.post("/projects/{project_name}/materials/generate")
async def submit_project(project_name: str, body: FreeRequest, user: CurrentUser):
    return await submit(body, user.id, project_name)


@router.get("/materials/global/batches/{batch_id}")
async def global_batch(batch_id: str, user: CurrentUser):
    try:
        return await get_generation_queue().get_generation_batch(batch_id=batch_id, user_id=user.id, project_name=None)
    except GenerationBatchNotFound as exc:
        raise NotFoundError("task_not_found", id=batch_id) from exc
