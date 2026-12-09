"""剧本读取、批量编辑、提示词预览与分镜/镜头/片段编辑路由。"""

import asyncio
import logging
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

from lib.i18n import render_generation_input_error, render_message
from lib.infra.api_errors import ApiError, BadRequestError, ConflictError, NotFoundError, UnprocessableError
from lib.infra.async_thread import (
    run_sync_transaction,
)
from lib.infra.content_digest import file_identity, file_version
from lib.infra.path_safety import safe_join
from lib.project.asset_types import asset_name_comparison_key
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from lib.script.blank_script import BlankScriptError, start_blank_script
from lib.script.script_batch_edit import ScriptBatchEditCommand, ScriptBatchEditor, blank_item_after, script_revision
from lib.script.script_editor import resolve_items
from server.http.dependencies import require_project_migration_ok
from server.http.i18n import DisplayNamesCatalog, Translator
from server.routers.episodes._script_edits import (
    execute_current_script_edit,
    require_script_edit_result,
    script_batch_status,
)
from server.services.admission.prompt_preview import ScriptItemNotFound, preview_item_prompts
from server.services.project.episode_display import with_problem_locations

router = APIRouter()

from server.routers.projects.schemas import (
    InsertScriptItemRequest,
    MoveScriptItemRequest,
    UpdateSceneRequest,
    UpdateSegmentRequest,
    UpdateShotRequest,
)

router = APIRouter()

_STORYBOARD_ITEM_KINDS = frozenset({"segments", "scenes", "shots"})
_SHOT_UPDATABLE_FIELDS = (
    "section",
    "voiceover_text",
    "duration_seconds",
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
                        return JSONResponse(
                            {"script": script, "revision": script_revision(script)},
                            headers={"X-ArcReel-Script-Version": file_version(before), "Cache-Control": "no-store"},
                        )
                raise HTTPException(status_code=409, detail=_t("script_conversion_conflict"))
            script = manager.load_script(name, script_file)
            return {"script": script, "revision": script_revision(script)}

        return await run_sync_transaction(read)
    except FileNotFoundError as exc:
        if request.headers.get("X-ArcReel-Optional-Read") == "1":
            return JSONResponse(
                content=None, headers={"Cache-Control": "no-store", "X-ArcReel-Script-Version": "missing"}
            )
        raise NotFoundError("script_not_found", name=script_file) from exc
    except HTTPException, ApiError:
        raise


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
    except ApiError:
        raise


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
):
    """渲染该条目当前会送进图像 / 视频模型的最终提示词文本。

    与执行路径共用同一渲染出口，结果逐字等于本次生成实际发出的提示词。只读：不向供应商
    发请求、不产生费用、不写产物清单。某一侧缺提示词或形状不合规时，该侧返回不可用原因、
    另一侧照常渲染，半成品条目仍能看到已写好的那一半。

    挂迁移闸门与生成入口同判据：商品参考的装配读产物清单，且被阻断的项目本就无法生成，
    此时报「先修复」比渲染一份不会被发出的文本诚实。
    """
    try:
        preview = await preview_item_prompts(name, script_file, item_id)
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
                    "previous_storyboard": rendered.previous_storyboard,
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
            "is_text_form": rendered.is_text_form,
            "warnings": [render_message(warning["key"], warning["params"], _t, names) for warning in rendered.warnings],
        }

    return {
        "item_id": preview.item_id,
        "content_mode": preview.content_mode,
        "storyboard_image": _side(preview.storyboard_image),
        "video": _side(preview.video),
    }


def _require_storyboard_items(script: dict, item_id: str | None) -> tuple[list, str, str]:
    """返回分镜图生视频剧本的条目数组；形态不支持或给定 id 未命中时抛对应 API 错误。"""
    items, id_field, kind = resolve_items(script)
    if kind not in _STORYBOARD_ITEM_KINDS:
        raise BadRequestError("storyboard_script_required")
    if item_id is not None and not any(isinstance(item, dict) and item.get(id_field) == item_id for item in items):
        raise NotFoundError("script_item_not_found", id=item_id)
    return items, id_field, kind


@router.post(
    "/projects/{name}/script-items",
    dependencies=[Depends(require_project_migration_ok)],
)
async def insert_script_item(
    name: str,
    req: InsertScriptItemRequest,
    _t: Translator,
    make_script_batch_editor: ScriptBatchEditorFactoryDep,
):
    """新增一条待编写分镜，按当前剧本 revision 执行 ``insert_after``；新分镜的编号由服务端另发，取本集从没用过的号。"""
    try:

        def _sync():
            manager = get_project_manager()
            current = manager.load_script(name, req.script_file)
            items, id_field, kind = _require_storyboard_items(current, req.after_id)
            last_id = next(
                (item.get(id_field) for item in reversed(items) if isinstance(item, dict)),
                None,
            )
            after_id = req.after_id if req.after_id is not None else last_id
            item = blank_item_after(current, after_id)
            if kind == "segments":
                if req.novel_text is None or not req.novel_text.strip():
                    raise UnprocessableError("narration_segment_text_required")
                item["novel_text"] = req.novel_text
            with project_change_source("webui"):
                result = execute_current_script_edit(
                    manager,
                    name,
                    req.script_file,
                    [{"op": "insert_after", "after_id": after_id, "item": item}],
                    editor=make_script_batch_editor(manager),
                    current_script=current,
                )
            require_script_edit_result(result, operation_not_found=True)
            saved_items, _id_field, _kind = resolve_items(manager.load_script(name, req.script_file))
            inserted_id = result.affected_ids[0] if result.affected_ids else None
            inserted = next(
                (entry for entry in saved_items if isinstance(entry, dict) and entry.get(id_field) == inserted_id),
                None,
            )
            return {"success": True, "item": inserted, "edit_result": result.model_dump(mode="json")}

        return await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("script_not_found", name=req.script_file) from exc
    except ValueError as exc:
        raise UnprocessableError("script_validation_failed").with_diagnostic(str(exc)) from exc
    except HTTPException, ApiError:
        raise


@router.post(
    "/projects/{name}/episodes/{episode}/blank-script",
    dependencies=[Depends(require_project_migration_ok)],
)
async def start_episode_blank_script(name: str, episode: int):
    """从空白开始：本集没有正式脚本时建出空的正式脚本，弃置未确认的脚本规划。"""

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


@router.delete(
    "/projects/{name}/script-items/{item_id}",
    dependencies=[Depends(require_project_migration_ok)],
)
async def remove_script_item(
    name: str,
    item_id: str,
    _t: Translator,
    make_script_batch_editor: ScriptBatchEditorFactoryDep,
    script_file: str = Query(..., description="剧本文件名"),
):
    """移除分镜 ``item_id``，按当前剧本 revision 执行 ``remove``；其产物随分镜一并移除。"""
    try:

        def _sync():
            manager = get_project_manager()
            current = manager.load_script(name, script_file)
            _require_storyboard_items(current, item_id)
            with project_change_source("webui"):
                result = execute_current_script_edit(
                    manager,
                    name,
                    script_file,
                    [{"op": "remove", "id": item_id}],
                    editor=make_script_batch_editor(manager),
                    current_script=current,
                )
            require_script_edit_result(result, operation_not_found=True)
            return {"success": True, "edit_result": result.model_dump(mode="json")}

        return await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("script_not_found", name=script_file) from exc
    except ValueError as exc:
        raise UnprocessableError("script_validation_failed").with_diagnostic(str(exc)) from exc
    except HTTPException, ApiError:
        raise


@router.post(
    "/projects/{name}/script-items/{item_id}/move",
    dependencies=[Depends(require_project_migration_ok)],
)
async def move_script_item(
    name: str,
    item_id: str,
    req: MoveScriptItemRequest,
    _t: Translator,
    make_script_batch_editor: ScriptBatchEditorFactoryDep,
):
    """把分镜 ``item_id`` 移到 ``after_id`` 之后，按当前剧本 revision 执行 ``move_after``；分镜连同产物一起移动。"""
    try:

        def _sync():
            manager = get_project_manager()
            current = manager.load_script(name, req.script_file)
            _require_storyboard_items(current, item_id)
            _require_storyboard_items(current, req.after_id)
            with project_change_source("webui"):
                result = execute_current_script_edit(
                    manager,
                    name,
                    req.script_file,
                    [{"op": "move_after", "id": item_id, "after_id": req.after_id}],
                    editor=make_script_batch_editor(manager),
                    current_script=current,
                )
            require_script_edit_result(result)
            return {"success": True, "edit_result": result.model_dump(mode="json")}

        return await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("script_not_found", name=req.script_file) from exc
    except ValueError as exc:
        raise UnprocessableError("script_validation_failed").with_diagnostic(str(exc)) from exc
    except HTTPException, ApiError:
        raise


@router.patch("/projects/{name}/script-scenes/{scene_id}", dependencies=[Depends(require_project_migration_ok)])
async def update_scene(
    name: str,
    scene_id: str,
    req: UpdateSceneRequest,
    _t: Translator,
    make_script_batch_editor: ScriptBatchEditorFactoryDep,
):
    """更新剧情演绎剧本中的单个分镜（按 scene_id 定位）。

    路径与项目场景资产 CRUD（``/projects/{name}/scenes/{entry_name}``）做明确区分，
    避免 FastAPI 按注册顺序优先匹配本端点导致 SceneCard 保存请求被截获、Pydantic
    必填字段校验返回双 "Field required"。
    """
    try:

        def _sync():
            manager = get_project_manager()
            current = manager.load_script(name, req.script_file)
            scenes = current.get("scenes")
            if not isinstance(scenes, list) or not any(
                isinstance(scene, dict) and scene.get("scene_id") == scene_id for scene in scenes
            ):
                raise HTTPException(status_code=404, detail=_t("scene_not_found", id=scene_id))
            allowed = {
                "duration_seconds",
                "image_prompt",
                "video_prompt",
                "characters_in_scene",
                "scenes",
                "props",
                "segment_break",
                "utterances",
                "note",
            }
            fields: dict[str, Any] = {}
            for key, raw_value in req.updates.items():
                if key not in allowed or (raw_value is None and key != "note"):
                    continue
                value = raw_value
                if key in {"characters_in_scene", "scenes", "props"} and isinstance(value, list):
                    value = [asset_name_comparison_key(entry) if isinstance(entry, str) else entry for entry in value]
                fields[key] = value
            if not fields:
                matched = next(scene for scene in scenes if scene.get("scene_id") == scene_id)
                return {"success": True, "scene": matched}
            with project_change_source("webui"):
                result = execute_current_script_edit(
                    manager,
                    name,
                    req.script_file,
                    [{"op": "update", "id": scene_id, "fields": fields}],
                    editor=make_script_batch_editor(manager),
                )
            require_script_edit_result(
                result,
                operation_not_found=True,
            )
            saved = manager.load_script(name, req.script_file)
            matched = next(scene for scene in saved["scenes"] if scene.get("scene_id") == scene_id)
            return {"success": True, "scene": matched, "edit_result": result.model_dump(mode="json")}

        return await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("script_not_found", name=req.script_file) from exc
    except ValueError as exc:
        raise UnprocessableError("script_validation_failed").with_diagnostic(str(exc)) from exc
    except HTTPException, ApiError:
        raise


def _require_ad_script(script: dict, _t: Translator) -> list[dict]:
    """断言剧本是 ad 形状（content_mode=ad 且含 shots 键），返回 shots 列表。

    与 update_segment 的 narration 守卫同模式：其他模式的脚本即使残留 shots 键也拒绝，
    避免被当 ad 改写。
    """
    if script.get("content_mode") != "ad" or "shots" not in script:
        raise HTTPException(status_code=400, detail=_t("ad_mode_required"))
    shots = script.get("shots")
    if not isinstance(shots, list):
        raise ValueError("ad script field 'shots' must be a list")
    if not all(isinstance(s, dict) for s in shots):
        raise ValueError("ad script field 'shots' contains non-object elements")
    if not all(isinstance(s.get("shot_id"), str) and s["shot_id"] for s in shots):
        raise ValueError("ad script field 'shots' contains elements missing valid 'shot_id'")
    shot_ids = [s["shot_id"] for s in shots]
    if len(set(shot_ids)) != len(shot_ids):
        raise ValueError("ad script field 'shots' contains duplicate 'shot_id' values")
    return shots


@router.patch("/projects/{name}/script-shots/{shot_id}", dependencies=[Depends(require_project_migration_ok)])
async def update_shot(
    name: str,
    shot_id: str,
    req: UpdateShotRequest,
    _t: Translator,
    make_script_batch_editor: ScriptBatchEditorFactoryDep,
):
    """更新广告/短片剧本中的单个分镜（按 shot_id 定位）。

    路径风格与 ``script-scenes`` 对齐；口播文案 / section / 时长 / 引用列表等
    白名单字段可改，结构合法性由写盘统一入口的「不更坏」校验兜底。
    """
    try:

        def _sync():
            manager = get_project_manager()
            current = manager.load_script(name, req.script_file)
            shots = _require_ad_script(current, _t)
            matched = next((shot for shot in shots if shot.get("shot_id") == shot_id), None)
            if matched is None:
                raise HTTPException(status_code=404, detail=_t("shot_not_found", id=shot_id))
            fields = {
                key: value
                for key, value in req.updates.items()
                if key in _SHOT_UPDATABLE_FIELDS and (value is not None or key == "note")
            }
            if not fields:
                return {"success": True, "shot": matched}
            with project_change_source("webui"):
                result = execute_current_script_edit(
                    manager,
                    name,
                    req.script_file,
                    [{"op": "update", "id": shot_id, "fields": fields}],
                    editor=make_script_batch_editor(manager),
                )
            require_script_edit_result(
                result,
                operation_not_found=True,
            )
            saved = manager.load_script(name, req.script_file)
            matched = next(shot for shot in saved["shots"] if shot.get("shot_id") == shot_id)
            return {"success": True, "shot": matched, "edit_result": result.model_dump(mode="json")}

        return await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("script_not_found", name=req.script_file) from exc
    except ValueError as exc:
        raise UnprocessableError("script_validation_failed").with_diagnostic(str(exc)) from exc
    except HTTPException, ApiError:
        raise


@router.patch("/projects/{name}/segments/{segment_id}", dependencies=[Depends(require_project_migration_ok)])
async def update_segment(
    name: str,
    segment_id: str,
    req: UpdateSegmentRequest,
    _t: Translator,
    make_script_batch_editor: ScriptBatchEditorFactoryDep,
):
    """更新旁白/解说分镜"""
    try:

        def _sync():
            manager = get_project_manager()
            current = manager.load_script(name, req.script_file)
            if current.get("content_mode") != "narration" or "segments" not in current:
                raise HTTPException(status_code=400, detail=_t("narration_mode_required"))
            segments = current.get("segments")
            if not isinstance(segments, list):
                raise ValueError("narration script field 'segments' must be a list")
            matched = next(
                (
                    segment
                    for segment in segments
                    if isinstance(segment, dict) and segment.get("segment_id") == segment_id
                ),
                None,
            )
            if matched is None:
                raise HTTPException(status_code=404, detail=_t("segment_not_found", id=segment_id))
            fields: dict[str, Any] = {}
            for field in (
                "duration_seconds",
                "segment_break",
                "novel_text",
                "image_prompt",
                "video_prompt",
            ):
                value = getattr(req, field)
                if value is not None:
                    fields[field] = value
            if "note" in req.model_fields_set:
                fields["note"] = req.note
            for field in ("characters_in_segment", "scenes", "props"):
                if field in req.model_fields_set:
                    fields[field] = [asset_name_comparison_key(value) for value in (getattr(req, field) or [])]
            if not fields:
                return {"success": True, "segment": matched}
            with project_change_source("webui"):
                result = execute_current_script_edit(
                    manager,
                    name,
                    req.script_file,
                    [{"op": "update", "id": segment_id, "fields": fields}],
                    editor=make_script_batch_editor(manager),
                )
            require_script_edit_result(
                result,
                operation_not_found=True,
            )
            saved = manager.load_script(name, req.script_file)
            matched = next(segment for segment in saved["segments"] if segment.get("segment_id") == segment_id)
            return {"success": True, "segment": matched, "edit_result": result.model_dump(mode="json")}

        return await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("script_not_found", name=req.script_file) from exc
    except ValueError as exc:
        raise UnprocessableError("script_validation_failed").with_diagnostic(str(exc)) from exc
    except HTTPException, ApiError:
        raise
