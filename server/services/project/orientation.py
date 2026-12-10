"""项目定向查询服务：工作流制作计划、统一多态提示词预览与模型能力查询。"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.artifacts.artifact_activation import resolve_artifact_episode
from lib.backends.image_errors import ImageCapabilityError
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import ImageBucketCapabilityError, NoAvailableProviderError
from lib.generation.video_request_facts import VideoRequestFactsError
from lib.i18n import _ as i18n_message
from lib.infra.api_errors import NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.project.asset_derivatives import (
    derivative_artifact_id,
    derivative_table,
    resolve_derivative_target,
    split_derivative_artifact_id,
)
from lib.project.asset_types import ASSET_SPECS, resolve_asset_key
from lib.script.grid.grid_resolution import resolve_large_grid_allowed
from lib.script.grid.layout import max_cell_count, plan_grid_chunks, video_aspect_ratio_of
from lib.script.storyboard_sequence import get_storyboard_items, group_scenes_by_segment_break
from lib.speech.narration_config import (
    NARRATION_DELIVERY_FIELD,
    TTS_BACKEND_FIELD,
    TTS_SPEED_FIELD,
    TTS_VOICE_FIELD,
)
from lib.video_runtime.audio import AudioRuntime, assemble_audio
from lib.workflow.workflow_plan import WorkflowPlan, WorkflowPlanRequest
from lib.workflow.workflow_state import WorkflowRequestError
from server.services.admission.asset_prompt_preview import render_asset_prompt
from server.services.admission.image_references import check_grid_image_limit, project_image_lane, reference_image_limit
from server.services.admission.prompt_preview import (
    ItemPromptPreview,
    RenderedPrompt,
    ScriptItemNotFound,
    preview_item_prompts,
)
from server.services.runtime import (
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    migration_gate,
    model_not_in_catalog_problem,
    no_available_provider_problem,
)
from server.services.tasks.video_caps import resolve_agent_video_capabilities


def _zh(key: str, **kwargs: Any) -> str:
    return i18n_message(key, "zh", **kwargs)


PromptPreviewTargetType = Literal[
    "script_item",
    "character",
    "scene",
    "prop",
    "product",
    "character_derivative",
]
"""统一提示词预览目标类型：分镜/参考视频单元、四类资产图与角色衍生图。"""


class PromptPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_type: PromptPreviewTargetType = Field(
        default="script_item",
        description=(
            "预览目标类型：script_item（分镜条目或参考生视频单元）、"
            "character / scene / prop / product（资产图）或 character_derivative（角色衍生图）"
        ),
    )
    target_id: str = Field(
        min_length=1,
        description=(
            "目标 ID：script_item 为分镜/单元 ID（如 E1S01、E1U1）；"
            "资产图为资产名；character_derivative 为「角色名/衍生名」"
        ),
    )
    script: str | SkipJsonSchema[None] = Field(
        default=None,
        description="剧本纯文件名（不含目录，如 episode_1.json）；仅 target_type=script_item 时必填",
    )
    description: str | SkipJsonSchema[None] = Field(
        default=None,
        description="可选草稿描述（仅资产/衍生图生效）；省略时使用项目内已保存的描述",
    )

    @model_validator(mode="after")
    def _validate_target_fields(self) -> Self:
        if self.target_type == "script_item":
            if not self.script:
                raise ValueError("target_type='script_item' 时必须提供 script（纯文件名，如 episode_1.json）")
            if "/" in self.script or "\\" in self.script or self.script in {".", ".."}:
                raise ValueError("script 必须是纯文件名（不含路径分隔符），如 episode_1.json")
            if self.description is not None:
                raise ValueError("target_type='script_item' 不支持 description 参数")
        elif self.script is not None:
            raise ValueError("仅 target_type='script_item' 使用 script 参数")
        return self


@dataclass(frozen=True)
class PromptPreviewResult:
    """统一多态提示词预览返回契约。"""

    target_type: str
    target_id: str
    prompts: dict[str, RenderedPrompt]
    script: str | None = None
    content_mode: str | None = None


type PromptPreviewHandler = Callable[
    [PromptPreviewRequest, ProjectScope, Services], Awaitable[ToolOutcome[PromptPreviewResult]]
]


async def _preview_script_item_prompts(
    value: PromptPreviewRequest,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[PromptPreviewResult]:
    assert value.script is not None
    try:
        preview: ItemPromptPreview = await preview_item_prompts(
            scope.project_name, value.script, value.target_id, projects=services.projects
        )
    except ScriptItemNotFound:
        return ToolOutcome(
            problem=ToolProblem(
                "item_not_found",
                f"剧本 {value.script} 中不存在条目 {value.target_id}；请先调用 get_episode_script 核对条目 ID",
                action="check_episode_script",
                params={"script": value.script, "target_id": value.target_id},
            )
        )
    except FileNotFoundError as exc:
        return ToolOutcome(
            problem=ToolProblem(
                "file_not_found",
                f"{exc}；请先调用 list_project_files 确认 scripts/ 下的剧本文件名",
                action="list_project_files",
                params={"script": value.script},
            )
        )
    except (TypeError, ValueError) as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", str(exc)))
    return ToolOutcome(
        value=PromptPreviewResult(
            target_type="script_item",
            target_id=preview.item_id,
            script=value.script,
            content_mode=preview.content_mode,
            prompts={
                "storyboard_image": preview.storyboard_image,
                "video": preview.video,
            },
        )
    )


async def _preview_asset_prompt(
    value: PromptPreviewRequest,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[PromptPreviewResult]:
    def _load() -> tuple[dict[str, Any], Path, str, str, str | None, str, str]:
        project = services.projects.load_project(scope.project_name)
        project_path = services.projects.get_project_path(scope.project_name)
        if value.target_type == "character_derivative":
            owner_name, derivative_name = split_derivative_artifact_id(value.target_id)
            target = resolve_derivative_target(project, owner_name, derivative_name)
            entry = project[ASSET_SPECS["character"].bucket_key][target.owner_key]
            derivative = derivative_table(entry)[target.derivative_key]
            saved_description = derivative.get("description") if isinstance(derivative, dict) else ""
            description = value.description if value.description is not None else str(saved_description or "")
            canonical_id = derivative_artifact_id(target.owner_key, target.derivative_key)
            return (
                project,
                project_path,
                "character",
                target.owner_key,
                target.derivative_key,
                description,
                canonical_id,
            )

        spec = ASSET_SPECS[value.target_type]
        bucket = project.get(spec.bucket_key)
        asset_key = resolve_asset_key(bucket, value.target_id)
        if asset_key is None or not isinstance(bucket, dict) or not isinstance(bucket.get(asset_key), dict):
            raise KeyError(value.target_id)
        entry = bucket[asset_key]
        saved_description = entry.get("description")
        description = value.description if value.description is not None else str(saved_description or "")
        return project, project_path, spec.asset_type, asset_key, None, description, asset_key

    try:
        (
            project,
            project_path,
            asset_type,
            asset_key,
            derivative_key,
            description,
            canonical_id,
        ) = await asyncio.to_thread(_load)
    except ValueError as exc:
        return ToolOutcome(
            problem=ToolProblem(
                "invalid_request",
                f"{value.target_type} 的 target_id 格式非法: {exc}",
                params={"target_type": value.target_type, "target_id": value.target_id},
            )
        )
    except KeyError, NotFoundError:
        hint = "list_character_derivatives" if value.target_type == "character_derivative" else "get_project_content"
        return ToolOutcome(
            problem=ToolProblem(
                "asset_not_found",
                f"资产 {value.target_type}/{value.target_id} 不存在；请先调用 {hint} 核对名称",
                action=hint,
                params={"target_type": value.target_type, "target_id": value.target_id},
            )
        )
    except FileNotFoundError as exc:
        return ToolOutcome(problem=ToolProblem("project_not_found", f"项目未找到或缺 project.json: {exc}"))

    rendered = await render_asset_prompt(
        scope.project_name,
        project,
        project_path,
        asset_type=asset_type,
        asset_key=asset_key,
        derivative_key=derivative_key,
        description=description,
    )
    raw_content_mode = project.get("content_mode")
    return ToolOutcome(
        value=PromptPreviewResult(
            target_type=value.target_type,
            target_id=canonical_id,
            content_mode=raw_content_mode if isinstance(raw_content_mode, str) else None,
            prompts={"asset_sheet": rendered},
        )
    )


PROMPT_PREVIEW_HANDLERS: dict[str, PromptPreviewHandler] = {
    "script_item": _preview_script_item_prompts,
    "character": _preview_asset_prompt,
    "scene": _preview_asset_prompt,
    "prop": _preview_asset_prompt,
    "product": _preview_asset_prompt,
    "character_derivative": _preview_asset_prompt,
}


async def get_prompt_preview(
    request: ToolRequest[PromptPreviewRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[PromptPreviewResult]:
    """统一多态提示词预览入口：只读，与真实生成路径共享渲染出口，不产生费用。"""
    try:
        if problem := await migration_gate(scope, services):
            return ToolOutcome(problem=problem)
        handler = PROMPT_PREVIEW_HANDLERS.get(request.value.target_type)
        if handler is None:
            return ToolOutcome(
                problem=ToolProblem(
                    "unsupported_target_type",
                    f"不支持的提示词预览目标类型: {request.value.target_type}",
                    params={"supported_target_types": sorted(PROMPT_PREVIEW_HANDLERS)},
                )
            )
        return await handler(request.value, scope, services)
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"get_prompt_preview 失败: {exc}"))


async def get_workflow_plan(
    request: ToolRequest[WorkflowPlanRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[WorkflowPlan]:
    try:
        plan = await services.workflow_planner.get_plan(
            scope.project_name,
            request.value,
            user_id=_caller.user_id,
            queue=services.queue,
            config_resolver=services.capabilities,
        )
    except WorkflowRequestError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"get_workflow_plan 失败: {exc}"))
    return ToolOutcome(value=plan)


ModelCapabilitiesMediaType = Literal["image", "video", "grid", "audio"]
"""模型能力查询的媒体类型：图像、视频、宫格与音频。"""


class ModelCapabilitiesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    media_type: ModelCapabilitiesMediaType | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "媒体类型：image（文生图/图生图参考上限）、video（视频模型与时长/尾帧档位）、"
            "grid（宫格档位上限与可选分组参考图统计）或 audio（TTS 能力与可用音色列表）；省略时同时返回全部"
        ),
    )
    episode: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description="可选，仅查询 grid 能力时与 script 搭配，返回该集各宫格分组的 reference_inputs 统计",
    )
    script: str | SkipJsonSchema[None] = Field(
        default=None,
        min_length=1,
        description="可选，仅查询 grid 能力时与 episode 搭配的目标剧本文件名（如 episode_1.json）",
    )

    @model_validator(mode="after")
    def _validate_grid_scope(self) -> Self:
        if (self.episode is None) != (self.script is None):
            raise ValueError("episode 与 script 必须同时提供或同时省略")
        if self.episode is not None and self.media_type not in (None, "grid"):
            raise ValueError("episode 与 script 仅在 media_type='grid' 或省略时可用")
        return self


async def _resolve_image_capabilities(
    project_name: str,
    project: dict[str, Any],
    path: Path,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for bucket in ("t2i", "i2i"):
        try:
            lane = await project_image_lane(project_name, project, path, bucket)
        except ImageBucketCapabilityError as exc:
            result[bucket] = {
                "provider": exc.provider_id,
                "model": exc.model_id,
                "max_reference_images": 0,
                "problem": {"code": exc.code},
            }
        except NoAvailableProviderError as exc:
            result[bucket] = {"problem": no_available_provider_problem(exc).model_dump()}
        except ModelNotInCatalogError as exc:
            result[bucket] = {"problem": model_not_in_catalog_problem(exc).model_dump()}
        except Exception as exc:
            result[bucket] = {"problem": {"code": "capabilities_unresolved", "detail": str(exc)}}
        else:
            result[bucket] = {
                "provider": lane.provider_model.provider_id,
                "model": lane.backend_model,
                "max_reference_images": lane.max_reference_images,
            }
    return result


async def _resolve_video_capabilities(
    project_name: str,
    project: dict[str, Any],
    services: Services,
) -> tuple[dict[str, Any] | None, ToolProblem | None]:
    try:
        payload = await resolve_agent_video_capabilities(
            project,
            config_resolver=services.capabilities,
            projects=services.projects,
            project_name=project_name,
        )
    except VideoRequestFactsError as exc:
        failure = exc.failure
        return None, ToolProblem(
            failure.code,
            f"无法解析视频模型能力: {failure.summary()}",
            action=failure.action,
            params=failure.parameters(),
        )
    except ModelNotInCatalogError as exc:
        return None, model_not_in_catalog_problem(exc)
    except ValueError as exc:
        return None, ToolProblem("capabilities_unresolved", f"无法解析视频模型能力: {exc}")
    except Exception as exc:
        return None, ToolProblem("internal_error", f"get_model_capabilities(video) 失败: {exc}")
    return payload, None


async def _resolve_grid_capabilities(
    project_name: str,
    project: dict[str, Any],
    path: Path,
    services: Services,
    *,
    episode: int | None = None,
    script_file: str | None = None,
) -> tuple[dict[str, Any] | None, ToolProblem | None]:
    try:
        allowed = await resolve_large_grid_allowed(project)
        payload: dict[str, Any] = {
            "large_grid_allowed": allowed,
            "max_cell_count": max_cell_count(allow_large_grid=allowed),
        }
        if episode is not None and script_file:
            limit = await reference_image_limit(project_name, project, path)

            def _assemble() -> list[dict[str, Any]]:
                script = services.projects.load_script_readonly(project_name, script_file)
                script_episode = resolve_artifact_episode(project=project, script=script, script_filename=script_file)
                if script_episode != episode:
                    raise ValueError(f"剧本 {script_file} 属于集 {script_episode}，与请求的集 {episode} 不一致")
                items, field, *_ = get_storyboard_items(script)
                inputs: list[dict[str, Any]] = []
                for group in group_scenes_by_segment_break(items, field):
                    for chunk, _layout in plan_grid_chunks(
                        group, video_aspect_ratio_of(project), allow_large_grid=allowed
                    ):
                        ids = [str(item[field]) for item in chunk]
                        try:
                            count = check_grid_image_limit(project, script, path, ids, limit)
                        except ImageCapabilityError as exc:
                            inputs.append(
                                {
                                    "scene_ids": ids,
                                    "count": exc.params["count"],
                                    "limit": limit[0],
                                    "message": _zh(exc.code, **exc.params),
                                }
                            )
                        else:
                            inputs.append({"scene_ids": ids, "count": count, "limit": limit[0]})
                return inputs

            payload["reference_inputs"] = await run_sync_transaction(_assemble)
        return payload, None
    except FileNotFoundError as exc:
        return None, ToolProblem("script_not_found", f"剧本未找到: {exc}")
    except ValueError as exc:
        return None, ToolProblem("invalid_request", str(exc))
    except Exception as exc:
        return None, ToolProblem("internal_error", f"get_model_capabilities(grid) 失败: {exc}")


async def _resolve_audio_capabilities(
    project: dict[str, Any],
    services: Services,
) -> dict[str, Any]:
    base: dict[str, Any] = {
        NARRATION_DELIVERY_FIELD: project.get(NARRATION_DELIVERY_FIELD),
        TTS_VOICE_FIELD: project.get(TTS_VOICE_FIELD),
        TTS_SPEED_FIELD: project.get(TTS_SPEED_FIELD),
        TTS_BACKEND_FIELD: project.get(TTS_BACKEND_FIELD),
    }
    try:
        target = await AudioRuntime(services.capabilities).resolve(project)
        backend = await assemble_audio(target.spec)
    except ModelNotInCatalogError as exc:
        return {
            "configured": False,
            "provider_id": None,
            "model": None,
            "capabilities": [],
            "voices": [],
            "problem": model_not_in_catalog_problem(exc).model_dump(),
            **base,
        }
    except NoAvailableProviderError, ValueError:
        return {
            "configured": False,
            "provider_id": None,
            "model": None,
            "capabilities": [],
            "voices": [],
            **base,
        }
    except Exception as exc:
        return {
            "configured": False,
            "provider_id": None,
            "model": None,
            "capabilities": [],
            "voices": [],
            "problem": {"code": "capabilities_unresolved", "detail": str(exc)},
            **base,
        }
    return {
        "configured": True,
        "provider_id": target.provider_id,
        "model": backend.model,
        "capabilities": sorted(cap.value for cap in backend.capabilities),
        "voices": [{"id": v.id, "label": i18n_message(v.label)} for v in backend.list_voices()],
        **base,
    }


async def get_model_capabilities(
    request: ToolRequest[ModelCapabilitiesRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    """统一查询项目图像/视频/宫格/音频模型能力与可用音色（只读，不调用供应商）。"""
    media_type = request.value.media_type
    try:
        project = await asyncio.to_thread(services.projects.load_project, scope.project_name)
        path = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    except FileNotFoundError as exc:
        return ToolOutcome(problem=ToolProblem("project_not_found", f"项目未找到或缺 project.json: {exc}"))

    if media_type == "image":
        return ToolOutcome(
            value={"media_type": "image", "image": await _resolve_image_capabilities(scope.project_name, project, path)}
        )
    if media_type == "video":
        video, problem = await _resolve_video_capabilities(scope.project_name, project, services)
        if problem is not None:
            return ToolOutcome(problem=problem)
        return ToolOutcome(value={"media_type": "video", "video": video})
    if media_type == "grid":
        grid, problem = await _resolve_grid_capabilities(
            scope.project_name,
            project,
            path,
            services,
            episode=request.value.episode,
            script_file=request.value.script,
        )
        if problem is not None:
            return ToolOutcome(problem=problem)
        return ToolOutcome(value={"media_type": "grid", "grid": grid})
    if media_type == "audio":
        return ToolOutcome(value={"media_type": "audio", "audio": await _resolve_audio_capabilities(project, services)})

    image = await _resolve_image_capabilities(scope.project_name, project, path)
    video, video_problem = await _resolve_video_capabilities(scope.project_name, project, services)
    grid, grid_problem = await _resolve_grid_capabilities(
        scope.project_name,
        project,
        path,
        services,
        episode=request.value.episode,
        script_file=request.value.script,
    )
    audio = await _resolve_audio_capabilities(project, services)
    return ToolOutcome(
        value={
            "media_type": "all",
            "image": image,
            "video": video if video is not None else {"problem": video_problem.model_dump() if video_problem else None},
            "grid": grid if grid is not None else {"problem": grid_problem.model_dump() if grid_problem else None},
            "audio": audio,
        }
    )


__all__ = [
    "PROMPT_PREVIEW_HANDLERS",
    "ModelCapabilitiesMediaType",
    "ModelCapabilitiesRequest",
    "PromptPreviewHandler",
    "PromptPreviewRequest",
    "PromptPreviewResult",
    "PromptPreviewTargetType",
    "get_model_capabilities",
    "get_prompt_preview",
    "get_workflow_plan",
]
