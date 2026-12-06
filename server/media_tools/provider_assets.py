"""Host-neutral supplier asset library tools: query links or browse library, upload current image,
select existing library image, and release a link.

Every handler calls the same orchestration the Web routes use (``server.services.project.provider_asset_links`` and
``provider_asset_import``), so link, account and scope rules live only in ``lib.asset_library.links``. Upload and
recheck only record the job and wake the background loop; they return at once and never wait for the supplier.
Results carry state facts only: no control-plane secrets, relay objects or signed download URLs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator
from pydantic.json_schema import SkipJsonSchema
from sqlalchemy.ext.asyncio import AsyncSession

from lib.asset_library.links import IN_FLIGHT_STATES
from lib.i18n import DEFAULT_LOCALE
from lib.i18n import _ as translate
from lib.infra.api_errors import ApiError
from server.media_tools.context import tool_error, tool_problem
from server.services.project import provider_asset_links as link_ops
from server.services.project.provider_asset_import import import_provider_asset
from server.services.tasks.image_edit_tasks import edit_version_resource_type
from server.tool_runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolRequest

LinkableImageType = Literal["character", "scene", "prop", "product", "character_derivative"]

_RESOURCE_ID = "资源 ID：资产为资产名称；character_derivative 为「本体名/衍生名」"
_ACCOUNT_ID = "素材库账号 ID，取自 query_provider_assets(view=links) 返回的 accounts[].id"


class QueryProviderAssetsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    view: Literal["links", "library"] = Field(
        description="查询视图：links 查询某图片当前版本的关联与可用素材库账号；library 分页列出指定账号的供应商素材"
    )
    resource_type: LinkableImageType | SkipJsonSchema[None] = Field(
        default=None, description="图片类型；view=links 时必填"
    )
    resource_id: str | SkipJsonSchema[None] = Field(
        default=None, min_length=1, max_length=512, description=f"{_RESOURCE_ID}；view=links 时必填"
    )
    recheck: StrictBool = Field(
        default=False,
        description="仅 view=links：为 true 时请后台重新查询处理中的入库任务，立即返回",
    )
    account_id: StrictInt | SkipJsonSchema[None] = Field(
        default=None, ge=1, description=f"{_ACCOUNT_ID}；view=library 时必填"
    )
    page: StrictInt = Field(default=1, ge=1, le=200, description="仅 view=library：页码，从 1 起")
    page_size: StrictInt = Field(default=20, ge=1, le=100, description="仅 view=library：每页条数")

    @model_validator(mode="after")
    def _validate_view_fields(self) -> Self:
        if self.view == "links":
            if self.resource_type is None or self.resource_id is None:
                raise ValueError("view='links' 时必须提供 resource_type 与 resource_id")
            if self.account_id is not None:
                raise ValueError("view='links' 时不要传 account_id；查账号素材列表请传 view='library'")
        else:
            if self.account_id is None:
                raise ValueError("view='library' 时必须提供 account_id（可先用 view='links' 查询可用账号）")
            if self.resource_type is not None or self.resource_id is not None or self.recheck:
                raise ValueError("view='library' 时不要传 resource_type / resource_id / recheck")
        return self


class UploadToProviderAssetLibraryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_type: LinkableImageType = Field(description="图片类型")
    resource_id: str = Field(min_length=1, max_length=512, description=_RESOURCE_ID)
    account_id: StrictInt = Field(ge=1, description=_ACCOUNT_ID)
    user_requested: Literal[True] = Field(
        description="仅在用户明确要求上传到供应商素材库时传 true（ADR 0114）",
    )


class SelectProviderLibraryAssetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_type: LinkableImageType = Field(description="要保存到的图片类型")
    resource_id: str = Field(min_length=1, max_length=512, description=_RESOURCE_ID)
    account_id: StrictInt = Field(ge=1, description=_ACCOUNT_ID)
    asset_id: str = Field(
        min_length=1,
        max_length=256,
        description="供应商素材 ID，取自 query_provider_assets(view=library) 的 items[].id",
    )


class ReleaseProviderAssetLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    link_id: StrictInt = Field(ge=1, description="关联 ID，取自 query_provider_assets(view=links) 返回的 links[].id")


async def _project_path(services: Services, scope: ProjectScope) -> Path:
    return await asyncio.to_thread(services.projects.get_project_path, scope.project_name)


async def _run(operation: str, services: Services, func: Callable[[AsyncSession], Awaitable[Any]]) -> ToolOutcome[Any]:
    """在一个数据库会话里执行操作；领域异常按默认语言转述，问题码沿用异常的 i18n key。"""
    try:
        async with services.sessions() as session:
            return ToolOutcome(value=await func(session))
    except ApiError as exc:
        return tool_problem(translate(exc.key, DEFAULT_LOCALE, **exc.params), code=exc.key, params=exc.params or None)
    except Exception as exc:
        return tool_error(operation, exc)


async def query_provider_assets(
    request: ToolRequest[QueryProviderAssetsRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    value = request.value
    if value.view == "links":
        assert value.resource_type is not None
        assert value.resource_id is not None
        resource_type = edit_version_resource_type(value.resource_type)
        resource_id = value.resource_id

        async def query_links(session: AsyncSession) -> dict[str, Any]:
            panel = await link_ops.load_link_panel(
                session,
                project_path=await _project_path(services, scope),
                project_name=scope.project_name,
                resource_type=resource_type,
                resource_id=resource_id,
            )
            if value.recheck:
                rechecked = [
                    await link_ops.recheck(session, project_name=scope.project_name, link_id=link.id)
                    if link.state in IN_FLIGHT_STATES
                    else link
                    for link in panel.links
                ]
                panel = panel.model_copy(update={"links": rechecked})
            return {"view": "links", **panel.model_dump(mode="json")}

        return await _run("query_provider_assets", services, query_links)

    assert value.account_id is not None
    account_id = value.account_id

    async def query_library(session: AsyncSession) -> dict[str, Any]:
        listing = await link_ops.browse_provider_assets(
            session, account_id=account_id, page=value.page, page_size=value.page_size
        )
        return {"view": "library", **listing.model_dump(mode="json")}

    return await _run("query_provider_assets", services, query_library)


async def upload_to_provider_asset_library(
    request: ToolRequest[UploadToProviderAssetLibraryRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[link_ops.LinkResponse]:
    value = request.value

    async def upload(session: AsyncSession) -> link_ops.LinkResponse:
        return await link_ops.start_upload(
            session,
            project_path=await _project_path(services, scope),
            project_name=scope.project_name,
            resource_type=edit_version_resource_type(value.resource_type),
            resource_id=value.resource_id,
            account_id=value.account_id,
        )

    return await _run("upload_to_provider_asset_library", services, upload)


async def select_provider_library_asset(
    request: ToolRequest[SelectProviderLibraryAssetRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    value = request.value

    async def select(session: AsyncSession) -> dict[str, Any]:
        imported = await import_provider_asset(
            session,
            project_name=scope.project_name,
            resource_type=edit_version_resource_type(value.resource_type),
            resource_id=value.resource_id,
            account_id=value.account_id,
            asset_id=value.asset_id,
            manager=services.projects,
            change_source="worker",
        )
        content_version = imported.content_version
        return {
            "content_version": link_ops.ContentVersionInfo(
                id=content_version.id, version=content_version.version, digest=content_version.digest
            ),
            "link": link_ops.link_response(imported.link),
        }

    return await _run("select_provider_library_asset", services, select)


async def release_provider_asset_link(
    request: ToolRequest[ReleaseProviderAssetLinkRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[link_ops.LinkResponse]:
    link_id = request.value.link_id
    return await _run(
        "release_provider_asset_link",
        services,
        lambda session: link_ops.release(session, project_name=scope.project_name, link_id=link_id),
    )


def upload_summary(link: link_ops.LinkResponse) -> str:
    return (
        f"已创建入库任务（关联 {link.id}），后台会完成上传与审核查询，本次调用不等待结果。"
        "稍后用 query_provider_assets(view=links) 查询状态，状态为 active 后再按用户意愿重新生成"
    )


def select_summary(value: dict[str, Any]) -> str:
    return f"已把素材库图片保存为第 {value['content_version'].version} 版，关联 {value['link'].id} 可用"


__all__ = [
    "LinkableImageType",
    "QueryProviderAssetsRequest",
    "ReleaseProviderAssetLinkRequest",
    "SelectProviderLibraryAssetRequest",
    "UploadToProviderAssetLibraryRequest",
    "query_provider_assets",
    "release_provider_asset_link",
    "select_provider_library_asset",
    "select_summary",
    "upload_summary",
    "upload_to_provider_asset_library",
]
