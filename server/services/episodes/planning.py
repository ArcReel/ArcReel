"""集生命周期管理服务（HTTP 路由与 Agent MCP 共用）。"""

import json
import logging
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.episode.episode_deletion import EpisodeDeletionResult, render_episode_deletion_text
from lib.episode.episode_deletion import delete_episode as delete_episode_entry
from lib.episode.episode_management import EpisodeManagementError
from lib.episode.episode_management import create_episode as create_episode_entry
from lib.episode.episode_management import move_episode as move_episode_entry
from lib.episode.episode_source_commands import EpisodeSourceError
from lib.episode.source_kinds import SourceKind
from lib.i18n import _ as i18n_message
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_migration_failure import MIGRATION_FAILURE_CODE, UnsupportedProjectSchemaError
from lib.script.blank_script import BlankScriptError, start_blank_script
from server.services.runtime import (
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolMessage,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    unexpected_problem,
)
from server.services.tasks.episode_activity import episode_has_active_tasks

logger = logging.getLogger(__name__)

EPISODE_META_FIELDS = ("title",)


def _zh(key: str, **kwargs: Any) -> str:
    return i18n_message(key, "zh", **kwargs)


class PatchEpisodeMetaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    script: str = Field(description="剧本纯文件名（不含目录），如 episode_1.json")
    field: Literal["title"] = Field(description=f"要编辑的剧本顶层字段，白名单 {list(EPISODE_META_FIELDS)}")
    value: str = Field(description="新值；title 须为非空字符串，首尾空白会被裁剪")

    @field_validator("script")
    @classmethod
    def _validate_script(cls, value: str) -> str:
        if not value or "/" in value or "\\" in value or value in (".", ".."):
            raise ValueError(f"script 必须是纯文件名，禁止路径分隔符: {value!r}")
        return value

    @field_validator("value")
    @classmethod
    def _validate_value(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("title 必须是非空字符串")
        return value.strip()


class PatchEpisodeMetaResult(ToolMessage):
    script: str
    field: str
    value: str


EpisodeManageAction = Literal["create", "move", "start_blank_script"]


class DeleteEpisodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_id: PositiveEpisode = Field(description="要移入项目回收站的集 ID，取自 get_project_context。")
    revision: str | SkipJsonSchema[None] = Field(
        default=None,
        min_length=1,
        description="省略只预览影响。执行删除时传预览返回的 impact.revision，内容变化后重新预览。",
    )


class ManageEpisodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: EpisodeManageAction = Field(
        description="操作类型：create 新建集、move 调整播出顺序、start_blank_script 为无正式脚本的集建空白正式脚本"
    )
    episode_id: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description="目标集 ID；action=move / start_blank_script 时必填",
    )
    after: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description="播出顺序锚点（集 ID）：action=create 省略时追加末尾；action=move 省略或 null 时移到最前",
    )
    title: Annotated[str, Field(max_length=200)] | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=create 可选：集显示标题",
    )
    hook: Annotated[str, Field(max_length=2000)] | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=create 可选：集摘要/看点",
    )
    source_text: str | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=create 可选：自带集原文（留空或省略则为无原文集）",
    )
    source_kind: SourceKind | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=create 且带 source_text 时可选：本集原文类型，与创作类型无关",
    )

    @model_validator(mode="after")
    def _validate_action_fields(self) -> Self:
        if self.action == "create":
            if self.episode_id is not None:
                raise ValueError("action='create' 不接受 episode_id")
        elif self.action == "move":
            if self.episode_id is None:
                raise ValueError("action='move' 时必须提供 episode_id")
            if any(field is not None for field in (self.title, self.hook, self.source_text, self.source_kind)):
                raise ValueError("action='move' 仅接受 episode_id 与可选 after")
        elif self.action == "start_blank_script":
            if self.episode_id is None:
                raise ValueError("action='start_blank_script' 时必须提供 episode_id")
            if any(
                field is not None for field in (self.after, self.title, self.hook, self.source_text, self.source_kind)
            ):
                raise ValueError("action='start_blank_script' 仅接受 episode_id")
        return self


class ManageEpisodeResult(ToolMessage):
    action: EpisodeManageAction | Literal["delete"]
    episode_id: int
    status: str
    script_file: str | None = None
    impact: dict[str, Any] | None = None
    order: list[int] | None = None


async def manage_episode(
    request: ToolRequest[ManageEpisodeRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ManageEpisodeResult]:
    """集生命周期操作：新建集、调序与建空白正式脚本。"""
    value = request.value
    try:
        if value.action == "create":
            episode = await run_sync_transaction(
                lambda: create_episode_entry(
                    services.projects,
                    scope.project_name,
                    after=value.after,
                    title=value.title or "",
                    hook=value.hook or "",
                    source_text=value.source_text,
                    source_kind=value.source_kind,
                )
            )
            script_file = f"episode_{episode}.json"
            return ToolOutcome(
                value=ManageEpisodeResult(
                    message=f"✅ 已新建集（id={episode}）",
                    action="create",
                    episode_id=episode,
                    status="created",
                    script_file=script_file,
                )
            )

        if value.action == "move":
            assert value.episode_id is not None
            episode_id = value.episode_id

            def _move() -> list[int]:
                move_episode_entry(services.projects, scope.project_name, episode_id, after=value.after)
                project = services.projects.load_project(scope.project_name)
                return [
                    int(entry["episode"])
                    for entry in project.get("episodes", [])
                    if isinstance(entry, dict) and isinstance(entry.get("episode"), int)
                ]

            order = await run_sync_transaction(_move)
            pos = "最前" if value.after is None else f"集 id={value.after} 之后"
            return ToolOutcome(
                value=ManageEpisodeResult(
                    message=f"✅ 已将集（id={episode_id}）移到{pos}；当前播出顺序：{order}",
                    action="move",
                    episode_id=episode_id,
                    status="moved",
                    order=order,
                )
            )

        assert value.episode_id is not None
        episode_id = value.episode_id
        script_file = await run_sync_transaction(
            lambda: start_blank_script(services.projects, scope.project_name, episode_id)
        )
        return ToolOutcome(
            value=ManageEpisodeResult(
                message=(
                    f"✅ 已为集（id={episode_id}）创建空白正式脚本 scripts/{script_file}；"
                    "可先调 get_episode_script 获取 base_revision，再用 patch_episode_script 逐条添加内容"
                ),
                action="start_blank_script",
                episode_id=episode_id,
                status="created_blank_script",
                script_file=script_file,
            )
        )

    except EpisodeManagementError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, _zh(f"episode_manage_{exc.code}")))
    except EpisodeSourceError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
    except BlankScriptError as exc:
        if exc.code == "formal_script_exists":
            return ToolOutcome(
                problem=ToolProblem(
                    "blank_script_formal_exists",
                    _zh("blank_script_formal_exists"),
                    action="edit_existing_script",
                    params={"episode_id": value.episode_id},
                )
            )
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
    except FileNotFoundError:
        return ToolOutcome(problem=ToolProblem("file_not_found", "项目或分集文件缺失", action="get_project_context"))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("manage_episode", exc))


async def delete_episode(
    request: ToolRequest[DeleteEpisodeRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ManageEpisodeResult]:
    value = request.value
    try:
        episode_id = value.episode_id
        if value.revision is not None and await episode_has_active_tasks(
            services.queue, scope.project_name, episode_id, projects=services.projects
        ):
            raise EpisodeManagementError("tasks_active", "本集仍有在途任务")

        def _delete() -> tuple[str, dict[str, Any]]:
            outcome = delete_episode_entry(
                services.projects,
                scope.project_name,
                episode_id,
                revision=value.revision,
            )
            impact = outcome.impact.to_dict()
            if isinstance(outcome, EpisodeDeletionResult):
                return "deleted", impact
            text = render_episode_deletion_text(impact, services.projects.load_project(scope.project_name), _zh)
            return "confirmation_required", {**impact, "text": text}

        status, impact = await run_sync_transaction(_delete)
        if status == "deleted":
            return ToolOutcome(
                value=ManageEpisodeResult(
                    message=f"✅ 已删除集（id={value.episode_id}）并移入项目回收站",
                    action="delete",
                    episode_id=value.episode_id,
                    status="deleted",
                    impact=impact,
                )
            )
        return ToolOutcome(
            value=ManageEpisodeResult(
                message=(
                    f"删除集（id={value.episode_id}）预览，尚未执行。\n"
                    f"{impact.get('text', '')}\n"
                    f"执行删除时带 revision={impact.get('revision')} 重新调用。"
                ),
                action="delete",
                episode_id=value.episode_id,
                status="confirmation_required",
                impact=impact,
            )
        )
    except EpisodeManagementError as exc:
        if exc.code == "tasks_active":
            return ToolOutcome(
                problem=ToolProblem(
                    "episode_tasks_active",
                    _zh("episode_manage_tasks_active"),
                    action="wait_or_cancel_tasks",
                    params={"episode_id": value.episode_id},
                )
            )
        return ToolOutcome(problem=ToolProblem(exc.code, _zh(f"episode_manage_{exc.code}")))
    except FileNotFoundError:
        return ToolOutcome(problem=ToolProblem("file_not_found", "项目或分集文件缺失", action="get_project_context"))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("delete_episode", exc))


def _patch_episode_meta_sync(
    request: ToolRequest[PatchEpisodeMetaRequest],
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[PatchEpisodeMetaResult]:
    value = request.value
    try:
        with services.projects.locked_script(scope.project_name, value.script) as script:
            script[value.field] = value.value
    except FileNotFoundError, NotADirectoryError:
        return ToolOutcome(
            problem=ToolProblem(
                "file_not_found",
                _zh("script_not_found", name=value.script),
                action="get_project_context",
                params={"path": value.script},
            )
        )
    except UnsupportedProjectSchemaError as exc:
        return ToolOutcome(
            problem=ToolProblem(
                MIGRATION_FAILURE_CODE,
                _zh(MIGRATION_FAILURE_CODE, name=exc.project_name or scope.project_name, reason=exc.violation),
            )
        )
    except ApiError as exc:
        return ToolOutcome(problem=ToolProblem(exc.key, _zh(exc.key, **exc.params), params=exc.params or None))
    except json.JSONDecodeError as exc:
        return ToolOutcome(problem=unexpected_problem("patch_episode_meta", exc))
    except ValueError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_input", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("patch_episode_meta", exc))
    return ToolOutcome(
        value=PatchEpisodeMetaResult(
            message=f"✅ 已更新分集{value.field}为「{value.value}」",
            script=value.script,
            field=value.field,
            value=value.value,
        )
    )


async def patch_episode_meta(
    request: ToolRequest[PatchEpisodeMetaRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[PatchEpisodeMetaResult]:
    return await run_sync_transaction(_patch_episode_meta_sync, request, scope, services)


__all__ = [
    "EPISODE_META_FIELDS",
    "DeleteEpisodeRequest",
    "EpisodeManageAction",
    "ManageEpisodeRequest",
    "ManageEpisodeResult",
    "PatchEpisodeMetaRequest",
    "PatchEpisodeMetaResult",
    "delete_episode",
    "manage_episode",
    "patch_episode_meta",
]
