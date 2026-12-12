"""内嵌和外部 MCP 沿用 HTTP 的脚本操作与写锁。"""

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from lib.infra.async_thread import run_sync_transaction
from lib.script.script_batch_edit import (
    ScriptBatchEditCommand,
    ScriptBatchEditor,
    ScriptBatchEditResult,
    ScriptBatchOperation,
    UpdateOperation,
)
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolProblem, ToolRequest


class PatchEpisodeScriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    script: str = Field(min_length=1, description="单集正式脚本的文件名，如 episode_1.json")
    base_revision: int = Field(
        ge=1, strict=True, description="get_episode_script 读到的 revision，冲突后重新读取并核对改动"
    )
    operations: list[ScriptBatchOperation] = Field(min_length=1)

    @field_validator("script")
    @classmethod
    def _validate_script(cls, value: str) -> str:
        if "/" in value or "\\" in value or not value.endswith(".json"):
            raise ValueError("script 必须是 JSON 文件名")
        return value

    @model_validator(mode="after")
    def command_is_valid(self):
        self.command()
        return self

    def command(self) -> ScriptBatchEditCommand:
        return ScriptBatchEditCommand(
            script=self.script, expected_revision=self.base_revision, operations=self.operations
        )


class ScriptPatchResult(ScriptBatchEditResult):
    regeneration_required_ids: tuple[str, ...] = ()


async def patch_episode_script(
    request: ToolRequest[PatchEpisodeScriptRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ScriptPatchResult]:
    command = request.value.command()
    try:
        result = await run_sync_transaction(ScriptBatchEditor(services.projects).execute, scope.project_name, command)
    except FileNotFoundError:
        return ToolOutcome(problem=ToolProblem("script_not_found", f"剧本不存在: {request.value.script}"))
    changed = tuple(
        dict.fromkeys(
            op.id
            for op in command.operations
            if isinstance(op, UpdateOperation) and op.fields.keys() & {"image_prompt", "video_prompt"}
        )
    )
    return ToolOutcome(
        value=ScriptPatchResult(**dict(result), regeneration_required_ids=changed if result.success else ())
    )
