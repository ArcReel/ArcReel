"""Host-neutral edit-timeline tools: query (list / detail / revisions / materials),
creation, renaming, restoration, deletion,
and batch clip and audio editing.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.edit_timeline import (
    EditTimelineError,
    EditTimelineReadout,
    EditTimelineService,
    EditTimelineWriteResult,
    IssueSeverity,
    RevisionAuthor,
    RevisionHistory,
    TimelineIssue,
    TimelineSummary,
)
from lib.edit_timeline.materials import project_sources
from lib.edit_timeline.model import TIMELINE_NAME_MAX_LENGTH
from lib.edit_timeline.operations import TimelineOperation
from lib.edit_timeline.service import REVISION_SUMMARY_MAX_LENGTH
from server.services.runtime import (
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    json_value,
    tool_error,
    tool_problem,
)


class MaterialListItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    duration: float | None
    media_type: str
    content_version_id: str


def materials_list_summary(items: tuple[MaterialListItem, ...]) -> str:
    if not items:
        return "项目里还没有素材"
    return "\n".join(f"- {item.id}「{item.name}」{item.media_type} {item.duration or ''}" for item in items)


_TIMELINE_ID_DESCRIPTION = "剪辑时间线 ID（如 tl-3f9a0c21），取自 get_timeline(view=list) 或 create_timeline"


class GetTimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    view: Literal["list", "detail", "revisions", "materials"] = Field(
        description="查询视图：list 列出时间线、detail 读取指定或最新修订内容与 issues、revisions 查修订历史、materials 列出项目素材"
    )
    episode: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None, description="仅 view=list：只列这一集（集 ID）；省略时列全部集"
    )
    timeline: str | SkipJsonSchema[None] = Field(
        default=None, min_length=1, description=f"view=detail / revisions 时必填。{_TIMELINE_ID_DESCRIPTION}"
    )

    revision: StrictInt | SkipJsonSchema[None] = Field(
        default=None, ge=1, description="仅 detail 可指定修订，省略时读取最新版"
    )

    @model_validator(mode="after")
    def _validate_view_fields(self) -> Self:
        if self.revision is not None and self.view != "detail":
            raise ValueError("仅 view='detail' 可以指定 revision")
        if self.view == "list":
            if self.timeline is not None:
                raise ValueError("view='list' 时不要传 timeline；读取单条时间线请传 view='detail'")
        elif self.view in {"detail", "revisions"}:
            if self.timeline is None:
                raise ValueError(f"view='{self.view}' 时必须提供 timeline（可先用 view='list' 查询时间线 ID）")
            if self.episode is not None:
                raise ValueError(f"view='{self.view}' 时不要传 episode")
        elif self.view == "materials" and (self.timeline is not None or self.episode is not None):
            raise ValueError("view='materials' 不接受 timeline 或 episode 参数")
        return self


class CreateTimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=TIMELINE_NAME_MAX_LENGTH, description="显示名（同集不可重名）")
    episode: PositiveEpisode | None = Field(default=None, description="按该集脚本新建时间线。与 timeline 二选一。")
    timeline: str | None = Field(
        default=None, min_length=1, description="复制该时间线为同集独立副本。取自 get_timeline(view=list)。"
    )
    revision: StrictInt | None = Field(default=None, ge=1, description="仅复制时可指定源修订号，省略时复制最新版。")

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if (self.episode is None) == (self.timeline is None):
            raise ValueError("episode 和 timeline 必须且只能提供一个")
        if self.timeline is None and self.revision is not None:
            raise ValueError("仅复制时间线时可指定 revision")
        return self


class TimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    timeline: str = Field(min_length=1, description=_TIMELINE_ID_DESCRIPTION)


class RenameTimelineRequest(TimelineRequest):
    name: str = Field(min_length=1, max_length=TIMELINE_NAME_MAX_LENGTH, description="新显示名（同集不可重名）")


class TimelineWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    base_revision: int = Field(
        ge=1, strict=True, description="实际读取的当前修订号，取自 get_timeline(view=detail) 的 revision"
    )


class RestoreTimelineBody(TimelineWrite):
    revision: int = Field(ge=1, strict=True, description="要恢复的历史修订号，取自 get_timeline(view=revisions)")


class RestoreTimelineRevisionRequest(TimelineRequest, RestoreTimelineBody):
    pass


class EditTimelineBody(TimelineWrite):
    summary: str = Field(
        min_length=1,
        max_length=REVISION_SUMMARY_MAX_LENGTH,
        description="一句话改动摘要，如「压低开场原声，把推门镜头提前」",
    )
    operations: list[TimelineOperation] = Field(min_length=1, description="按顺序执行的剪辑操作列表，整批原子提交")

    async def apply(
        self, service: EditTimelineService, project_name: str, timeline_id: str, author: RevisionAuthor
    ) -> EditTimelineWriteResult:
        return await service.edit(
            project_name,
            timeline_id,
            base_revision=self.base_revision,
            summary=self.summary,
            operations=self.operations,
            author=author,
        )


class EditTimelineRequest(TimelineRequest, EditTimelineBody):
    pass


@dataclass(frozen=True, slots=True)
class TimelineQueryResult:
    view: Literal["list", "detail", "revisions", "materials"]
    payload: tuple[TimelineSummary, ...] | EditTimelineReadout | RevisionHistory | tuple[MaterialListItem, ...]


@dataclass(frozen=True, slots=True)
class TimelineDeleteResult:
    timeline_id: str
    status: Literal["deleted"] = "deleted"


def _author(caller: CallerContext) -> RevisionAuthor:
    kind = "arcreel_agent" if caller.is_arcreel_agent else "external_agent"
    return RevisionAuthor(kind=kind, user_id=caller.user_id)


def _timeline_errors[**P, T](
    handler: Callable[P, Awaitable[ToolOutcome[T]]],
) -> Callable[P, Awaitable[ToolOutcome[T]]]:
    @wraps(handler)
    async def invoke(*args: P.args, **kwargs: P.kwargs) -> ToolOutcome[T]:
        try:
            return await handler(*args, **kwargs)
        except EditTimelineError as exc:
            return tool_problem(str(exc), code=exc.code, action=exc.params.get("action"), params=exc.params or None)
        except Exception as exc:
            return tool_error(getattr(handler, "__name__", repr(handler)), exc)

    return invoke


@_timeline_errors
async def get_timeline(
    request: ToolRequest[GetTimelineRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[TimelineQueryResult]:
    value = request.value
    if value.view == "list":
        timelines = await EditTimelineService(services.projects).list_timelines(
            scope.project_name, episode=value.episode
        )
        return ToolOutcome(value=TimelineQueryResult(view="list", payload=timelines))
    if value.view == "detail":
        assert value.timeline is not None
        readout = await EditTimelineService(services.projects).read(
            scope.project_name, value.timeline, revision=value.revision
        )
        return ToolOutcome(value=TimelineQueryResult(view="detail", payload=readout))
    if value.view == "revisions":
        assert value.timeline is not None
        history = await EditTimelineService(services.projects).list_revisions(scope.project_name, value.timeline)
        return ToolOutcome(value=TimelineQueryResult(view="revisions", payload=history))
    root = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    records = await asyncio.to_thread(project_sources, root)
    items = tuple(
        MaterialListItem(
            id=item.id,
            name=item.name,
            duration=item.duration_seconds,
            media_type=item.media_type,
            content_version_id=item.content_version_id,
        )
        for item in records.values()
    )
    return ToolOutcome(value=TimelineQueryResult(view="materials", payload=items))


@_timeline_errors
async def create_timeline(
    request: ToolRequest[CreateTimelineRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[EditTimelineReadout]:
    value = request.value
    service = EditTimelineService(services.projects)
    if value.timeline is not None:
        readout = await service.copy(
            scope.project_name,
            value.timeline,
            name=value.name,
            revision=value.revision,
            author=_author(caller),
            source=caller.source,
        )
    else:
        assert value.episode is not None
        readout = await service.create_from_script(
            scope.project_name, episode=value.episode, name=value.name, author=_author(caller), source=caller.source
        )
    return ToolOutcome(value=readout)


@_timeline_errors
async def rename_timeline(
    request: ToolRequest[RenameTimelineRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[TimelineSummary]:
    value = request.value
    service = EditTimelineService(services.projects)
    return ToolOutcome(value=await service.rename(scope.project_name, value.timeline, name=value.name))


@_timeline_errors
async def restore_timeline_revision(
    request: ToolRequest[RestoreTimelineRevisionRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[EditTimelineWriteResult]:
    value = request.value
    service = EditTimelineService(services.projects, queue=services.queue)
    return ToolOutcome(
        value=await service.restore(
            scope.project_name,
            value.timeline,
            base_revision=value.base_revision,
            revision=value.revision,
            author=_author(caller),
        )
    )


@_timeline_errors
async def delete_timeline(
    request: ToolRequest[TimelineRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[TimelineDeleteResult]:
    value = request.value
    service = EditTimelineService(services.projects, queue=services.queue)
    from lib.i18n import DEFAULT_LOCALE
    from lib.i18n import _ as translate
    from server.services.tasks.render_tasks import timeline_render_resource_ids

    for task_type, resource_ids in timeline_render_resource_ids(value.timeline).items():
        active = await services.queue.get_active_tasks_for_resources(
            project_name=scope.project_name,
            task_type=task_type,
            resource_ids=resource_ids,
            user_id=caller.user_id,
        )
        if active:
            return tool_problem(
                translate("edit_timeline_render_in_progress", DEFAULT_LOCALE),
                code="edit_timeline_render_in_progress",
                action="wait_or_cancel_render",
                params={"timeline": value.timeline, "task_id": active[0]["task_id"]},
            )
    await service.delete(scope.project_name, value.timeline)
    return ToolOutcome(value=TimelineDeleteResult(timeline_id=value.timeline))


@_timeline_errors
async def edit_timeline(
    request: ToolRequest[EditTimelineRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[EditTimelineWriteResult]:
    value = request.value
    result = await value.apply(
        EditTimelineService(services.projects, queue=services.queue),
        scope.project_name,
        value.timeline,
        _author(caller),
    )
    return ToolOutcome(value=result)


_SEVERITY_LABELS = {
    IssueSeverity.BLOCKING: "阻断",
    IssueSeverity.WARNING: "警告",
    IssueSeverity.INFO: "提示",
}


def _issue_counts(issues: tuple[TimelineIssue, ...]) -> str:
    return "、".join(
        f"{label} {sum(1 for issue in issues if issue.severity is severity)}"
        for severity, label in _SEVERITY_LABELS.items()
    )


def timeline_readout_summary(readout: EditTimelineReadout) -> str:
    timeline = readout.timeline
    return (
        f"剪辑时间线「{timeline.name}」（{timeline.id}）属于集（id={timeline.episode}），修订 {readout.revision}："
        f"{len(readout.clips)} 个剪辑片段、{len(readout.audio_clips)} 个音频片段，总时长 {readout.duration} 秒；"
        f"issues：{_issue_counts(readout.issues)}"
    )


def timeline_write_summary(result: EditTimelineWriteResult) -> str:
    changed = "、".join([*(clip.id for clip in result.clips), *(item.id for item in result.audio_clips)]) or "无"
    deleted = f"；删除 {'、'.join(result.deleted_clip_ids)}" if result.deleted_clip_ids else ""
    return (
        f"{result.message}\n受影响片段 {changed}{deleted}；总时长 {result.duration} 秒；"
        f"issues：{_issue_counts(result.issues)}"
    )


def timeline_list_summary(timelines: tuple[TimelineSummary, ...]) -> str:
    if not timelines:
        return "还没有剪辑时间线；用 create_timeline 新建一条"
    return "\n".join(
        f"- {item.id} 集（id={item.episode}）「{item.name}」修订 {item.revision}，{item.clip_count} 个剪辑片段，"
        f"最近修改 {item.updated_at}"
        for item in timelines
    )


def timeline_renamed_summary(summary: TimelineSummary) -> str:
    return f"剪辑时间线 {summary.id}（集 id={summary.episode}）已改名为「{summary.name}」，剪辑内容与修订不变"


def revision_history_summary(history: RevisionHistory) -> str:
    timeline = history.timeline
    lines = [
        f"剪辑时间线「{timeline.name}」（{timeline.id}，集 id={timeline.episode}）共 {len(history.revisions)} 个修订，"
        f"最新修订 {history.latest_revision}"
    ]
    for revision in history.revisions:
        restored = f"（回滚到修订 {revision.restored_from}）" if revision.restored_from is not None else ""
        lines.append(
            f"- 修订 {revision.number}{restored} {revision.created_at} {revision.author.kind}：{revision.summary}"
        )
    return "\n".join(lines)


def timeline_query_projection(result: TimelineQueryResult) -> dict[str, Any]:
    key_by_view = {
        "list": "edit_timelines",
        "detail": "edit_timeline",
        "revisions": "edit_timeline_revisions",
        "materials": "materials",
    }
    return {"view": result.view, key_by_view[result.view]: json_value(result.payload)}


def timeline_query_summary(result: TimelineQueryResult) -> str:
    if result.view == "list":
        assert isinstance(result.payload, tuple)
        return timeline_list_summary(tuple(item for item in result.payload if isinstance(item, TimelineSummary)))
    if result.view == "detail":
        assert isinstance(result.payload, EditTimelineReadout)
        return timeline_readout_summary(result.payload)
    if result.view == "revisions":
        assert isinstance(result.payload, RevisionHistory)
        return revision_history_summary(result.payload)
    assert isinstance(result.payload, tuple)
    return materials_list_summary(tuple(item for item in result.payload if isinstance(item, MaterialListItem)))


__all__ = [
    "CreateTimelineRequest",
    "EditTimelineBody",
    "EditTimelineRequest",
    "GetTimelineRequest",
    "MaterialListItem",
    "RenameTimelineRequest",
    "RestoreTimelineBody",
    "RestoreTimelineRevisionRequest",
    "TimelineQueryResult",
    "TimelineRequest",
    "create_timeline",
    "delete_timeline",
    "edit_timeline",
    "get_timeline",
    "materials_list_summary",
    "rename_timeline",
    "restore_timeline_revision",
    "revision_history_summary",
    "timeline_list_summary",
    "timeline_query_projection",
    "timeline_query_summary",
    "timeline_readout_summary",
    "timeline_renamed_summary",
    "timeline_write_summary",
]
