"""
宫格图生成 API 路由

处理宫格图（grid-image）的生成、列表查询、单项查询和重新生成请求。
所有生成请求入队到 GenerationQueue，由 GenerationWorker 异步执行。
"""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.artifact_activation import (
    ArtifactCurrencyResolver,
    register_current_resource_artifact,
    resolve_artifact_episode,
    resolve_current_resource_artifact_basis,
)
from lib.artifacts.artifact_version_provenance import IMAGE_ARTIFACT_BASIS_FIELD
from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.version_manager import VersionManager
from lib.backends.image_errors import ImageCapabilityError
from lib.generation.generation_batch import GenerationBatchReadModel
from lib.generation.generation_queue import get_generation_queue
from lib.generation.generation_queue_client import TaskSpec
from lib.generation.generation_result import GenerationProblemCode
from lib.infra.api_errors import BadRequestError, ConflictError, NotFoundError
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.infra.image_utils import MAX_UPLOAD_PIXELS, ImagePixelLimitError, normalize_storyboard_upload
from lib.infra.json_io import domain_error_on_value_error
from lib.material.formal_objects import formal_commit
from lib.material.work_files import local_work_files, material_file_digest, material_file_present
from lib.project.project_change_hints import build_change_label, emit_project_change_batch, project_change_source
from lib.project.project_manager import get_project_manager
from lib.project.sample import is_sample_metadata
from lib.script.grid.grid_access import ensure_grid_writable
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.grid_resolution import resolve_large_grid_allowed
from lib.script.grid.layout import grid_aspect_ratio_for, max_cell_count, video_aspect_ratio_of
from lib.script.grid.models import GridGeneration, build_grid_task_payload
from lib.script.grid.prompt_builder import pending_grid_prompt_ids
from lib.script.shot_models import resolve_grid_spec
from lib.script.storyboard_sequence import get_storyboard_items, group_shots_by_scene
from lib.telemetry.client import telemetry
from server.http.auth import CurrentUser
from server.http.i18n import DisplayNamesCatalog, Translator
from server.routers.generation._image_upload import read_image_upload
from server.services.admission.image_references import (
    check_grid_image_limit,
    plan_auto_grid_chunks,
    reference_image_limit,
    require_i2i_external_image_supply_if_needed,
)
from server.services.admission.reference_admission import require_admitted_storyboard_references
from server.services.currency.upload_finalize import (
    UPLOAD_VERSION_SOURCE,
    UploadValidationError,
    stage_uploaded_bytes,
    validate_upload,
)
from server.services.grid.grid_error import present_grid_for_rest
from server.services.grid.grid_split import (
    GridImageChangedError,
    GridImageNotReadyError,
    GridReviewConflictError,
    apply_grid_split,
    read_grid_composite,
)
from server.services.grid.grid_submission import (
    BlockedScene,
    GridSubmissionPlan,
    commit_grid_submission,
    ensure_grid_submittable,
    grid_is_in_flight,
    grid_ready_for_review,
    grid_submission_section,
    plan_grid_submission,
    queue_active_grid_tasks,
)
from server.services.media.batch_submission import submit_web_task, submit_web_tasks
from server.services.project.episode_display import present_request_diagnostics

router = APIRouter(prefix="/projects/{project_name}", tags=["grids"])


class GenerateGridRequest(BaseModel):
    count: int = Field(default=1, ge=1, le=8, strict=True)
    script_file: str
    scene_ids: list[str] | None = Field(default=None, min_length=1)


class GenerateGridResponse(BaseModel):
    generation_batch: GenerationBatchReadModel | None = None
    blocked: list[dict[str, Any]]
    success: bool
    grid_ids: list[str]
    task_ids: list[str]
    task_ids_by_grid: dict[str, str]
    unsplit_grid_ids: list[str]
    deduped: bool
    message: str


def _load_admitted_grid_script(
    project_name: str,
    project: dict,
    script_file: str,
    episode: int,
) -> dict:
    """Load a grid script and prove its active project/episode binding."""

    with domain_error_on_value_error(lambda _exc: BadRequestError("invalid_script_file", name=script_file)):
        script = get_project_manager().load_script(project_name, script_file)
        script_episode = resolve_artifact_episode(
            project=project,
            script=script,
            script_filename=script_file,
        )
        if script_episode != episode:
            raise ValueError(f"script episode {script_episode!r} does not match requested episode {episode}")
    return script


@router.post("/generate/grid/{episode}", response_model=GenerateGridResponse)
async def generate_grid(
    project_name: str,
    episode: int,
    req: GenerateGridRequest,
    user: CurrentUser,
    _t: Translator,
):
    """提交宫格联合图生成任务到队列，立即返回 grid_ids、task_ids 与两者的逐项映射。

    不传 scene_ids 时缺失即生成：只为仍缺分镜图的分组出图，联合图已就绪而未切分落格的宫格
    跳过（``unsplit_grid_ids``）；传 scene_ids 时只为选中的镜头生成联合图。同一组分镜的宫格
    正在生成时沿用在途记录，入队去重、不重复计费。任务只产出联合图，切分落格由用户审阅后另行发起。

    规划与落地见 :mod:`server.services.grid.grid_submission`；准入是整批的，任一分镜受阻即
    不建任何任务。
    """

    def _prepare() -> tuple[dict, dict, Path]:
        project = _load_project_for_grid_write(project_name)
        script = _load_admitted_grid_script(project_name, project, req.script_file, episode)
        return project, script, get_project_manager().get_project_path(project_name)

    project, script, project_path = await run_sync_transaction(_prepare)
    queue = get_generation_queue()

    async with grid_submission_section(project_name) as section:
        plan = await plan_grid_submission(
            project=project,
            project_path=project_path,
            script=script,
            script_file=req.script_file,
            episode=episode,
            scene_ids=req.scene_ids,
            section=section,
            active_grid_tasks=queue_active_grid_tasks(
                queue, project_name=project_name, script_file=req.script_file, user_id=user.id
            ),
            large_grid_gate=resolve_large_grid_allowed,
        )
        _raise_for_refused_submission(project, plan)
        specs = [
            TaskSpec(
                task_type="grid",
                media_type="image",
                resource_id=submission.grid.id,
                payload=submission.payload,
                script_file=req.script_file,
            )
            for submission in await run_sync_transaction(commit_grid_submission, plan, project_path)
        ]
        batch = await submit_web_tasks(queue, project_name, user.id, specs, count=req.count) if specs else None
    members = batch.members if batch else []
    task_ids_by_grid = {member.unit_id: member.task_id for member in members if member.task_id}
    grid_ids = list(task_ids_by_grid)
    task_ids = [member.task_id for member in members if member.task_id]
    unsplit_grid_ids = plan.unsplit_grid_ids
    blocked = [
        {
            "scene_id": item.scene_id,
            "code": item.problem.code,
            "params": item.problem.params,
            "message": _t(item.problem.code, **item.problem.params),
        }
        for item in plan.blocked
    ]
    messages = [f"{item['scene_id']} · {item['message']}" for item in blocked]
    failures = [f"{m.unit_id} · {_t(m.problem.code)}" for m in members if m.problem]
    messages.extend(failures)
    if grid_ids or unsplit_grid_ids or not messages:
        messages.insert(0, _submission_message(_t, submitted=len(grid_ids), unsplit=len(unsplit_grid_ids)))
    return GenerateGridResponse(
        generation_batch=batch,
        blocked=blocked,
        success=not failures and (bool(grid_ids) or not blocked),
        grid_ids=grid_ids,
        task_ids=task_ids,
        task_ids_by_grid=task_ids_by_grid,
        unsplit_grid_ids=unsplit_grid_ids,
        deduped=bool(task_ids) and all(m.deduped for m in members),
        message="\n".join(messages),
    )


def _submission_message(_t: Callable[..., str], *, submitted: int, unsplit: int) -> str:
    if submitted and unsplit:
        return _t("grid_task_submitted_with_unsplit", count=submitted, unsplit=unsplit)
    if submitted:
        return _t("grid_task_submitted", count=submitted)
    if unsplit:
        return _t("grid_unsplit_awaiting_split", unsplit=unsplit)
    return _t("grid_nothing_to_generate")


def _raise_for_refused_submission(project: dict, plan: GridSubmissionPlan) -> None:
    """整批受阻时按类别报出一条错误；同一类别的缺口一次报全。"""

    if not plan.refused:
        return
    by_code: dict[str, list[BlockedScene]] = {}
    for blocked in plan.blocked:
        by_code.setdefault(blocked.problem.code, []).append(blocked)
    if missing := by_code.get(GenerationProblemCode.UNIT_NOT_FOUND):
        raise BadRequestError("segment_not_found", id=", ".join(b.scene_id for b in missing))
    if by_code.get(GenerationProblemCode.ARTIFACT_STATE_UNAVAILABLE):
        raise ConflictError("generation_artifact_state_unavailable")
    if conflicts := by_code.get(GenerationProblemCode.ACTIVE_TASK_CONFLICT):
        grid_ids = dict.fromkeys(gid for b in conflicts for gid in b.problem.params.get("grid_ids", []))
        raise ConflictError("grid_generation_in_progress", grid_id=", ".join(grid_ids))
    require_admitted_storyboard_references(project, plan.admission_items)
    _require_grid_prompts_written(list(plan.admission_items), plan.id_field)
    raise RuntimeError(f"grid submission refused without a reportable reason: {sorted(by_code)}")


class GridReferenceCount(BaseModel):
    scene_ids: list[str]
    count: int
    limit: int | None
    message: str | None = None


class GridCapabilityResponse(BaseModel):
    reference_inputs: list[GridReferenceCount] | None = None
    large_grid_allowed: bool
    max_cell_count: int


@router.get("/grid-capability", response_model=GridCapabilityResponse, response_model_exclude_unset=True)
async def get_grid_capability(
    project_name: str, _t: Translator, episode: int | None = None, script_file: str | None = None
):
    """当前项目的宫格档位上限。

    前端批次预览据此镜像后端阶梯——预览与入队若各自判定 4K 门控，批次数会漂移。
    路径不挂在 ``/grids/`` 下，避免与 ``/grids/{grid_id}`` 抢匹配。
    """

    def _load() -> dict:
        with domain_error_on_value_error(lambda _exc: BadRequestError("invalid_project_name", name=project_name)):
            return get_project_manager().load_project(project_name)

    project = await asyncio.to_thread(_load)
    large_t2i = await resolve_large_grid_allowed(project)
    counts: dict[str, Any] = {}
    if episode is not None and script_file:
        large_i2i = await resolve_large_grid_allowed(project, bucket="i2i")
        path = await asyncio.to_thread(get_project_manager().get_project_path, project_name)
        limit = await reference_image_limit(project_name, project, path)

        def assemble():
            script = _load_admitted_grid_script(project_name, project, script_file, episode)
            items, field, *_ = get_storyboard_items(script)
            inputs = []
            for group in group_shots_by_scene(items):
                for chunk, _layout in plan_auto_grid_chunks(
                    project, script, path, group, maximum=limit[0], large_t2i=large_t2i, large_i2i=large_i2i
                ):
                    ids = [str(item[field]) for item in chunk]
                    try:
                        count = check_grid_image_limit(project, script, path, ids, limit)
                    except ImageCapabilityError as exc:
                        inputs.append(
                            GridReferenceCount(
                                scene_ids=ids,
                                count=exc.params["count"],
                                limit=limit[0],
                                message=_t(exc.code, **exc.params),
                            )
                        )
                    else:
                        inputs.append(GridReferenceCount(scene_ids=ids, count=count, limit=limit[0]))
            return inputs

        counts["reference_inputs"] = await run_sync_transaction(assemble)
    return GridCapabilityResponse(
        **counts,
        large_grid_allowed=large_t2i,
        max_cell_count=max_cell_count(allow_large_grid=large_t2i),
    )


@router.get("/grids")
async def list_grids(
    project_name: str, request: Request, _t: Translator, names: DisplayNamesCatalog, review_episode: int | None = None
):
    """默认列出全部记录。工作台只查询指定集可审阅的联合图。"""

    def load():
        path = _grid_project_path(project_name)
        records = GridManager(path).list_all()
        if review_episode is None:
            return records
        resolver = ArtifactCurrencyResolver(path)
        available = []
        script_ids: dict[str, set[str]] = {}
        for grid in records:
            if grid.episode != review_episode or not grid_ready_for_review(grid, resolver):
                continue
            if grid.script_file not in script_ids:
                script = get_project_manager().load_script(project_name, grid.script_file)
                items, id_field, *_ = get_storyboard_items(script)
                script_ids[grid.script_file] = {str(item[id_field]) for item in items}
            if script_ids[grid.script_file].intersection(grid.scene_ids):
                available.append(grid)
        return available

    records = await asyncio.to_thread(load)
    return await present_request_diagnostics([present_grid_for_rest(g, _t, names) for g in records], request, _t)


def _grid_project_path(project_name: str) -> Path:
    try:
        return get_project_manager().get_project_path(project_name)
    except ValueError as exc:
        raise BadRequestError("invalid_project_name", name=project_name) from exc


def _load_grid_or_404(project_path: Path, grid_id: str) -> GridGeneration:
    """按 ID 取宫格记录；ID 格式非法与记录不存在同样收口为 404，不泄漏格式细节。"""
    try:
        grid = GridManager(project_path).get(grid_id)
    except ValueError as exc:
        raise NotFoundError("grid_not_found", grid_id=grid_id) from exc
    if grid is None:
        raise NotFoundError("grid_not_found", grid_id=grid_id)
    return grid


@router.get("/grids/{grid_id}")
async def get_grid(project_name: str, grid_id: str, request: Request, _t: Translator, names: DisplayNamesCatalog):
    """获取单个宫格图记录。"""
    grid = await asyncio.to_thread(lambda: _load_grid_or_404(_grid_project_path(project_name), grid_id))
    return await present_request_diagnostics(present_grid_for_rest(grid, _t, names), request, _t)


def _require_grid_prompts_written(items: list[dict], id_field: str) -> None:
    """任一分镜的 ``image_prompt`` 待生成即拒绝：联合图的提示词由各格拼成，缺一格整张图都出不了。"""
    pending_ids = pending_grid_prompt_ids(items, id_field)
    if pending_ids:
        raise ConflictError("script_prompt_pending", segment_id=", ".join(pending_ids))


def _load_project_for_grid_write(project_name: str) -> dict:
    """加载项目并校验宫格写操作闸门；判定与版本还原共用 ``ensure_grid_writable``。"""
    with domain_error_on_value_error(lambda _exc: BadRequestError("invalid_project_name", name=project_name)):
        project = get_project_manager().load_project(project_name)
    ensure_grid_writable(project)
    return project


def _grid_write_target(project_name: str) -> tuple[dict, Path]:
    """宫格写操作的项目与项目目录。"""
    project = _load_project_for_grid_write(project_name)
    return project, get_project_manager().get_project_path(project_name)


async def _ensure_grid_idle(project_name: str, grid: GridGeneration, user_id: str) -> None:
    """生成在途（pending/generating）的宫格拒绝切分、上传或丢弃：worker 完成时会覆写联合图，
    与刚上传的图或按旧图的切分互相踩踏。只有队列里仍有活动任务才算在途；任务被取消、
    重启丢失或入队失败后，停在中间态的孤儿记录可以由用户动作接管。"""
    if await grid_is_in_flight(
        grid,
        queue=get_generation_queue(),
        project_name=project_name,
        user_id=user_id,
    ):
        raise ConflictError("grid_generation_in_progress", grid_id=grid.id)


class RegenerateGridRequest(BaseModel):
    count: int = Field(default=1, ge=1, le=8, strict=True)


@router.post("/grids/{grid_id}/regenerate")
async def regenerate_grid(project_name: str, grid_id: str, user: CurrentUser, req: RegenerateGridRequest | None = None):
    """重置宫格图状态并重新入队联合图生成任务（不隐含落格，切分另行显式触发）。

    读记录、置 pending 与入队同在提交临界区内：另一提交既不会在其间清理掉这条记录，
    也不会看到它停在 pending 却还没有任务。
    """
    project, project_path = await asyncio.to_thread(_grid_write_target, project_name)
    queue = get_generation_queue()
    async with grid_submission_section(project_name):

        def _load_grid_and_script() -> tuple[GridGeneration, dict]:
            grid = _load_grid_or_404(project_path, grid_id)
            return grid, _load_admitted_grid_script(project_name, project, grid.script_file, grid.episode)

        grid, script = await run_sync_transaction(_load_grid_and_script)
        ensure_grid_submittable(project, script)
        items, id_field, _, _, _ = get_storyboard_items(script)
        scene_ids = set(grid.scene_ids)
        members = [item for item in items if str(item.get(id_field, "")) in scene_ids]
        missing = scene_ids.difference(str(item[id_field]) for item in members)
        if missing:
            raise BadRequestError("script_item_not_found", id=", ".join(sorted(missing)))
        require_admitted_storyboard_references(project, members)
        _require_grid_prompts_written(members, id_field)
        project = resolve_grid_spec(project, script, grid.scene_ids)
        image_limit = await reference_image_limit(project_name, project, project_path)
        try:
            ref_count = await asyncio.to_thread(
                check_grid_image_limit, project, script, project_path, grid.scene_ids, image_limit
            )
        except ImageCapabilityError as exc:
            raise BadRequestError(exc.code, **exc.params) from exc
        await require_i2i_external_image_supply_if_needed(project, has_references=ref_count > 0)

        aspect_ratio = grid.video_aspect_ratio or video_aspect_ratio_of(project)
        grid_aspect_ratio = grid_aspect_ratio_for(grid.rows, grid.cols, aspect_ratio)

        grid.status = "pending"
        grid.error_message = None
        grid.provider = ""
        grid.model = ""
        grid.video_aspect_ratio = aspect_ratio
        await run_sync_transaction(lambda: GridManager(project_path).save(grid))
        return await submit_web_task(
            queue,
            project_name,
            user.id,
            TaskSpec(
                task_type="grid",
                media_type="image",
                resource_id=grid.id,
                payload=build_grid_task_payload(
                    prompt=grid.prompt,
                    script_file=grid.script_file,
                    scene_ids=grid.scene_ids,
                    grid_size=grid.grid_size,
                    rows=grid.rows,
                    cols=grid.cols,
                    grid_aspect_ratio=grid_aspect_ratio,
                    video_aspect_ratio=aspect_ratio,
                ),
                script_file=grid.script_file,
            ),
            count=req.count if req else 1,
        )


@router.get("/grids/{grid_id}/preview", response_class=Response)
async def preview_grid(project_name: str, grid_id: str) -> Response:
    """返回审阅用的联合图及其内容摘要。重新打开时总是读取当前图片。"""

    def _resolve() -> tuple[Path, Path]:
        project = _grid_project_path(project_name)
        grid = _load_grid_or_404(project, grid_id)
        if not grid.grid_image_path:
            raise BadRequestError("grid_image_not_ready", grid_id=grid_id)
        return project, GridManager(project).image_path(grid_id)

    project, path = await asyncio.to_thread(_resolve)
    async with local_work_files(project, [path]):
        try:
            image, digest = await asyncio.to_thread(read_grid_composite, path)
        except FileNotFoundError as exc:
            raise BadRequestError("grid_image_not_ready", grid_id=grid_id) from exc
    return Response(image, media_type="image/png", headers={"Cache-Control": "no-store", "X-ArcReel-SHA256": digest})


@router.delete("/grids/{grid_id}")
async def discard_grid(
    project_name: str,
    grid_id: str,
    user: CurrentUser,
    expected_sha256: str | None = Query(default=None, pattern=r"^[0-9a-f]{64}$"),
):
    """将尚未切分的联合图及其版本移入项目回收站。"""
    project, project_path = await asyncio.to_thread(_grid_write_target, project_name)
    async with grid_submission_section(project_name):
        grid = await asyncio.to_thread(_load_grid_or_404, project_path, grid_id)
        await _ensure_grid_idle(project_name, grid, user.id)
        if grid.split_at is not None:
            raise ConflictError("grid_review_conflict")

        def discard() -> None:
            manager = GridManager(project_path)
            with project_metadata_lock(project_path):
                if expected_sha256 is not None:
                    try:
                        digest = material_file_digest(manager.image_path(grid_id))
                    except FileNotFoundError as exc:
                        raise ConflictError("grid_image_changed") from exc
                    if digest != expected_sha256:
                        raise ConflictError("grid_image_changed")
                if not manager.move_to_trash(grid_id):
                    raise NotFoundError("grid_not_found", grid_id=grid_id)
            emit_project_change_batch(
                project_name,
                [
                    {
                        "entity_type": "grid",
                        "entity_id": grid_id,
                        "action": "deleted",
                        "important": False,
                        "episode": grid.episode,
                        "script_file": grid.script_file,
                        **build_change_label("grid", id=grid_id),
                    }
                ],
            )

        with project_change_source("webui"):
            async with formal_commit(project_name):
                await run_noninterruptible_sync(discard)
    telemetry.rework(
        "grid_discard",
        project_name,
        grid_id,
        resource_type="grids",
        source="webui",
        is_sample=is_sample_metadata(project),
    )
    return {"success": True}


class GridSplitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


@router.post("/grids/{grid_id}/split")
async def split_grid(project_name: str, grid_id: str, user: CurrentUser, body: GridSplitRequest | None = None):
    """将整张联合图切分到仍在脚本中的镜头，已删镜头通过 missing_scene_ids 返回。审阅摘要不匹配时返回 409。"""
    project, project_path = await asyncio.to_thread(_grid_write_target, project_name)
    async with grid_submission_section(project_name):
        grid = await asyncio.to_thread(_load_grid_or_404, project_path, grid_id)
        await _ensure_grid_idle(project_name, grid, user.id)
        if not grid.grid_image_path or not await asyncio.to_thread(
            lambda: material_file_present(GridManager(project_path).image_path(grid_id))
        ):
            raise BadRequestError("grid_image_not_ready", grid_id=grid_id)

        try:
            with project_change_source("webui"):
                result = await apply_grid_split(
                    project_name,
                    grid,
                    expected_sha256=body.expected_sha256 if body else None,
                )
        except GridImageNotReadyError as exc:
            if body and body.expected_sha256:
                raise ConflictError("grid_review_conflict") from exc
            raise BadRequestError("grid_image_not_ready", grid_id=grid_id) from exc
        except GridImageChangedError as exc:
            raise ConflictError("grid_image_changed") from exc
        except GridReviewConflictError as exc:
            raise ConflictError("grid_review_conflict") from exc

    telemetry.rework("grid_split", project_name, grid_id, source="webui", is_sample=is_sample_metadata(project))
    return {
        "success": True,
        "split_at": grid.split_at,
        "updated_scene_ids": result.updated_scene_ids,
        "missing_scene_ids": result.missing_scene_ids,
        "asset_fingerprints": result.asset_fingerprints,
    }


@router.post("/grids/{grid_id}/upload")
async def upload_grid_image(
    project_name: str,
    grid_id: str,
    user: CurrentUser,
    _t: Translator,
    file: UploadFile = File(...),
):
    """上传联合图替换当前宫格图。

    仅做格式归一化（转 PNG、EXIF 方向矫正，不缩放不校验 rows×cols 布局，
    布局正确性由用户自行负责），登记为一个新的 grids 版本；不触发切分、
    不触碰任何分镜格。
    """

    def _prepare() -> tuple[dict, Path, GridGeneration]:
        project, project_path = _grid_write_target(project_name)
        return project, project_path, _load_grid_or_404(project_path, grid_id)

    project, project_path, grid = await asyncio.to_thread(_prepare)
    await _ensure_grid_idle(project_name, grid, user.id)
    aspect_ratio = video_aspect_ratio_of(project)

    try:
        max_bytes = validate_upload(file.filename, file.size, kind="image")
        content = await read_image_upload(file, max_bytes)
    except UploadValidationError as e:
        raise HTTPException(status_code=e.status_code, detail=_t(e.key, **e.params)) from e
    try:
        png_bytes = await asyncio.to_thread(normalize_storyboard_upload, content, max_long_edge=None)
    except ImagePixelLimitError as exc:
        raise BadRequestError("image_pixels_too_large", max_megapixels=MAX_UPLOAD_PIXELS // 1_000_000) from exc
    except ValueError as exc:
        raise BadRequestError("invalid_image_file") from exc

    staged_files: list[Path] = []

    def _stage() -> Path:
        target = GridManager(project_path).image_path(grid_id)
        staged_files.append(stage_uploaded_bytes(png_bytes, target))
        return target

    try:
        with project_change_source("webui"):
            target = await run_sync_transaction(_stage)
        staged_file = staged_files[0]
        async with grid_submission_section(project_name):
            current_grid = await asyncio.to_thread(_load_grid_or_404, project_path, grid_id)
            await _ensure_grid_idle(project_name, current_grid, user.id)

            def _commit() -> int:
                grid_manager = GridManager(project_path)
                versions = VersionManager(project_path)
                version_box: list[int] = []

                def _replace_record(current_grid: GridGeneration) -> None:
                    current_grid.status = "completed"
                    current_grid.error_message = None
                    current_grid.mark_composite_replaced()
                    current_grid.video_aspect_ratio = aspect_ratio

                def _activate() -> None:
                    basis = resolve_current_resource_artifact_basis(
                        project_path,
                        resource_type="grids",
                        resource_id=grid_id,
                    )
                    metadata: dict[str, object] = {"source": UPLOAD_VERSION_SOURCE}
                    if file.filename:
                        metadata["original_filename"] = file.filename
                    if basis is not None:
                        metadata[IMAGE_ARTIFACT_BASIS_FIELD] = basis.to_evidence_dict()

                    def _register() -> None:
                        register_current_resource_artifact(
                            project_path,
                            resource_type="grids",
                            resource_id=grid_id,
                            basis=basis,
                        )

                    version_box.append(
                        versions.commit_staged_version(
                            resource_type="grids",
                            resource_id=grid_id,
                            prompt="",
                            staged_file=staged_file,
                            current_file=target,
                            on_commit=_register,
                            **metadata,
                        )
                    )

                with project_change_source("webui"):
                    committed = grid_manager.update_formal(grid_id, _replace_record, on_commit=_activate)
                    if committed is None or len(version_box) != 1:
                        raise RuntimeError("grid upload metadata commit skipped staged activation")
                    return version_box[0]

            async with formal_commit(project_name):
                version = await run_noninterruptible_sync(_commit)

        with project_change_source("webui"):
            from server.services.tasks.generation_tasks import emit_generation_success_batch

            fingerprints = await run_sync_transaction(
                emit_generation_success_batch,
                task_type="grid",
                project_name=project_name,
                resource_id=grid_id,
                payload={"script_file": grid.script_file},
            )
    finally:
        for path in staged_files:
            await asyncio.to_thread(path.unlink, missing_ok=True)

    return {
        "success": True,
        "path": f"grids/{grid_id}.png",
        "version": version,
        "asset_fingerprints": fingerprints,
    }
