"""Host-neutral tools for asset sheet status inspection and image generation.

``get_asset_sheet_status`` replaces both the bare HTTP bypass
``GET /projects/{project_name}/asset-sheets/status`` and the legacy string-only
``list_pending_assets`` tool: by default it covers the entire project (distinct from
``get_workflow_plan``'s target-episode-referenced subset), while supporting optional
``episode_id`` / ``type`` / ``only_pending`` / ``include_derivative_references`` filters.
``generate_assets`` addresses one asset by its qualified ``<type>/<name>`` unit ID
(a derivative is ``character/<owner>/<derivative>``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.artifacts.artifact_activation import active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactManifestError
from lib.generation.generation_result import (
    GenerationResultBuilder,
    normalize_requested_ids,
    record_batch_outcomes,
)
from lib.project.asset_types import ASSET_SPECS, asset_name_comparison_key
from lib.references.reference_catalog import derivative_reference
from lib.script.script_references import payload_reference_names
from server.episode_params import PositiveEpisode
from server.media_tools.context import (
    GenerationToolValue,
    RequestedIds,
    generation_batch_submission_outcome,
    generation_result_outcome,
    tool_error,
    tool_problem,
)
from server.services.admission.asset_sheet_batch import (
    ASSET_BATCH_OPERATION,
    AssetBatchEpisodeNotFound,
    AssetSheetScope,
    asset_sheet_statuses,
    load_asset_sheet_batch_plan,
)
from server.tool_runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    migration_gate,
    submit_media_generation,
)

logger = logging.getLogger(__name__)

ALL_TYPES: tuple[str, ...] = tuple(ASSET_SPECS.keys())

AssetType = Literal["character", "scene", "prop", "product"]
if get_args(AssetType) != ALL_TYPES:
    raise RuntimeError("AssetType 须与 ASSET_SPECS 的资产类型逐项一致")

_EPISODE_ID_DESCRIPTION = "集 ID；仅覆盖该集正式脚本引用的资产（含衍生及其本体）"


class AssetSheetStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: AssetType | SkipJsonSchema[None] = Field(
        default=None,
        description="按资产类型过滤（character / scene / prop / product）；省略时覆盖全部类型",
    )
    episode_id: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description="可选集 ID；省略时查询全项目资产（与 get_workflow_plan 仅报目标集引用资产区分），给出时仅覆盖该集引用资产",
    )
    only_pending: bool = Field(
        default=False,
        description="为 true 时仅返回尚未就绪（missing / blocked 或生成中）的资产条目",
    )
    include_derivative_references: bool = Field(
        default=False,
        description="为 true 时为角色衍生行附加 referenced（是否被全项目剧本引用）",
    )


class AssetSheetStatusSummary(BaseModel):
    total: int
    current: int
    stale: int
    missing: int
    blocked: int
    generating: int
    description_missing: int


class AssetSheetStatusResult(BaseModel):
    scope: Literal["project", "episode"]
    episode_id: int | None = None
    asset_type: AssetType | None = None
    only_pending: bool = False
    summary: AssetSheetStatusSummary
    assets: list[dict[str, Any]]


def _collect_derivative_references(
    services: Services, project_name: str, project: dict[str, Any]
) -> tuple[set[str], bool]:
    names: set[str] = set()
    complete = True
    for entry in project.get("episodes", []):
        if filename := entry.get("script_file"):
            try:
                names.update(payload_reference_names(services.projects.load_script_readonly(project_name, filename)))
            except (OSError, ValueError):
                complete = False
    return names, complete


async def get_asset_sheet_status(
    request: ToolRequest[AssetSheetStatusRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[AssetSheetStatusResult]:
    """查询全项目（或指定集）资产图状态，替代裸 HTTP /asset-sheets/status 与 list_pending_assets。"""
    try:
        problem = await migration_gate(scope, services)
        if problem is not None:
            return ToolOutcome(problem=problem)

        value = request.value
        plan_scope = (
            AssetSheetScope(episode_id=value.episode_id)
            if value.episode_id is not None
            else AssetSheetScope(asset_type=value.type)
        )
        project, plan = await load_asset_sheet_batch_plan(
            services.projects,
            services.queue,
            project_name=scope.project_name,
            scope=plan_scope,
            user_id=caller.user_id,
        )

        def _build_rows() -> list[dict[str, Any]]:
            project_path = services.projects.get_project_path(scope.project_name)
            try:
                resolver = active_artifact_currency_resolver(project_path, project)
            except ArtifactManifestError:
                logger.exception("asset sheet status: artifact manifest unreadable for project %s", scope.project_name)
                resolver = None
            rows = asset_sheet_statuses(project, resolver)
            if value.episode_id is not None:
                allowed_ids = set(plan.units)
                rows = [row for row in rows if row["unit_id"] in allowed_ids]
            if value.type is not None:
                rows = [row for row in rows if row["asset_type"] == value.type]

            ref_names: set[str] = set()
            ref_complete = True
            if value.include_derivative_references:
                ref_names, ref_complete = _collect_derivative_references(services, scope.project_name, project)

            for row in rows:
                row["generating"] = row["unit_id"] in plan.generating
                if value.include_derivative_references and (derivative := row["derivative"]):
                    ref = derivative_reference(
                        asset_name_comparison_key(row["name"]), asset_name_comparison_key(derivative)
                    )
                    row["referenced"] = True if ref in ref_names else False if ref_complete else None
            return rows

        scoped_rows = await asyncio.to_thread(_build_rows)
        summary = AssetSheetStatusSummary(
            total=len(scoped_rows),
            current=sum(1 for r in scoped_rows if r["status"] == "current"),
            stale=sum(1 for r in scoped_rows if r["status"] == "stale"),
            missing=sum(1 for r in scoped_rows if r["status"] == "missing"),
            blocked=sum(1 for r in scoped_rows if r["status"] == "blocked"),
            generating=sum(1 for r in scoped_rows if r["generating"]),
            description_missing=sum(1 for r in scoped_rows if r["description_missing"]),
        )
        returned_rows = (
            [r for r in scoped_rows if r["status"] in {"missing", "blocked"} or r["generating"]]
            if value.only_pending
            else scoped_rows
        )
        return ToolOutcome(
            value=AssetSheetStatusResult(
                scope="episode" if value.episode_id is not None else "project",
                episode_id=value.episode_id,
                asset_type=value.type,
                only_pending=value.only_pending,
                summary=summary,
                assets=returned_rows,
            )
        )
    except AssetBatchEpisodeNotFound as exc:
        return tool_problem(
            f"{exc}；请先用 get_project_content 核对 episodes[].episode 集 ID",
            code="episode_not_found",
            action="check_episode_id",
            params={"episode_id": exc.episode_id},
        )
    except Exception as exc:
        return tool_error("get_asset_sheet_status", exc)


def asset_sheet_status_summary(result: AssetSheetStatusResult) -> str:
    s = result.summary
    scope_label = f"第 episode_id={result.episode_id} 集引用" if result.scope == "episode" else "全项目"
    type_label = f"（{ASSET_SPECS[result.asset_type].label_zh}）" if result.asset_type else ""
    pending_note = f"；仅展示待处理 {len(result.assets)} 项" if result.only_pending else ""
    return (
        f"{scope_label}资产图状态{type_label}：共 {s.total} 项"
        f"（就绪 {s.current}、过期 {s.stale}、缺图 {s.missing}、受阻 {s.blocked}、生成中 {s.generating}、"
        f"缺描述 {s.description_missing}）{pending_note}"
    )


class GenerateAssetsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: AssetType | SkipJsonSchema[None] = Field(default=None, description="资产类型；省略则覆盖全部类型")
    names: RequestedIds | SkipJsonSchema[None] = Field(
        default=None,
        description="要生成的资产名列表（衍生写作 本体/衍生）；须配合 type，与 all / episode_id 互斥；省略则只补缺图",
    )
    all: bool = Field(
        default=False,
        description="扫描所选类型的全部缺图资产；与 names 互斥",
    )
    episode_id: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description=f"{_EPISODE_ID_DESCRIPTION}；不能与 type / names 同时使用",
    )

    @model_validator(mode="after")
    def _names_need_one_type(self) -> Self:
        if self.names is not None and self.type is None:
            raise ValueError("names 必须配合 type 使用")
        if self.names is not None and self.all:
            raise ValueError("all 与 names 互斥，不能同时使用")
        if self.episode_id is not None and (self.type is not None or self.names is not None):
            raise ValueError("episode_id 不能与 type / names 同时使用")
        return self


async def generate_assets(
    request: ToolRequest[GenerateAssetsRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[GenerationToolValue]:
    try:
        value = request.value
        names = normalize_requested_ids(value.names, field="names")
        project, plan = await load_asset_sheet_batch_plan(
            services.projects,
            services.queue,
            project_name=scope.project_name,
            scope=AssetSheetScope(
                asset_type=value.type,
                episode_id=value.episode_id,
                names=tuple(names) if names is not None else None,
            ),
            user_id=caller.user_id,
        )
        submitted = await submit_media_generation(
            scope=scope,
            caller=caller,
            services=services,
            operation=ASSET_BATCH_OPERATION,
            preflight=plan.preflight,
            pending_ids=plan.target_ids,
            specs=plan.task_specs(source=caller.source),
            states=dict(plan.states),
            dependencies=plan.dependencies,
        )
        successes, failures = submitted.successes, submitted.failures
        if successes is None or failures is None:
            return generation_batch_submission_outcome(submitted.batch)

        builder = GenerationResultBuilder.from_preflight(plan.preflight)

        def record_outcomes() -> None:
            resolver = active_artifact_currency_resolver(
                services.projects.get_project_path(scope.project_name), project
            )
            record_batch_outcomes(
                builder,
                successes=successes,
                failures=failures,
                states=plan.states,
                resolver=resolver,
                fallback_path=lambda unit_id: plan.units[unit_id].default_sheet_path,
                dependencies=plan.dependencies,
            )

        await asyncio.to_thread(record_outcomes)
        return generation_result_outcome(builder.build(), batch_id=submitted.batch.batch_id)
    except AssetBatchEpisodeNotFound as exc:
        return tool_problem(str(exc), code="episode_not_found", params={"episode_id": exc.episode_id})
    except Exception as exc:
        return tool_error(ASSET_BATCH_OPERATION, exc)


__all__ = [
    "ALL_TYPES",
    "AssetSheetStatusRequest",
    "AssetSheetStatusResult",
    "AssetSheetStatusSummary",
    "AssetType",
    "GenerateAssetsRequest",
    "asset_sheet_status_summary",
    "generate_assets",
    "get_asset_sheet_status",
]
