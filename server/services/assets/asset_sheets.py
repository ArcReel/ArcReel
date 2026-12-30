"""Host-neutral tools for asset sheet status inspection and image generation.

``get_asset_sheet_status`` covers the entire project by default and supports
``episode_id`` / ``type`` / ``only_pending`` / ``include_derivative_references`` filters.
``submit_generation`` addresses one asset by its qualified ``<type>/<name>`` unit ID
(a derivative is ``<type>/<owner>/<derivative>``).
"""

import asyncio
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from lib.artifacts.artifact_activation import active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import MANIFEST_FILENAME
from lib.artifacts.formal_write import formal_write_transaction
from lib.artifacts.version_manager import VersionManager
from lib.infra.async_thread import run_sync_transaction
from lib.project.asset_types import ASSET_SPECS, asset_name_comparison_key
from lib.project.project_change_hints import build_change_label, emit_project_change_batch
from lib.project.project_manager import ProjectManager
from lib.project.sample import is_sample_metadata
from lib.telemetry.client import ProjectSource
from server.services.admission.asset_sheet_batch import (
    AssetBatchEpisodeNotFound,
    active_asset_unit_ids,
    collect_asset_sheet_statuses,
    project_asset_sheet_units,
)
from server.services.currency.asset_sheet_keep import keep_selected_image
from server.services.runtime import (
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    migration_gate,
    tool_error,
    tool_problem,
)

ALL_TYPES: tuple[str, ...] = tuple(ASSET_SPECS.keys())

AssetType = Literal["character", "scene", "prop", "product"]
if get_args(AssetType) != ALL_TYPES:
    raise RuntimeError("AssetType 须与 ASSET_SPECS 的资产类型逐项一致")


class AssetSheetStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: AssetType | SkipJsonSchema[None] = Field(
        default=None,
        description="按资产类型过滤（character / scene / prop / product）；省略时覆盖全部类型",
    )
    episode_id: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description="可选集 ID；省略时查询全项目资产，给出时仅覆盖该集引用资产",
    )
    asset_name: str | None = Field(
        default=None, min_length=1, description="只查指定本体及其衍生，不能与 character_name 同时使用。"
    )
    character_name: str | None = Field(default=None, min_length=1, description="只查指定角色本体及其造型。")
    derivatives_only: bool = Field(
        default=False, description="只列角色造型和场景视角的描述、图片路径和状态，可搭配 asset_name。"
    )
    only_pending: bool = Field(
        default=False,
        description="为 true 时仅返回尚未就绪（missing / blocked 或生成中）的资产条目",
    )
    include_derivative_references: bool = Field(
        default=False,
        description="为 true 时为衍生行附加 referenced（是否被全项目剧本引用）",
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
        if value.character_name is not None and value.asset_name is not None:
            return tool_problem("asset_name 和 character_name 不能同时使用")
        if value.character_name and value.type not in (None, "character"):
            return tool_problem("character_name 仅适用于角色")
        asset_type = "character" if value.character_name else value.type
        if value.derivatives_only and asset_type and not ASSET_SPECS[asset_type].supports_derivatives:
            return tool_problem("derivatives_only 仅适用于角色和场景")
        scoped_units, scoped_rows = await asyncio.to_thread(
            collect_asset_sheet_statuses,
            services.projects,
            scope.project_name,
            asset_type=asset_type,
            episode_id=value.episode_id,
            include_derivative_references=value.include_derivative_references,
        )
        if owner_name := value.asset_name or value.character_name:
            owner = asset_name_comparison_key(owner_name)
            scoped_rows = [row for row in scoped_rows if asset_name_comparison_key(row["name"]) == owner]
            if not scoped_rows and value.episode_id is None:
                return tool_problem("找不到该资产", code="asset_not_found", action="get_project_context")
        if value.derivatives_only:
            scoped_rows = [row for row in scoped_rows if row["derivative"]]
        units = {unit.unit_id: unit for unit in scoped_units}
        generating = await active_asset_unit_ids(
            services.queue,
            project_name=scope.project_name,
            units=[units[row["unit_id"]] for row in scoped_rows],
            user_id=caller.user_id,
        )
        for row in scoped_rows:
            if row["derivative"]:
                unit = units[row["unit_id"]]
                row["description"] = unit.description or ""
                row[ASSET_SPECS[unit.asset_type].sheet_field] = unit.candidate.artifact_path or ""
            row["generating"] = row["unit_id"] in generating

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
                asset_type=asset_type,
                only_pending=value.only_pending,
                summary=summary,
                assets=returned_rows,
            )
        )
    except AssetBatchEpisodeNotFound as exc:
        return tool_problem(
            f"{exc}；请先用 get_project_context 核对 episodes[].episode 集 ID",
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


def keep_edited_sheets(
    projects: ProjectManager, project_name: str, asset_type: str, names: set[str], *, source: ProjectSource = "webui"
) -> None:
    project = projects.load_project(project_name)
    directory = projects.get_project_path(project_name)
    resolver = active_artifact_currency_resolver(directory, project)
    targets = {asset_name_comparison_key(name) for name in names}
    with formal_write_transaction(directory / MANIFEST_FILENAME, VersionManager(directory).versions_file):
        for unit in project_asset_sheet_units(project, asset_type):
            if asset_name_comparison_key(unit.name) not in targets or not unit.candidate.artifact_path:
                continue
            key = unit.candidate.artifact_key
            assert key is not None
            keep_selected_image(
                directory,
                resolver,
                key,
                unit.resource_type,
                unit.name,
                unit.candidate.artifact_path,
                source=source,
                is_sample=is_sample_metadata(project),
            )


class KeepAssetSheetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unit_id: str = Field(min_length=1)
    keep_token: str = Field(min_length=1, description="get_asset_sheet_status 返回的这张设定图的 keep_token")


def keep_asset_sheet(
    projects: ProjectManager, project_name: str, request: KeepAssetSheetRequest, *, source: ProjectSource = "webui"
) -> bool:
    """与换版和改描述共持项目写锁，清单再按原登记做比较交换。"""
    directory = projects.get_project_path(project_name)
    with projects.locked_project_snapshot(project_name) as project:
        unit = next((u for u in project_asset_sheet_units(project) if u.unit_id == request.unit_id), None)
        if unit is None or not unit.candidate.artifact_path:
            return False
        resolver = active_artifact_currency_resolver(directory, project)
        key = unit.candidate.artifact_key
        assert key is not None
        if not keep_selected_image(
            directory,
            resolver,
            key,
            unit.resource_type,
            unit.name,
            unit.candidate.artifact_path,
            source=source,
            is_sample=is_sample_metadata(project),
            keep_token=request.keep_token,
        ):
            return False
    label = f"asset_image_{unit.task_type}"
    emit_project_change_batch(
        project_name,
        [
            {
                "entity_type": unit.asset_type,
                "entity_id": unit.name,
                "action": "updated",
                "fields": ["basis_digest"],
                "important": False,
                **build_change_label(label, id=unit.name),
            }
        ],
    )
    return True


async def keep_sheet(
    request: ToolRequest[KeepAssetSheetRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[dict[str, str]]:
    if not await run_sync_transaction(
        keep_asset_sheet, services.projects, scope.project_name, request.value, source=caller.source
    ):
        return tool_problem(
            "设定图或描述已变，请重新读取 get_asset_sheet_status 后核对。",
            code="asset_sheet_changed",
            action="get_asset_sheet_status",
        )
    return ToolOutcome(value={"unit_id": request.value.unit_id})


__all__ = [
    "ALL_TYPES",
    "AssetSheetStatusRequest",
    "AssetSheetStatusResult",
    "AssetSheetStatusSummary",
    "AssetType",
    "asset_sheet_status_summary",
    "get_asset_sheet_status",
]
