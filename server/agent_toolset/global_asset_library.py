"""本地全局资产库复用工具的声明与薄 MCP 适配层（严格限定本地跨项目复用，绝不触发供应商素材库上传）。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from pydantic.json_schema import SkipJsonSchema

from lib.generation.asset_admission import AssetResourceBusy
from lib.i18n import _ as i18n_message
from lib.project.asset_types import ProjectAssetNameConflictError
from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk, UnscopedToolDeclaration
from server.services.assets.global_library import (
    GlobalAssetConflictError,
    GlobalAssetInvalidError,
    GlobalAssetNotFoundError,
    apply_global_assets_to_project_service,
    list_global_assets_service,
    save_project_asset_to_global_library_service,
)
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    tool_error,
    tool_problem,
    unexpected_problem,
)

GlobalAssetType = Literal["character", "scene", "prop"]
ConflictPolicy = Literal["skip", "overwrite", "rename"]


class ListGlobalAssetsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    asset_type: GlobalAssetType | SkipJsonSchema[None] = Field(
        default=None,
        description="按资产类型筛选：character / scene / prop；省略时返回全部类型",
    )
    query: str | SkipJsonSchema[None] = Field(
        default=None,
        description="可选搜索关键词（按资产名称匹配）",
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

    asset_type: GlobalAssetType = Field(description="资产类型：character / scene / prop")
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
        return ToolOutcome(problem=unexpected_problem("apply_global_assets", exc))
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
            action="get_project_context" if exc.code == "asset_not_found" else None,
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


LIST_GLOBAL_ASSETS = UnscopedToolDeclaration(
    name="list_global_assets",
    risk=ToolRisk.READ_ONLY,
    description=(
        "浏览本地全局资产库（character / scene / prop 及衍生），支持按类型与关键词分页检索。"
        "仅限本地跨项目复用，不涉及供应商素材库。只读。"
    ),
    request_model=ListGlobalAssetsRequest,
    domain_key="global_assets",
    handler=list_global_assets,
    session_policy="allow",
)

APPLY_GLOBAL_ASSETS = ToolDeclaration(
    name="apply_global_assets",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.DESTRUCTIVE if req.conflict_policy == "overwrite" else ToolRisk.EDIT,
    description=(
        "将本地全局资产库中的指定资产（含图片、衍生图与角色参考音频）应用到当前项目，支持 skip / overwrite / rename 冲突策略。"
        "仅限本地跨项目复用，不触发任何供应商素材库上传。"
    ),
    request_model=ApplyGlobalAssetsRequest,
    migration=BLOCKED,
    domain_key="global_asset_apply",
    handler=apply_global_assets,
    summary=apply_global_assets_summary,
)

SAVE_ASSET_TO_GLOBAL_LIBRARY = ToolDeclaration(
    name="save_asset_to_global_library",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.DESTRUCTIVE if req.overwrite else ToolRisk.EDIT,
    description=(
        "将当前项目的指定资产（含当前资产图、衍生与角色参考音频）保存到本地全局资产库供跨项目复用。"
        "严格仅存本地全局库，绝不上传或提交至任何供应商素材库（供应商入库另用 upload_to_provider_asset_library）。"
    ),
    request_model=SaveAssetToGlobalLibraryRequest,
    migration=BLOCKED,
    domain_key="global_asset_save",
    handler=save_asset_to_global_library,
    summary=save_asset_to_global_library_summary,
)

GLOBAL_ASSET_LIBRARY_TOOLS = (
    LIST_GLOBAL_ASSETS,
    APPLY_GLOBAL_ASSETS,
    SAVE_ASSET_TO_GLOBAL_LIBRARY,
)

__all__ = [
    "APPLY_GLOBAL_ASSETS",
    "GLOBAL_ASSET_LIBRARY_TOOLS",
    "LIST_GLOBAL_ASSETS",
    "SAVE_ASSET_TO_GLOBAL_LIBRARY",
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
