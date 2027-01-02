"""剧本读取、批量编辑、提示词预览与分镜/镜头/片段编辑路由。"""

import asyncio
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from lib.i18n import render_generation_input_error, render_message
from lib.infra.api_errors import BadRequestError, ConflictError, NotFoundError, UnprocessableError
from lib.infra.async_thread import (
    run_sync_transaction,
)
from lib.infra.content_digest import file_identity, file_version
from lib.infra.path_safety import safe_join
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from lib.script.blank_script import BlankScriptError, start_blank_script
from lib.script.script_batch_edit import ScriptBatchEditCommand, ScriptBatchEditor, blank_item, script_revision
from lib.script.script_editor import resolve_items
from lib.script.script_history import ScriptRevisionNotFound, read_history
from server.http.conditional_json import DEFAULT_VARY, json_etag_response
from server.http.dependencies import require_project_migration_ok
from server.http.i18n import DisplayNamesCatalog, Translator
from server.routers.episodes._script_edits import (
    require_script_edit_result,
    script_batch_status,
)
from server.routers.projects.schemas import (
    InsertScriptItemRequest,
    MoveScriptItemRequest,
    UpdateSceneRequest,
    UpdateSegmentRequest,
    UpdateShotRequest,
)
from server.services.admission.prompt_preview import ScriptItemNotFound, preview_item_prompts
from server.services.project.episode_display import with_problem_locations

router = APIRouter()

_SCRIPT_VARY: tuple[str, ...] = (*DEFAULT_VARY, "X-ArcReel-Script-Version", "X-ArcReel-Optional-Read")
_STORYBOARD_ITEM_KINDS = frozenset({"segments", "scenes", "shots"})
_SHOT_UPDATABLE_FIELDS = (
    "section",
    "source_text",
    "voiceover_text",
    "duration_seconds",
    "image_model",
    "image_resolution",
    "video_resolution",
    "extra_reference_materials",
    "shot_reference",
    "reference_views",
    "video_model",
    "image_prompt",
    "video_prompt",
    "characters_in_shot",
    "scenes",
    "props",
    "products_in_shot",
    "note",
)


def get_script_batch_editor(manager: Any | None = None) -> ScriptBatchEditor:
    return ScriptBatchEditor(manager or get_project_manager())


def get_script_batch_editor_factory() -> Callable[[Any], ScriptBatchEditor]:
    """批量编辑器的路由依赖；编辑器要绑处理器内解析出的 manager，故注入工厂而非实例。"""
    return get_script_batch_editor


ScriptBatchEditorFactoryDep = Annotated[Callable[[Any], ScriptBatchEditor], Depends(get_script_batch_editor_factory)]


@router.get("/projects/{name}/scripts/{script_file}")
async def get_script(name: str, script_file: str, request: Request, _t: Translator):
    """获取剧本内容"""
    try:

        def read():
            manager = get_project_manager()
            version_mode = request.headers.get("X-ArcReel-Script-Version")
            if version_mode in {"include", "only"}:
                path = safe_join(
                    manager.get_project_path(name) / "scripts", manager.normalize_script_filename(script_file)
                )
                if version_mode == "only":
                    try:
                        version = file_version(file_identity(path.stat()))
                    except FileNotFoundError:
                        version = None
                    return JSONResponse({"file_version": version}, headers={"Cache-Control": "no-store"})

                for _ in range(3):
                    before = file_identity(path.stat())
                    script = manager.load_script(name, script_file)
                    if before == file_identity(path.stat()):
                        response = json_etag_response(
                            request,
                            {"script": script, "revision": script_revision(script)},
                            vary=_SCRIPT_VARY,
                        )
                        response.headers["X-ArcReel-Script-Version"] = file_version(before)
                        return response
                raise HTTPException(status_code=409, detail=_t("script_conversion_conflict"))
            script = manager.load_script(name, script_file)
            return json_etag_response(
                request,
                {"script": script, "revision": script_revision(script)},
                vary=_SCRIPT_VARY,
            )

        return await run_sync_transaction(read)
    except FileNotFoundError as exc:
        if request.headers.get("X-ArcReel-Optional-Read") == "1":
            return JSONResponse(
                content=None, headers={"Cache-Control": "no-store", "X-ArcReel-Script-Version": "missing"}
            )
        raise NotFoundError("script_not_found", name=script_file) from exc


@router.get("/projects/{name}/scripts/{script_file}/history")
async def script_history(name: str, script_file: str, revision: int | None = Query(None, ge=1)):
    def read():
        pm = get_project_manager()
        with pm.script_lock(name, script_file):
            current = pm.load_script(name, script_file)
            snapshot, history = read_history(pm.get_project_path(name), current, revision)
            return {
                "revision": revision or script_revision(current),
                "script": snapshot,
                "history": history if revision is None else (),
            }

    try:
        return await asyncio.to_thread(read)
    except ScriptRevisionNotFound as exc:
        raise NotFoundError("script_revision_not_found", revision=revision) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("script_not_found", name=script_file) from exc


@router.post("/projects/{name}/script-timing")
async def script_timing(name: str, script: dict):
    """草稿语速估算只读，不查询模型，也不替作者填写时长。"""
    from math import ceil

    from lib.speech.speech_composition import admit_script_unit
    from lib.speech.speech_rate import estimate_spoken_seconds, project_speech_rate_override

    def estimate():
        project = get_project_manager().load_project(name)
        items, key, kind = resolve_items(script)
        rate = project_speech_rate_override(project)
        return {
            item[key]: ceil(
                sum(
                    estimate_spoken_seconds(line.text, project.get("source_language"), rate)
                    for line in admit_script_unit(kind, item, ignore_marker=True).preparation.utterances
                )
            )
            for item in items
            if isinstance(item, dict) and isinstance(item.get(key), str)
        }

    try:
        return await asyncio.to_thread(estimate)
    except ValueError as exc:
        raise UnprocessableError("script_validation_failed") from exc


@router.post(
    "/projects/{name}/script-edits",
    response_model=None,
    dependencies=[Depends(require_project_migration_ok)],
)
async def edit_script_batch(
    name: str,
    request: Request,
    command: ScriptBatchEditCommand,
    _t: Translator,
    make_script_batch_editor: ScriptBatchEditorFactoryDep,
) -> JSONResponse:
    """Execute the same revisioned script-edit command exposed to the in-process Agent."""

    manager = None
    try:
        manager = get_project_manager()
        try:
            await asyncio.to_thread(manager.get_project_path, name)
        except ValueError as exc:
            raise BadRequestError("invalid_project_name", name=name) from exc
        except FileNotFoundError as exc:
            raise NotFoundError("project_not_found", name=name) from exc

        with project_change_source("webui"):
            result = await run_sync_transaction(make_script_batch_editor(manager).execute, name, command)
        payload = result.model_dump(mode="json")
        if not result.success:
            payload = with_problem_locations(request, payload)
        return JSONResponse(status_code=script_batch_status(result), content=payload)
    except FileNotFoundError as exc:
        if manager is None or not await asyncio.to_thread(manager.project_exists, name):
            raise NotFoundError("project_not_found", name=name) from exc
        target = command.script or str(command.episode)
        raise NotFoundError("script_not_found", name=target) from exc


@router.get(
    "/projects/{name}/script-items/{item_id}/prompt-preview",
    dependencies=[Depends(require_project_migration_ok)],
)
async def preview_script_item_prompts(
    name: str,
    item_id: str,
    _t: Translator,
    names: DisplayNamesCatalog,
    script_file: str = Query(..., description="剧本文件名"),
    extra_ref_material_ids: list[str] | None = Query(default=None),
):
    """渲染该条目当前会送进图像 / 视频模型的最终提示词文本。

    与执行路径共用同一渲染出口，结果逐字等于本次生成实际发出的提示词。只读：不向供应商
    发请求、不产生费用、不写产物清单。某一侧缺提示词或形状不合规时，该侧返回不可用原因、
    另一侧照常渲染，半成品条目仍能看到已写好的那一半。

    挂迁移闸门与生成入口同判据：商品参考的装配读产物清单，且被阻断的项目本就无法生成，
    此时报「先修复」比渲染一份不会被发出的文本诚实。
    """
    try:
        preview = await preview_item_prompts(name, script_file, item_id, extra_ref_material_ids=extra_ref_material_ids)
    except ScriptItemNotFound as exc:
        raise NotFoundError("script_item_not_found", id=item_id) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("script_not_found", name=script_file) from exc
    except ValueError as exc:
        raise UnprocessableError("script_validation_failed").with_diagnostic(str(exc)) from exc

    def _side(rendered):
        gaps = rendered.unavailable_params.get("gaps")
        return {
            **(
                {
                    "reference_count": rendered.reference_count,
                    "max_reference_images": rendered.max_reference_images,
                }
                if rendered.reference_count is not None
                else {}
            ),
            **({"unavailable_code": rendered.unavailable} if rendered.unavailable else {}),
            **({"gaps": gaps} if isinstance(gaps, list) else {}),
            "text": rendered.text,
            "unavailable": render_generation_input_error(rendered.unavailable, rendered.unavailable_params, _t, names)
            if rendered.unavailable
            else None,
            "warnings": [render_message(warning["key"], warning["params"], _t, names) for warning in rendered.warnings],
        }

    return {
        "item_id": preview.item_id,
        "content_mode": preview.content_mode,
        "storyboard_image": {**_side(preview.storyboard_image), "references": preview.storyboard_image.references},
        "video": _side(preview.video),
    }


@router.post(
    "/projects/{name}/episodes/{episode}/blank-script",
    dependencies=[Depends(require_project_migration_ok)],
)
async def start_episode_blank_script(name: str, episode: int):
    """从空白开始：本集没有正式脚本时建出空的正式脚本。"""

    def _sync():
        with project_change_source("webui"):
            return start_blank_script(get_project_manager(), name, episode)

    try:
        script_file = await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except BlankScriptError as exc:
        if exc.code == "episode_not_found":
            raise NotFoundError("episode_not_found", episode=episode) from exc
        raise ConflictError("blank_script_formal_exists").with_diagnostic(str(exc)) from exc
    return {"success": True, "script_file": script_file}


def _edit_item(
    name: str,
    filename: str,
    base: int,
    operation: dict,
    factory: Callable[[Any], ScriptBatchEditor],
    response_key: str | None = None,
    kind: str | None = None,
):
    """单镜路由只转换旧的字段形状。基线和锚点由批量编辑器在锁内核对。"""
    manager = get_project_manager()
    try:
        current = manager.load_script(name, filename)
        _, key, actual = resolve_items(current)
        if actual not in _STORYBOARD_ITEM_KINDS or (kind and actual != kind):
            raise BadRequestError("storyboard_script_required")
        if operation["op"] == "insert":
            item = blank_item(actual)
            if actual == "segments":
                item["novel_text"] = operation.pop("novel_text") or ""
            else:
                operation.pop("novel_text")
            operation["item"] = item
        command = ScriptBatchEditCommand.model_validate(
            {"script": filename, "expected_revision": base, "operations": [operation]}
        )
        with project_change_source("webui"):
            result = factory(manager).execute(name, command)
        require_script_edit_result(
            result, operation_not_found=not (operation["op"] == "move" and operation["id"] == operation["after_id"])
        )
        response = {"success": True, "edit_result": result.model_dump(mode="json")}
        if response_key:
            response[response_key] = next(
                (row for row in result.committed_items if row[key] == result.affected_ids[0]), None
            )
        return response
    except FileNotFoundError as exc:
        raise NotFoundError("script_not_found", name=filename) from exc
    except ValueError as exc:
        raise UnprocessableError("script_validation_failed").with_diagnostic(str(exc)) from exc


@router.post("/projects/{name}/script-items", dependencies=[Depends(require_project_migration_ok)])
async def insert_script_item(
    name: str, req: InsertScriptItemRequest, make_script_batch_editor: ScriptBatchEditorFactoryDep
):
    return await run_sync_transaction(
        _edit_item,
        name,
        req.script_file,
        req.base_revision,
        {"op": "insert", "after_id": req.after_id, "novel_text": req.novel_text},
        make_script_batch_editor,
        "item",
    )


@router.delete("/projects/{name}/script-items/{item_id}", dependencies=[Depends(require_project_migration_ok)])
async def remove_script_item(
    name: str,
    item_id: str,
    make_script_batch_editor: ScriptBatchEditorFactoryDep,
    script_file: str,
    base_revision: int = Query(ge=1),
):
    return await run_sync_transaction(
        _edit_item, name, script_file, base_revision, {"op": "remove", "id": item_id}, make_script_batch_editor
    )


@router.post("/projects/{name}/script-items/{item_id}/move", dependencies=[Depends(require_project_migration_ok)])
async def move_script_item(
    name: str, item_id: str, req: MoveScriptItemRequest, make_script_batch_editor: ScriptBatchEditorFactoryDep
):
    return await run_sync_transaction(
        _edit_item,
        name,
        req.script_file,
        req.base_revision,
        {"op": "move", "id": item_id, "after_id": req.after_id},
        make_script_batch_editor,
    )


@router.patch("/projects/{name}/script-scenes/{scene_id}", dependencies=[Depends(require_project_migration_ok)])
async def update_scene(
    name: str, scene_id: str, req: UpdateSceneRequest, make_script_batch_editor: ScriptBatchEditorFactoryDep
):
    allowed = {
        "duration_seconds",
        "image_model",
        "image_resolution",
        "video_resolution",
        "extra_reference_materials",
        "shot_reference",
        "reference_views",
        "video_model",
        "image_prompt",
        "video_prompt",
        "characters_in_scene",
        "scenes",
        "props",
        "voiceover",
        "note",
        "source_text",
        "scene_description",
    }
    return await run_sync_transaction(
        _edit_item,
        name,
        req.script_file,
        req.base_revision,
        {"op": "update", "id": scene_id, "fields": {k: v for k, v in req.updates.items() if k in allowed}},
        make_script_batch_editor,
        "scene",
        "scenes",
    )


@router.patch("/projects/{name}/script-shots/{shot_id}", dependencies=[Depends(require_project_migration_ok)])
async def update_shot(
    name: str, shot_id: str, req: UpdateShotRequest, make_script_batch_editor: ScriptBatchEditorFactoryDep
):
    return await run_sync_transaction(
        _edit_item,
        name,
        req.script_file,
        req.base_revision,
        {
            "op": "update",
            "id": shot_id,
            "fields": {k: v for k, v in req.updates.items() if k in _SHOT_UPDATABLE_FIELDS},
        },
        make_script_batch_editor,
        "shot",
        "shots",
    )


@router.patch("/projects/{name}/segments/{segment_id}", dependencies=[Depends(require_project_migration_ok)])
async def update_segment(
    name: str, segment_id: str, req: UpdateSegmentRequest, make_script_batch_editor: ScriptBatchEditorFactoryDep
):
    fields = req.model_dump(exclude_unset=True, exclude={"script_file", "base_revision"})
    return await run_sync_transaction(
        _edit_item,
        name,
        req.script_file,
        req.base_revision,
        {"op": "update", "id": segment_id, "fields": fields},
        make_script_batch_editor,
        "segment",
        "segments",
    )
