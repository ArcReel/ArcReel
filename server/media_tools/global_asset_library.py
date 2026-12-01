"""本地全局资产库复用工具（严格限定为本地跨项目复用，绝不触碰供应商素材库上传，ADR 0114）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from pydantic.json_schema import SkipJsonSchema

from lib.generation.asset_admission import AssetResourceBusy
from lib.i18n import _ as i18n_message
from lib.project.asset_types import ProjectAssetNameConflictError
from server.media_tools.context import tool_error, tool_problem
from server.services.project.global_asset_library import (
    GlobalAssetConflictError,
    GlobalAssetInvalidError,
    GlobalAssetNotFoundError,
    apply_global_assets_to_project_service,
    list_global_assets_service,
    save_project_asset_to_global_library_service,
)
from server.tool_runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolRequest

GlobalAssetType = Literal["character", "scene", "prop", "product"]
ConflictPolicy = Literal["skip", "overwrite", "rename"]


class ListGlobalAssetsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    asset_type: GlobalAssetType | SkipJsonSchema[None] = Field(
        default=None,
        description="按资产类型筛选：character / scene / prop / product；省略时返回全部类型",
    )
    query: str | SkipJsonSchema[None] = Field(
        default=None,
        description="可选搜索关键词（匹配名称或描述）",
    )
    limit: StrictInt = Field(default=50, ge=1, le=200, description="单页最大条数（1-200，默认 50）")
    offset: StrictInt = Field(default=0, ge=0, description="分页偏移量（默认 0）")


class ApplyGlobalAssetsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    asset_ids: list[str] = Field(
        min_length=1,
        max_length=50,
        description="要应用到当前项目的本地全局资产 ID 列表（可先由 list_global_assets 查询）",
    )
    conflict_policy: ConflictPolicy = Field(
        default="skip",
        description="与项目内已有同名资产冲突时的策略：skip（跳过，默认）/ overwrite（覆盖同类型）/ rename（自动追加编号）",
    )


class SaveAssetToGlobalLibraryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    asset_type: GlobalAssetType = Field(description="资产类型：character / scene / prop / product")
    name: str = Field(min_length=1, description="当前项目内的资产名")
    override_name: str | SkipJsonSchema[None] = Field(
        default=None,
        description="可选：保存到本地全局资产库时使用的新名称（省略时沿用项目内资产名）",
    )
    overwrite: bool = Field(
        default=False,
        description="全局库已存在同名同类型条目时是否覆盖（默认 false，遇冲突返回 asset_already_exists 与已有条目信息）",
    )
    overwrite_asset_id: str | SkipJsonSchema[None] = Field(
        default=None,
        description="可选：配合 overwrite=true 锁定要覆盖的既有全局资产 ID，防止并发覆盖错误目标",
    )


async def list_global_assets(
    request: ToolRequest[ListGlobalAssetsRequest],
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    value = request.value
    try:
        result = await list_global_assets_service(
            services.sessions,
            asset_type=value.asset_type,
            query=value.query,
            limit=value.limit,
            offset=value.offset,
        )
    except GlobalAssetInvalidError as exc:
        return tool_problem(str(exc), code=exc.code)
    except Exception as exc:
        return tool_error("list_global_assets", exc)
    return ToolOutcome(value=result)


async def apply_global_assets(
    request: ToolRequest[ApplyGlobalAssetsRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    value = request.value
    try:
        result = await apply_global_assets_to_project_service(
            services.projects,
            services.sessions,
            target_project=scope.project_name,
            asset_ids=value.asset_ids,
            conflict_policy=value.conflict_policy,
            change_source="worker",
        )
    except GlobalAssetInvalidError as exc:
        return tool_problem(str(exc), code=exc.code)
    except GlobalAssetNotFoundError as exc:
        return tool_problem(str(exc), code=exc.code)
    except ProjectAssetNameConflictError as exc:
        return tool_problem(str(exc), code="asset_name_conflict")
    except Exception as exc:
        return tool_error("apply_global_assets", exc)
    return ToolOutcome(value=result)


async def save_asset_to_global_library(
    request: ToolRequest[SaveAssetToGlobalLibraryRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    value = request.value
    try:
        result = await save_project_asset_to_global_library_service(
            services.projects,
            services.sessions,
            project_name=scope.project_name,
            resource_type=value.asset_type,
            resource_id=value.name,
            override_name=value.override_name,
            overwrite=value.overwrite,
            overwrite_asset_id=value.overwrite_asset_id,
        )
    except GlobalAssetInvalidError as exc:
        return tool_problem(str(exc), code=exc.code)
    except GlobalAssetNotFoundError as exc:
        return tool_problem(
            str(exc),
            code=exc.code,
            action="get_project_content" if exc.code == "asset_not_found" else None,
        )
    except GlobalAssetConflictError as exc:
        return tool_problem(
            str(exc),
            code=exc.code,
            action="list_global_assets",
            params={"existing": exc.existing} if exc.existing is not None else None,
        )
    except AssetResourceBusy as exc:
        return tool_problem(i18n_message(exc.key), code=exc.key)
    except Exception as exc:
        return tool_error("save_asset_to_global_library", exc)
    return ToolOutcome(value=result)


def apply_global_assets_summary(value: dict[str, Any]) -> str:
    succeeded = value.get("succeeded") or []
    skipped = value.get("skipped") or []
    failed = value.get("failed") or []
    return f"本地全局资产应用完成：成功 {len(succeeded)}，跳过 {len(skipped)}，失败 {len(failed)}"


def save_asset_to_global_library_summary(value: dict[str, Any]) -> str:
    asset = value.get("asset") or {}
    return f"✅ 已将 {asset.get('type', '')}/{asset.get('name', '')} 保存到本地全局资产库（id={asset.get('id', '')}）"


__all__ = [
    "ApplyGlobalAssetsRequest",
    "ConflictPolicy",
    "GlobalAssetType",
    "ListGlobalAssetsRequest",
    "SaveAssetToGlobalLibraryRequest",
    "apply_global_assets",
    "apply_global_assets_summary",
    "list_global_assets",
    "save_asset_to_global_library",
    "save_asset_to_global_library_summary",
]
