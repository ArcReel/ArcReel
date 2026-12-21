"""Project storyboard end-frame selection and removal."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from server.services.runtime import (
    CallerContext,
    ProjectScope,
    ScriptFilename,
    Services,
    ToolOutcome,
    ToolRequest,
    tool_error,
    tool_problem,
)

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
    "ManageEndFrameRequest",
    "ManageEndFrameResult",
    "manage_end_frame",
    "manage_end_frame_summary",
]
