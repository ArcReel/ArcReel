"""内嵌和外部 MCP 沿用 HTTP 的脚本操作与写锁。"""

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from lib.infra.async_thread import run_sync_transaction
from lib.script.script_batch_edit import (
    ScriptBatchEditCommand,
    ScriptBatchEditor,
    ScriptBatchEditResult,
    ScriptBatchOperation,
)
from lib.script.script_models import get_generated_assets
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


class ShotPreview(BaseModel):
    shot_id: str
    before: str
    after: str
    thumbnail: str | None


def _shot_preview(result: ScriptBatchEditResult) -> ShotPreview | None:
    """One bounded excerpt from the committed pair, even if a later edit has already landed."""
    change = result.preview_change
    if change is None:
        return None

    def excerpt(row: dict[str, Any]) -> str:
        parts = []
        for key in change.fields:
            if key in row:
                value = row[key]
                parts.append(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        text = " · ".join(parts)
        return text if len(text) <= 240 else text[:239] + "…"

    media = get_generated_assets(change.after) or get_generated_assets(change.before)
    thumbnail = media.get("storyboard_image") or media.get("video_thumbnail")
    return ShotPreview(
        shot_id=change.shot_id,
        before=excerpt(change.before),
        after=excerpt(change.after),
        thumbnail=thumbnail if isinstance(thumbnail, str) else None,
    )


class ScriptPatchResult(ScriptBatchEditResult):
    """仅工具回执对外列出须重新生成的镜头。"""

    regeneration_required_ids: tuple[str, ...] = ()
    preview: ShotPreview | None = None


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
    return ToolOutcome(value=ScriptPatchResult(**dict(result), preview=_shot_preview(result)))
