"""成片和剪映草稿共用时间线检查、渲染队列与批次回执。"""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.edit_timeline.errors import EditTimelineError
from lib.final_cut.basis import BURNED_SUBTITLES, NO_SUBTITLES, final_cut_download_url
from lib.final_cut.errors import FinalCutError
from lib.final_cut.service import FinalCutRender, FinalCutService
from lib.generation.generation_batch import GenerationBatchReadModel
from lib.jianying_draft.basis import WITH_NARRATION, DraftNarration
from lib.jianying_draft.errors import JianyingDraftError
from lib.jianying_draft.results import JianyingDraftRender
from lib.telemetry.project_events import record_project_event
from server.services.media.render_submission import submit_render_task
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    json_value,
    tool_error,
    tool_problem,
)
from server.services.tasks.render_tasks import final_cut_task_request, jianying_draft_task_request


class ExportTimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal["final_cut", "jianying_draft"] = Field(
        description="导出格式。final_cut 生成成片，jianying_draft 生成剪映草稿。"
    )
    timeline: str = Field(min_length=1, description="剪辑时间线 ID（如 tl-3f9a0c21），取自 get_timeline(view=list)")
    revision: int | SkipJsonSchema[None] = Field(
        default=None,
        ge=1,
        description="导出哪个修订；省略时取提交时的最新修订",
    )
    narration: DraftNarration | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "旁白版本：without_narration 不混入旁白配音；with_narration 混入旁白配音，只对 TTS 配音项目开放。"
            "省略时 TTS 配音项目取 with_narration，其余取 without_narration"
        ),
    )
    burn_subtitles: bool = Field(default=True, description="仅成片可选。默认把字幕烧进画面，false 导出不带字幕的画面。")

    @model_validator(mode="after")
    def validate_subtitles(self) -> Self:
        if self.format == "jianying_draft" and "burn_subtitles" in self.model_fields_set:
            raise ValueError("剪映草稿不支持 burn_subtitles")
        return self


class JianyingDraftToolResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    jianying_draft: JianyingDraftRender
    batch_id: str


class FinalCutToolResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    final_cut: FinalCutRender
    download_url: str
    batch_id: str


type ExportValue = FinalCutToolResult | JianyingDraftToolResult | GenerationBatchReadModel


async def export_timeline(
    request: ToolRequest[ExportTimelineRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[ExportValue]:
    value = request.value
    try:
        if value.format == "final_cut":
            cut = await FinalCutService(services.projects).check(
                scope.project_name,
                value.timeline,
                revision=value.revision,
                narration=value.narration,
                subtitles=BURNED_SUBTITLES if value.burn_subtitles else NO_SUBTITLES,
            )
            task = final_cut_task_request(
                episode=cut.episode, timeline_id=cut.timeline_id, revision=cut.revision, variant=cut.variant
            )
            operation = "render_final_cut"
        else:
            from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService

            draft = await TimelineJianyingDraftService(services.projects).check(
                scope.project_name, value.timeline, narration=value.narration, revision=value.revision
            )
            task = jianying_draft_task_request(
                episode=draft.episode, timeline_id=draft.timeline_id, revision=draft.revision, narration=draft.narration
            )
            operation = "export_jianying_draft"
    except (FinalCutError, JianyingDraftError, EditTimelineError) as exc:
        await record_project_event(
            "delivery_blocked",
            scope.project_name,
            manager=services.projects,
            kind=value.format,
            source=caller.source,
            failure_code=exc.code,
        )
        return tool_problem(str(exc), code=exc.code, params=exc.params or None)
    except Exception as exc:
        return tool_error("export_timeline", exc)
    try:
        submission = await submit_render_task(task, operation=operation, scope=scope, caller=caller, services=services)
    except (FinalCutError, JianyingDraftError, EditTimelineError) as exc:
        return tool_problem(str(exc), code=exc.code, params=exc.params or None)
    except Exception as exc:
        return tool_error("export_timeline", exc)
    if isinstance(submission, ToolProblem):
        return ToolOutcome(problem=submission)
    if submission.problem is not None:
        return ToolOutcome(problem=submission.problem)
    if submission.result is None:
        return ToolOutcome(value=submission.batch)
    if value.format == "jianying_draft":
        return ToolOutcome(
            value=JianyingDraftToolResult(
                jianying_draft=JianyingDraftRender.model_validate(submission.result["jianying_draft"]),
                batch_id=submission.batch.batch_id,
            )
        )
    final_cut = FinalCutRender.model_validate(submission.result["final_cut"])
    return ToolOutcome(
        value=FinalCutToolResult(
            final_cut=final_cut,
            download_url=final_cut_download_url(scope.project_name, final_cut.artifact_path, final_cut.version),
            batch_id=submission.batch.batch_id,
        )
    )


def export_projection(value: ExportValue) -> dict[str, Any]:
    if isinstance(value, GenerationBatchReadModel):
        return {"generation_batch": json_value(value)}
    return json_value(value)


def export_summary(value: ExportValue) -> str | None:
    if isinstance(value, GenerationBatchReadModel):
        return None
    if isinstance(value, JianyingDraftToolResult):
        draft = value.jianying_draft
        label = "带旁白" if draft.narration == WITH_NARRATION else "不带旁白"
        warnings = f"；警告 {len(draft.warnings)} 条" if draft.warnings else ""
        return (
            f"剪映草稿已导出：剪辑时间线 {draft.timeline_id} 修订 {draft.revision}，{label}版本，第 {draft.version} 版，"
            f"时长 {draft.duration} 秒{warnings}。创作者在 Web 端填写本机剪映草稿目录后下载。"
        )
    final_cut = value.final_cut
    acceptance = final_cut.acceptance
    warnings = f"；警告 {len(final_cut.warnings)} 条" if final_cut.warnings else ""
    return (
        f"成片已渲染：剪辑时间线 {final_cut.timeline_id} 修订 {final_cut.revision}，第 {final_cut.version} 版，"
        f"时长 {acceptance.video_duration} 秒（剪辑时间线 {acceptance.expected_duration} 秒）{warnings}。"
        f"下载：{value.download_url}"
    )
