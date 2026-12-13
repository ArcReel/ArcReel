"""Host-neutral tool for storyboard image generation (narration / drama)."""

import asyncio
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.artifacts.artifact_activation import (
    active_artifact_currency_resolver,
    resolve_artifact_episode,
)
from lib.generation.generation_result import (
    GenerationResultBuilder,
    normalize_requested_ids,
    record_batch_outcomes,
)
from lib.infra.async_thread import run_sync_transaction
from lib.project.resource_paths import resource_relative_path
from lib.script.script_models import resolve_content_mode
from lib.script.script_skeleton import ensure_route_skeleton
from server.services.admission.image_references import (
    active_storyboard_ids,
    planned_previous_storyboard_ids,
    reference_image_limit,
)
from server.services.admission.storyboard_batch import (
    STORYBOARD_BATCH_OPERATION,
    plan_storyboard_image_batch,
    shot_image_limits,
)
from server.services.media.batch_submission import (
    GenerationToolValue,
    generation_batch_submission_outcome,
    generation_result_outcome,
    submit_media_generation,
)
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    RequestedIds,
    ScriptFilename,
    Services,
    ToolOutcome,
    ToolRequest,
    tool_error,
    tool_problem,
)

_OPERATION = STORYBOARD_BATCH_OPERATION


class _FailureRecorder:
    """Records storyboard failures to ``storyboards/generation_failures.json``."""

    def __init__(self, output_dir: Path) -> None:
        self.output_path = output_dir / "generation_failures.json"
        self.failures: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def record(self, resource_id: str, resource_type: str, error: str, attempts: int = 3) -> None:
        """Append a failure entry. ``resource_type`` is ``segment`` (narration)
        or ``scene`` (drama) — driven by the script's ``id_field``."""
        with self._lock:
            self.failures.append(
                {
                    "resource_id": resource_id,
                    "type": resource_type,
                    "error": error,
                    "attempts": attempts,
                    "timestamp": datetime.now(UTC).isoformat(),
                }
            )

    def save(self) -> None:
        if not self.failures:
            return
        with self._lock:
            data = {
                "generated_at": datetime.now(UTC).isoformat(),
                "total_failures": len(self.failures),
                "failures": self.failures,
            }
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            self.output_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class GenerateStoryboardsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    script: ScriptFilename = Field(description="剧本纯文件名（不含目录），如 episode_1.json")
    segment_ids: RequestedIds | SkipJsonSchema[None] = Field(
        default=None,
        description="要生成或重生的分镜 ID（segment_id / scene_id）列表；省略则只选缺分镜图的分镜",
    )


async def generate_storyboards(
    request: ToolRequest[GenerateStoryboardsRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[GenerationToolValue]:
    try:
        script_filename = request.value.script
        segment_ids = normalize_requested_ids(request.value.segment_ids, field="segment_ids")

        def load_inputs():
            script = services.projects.load_script(scope.project_name, script_filename)
            project_dir = services.projects.get_project_path(scope.project_name)

            try:
                project_data = services.projects.load_project(scope.project_name)
            except FileNotFoundError:
                project_data = {}

            if project_data:
                ensure_route_skeleton(
                    script, resolve_content_mode(script, project_data), project_data.get("generation_mode")
                )

            episode = (
                resolve_artifact_episode(
                    project=project_data,
                    script=script,
                    script_filename=script_filename,
                )
                or 1
            )
            return project_dir, project_data, script, episode

        project_dir, project_data, script, episode = await run_sync_transaction(load_inputs)
        image_limit = await reference_image_limit(scope.project_name, project_data, project_dir)
        model_limits = await shot_image_limits(scope.project_name, project_data, project_dir, script, segment_ids)
        previous_ids = (
            planned_previous_storyboard_ids(script, segment_ids) if image_limit[0] is not None or model_limits else []
        )
        active_ids = await active_storyboard_ids(
            services.queue,
            project_name=scope.project_name,
            script_file=script_filename,
            resource_ids=previous_ids,
            user_id=caller.user_id,
        )

        def plan_batch():
            current_script = (
                services.projects.load_script(scope.project_name, script_filename) if previous_ids else script
            )
            resolver = active_artifact_currency_resolver(project_dir, project_data)
            plan = plan_storyboard_image_batch(
                project=project_data,
                script=current_script,
                script_file=script_filename,
                episode=episode,
                resolver=resolver,
                requested_ids=segment_ids,
                project_path=project_dir,
                image_limit=image_limit,
                model_limits=model_limits,
                active_ids=active_ids,
            )
            return plan, resolver

        plan, resolver = await run_sync_transaction(plan_batch)
        by_id = plan.states
        specs = plan.task_specs(source=caller.source)

        submitted = await submit_media_generation(
            scope=scope,
            caller=caller,
            services=services,
            operation=_OPERATION,
            preflight=plan.preflight,
            pending_ids=plan.target_ids,
            specs=specs,
            states=by_id,
        )
        if submitted.successes is None or submitted.failures is None:
            return generation_batch_submission_outcome(submitted.batch)
        if specs:
            recorder = _FailureRecorder(project_dir / "storyboards")
            resource_type = "segment" if plan.id_field == "segment_id" else "scene"
            for br in submitted.failures:
                recorder.record(br.resource_id, resource_type, br.error or "unknown")
            await run_sync_transaction(recorder.save)

            builder = GenerationResultBuilder.from_preflight(plan.preflight)
            await asyncio.to_thread(
                record_batch_outcomes,
                builder,
                successes=submitted.successes,
                failures=submitted.failures,
                states=by_id,
                resolver=resolver,
                fallback_path=lambda rid: resource_relative_path("storyboards", rid),
            )

            return generation_result_outcome(builder.build(), batch_id=submitted.batch.batch_id)
        return generation_result_outcome(plan.preflight, batch_id=submitted.batch.batch_id)
    except Exception as exc:
        return tool_error(_OPERATION, exc)


EndFrameAction = Literal["select", "remove"]


class ManageEndFrameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: EndFrameAction = Field(
        description="操作类型：select 从项目内已有图片选定尾帧快照；remove 清除尾帧（移入回收站）"
    )
    script: ScriptFilename = Field(description="目标集正式剧本文件名（如 episode_1.json）")
    shot_id: str = Field(min_length=1, description="目标分镜 ID（如 S01 / seg_01）")
    source_path: str | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=select 必填：项目内已有图片的相对路径（如 storyboards/scene_S02.png）",
    )

    @model_validator(mode="after")
    def _validate_action(self) -> Self:
        if self.action == "select":
            if not self.source_path or not self.source_path.strip():
                raise ValueError("action='select' 时必须提供非空 source_path")
        elif self.source_path is not None:
            raise ValueError("action='remove' 不接受 source_path")
        return self


class ManageEndFrameResult(BaseModel):
    action: EndFrameAction
    script: str
    shot_id: str
    end_frame_image: str | None = None


async def manage_end_frame(
    request: ToolRequest[ManageEndFrameRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[ManageEndFrameResult]:
    """选择或移除分镜尾帧（快照复制 / 移入回收站，与 Web 共享同一服务与剧本锁）。"""
    from lib.i18n import DEFAULT_LOCALE
    from lib.i18n import _ as translate
    from server.services.project.end_frame import (
        EndFrameError,
        clear_end_frame,
        set_end_frame_from_project_image,
    )

    value = request.value
    try:
        if value.action == "select":
            assert value.source_path is not None
            relative = await set_end_frame_from_project_image(
                project_name=scope.project_name,
                script_file=value.script,
                shot_id=value.shot_id,
                source_path=value.source_path,
                projects=services.projects,
                change_source="worker",
            )
            return ToolOutcome(
                value=ManageEndFrameResult(
                    action="select",
                    script=value.script,
                    shot_id=value.shot_id,
                    end_frame_image=relative,
                )
            )
        await clear_end_frame(
            project_name=scope.project_name,
            script_file=value.script,
            shot_id=value.shot_id,
            projects=services.projects,
            change_source="worker",
        )
        return ToolOutcome(
            value=ManageEndFrameResult(
                action="remove",
                script=value.script,
                shot_id=value.shot_id,
                end_frame_image=None,
            )
        )
    except EndFrameError as exc:
        return tool_problem(translate(exc.key, DEFAULT_LOCALE, **exc.params), code=exc.key, params=exc.params or None)
    except FileNotFoundError as exc:
        return tool_problem(f"剧本未找到: {exc}", code="script_not_found")
    except Exception as exc:
        return tool_error("manage_end_frame", exc)


def manage_end_frame_summary(result: ManageEndFrameResult) -> str:
    if result.action == "select":
        return f"✅ 已为分镜 {result.shot_id} 选定尾帧快照 {result.end_frame_image}"
    return f"✅ 已移除分镜 {result.shot_id} 的尾帧（原快照已移入回收站）"


__all__ = [
    "EndFrameAction",
    "GenerateStoryboardsRequest",
    "ManageEndFrameRequest",
    "ManageEndFrameResult",
    "generate_storyboards",
    "manage_end_frame",
    "manage_end_frame_summary",
]
