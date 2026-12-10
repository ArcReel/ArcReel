"""单集剧本编写、脚本规划生成与剧本审阅确认服务（HTTP 路由与 Agent MCP 共用）。"""

import asyncio
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.episode.episode_ids import episode_resource_id
from lib.project.project_manager import is_reference_video_project
from server.services.episodes.text_task_queue import (
    TEXT_DRAMA_SCRIPT_PLAN,
    TEXT_EPISODE_SCRIPT,
    TEXT_NARRATION_SCRIPT_PLAN,
    TEXT_REFERENCE_SCRIPT_PLAN,
    execute_text_handler,
    not_admitted_problem,
    prompt_overwrite_problem,
    run_text_generation,
    script_overwrite_problem,
    submit_text_task,
)
from server.services.runtime import (
    EPISODE_ID_DESCRIPTION,
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
)
from server.text_generation import (
    MAX_INSTRUCTIONS_LEN,
    SCOPE_REMOVED_MESSAGE,
    OperationNotAdmittedError,
    PromptOverwriteRequiredError,
    ScriptOverwriteRequiredError,
    TextGenerationError,
    TextGenerationRequest,
    TextGenerationResult,
    generate_drama_script_plan,
    generate_narration_script_plan,
    generate_reference_script_plan,
    prompt_authoring_preflight,
    script_plan_preflight,
)
from server.text_generation import (
    confirm_script_review as confirm_script_review_handler,
)
from server.text_generation import (
    generate_episode_script as generate_episode_script_handler,
)

_TextInstructions = Annotated[
    str,
    Field(
        max_length=MAX_INSTRUCTIONS_LEN,
        description=(
            "用户对本次生成的附加指令原文（可选）；原样注入 prompt 末尾的「附加指令」分节，"
            f"遵循强度由正文表达，缺省/空白视同未传，最长 {MAX_INSTRUCTIONS_LEN} 字符"
        ),
    ),
]
_DRY_RUN_DESCRIPTION = "仅返回 prompt，不调用模型"


class GenerateEpisodeScriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_id: PositiveEpisode = Field(description=EPISODE_ID_DESCRIPTION)
    instructions: _TextInstructions | SkipJsonSchema[None] = None
    entry_ids: list[Annotated[str, Field(min_length=1)]] | SkipJsonSchema[None] = Field(
        default=None,
        description="本次编写的范围（分镜 / 单元 id）；省略时为全部待编写条目。点名只划定范围，不授权覆盖已有内容",
    )
    rewrite: bool = Field(
        default=False,
        description="显式重写范围内条目的全部视觉层；省略时补缺，已有的图片 / 视频提示词保留、只补缺失的那一份",
    )
    regenerate: bool = Field(
        default=False,
        description=(
            "仅广告/短片：整份重新生成脚本，替换已有的正式脚本，结果直接成为正式脚本；"
            "不与 entry_ids / rewrite 同用。已有正式脚本时先返回 script_overwrite 丢失清单"
        ),
    )
    overwrite_revision: str | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "用户听完丢失清单并同意覆盖后，才传入的令牌：提示词重写取 prompt_overwrite.revision，"
            "整份重做取 script_overwrite.revision；带 sha256-v1: 前缀与裸 hex 两种写法等价；不覆盖已有内容时不必给"
        ),
    )
    dry_run: bool = Field(default=False, description=_DRY_RUN_DESCRIPTION)

    @model_validator(mode="before")
    @classmethod
    def _reject_retired_scope(cls, data: Any) -> Any:
        if isinstance(data, dict) and "scope" in data:
            raise ValueError(SCOPE_REMOVED_MESSAGE)
        return data

    @model_validator(mode="after")
    def _regenerate_is_whole_script(self) -> Self:
        if self.regenerate and (self.entry_ids or self.rewrite):
            raise ValueError("regenerate 整份重做全部条目，不与 entry_ids / rewrite 同用")
        return self

    def text_request(self) -> TextGenerationRequest:
        return TextGenerationRequest(
            episode=self.episode_id,
            instructions=self.instructions,
            entry_ids=tuple(self.entry_ids or ()),
            rewrite=self.rewrite,
            overwrite_revision=self.overwrite_revision,
            dry_run=self.dry_run,
            regenerate=self.regenerate,
        )


class GenerateScriptPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_id: PositiveEpisode = Field(description=EPISODE_ID_DESCRIPTION)
    source: str | SkipJsonSchema[None] = Field(
        default=None, description="仅接受本集规范集原文路径 source/episode_N.txt，可省略"
    )
    instructions: _TextInstructions | SkipJsonSchema[None] = None
    dry_run: bool = Field(default=False, description=_DRY_RUN_DESCRIPTION)

    def text_request(self) -> TextGenerationRequest:
        return TextGenerationRequest(
            episode=self.episode_id, source=self.source, instructions=self.instructions, dry_run=self.dry_run
        )


async def generate_episode_script(
    request: ToolRequest[GenerateEpisodeScriptRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[Any]:
    text_request = request.value.text_request()
    if text_request.dry_run:
        return await execute_text_handler(
            "generate_episode_script", generate_episode_script_handler, text_request, scope, services
        )
    try:
        await asyncio.to_thread(
            lambda: prompt_authoring_preflight(
                services.projects.get_project_path(scope.project_name),
                text_request.episode,
                entry_ids=text_request.entry_ids,
                rewrite=text_request.rewrite,
                overwrite_revision=text_request.overwrite_revision,
                regenerate=text_request.regenerate,
            )
        )
    except ScriptOverwriteRequiredError as exc:
        return ToolOutcome(problem=script_overwrite_problem(exc))
    except PromptOverwriteRequiredError as exc:
        return ToolOutcome(problem=prompt_overwrite_problem(exc))
    except OperationNotAdmittedError as exc:
        return ToolOutcome(problem=not_admitted_problem(exc))
    except TextGenerationError as exc:
        return ToolOutcome(problem=ToolProblem("generation_refused", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"generate_episode_script 失败: {exc}"))
    return await submit_text_task(
        task_type=TEXT_EPISODE_SCRIPT,
        operation="generate_episode_script",
        unit_id=episode_resource_id(text_request.episode),
        payload=text_request.to_payload(),
        scope=scope,
        caller=_caller,
        services=services,
    )


async def generate_script_plan(
    request: ToolRequest[GenerateScriptPlanRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[Any]:
    text_request = request.value.text_request()
    try:
        project = await asyncio.to_thread(services.projects.load_project, scope.project_name)
        content_mode = project.get("content_mode", "narration")
        if content_mode not in {"narration", "drama", "ad"}:
            raise TextGenerationError(f"不支持的创作类型: {content_mode}")
        await asyncio.to_thread(
            lambda: script_plan_preflight(
                services.projects.get_project_path(scope.project_name),
                project,
                text_request.episode,
                text_request.source,
            )
        )
        if is_reference_video_project(project):
            handler, task_type = generate_reference_script_plan, TEXT_REFERENCE_SCRIPT_PLAN
        elif content_mode == "narration":
            handler, task_type = generate_narration_script_plan, TEXT_NARRATION_SCRIPT_PLAN
        else:
            handler, task_type = generate_drama_script_plan, TEXT_DRAMA_SCRIPT_PLAN
    except OperationNotAdmittedError as exc:
        return ToolOutcome(problem=not_admitted_problem(exc))
    except TextGenerationError as exc:
        return ToolOutcome(problem=ToolProblem("generation_refused", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"generate_script_plan 失败: {exc}"))
    if text_request.dry_run:
        return await execute_text_handler("generate_script_plan", handler, text_request, scope, services)
    return await submit_text_task(
        task_type=task_type,
        operation="generate_script_plan",
        unit_id=episode_resource_id(text_request.episode),
        payload=text_request.to_payload(),
        scope=scope,
        caller=_caller,
        services=services,
    )


class ConfirmScriptReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_id: PositiveEpisode = Field(description=EPISODE_ID_DESCRIPTION)
    overwrite_revision: str | SkipJsonSchema[None] = Field(
        default=None,
        description="用户听完丢失清单并同意覆盖后，才传入的令牌，取自 script_overwrite.revision；带 sha256-v1: 前缀与裸 hex 两种写法等价；尚无正式脚本时不必给",
    )


async def confirm_script_review(
    request: ToolRequest[ConfirmScriptReviewRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[TextGenerationResult]:
    return await run_text_generation(
        "confirm_script_review",
        confirm_script_review_handler(
            request.value.episode_id,
            overwrite_revision=request.value.overwrite_revision,
            project_name=scope.project_name,
            projects=services.projects,
            config_resolver=services.capabilities,
        ),
    )


__all__ = [
    "ConfirmScriptReviewRequest",
    "GenerateEpisodeScriptRequest",
    "GenerateScriptPlanRequest",
    "confirm_script_review",
    "generate_episode_script",
    "generate_script_plan",
]
