"""内嵌和外部 MCP 沿用 HTTP 的脚本操作与写锁。"""

import json
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus
from lib.infra.async_thread import run_sync_transaction
from lib.project.sample import is_onboarding_sample_project
from lib.script.patch_operations import (
    AdShotInput,
    AuthoringShot,
    DramaSceneInput,
    HistoryOperation,
    NarrationSegmentInput,
    PatchAppendOperation,
    PatchInsertOperation,
    PatchMoveOperation,
    PatchRemoveOperation,
    PatchReplaceOperation,
    PatchSplitOperation,
    PatchUpdateOperation,
    ReferenceVideoUnitInput,
    ShotFields,
)
from lib.script.script_batch_edit import (
    ScriptBatchEditCommand,
    ScriptBatchEditor,
    ScriptBatchEditResult,
)
from lib.script.script_models import get_generated_assets
from lib.script.script_skeleton import resolve_kind_items
from lib.telemetry.client import telemetry
from server.services.currency.asset_sheet_keep import keep_selected_image
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolProblem, ToolRequest

REVISION_HINT = "base_revision 请传入 get_episode_script 返回的整数 revision，不能传文件哈希。"

SHOT_INPUT_BY_KIND: dict[str, type[AuthoringShot]] = {
    "segments": NarrationSegmentInput,
    "scenes": DramaSceneInput,
    "shots": AdShotInput,
    "video_units": ReferenceVideoUnitInput,
}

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
    keep_existing_images: bool = Field(
        default=False, strict=True, description="沿用本次修改的镜头已有的分镜图，不影响视频。"
    )
    operations: list[AuthoringOperation] = Field(
        min_length=1,
        description='按顺序原子执行。先登记资产和造型。追加如 {"op":"append","items":[{...}]}，时长字段为 duration_seconds。',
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
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[ScriptPatchResult]:
    command = request.value.command()
    kept: set[str] = set()

    def keep(original: dict[str, Any], candidate: dict[str, Any], affected: frozenset[str]) -> None:
        items, field, kind = resolve_kind_items(candidate)
        before = {row[field]: row for row in original.get(kind, [])}
        directory = services.projects.get_project_path(scope.project_name)
        resolver = ArtifactCurrencyResolver(directory)
        is_sample = telemetry.enabled and is_onboarding_sample_project(services.projects, scope.project_name)
        for item in items:
            uid = item[field]
            previous = before.get(uid)
            if uid not in affected or not previous or previous == item:
                continue
            assets = get_generated_assets(item)
            path = assets.get("storyboard_image")
            if not path or path != get_generated_assets(previous).get("storyboard_image"):
                continue
            key = ArtifactKey.episode_storyboard(candidate["episode"], uid)
            accepted = keep_selected_image(
                directory, resolver, key, "storyboards", uid, path, source=caller.source, is_sample=is_sample
            )
            if not accepted or item.get("video_prompt") != previous.get("video_prompt"):
                continue
            if video := assets.get("video_clip"):
                video_key = ArtifactKey.episode_video(candidate["episode"], uid)
                if (
                    ArtifactCurrencyResolver(directory).compare(video_key, artifact_path=video).status
                    is ArtifactStatus.STALE
                ):
                    continue
            kept.add(uid)

    try:
        result = await run_sync_transaction(
            ScriptBatchEditor(services.projects).execute,
            scope.project_name,
            command,
            on_commit=keep if request.value.keep_existing_images else None,
            source=caller.source,
        )
    except FileNotFoundError:
        return ToolOutcome(problem=ToolProblem("script_not_found", f"剧本不存在: {request.value.script}"))
    if result.problems and result.problems[0].code == "revision_conflict":
        problem = result.problems[0].model_copy(update={"action": REVISION_HINT + "请重新读取并核对修改。"})
        result = result.model_copy(update={"problems": (problem,)})
    if kept:
        result = result.model_copy(
            update={
                "regeneration_required_ids": tuple(uid for uid in result.regeneration_required_ids if uid not in kept)
            }
        )
    return ToolOutcome(value=ScriptPatchResult(**dict(result), preview=_shot_preview(result)))
