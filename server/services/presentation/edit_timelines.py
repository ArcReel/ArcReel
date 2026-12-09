"""Host-neutral edit-timeline tools: query (list / detail / revisions / bgm),
lifecycle management (create / rename / restore_revision; #4253 extends with delete),
and batch clip/BGM editing.
"""

from dataclasses import dataclass
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.bgm.service import BgmError, BgmLibraryService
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


class BgmListItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    duration: float


def bgm_list_summary(items: tuple[BgmListItem, ...]) -> str:
    if not items:
        return "项目里还没有 BGM；BGM 由创作者在剪辑视图的 BGM 轨上传"
    return "\n".join(f"- {item.id}「{item.name}」{item.duration} 秒" for item in items)


_TIMELINE_ID_DESCRIPTION = (
    "剪辑时间线 ID（如 tl-3f9a0c21），取自 get_timeline(view=list) 或 manage_timeline(action=create)"
)


class GetTimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    view: Literal["list", "detail", "revisions", "bgm"] = Field(
        description="查询视图：list 列出时间线、detail 读取最新修订内容与 issues、revisions 查修订历史、bgm 列出项目已上传 BGM"
    )
    episode: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None, description="仅 view=list：只列这一集（集 ID）；省略时列全部集"
    )
    timeline: str | SkipJsonSchema[None] = Field(
        default=None, min_length=1, description=f"view=detail / revisions 时必填。{_TIMELINE_ID_DESCRIPTION}"
    )

    @model_validator(mode="after")
    def _validate_view_fields(self) -> Self:
        if self.view == "list":
            if self.timeline is not None:
                raise ValueError("view='list' 时不要传 timeline；读取单条时间线请传 view='detail'")
        elif self.view in {"detail", "revisions"}:
            if self.timeline is None:
                raise ValueError(f"view='{self.view}' 时必须提供 timeline（可先用 view='list' 查询时间线 ID）")
            if self.episode is not None:
                raise ValueError(f"view='{self.view}' 时不要传 episode")
        elif self.view == "bgm" and (self.timeline is not None or self.episode is not None):
            raise ValueError("view='bgm' 不接受 timeline 或 episode 参数")
        return self


TimelineManageAction = Literal["create", "rename", "restore_revision", "delete"]


class ManageTimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: TimelineManageAction = Field(
        description="操作类型：create 新建/复制时间线、rename 改名、restore_revision 回滚到历史修订、delete 删除时间线（移入回收站）"
    )
    source: Literal["script", "timeline"] | SkipJsonSchema[None] = Field(
        default=None,
        alias="from",
        description="仅 action=create 必填：script 按脚本新建（需 episode），timeline 复制已有时间线（需 timeline，可选 revision）",
    )
    name: str | SkipJsonSchema[None] = Field(
        default=None,
        min_length=1,
        max_length=TIMELINE_NAME_MAX_LENGTH,
        description="显示名（同集不可重名）；action=create / rename 时必填",
    )
    episode: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None, description="集 ID；action=create 且 from=script 时必填"
    )
    timeline: str | SkipJsonSchema[None] = Field(
        default=None,
        min_length=1,
        description=f"目标时间线 ID；action=rename / restore_revision / delete 或 create+from=timeline 时必填。{_TIMELINE_ID_DESCRIPTION}",
    )
    revision: int | SkipJsonSchema[None] = Field(
        default=None,
        ge=1,
        description="修订号（取自 get_timeline(view=revisions)）；action=restore_revision 必填，create+from=timeline 可选",
    )

    @model_validator(mode="after")
    def _validate_action_fields(self) -> Self:
        if self.action == "create":
            if self.source is None:
                raise ValueError("action='create' 时必须提供 from（'script' 或 'timeline'）")
            if not self.name:
                raise ValueError("action='create' 时必须提供 name")
            if self.source == "script":
                if self.episode is None:
                    raise ValueError("action='create' 且 from='script' 时必须提供 episode")
                if self.timeline is not None or self.revision is not None:
                    raise ValueError("from='script' 时不要传 timeline 或 revision")
            else:
                if self.timeline is None:
                    raise ValueError("action='create' 且 from='timeline' 时必须提供 timeline")
                if self.episode is not None:
                    raise ValueError("from='timeline' 时集取自源时间线，不要传 episode")
        elif self.action == "rename":
            if self.timeline is None or not self.name:
                raise ValueError("action='rename' 时必须提供 timeline 与 name")
            if self.source is not None or self.episode is not None or self.revision is not None:
                raise ValueError("action='rename' 仅接受 timeline 与 name")
        elif self.action == "restore_revision":
            if self.timeline is None or self.revision is None:
                raise ValueError("action='restore_revision' 时必须提供 timeline 与 revision")
            if self.source is not None or self.episode is not None or self.name is not None:
                raise ValueError("action='restore_revision' 仅接受 timeline 与 revision")
        elif self.action == "delete":
            if self.timeline is None:
                raise ValueError("action='delete' 时必须提供 timeline")
            if (
                self.source is not None
                or self.episode is not None
                or self.name is not None
                or self.revision is not None
            ):
                raise ValueError("action='delete' 仅接受 timeline")
        return self


class EditTimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    timeline: str = Field(min_length=1, description=_TIMELINE_ID_DESCRIPTION)
    base_revision: int = Field(ge=1, description="所依据的修订号，取自 get_timeline(view=detail) 的 revision")
    summary: str = Field(
        min_length=1,
        max_length=REVISION_SUMMARY_MAX_LENGTH,
        description="一句话改动摘要，如「压低开场原声，把推门镜头提前」",
    )
    operations: list[TimelineOperation] = Field(min_length=1, description="按顺序执行的剪辑/BGM 操作列表，整批原子提交")


@dataclass(frozen=True, slots=True)
class TimelineQueryResult:
    view: Literal["list", "detail", "revisions", "bgm"]
    payload: tuple[TimelineSummary, ...] | EditTimelineReadout | RevisionHistory | tuple[BgmListItem, ...]


@dataclass(frozen=True, slots=True)
class TimelineDeleteResult:
    timeline_id: str
    status: Literal["deleted"] = "deleted"


@dataclass(frozen=True, slots=True)
class TimelineManageResult:
    action: TimelineManageAction
    payload: EditTimelineReadout | TimelineSummary | EditTimelineWriteResult | TimelineDeleteResult


def _author(caller: CallerContext) -> RevisionAuthor:
    kind = "arcreel_agent" if caller.is_arcreel_agent else "external_agent"
    return RevisionAuthor(kind=kind, user_id=caller.user_id)


def _domain_problem(exc: EditTimelineError) -> ToolOutcome[Any]:
    return tool_problem(str(exc), code=exc.code, params=exc.params or None)


async def get_timeline(
    request: ToolRequest[GetTimelineRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[TimelineQueryResult]:
    value = request.value
    try:
        if value.view == "list":
            timelines = await EditTimelineService(services.projects).list_timelines(
                scope.project_name, episode=value.episode
            )
            return ToolOutcome(value=TimelineQueryResult(view="list", payload=timelines))
        if value.view == "detail":
            assert value.timeline is not None
            readout = await EditTimelineService(services.projects).read(scope.project_name, value.timeline)
            return ToolOutcome(value=TimelineQueryResult(view="detail", payload=readout))
        if value.view == "revisions":
            assert value.timeline is not None
            history = await EditTimelineService(services.projects).list_revisions(scope.project_name, value.timeline)
            return ToolOutcome(value=TimelineQueryResult(view="revisions", payload=history))
        tracks = await BgmLibraryService(services.projects).list(scope.project_name)
        items = tuple(BgmListItem(id=track.id, name=track.name, duration=track.duration) for track in tracks)
        return ToolOutcome(value=TimelineQueryResult(view="bgm", payload=items))
    except EditTimelineError as exc:
        return _domain_problem(exc)
    except BgmError as exc:
        return tool_problem(str(exc), code=exc.code, params=exc.params or None)
    except Exception as exc:
        return tool_error("get_timeline", exc)


async def manage_timeline(
    request: ToolRequest[ManageTimelineRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[TimelineManageResult]:
    value = request.value
    service = EditTimelineService(services.projects)
    try:
        if value.action == "create":
            assert value.name is not None
            if value.source == "timeline":
                assert value.timeline is not None
                readout = await service.copy(
                    scope.project_name,
                    value.timeline,
                    name=value.name,
                    revision=value.revision,
                    author=_author(caller),
                )
            else:
                assert value.episode is not None
                readout = await service.create_from_script(
                    scope.project_name,
                    episode=value.episode,
                    name=value.name,
                    author=_author(caller),
                )
            return ToolOutcome(value=TimelineManageResult(action="create", payload=readout))
        if value.action == "rename":
            assert value.timeline is not None
            assert value.name is not None
            summary = await service.rename(scope.project_name, value.timeline, name=value.name)
            return ToolOutcome(value=TimelineManageResult(action="rename", payload=summary))
        if value.action == "delete":
            from lib.i18n import DEFAULT_LOCALE
            from lib.i18n import _ as translate
            from server.services.tasks.render_tasks import timeline_render_resource_ids

            assert value.timeline is not None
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
            return ToolOutcome(
                value=TimelineManageResult(action="delete", payload=TimelineDeleteResult(timeline_id=value.timeline))
            )
        assert value.timeline is not None
        assert value.revision is not None
        restored = await service.restore(
            scope.project_name,
            value.timeline,
            revision=value.revision,
            author=_author(caller),
        )
        return ToolOutcome(value=TimelineManageResult(action="restore_revision", payload=restored))
    except EditTimelineError as exc:
        return _domain_problem(exc)
    except Exception as exc:
        return tool_error("manage_timeline", exc)


async def edit_timeline(
    request: ToolRequest[EditTimelineRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[EditTimelineWriteResult]:
    value = request.value
    try:
        result = await EditTimelineService(services.projects).edit(
            scope.project_name,
            value.timeline,
            base_revision=value.base_revision,
            summary=value.summary,
            operations=value.operations,
            author=_author(caller),
        )
    except EditTimelineError as exc:
        return _domain_problem(exc)
    except Exception as exc:
        return tool_error("edit_timeline", exc)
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
        f"{len(readout.clips)} 个剪辑片段、{len(readout.bgm)} 个 BGM 片段，总时长 {readout.duration} 秒；"
        f"issues：{_issue_counts(readout.issues)}"
    )


def timeline_write_summary(result: EditTimelineWriteResult) -> str:
    changed = "、".join([*(clip.id for clip in result.clips), *(item.id for item in result.bgm)]) or "无"
    deleted = f"；删除 {'、'.join(result.deleted_clip_ids)}" if result.deleted_clip_ids else ""
    return (
        f"{result.message}\n受影响片段 {changed}{deleted}；总时长 {result.duration} 秒；"
        f"issues：{_issue_counts(result.issues)}"
    )


def timeline_list_summary(timelines: tuple[TimelineSummary, ...]) -> str:
    if not timelines:
        return "还没有剪辑时间线；用 manage_timeline(action=create, from=script) 新建一条"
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
        "bgm": "bgm",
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
    return bgm_list_summary(tuple(item for item in result.payload if isinstance(item, BgmListItem)))


def timeline_manage_projection(result: TimelineManageResult) -> dict[str, Any]:
    key_by_action = {
        "create": "edit_timeline",
        "rename": "edit_timeline_summary",
        "restore_revision": "timeline_edit",
        "delete": "edit_timeline_delete",
    }
    return {"action": result.action, key_by_action[result.action]: json_value(result.payload)}


def timeline_manage_summary(result: TimelineManageResult) -> str:
    if result.action == "create":
        assert isinstance(result.payload, EditTimelineReadout)
        return timeline_readout_summary(result.payload)
    if result.action == "rename":
        assert isinstance(result.payload, TimelineSummary)
        return timeline_renamed_summary(result.payload)
    if result.action == "delete":
        assert isinstance(result.payload, TimelineDeleteResult)
        return f"✅ 已删除剪辑时间线 {result.payload.timeline_id} 及其渲染产物并移入项目回收站"
    assert isinstance(result.payload, EditTimelineWriteResult)
    return timeline_write_summary(result.payload)


__all__ = [
    "BgmListItem",
    "EditTimelineRequest",
    "GetTimelineRequest",
    "ManageTimelineRequest",
    "TimelineManageAction",
    "TimelineManageResult",
    "TimelineQueryResult",
    "bgm_list_summary",
    "edit_timeline",
    "get_timeline",
    "manage_timeline",
    "revision_history_summary",
    "timeline_list_summary",
    "timeline_manage_projection",
    "timeline_manage_summary",
    "timeline_query_projection",
    "timeline_query_summary",
    "timeline_readout_summary",
    "timeline_renamed_summary",
    "timeline_write_summary",
]
