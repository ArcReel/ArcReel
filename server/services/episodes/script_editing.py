"""内嵌和外部 MCP 沿用 HTTP 的脚本操作与写锁。"""

import json
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from lib.infra.async_thread import run_sync_transaction
from lib.script.patch_operations import (
    AuthoringShot,
    HistoryOperation,
    PatchAppendOperation,
    PatchInsertOperation,
    PatchMoveOperation,
    PatchRemoveOperation,
    PatchReplaceOperation,
    PatchSplitOperation,
    PatchUpdateOperation,
    ShotFields,
)
from lib.script.script_batch_edit import (
    ScriptBatchEditCommand,
    ScriptBatchEditor,
    ScriptBatchEditResult,
)
from lib.script.script_models import get_generated_assets
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolProblem, ToolRequest

REVISION_HINT = "base_revision 请传入 get_episode_script 返回的整数 revision，不能传文件哈希。"

AuthoringOperation = Annotated[
    PatchUpdateOperation[ShotFields]
    | PatchInsertOperation[AuthoringShot]
    | PatchSplitOperation[AuthoringShot]
    | PatchAppendOperation
    | PatchReplaceOperation
    | PatchRemoveOperation
    | PatchMoveOperation
    | HistoryOperation,
    Field(discriminator="op"),
]


class PatchEpisodeScriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    script: str = Field(min_length=1, description="单集正式脚本的文件名，如 episode_1.json")
    base_revision: int = Field(
        default=0, ge=0, strict=True, description=REVISION_HINT + "仅无正式稿的首次 append 可以省略或传 0。"
    )
    generation_id: str | None = Field(
        default=None, pattern=r"\S", description="同一集一次写稿的各批共用一个唯一标识，undo_generation 可整组撤销。"
    )
    operations: list[AuthoringOperation] = Field(
        min_length=1, description="按顺序原子执行。新增镜头须符合项目模式，先登记资产和造型。"
    )

    @field_validator("base_revision", mode="before")
    @classmethod
    def validate_revision(cls, value: object) -> int:
        if type(value) is not int or value < 0:
            raise ValueError(REVISION_HINT)
        return value

    @field_validator("script")
    @classmethod
    def _validate_script(cls, value: str) -> str:
        if "/" in value or "\\" in value or not value.endswith(".json"):
            raise ValueError("script 必须是 JSON 文件名")
        return value

    @model_validator(mode="after")
    def command_is_valid(self):
        if self.base_revision == 0 and self.operations[0].op != "append":
            raise ValueError(REVISION_HINT)
        if any(isinstance(op, HistoryOperation) for op in self.operations) and self.generation_id is not None:
            raise ValueError("撤销或恢复时不要传 generation_id")
        if len(self.operations) > 1 and any(
            isinstance(op, (HistoryOperation, PatchReplaceOperation)) for op in self.operations
        ):
            raise ValueError("历史操作与整集覆盖须单独提交")
        return self

    def command(self) -> ScriptBatchEditCommand:
        return ScriptBatchEditCommand.model_validate(
            {
                "script": self.script,
                "expected_revision": self.base_revision,
                "operations": [op.model_dump(exclude_unset=True) for op in self.operations],
            }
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
        result = await run_sync_transaction(
            ScriptBatchEditor(services.projects).execute,
            scope.project_name,
            command,
            generation_id=request.value.generation_id,
        )
    except FileNotFoundError:
        return ToolOutcome(problem=ToolProblem("script_not_found", f"剧本不存在: {request.value.script}"))
    if result.problems and result.problems[0].code == "revision_conflict":
        problem = result.problems[0].model_copy(update={"action": REVISION_HINT + "请重新读取并核对修改。"})
        result = result.model_copy(update={"problems": (problem,)})
    return ToolOutcome(value=ScriptPatchResult(**dict(result), preview=_shot_preview(result)))
