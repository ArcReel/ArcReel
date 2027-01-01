"""市场 API：市场源的登记、排序与刷新，以及条目的浏览。

只服务前端、走现有会话鉴权。添加即抓取一次，抓取失败或索引无效即 422 不落库；官方市场源
可禁用、可排序、可改名，删除返回 409。刷新失败不算请求失败：结果落在源的 ``status`` 与
``last_error`` 上。条目列表与详情只读缓存快照；定义原文与 icon 按需经抓取边界取回，上游取不回
或内容不可用时返回 502。
"""

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_market_core.endpoint_definition import meets_min_app_version, validate_definition
from arcreel_market_core.market import ENDPOINT_ENTRY_TYPE, check_entry_definition
from arcreel_market_core.market.address import SourceAddressError, source_identity
from arcreel_market_core.market.fetch import MarketFetchError
from arcreel_market_core.market.index import ENTRY_TYPES, MarketIndexEntry, SkillIndexEntry
from arcreel_market_core.market.issues import MarketIssue, MarketIssueCode
from lib.agent.skill_files import FilePreview, Skill, file_previews
from lib.agent.skill_manager import SkillManager
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.db.models.config import SystemSetting
from lib.db.models.market_source import MarketSource
from lib.db.repositories.market_source_repo import OFFICIAL_KIND, MarketSourceRepository
from lib.infra.api_errors import BadGatewayError, BadRequestError, ConflictError, NotFoundError, UnprocessableError
from lib.market.entries import (
    MarketAssetFetchError,
    MarketAssetInvalidError,
    MarketEntryNotFoundError,
    MarketEntryService,
    MarketSourceDisabledError,
    MissingTarget,
    SourcedEntry,
    find_entry,
    get_market_entry_service,
    merge_entries,
)
from lib.market.installations import InstallationState, definition_digest, write_installation
from lib.market.official_service import (
    INSTANCE_ID_SETTING,
    RATINGS_SETTING,
    EntryRef,
    OfficialServiceError,
    OfficialServiceGateway,
    get_official_service_gateway,
)
from lib.market.skills import SkillInstallation, installed_scopes, skill_installations
from lib.market.sources import DuplicateSourceError, MarketSourceService, get_market_source_service
from server.http.i18n import Translator
from server.routers.providers._market_installations import (
    EntryInstallationResponse,
    endpoint_installation,
    entry_installation,
    entry_installations,
    run_skill_action,
)
from server.routers.providers._reorder import full_permutation_error
from server.routers.providers.custom_endpoints import CustomEndpointResponse, endpoint_response
from server.routers.system.system_config import get_app_version_reader

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/market", tags=["Market"])

Service = Annotated[MarketSourceService, Depends(get_market_source_service)]
EntryService = Annotated[MarketEntryService, Depends(get_market_entry_service)]
AppVersionReader = Annotated[Callable[[], str], Depends(get_app_version_reader)]
OfficialService = Annotated[OfficialServiceGateway, Depends(get_official_service_gateway)]

ICON_CACHE_CONTROL = "private, max-age=86400"
ICON_CONTENT_SECURITY_POLICY = "default-src 'none'; style-src 'unsafe-inline'; sandbox"

_MISSING_KEYS = {
    MissingTarget.SOURCE: "market_source_not_found",
    MissingTarget.ENTRY: "market_entry_not_found",
    MissingTarget.ICON: "market_entry_icon_not_found",
}

_ORDER_ERROR_KEYS = {
    "length": "market_source_order_length_mismatch",
    "duplicate": "market_source_order_duplicate_ids",
    "mismatch": "market_source_order_ids_mismatch",
}


class MarketIndexSummary(BaseModel):
    name: str
    description: str | None = None
    homepage: str | None = None


class MarketSourceResponse(BaseModel):
    id: int
    kind: str
    display_name: str
    address: str
    index_url: str
    canonical_key: str
    is_enabled: bool
    position: int
    status: str
    last_error: str | None
    fetched_at: str | None
    created_at: str | None
    updated_at: str | None
    entry_count: int
    index: MarketIndexSummary | None


class MarketSourceListResponse(BaseModel):
    sources: list[MarketSourceResponse]
    official_service_available: bool = True


class MarketEntryResponse(BaseModel):
    installed_anywhere: bool
    installed_global: bool
    installed_project: bool
    user_invocable: bool
    has_scripts: bool
    source_id: int
    source_display_name: str
    type: str
    slug: str
    path: str
    name: str
    author: str
    version: str
    media_type: str
    description: str | None
    homepage: str | None
    icon: str | None
    icon_name: str | None = None
    min_app_version: str | None
    min_app_version_satisfied: bool
    installation: EntryInstallationResponse | SkillInstallation | None = None


class MarketEntryListResponse(BaseModel):
    entries: list[MarketEntryResponse]
    app_version: str | None


class MarketEntrySourceSummary(BaseModel):
    id: int
    kind: str
    display_name: str
    canonical_key: str
    is_enabled: bool
    status: str
    fetched_at: str | None
    index: MarketIndexSummary | None


class MarketEntryAggregateResponse(BaseModel):
    source_id: int
    slug: str
    installs: int
    rating_count: int
    rating_average: float | None
    my_rating: int | None


class MarketEntryAggregateListResponse(BaseModel):
    items: list[MarketEntryAggregateResponse]


class RateMarketEntryRequest(BaseModel):
    project: str | None = None
    stars: int = Field(ge=1, le=5, strict=True)


class MarketEntryDetailResponse(BaseModel):
    entry: MarketEntryResponse
    source: MarketEntrySourceSummary
    app_version: str | None


class MarketEntryDefinitionResponse(BaseModel):
    definition: Any
    entry_matches_definition: bool
    definition_digest: str | None


class AddMarketSourceRequest(BaseModel):
    address: str = Field(max_length=2048)
    display_name: str | None = Field(default=None, max_length=128)


class UpdateMarketSourceRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=128)
    is_enabled: bool | None = None


class ReorderMarketSourcesRequest(BaseModel):
    ids: list[int]


def _to_response(source: MarketSource) -> MarketSourceResponse:
    document: Any = source.cached_index
    summary = _index_summary(source)
    entry_count = 0
    if isinstance(document, dict):
        entries = document.get("entries")
        if isinstance(entries, list):
            entry_count = sum(1 for e in entries if isinstance(e, dict) and e.get("type") in ENTRY_TYPES)
    return MarketSourceResponse(
        id=source.id,
        kind=source.kind,
        display_name=source.display_name,
        address=source.address,
        index_url=source.index_url,
        canonical_key=source.canonical_key,
        is_enabled=source.is_enabled,
        position=source.position,
        status=source.status,
        last_error=source.last_error,
        fetched_at=_iso_utc(source.fetched_at),
        created_at=_iso_utc(source.created_at),
        updated_at=_iso_utc(source.updated_at),
        entry_count=entry_count,
        index=summary,
    )


def _index_summary(source: MarketSource) -> MarketIndexSummary | None:
    document: Any = source.cached_index
    if not isinstance(document, dict):
        return None
    return MarketIndexSummary(
        name=document.get("name", ""), description=document.get("description"), homepage=document.get("homepage")
    )


def _entry_response(
    sourced: SourcedEntry,
    app_version: str | None,
    installation: EntryInstallationResponse | SkillInstallation | None = None,
    scopes: set[str] | None = None,
) -> MarketEntryResponse:
    entry: MarketIndexEntry = sourced.entry
    satisfied = (
        entry.min_app_version is None
        or app_version is None
        or meets_min_app_version(entry.min_app_version, app_version)
    )
    return MarketEntryResponse(
        installation=installation,
        installed_anywhere=bool(scopes or installation),
        installed_global="global" in (scopes or ()),
        installed_project="project" in (scopes or ()),
        user_invocable=isinstance(entry, SkillIndexEntry) and entry.user_invocable is not False,
        has_scripts=isinstance(entry, SkillIndexEntry) and entry.has_scripts,
        source_id=sourced.source.id,
        source_display_name=sourced.source.display_name,
        type=entry.type,
        slug=entry.slug,
        path=entry.path,
        name=entry.title if isinstance(entry, SkillIndexEntry) and entry.title else entry.name,
        author=entry.author,
        version=entry.version,
        media_type=entry.media_type,
        description=entry.description,
        homepage=entry.homepage,
        icon=entry.icon,
        icon_name=entry.icon_name if isinstance(entry, SkillIndexEntry) else None,
        min_app_version=entry.min_app_version,
        min_app_version_satisfied=satisfied,
    )


def _app_version(read_app_version: Callable[[], str]) -> str | None:
    try:
        return read_app_version()
    except Exception:
        logger.exception("Failed to read app version")
        return None


def _entry_api_error(
    exc: MarketEntryNotFoundError | MarketSourceDisabledError | MarketAssetFetchError | MarketAssetInvalidError,
) -> NotFoundError | ConflictError | BadGatewayError:
    if isinstance(exc, MarketEntryNotFoundError):
        return NotFoundError(_MISSING_KEYS[exc.target])
    if isinstance(exc, MarketSourceDisabledError):
        return ConflictError("market_source_disabled")
    key = "market_entry_fetch_failed" if isinstance(exc, MarketAssetFetchError) else "market_entry_asset_invalid"
    return BadGatewayError(key, reason=str(exc)).with_diagnostic({"reason": str(exc)})


def _iso_utc(value: datetime | None) -> str | None:
    """SQLite 读回的时间不带时区，库内一律按 UTC 存，序列化时补上。"""
    if value is None:
        return None
    return (value if value.tzinfo is not None else value.replace(tzinfo=UTC)).isoformat()


async def _require_source(repo: MarketSourceRepository, source_id: int) -> MarketSource:
    source = await repo.get(source_id)
    if source is None:
        raise NotFoundError("market_source_not_found")
    return source


@router.get("/sources", response_model=MarketSourceListResponse)
async def list_sources(
    official: OfficialService, session: AsyncSession = Depends(get_async_session)
) -> MarketSourceListResponse:
    sources = await MarketSourceRepository(session).list_ordered()
    return MarketSourceListResponse(
        official_service_available=official.available, sources=[_to_response(s) for s in sources]
    )


@router.post("/sources", status_code=201, response_model=MarketSourceResponse)
async def add_source(body: AddMarketSourceRequest, service: Service, _t: Translator) -> MarketSourceResponse:
    try:
        source = await service.add_source(body.address, body.display_name)
    except SourceAddressError as exc:
        raise UnprocessableError(f"market_source_address_{exc.code.value}") from exc
    except DuplicateSourceError as exc:
        raise ConflictError("market_source_duplicate") from exc
    except MarketFetchError as exc:
        raise UnprocessableError(
            "market_source_fetch_failed", status=_t(f"market_source_status_{exc.status.value}"), reason=exc.detail
        ).with_diagnostic({"status": exc.status.value, "reason": exc.detail}) from exc
    return _to_response(source)


@router.put("/sources/order", response_model=MarketSourceListResponse)
async def reorder_sources(
    body: ReorderMarketSourcesRequest, official: OfficialService, session: AsyncSession = Depends(get_async_session)
) -> MarketSourceListResponse:
    repo = MarketSourceRepository(session)
    existing_ids = [source.id for source in await repo.list_ordered()]
    error_kind = full_permutation_error(existing_ids, body.ids)
    if error_kind is not None:
        raise BadRequestError(_ORDER_ERROR_KEYS[error_kind])
    await repo.apply_order(body.ids)
    await session.commit()
    return MarketSourceListResponse(
        official_service_available=official.available, sources=[_to_response(s) for s in await repo.list_ordered()]
    )


@router.patch("/sources/{source_id}", response_model=MarketSourceResponse)
async def update_source(
    source_id: int, body: UpdateMarketSourceRequest, session: AsyncSession = Depends(get_async_session)
) -> MarketSourceResponse:
    repo = MarketSourceRepository(session)
    source = await _require_source(repo, source_id)
    if body.display_name is not None:
        display_name = body.display_name.strip()
        if not display_name:
            raise UnprocessableError("market_source_display_name_required")
        source.display_name = display_name
    if body.is_enabled is not None:
        source.is_enabled = body.is_enabled
    await session.commit()
    await session.refresh(source)
    return _to_response(source)


@router.delete("/sources/{source_id}", status_code=204)
async def delete_source(source_id: int, session: AsyncSession = Depends(get_async_session)) -> Response:
    repo = MarketSourceRepository(session)
    source = await _require_source(repo, source_id)
    if source.kind == OFFICIAL_KIND:
        raise ConflictError("market_source_official_undeletable")
    await repo.delete(source_id)
    await session.commit()
    return Response(status_code=204)


@router.post("/sources/{source_id}/refresh", response_model=MarketSourceResponse)
async def refresh_source(source_id: int, service: Service) -> MarketSourceResponse:
    source = await service.refresh_source(source_id, manual=True)
    if source is None:
        raise NotFoundError("market_source_not_found")
    return _to_response(source)


@router.post("/refresh", response_model=MarketSourceListResponse)
async def refresh_sources(
    service: Service,
    official: OfficialService,
    stale_only: Annotated[
        bool, Query(description="只刷新距上次成功刷新超过 1 小时的启用源（打开市场页时的自动刷新）")
    ] = False,
) -> MarketSourceListResponse:
    """刷新全部启用源，逐源返回刷新后的行；禁用源不刷新、不出现在结果里。"""
    sources = await service.refresh_all(stale_only=stale_only)
    return MarketSourceListResponse(
        official_service_available=official.available, sources=[_to_response(s) for s in sources]
    )


async def _installations(session: AsyncSession, entries: list[SourcedEntry], project: str | None):
    endpoints = [item for item in entries if item.entry.type == ENDPOINT_ENTRY_TYPE]
    records: dict[tuple[str, str], EntryInstallationResponse | SkillInstallation] = {}
    records.update(await entry_installations(session, endpoints))
    skills = [item for item in entries if isinstance(item.entry, SkillIndexEntry)]
    scopes = {}
    if skills:
        installed, scopes = await run_skill_action(
            project, lambda manager: (skill_installations(manager, skills), installed_scopes(manager))
        )
        for item in skills:
            key = item.source.canonical_key
            if record := installed.get((source_identity(key), item.entry.slug)):
                records[key, item.entry.slug] = record
    return records, scopes


@router.get("/entries", response_model=MarketEntryListResponse)
async def list_entries(
    read_app_version: AppVersionReader,
    project: str | None = None,
    session: AsyncSession = Depends(get_async_session),
    entry_type: Annotated[str, Query(alias="type", description="endpoint / skill / all")] = ENDPOINT_ENTRY_TYPE,
) -> MarketEntryListResponse:
    """所有启用源缓存快照里的条目：按源顺序、源内按名称排列，不分页、不发请求。"""
    sources = await MarketSourceRepository(session).list_ordered()
    app_version = _app_version(read_app_version)
    merged = merge_entries(sources, entry_type=entry_type)
    installations, scopes = await _installations(session, merged, project)
    return MarketEntryListResponse(
        entries=[
            _entry_response(
                item,
                app_version,
                installations.get((item.source.canonical_key, item.entry.slug)),
                scopes.get((source_identity(item.source.canonical_key), item.entry.slug)),
            )
            for item in merged
        ],
        app_version=app_version,
    )


async def _ratings(settings: SystemSettingRepository, instance_id: str) -> dict[str, int]:
    stored = json.loads(await settings.get(RATINGS_SETTING, "{}"))
    return stored["ratings"] if stored.get("instance_id") == instance_id else {}


@router.get("/entries/aggregates", response_model=MarketEntryAggregateListResponse)
async def list_entry_aggregates(
    official: OfficialService,
    session: AsyncSession = Depends(get_async_session),
    entry_type: Annotated[str, Query(alias="type", description="endpoint / skill / all")] = ENDPOINT_ENTRY_TYPE,
) -> MarketEntryAggregateListResponse:
    """启用的官方市场源里各条目在官方服务的安装量与评分；第三方源的条目不发给官方服务。官方服务关闭时 409。"""
    client = await official.require()
    sources = [
        source for source in await MarketSourceRepository(session).list_ordered() if source.kind == OFFICIAL_KIND
    ]
    merged = merge_entries(sources, entry_type=entry_type)
    aggregates = await client.aggregates(
        [EntryRef(type=item.entry.type, source=item.source.canonical_key, slug=item.entry.slug) for item in merged]
    )
    ratings = await _ratings(SystemSettingRepository(session), client.instance_id)
    return MarketEntryAggregateListResponse(
        items=[
            MarketEntryAggregateResponse(
                source_id=item.source.id,
                slug=item.entry.slug,
                installs=aggregate.installs,
                rating_count=aggregate.rating_count,
                my_rating=ratings.get(f"{item.entry.type}/{item.source.canonical_key}/{item.entry.slug}"),
                rating_average=aggregate.rating_average,
            )
            for item, aggregate in zip(merged, aggregates, strict=True)
        ]
    )


@router.get("/sources/{source_id}/entries/{slug}", response_model=MarketEntryDetailResponse)
async def get_entry(
    source_id: int,
    slug: str,
    read_app_version: AppVersionReader,
    project: str | None = None,
    session: AsyncSession = Depends(get_async_session),
) -> MarketEntryDetailResponse:
    """索引条目与源摘要，只读缓存快照、不抓定义；禁用源的条目同样可查。"""
    source = await _require_source(MarketSourceRepository(session), source_id)
    entry = find_entry(source, slug)
    if entry is None:
        raise NotFoundError("market_entry_not_found")
    app_version = _app_version(read_app_version)
    sourced = SourcedEntry(source=source, entry=entry)
    records, scopes = await _installations(session, [sourced], project)
    return MarketEntryDetailResponse(
        entry=_entry_response(
            sourced,
            app_version,
            records.get((source.canonical_key, slug)),
            scopes.get((source_identity(source.canonical_key), slug)),
        ),
        source=MarketEntrySourceSummary(
            id=source.id,
            kind=source.kind,
            display_name=source.display_name,
            canonical_key=source.canonical_key,
            is_enabled=source.is_enabled,
            status=source.status,
            fetched_at=_iso_utc(source.fetched_at),
            index=_index_summary(source),
        ),
        app_version=app_version,
    )


@dataclass(frozen=True)
class _CheckedDefinition:
    source: MarketSource
    entry: MarketIndexEntry
    definition: Any
    issues: list[MarketIssue]

    @property
    def matches_entry(self) -> bool:
        return not any(issue.code == MarketIssueCode.PROJECTION_MISMATCH for issue in self.issues)

    @property
    def digest(self) -> str | None:
        return definition_digest(self.definition) if isinstance(self.definition, dict) else None


async def _checked_definition(
    service: MarketEntryService, session: AsyncSession, source_id: int, slug: str
) -> _CheckedDefinition:
    """抓定义后再读当前快照做规则 ④⑤；抓取期间源已刷新、条目或索引地址变了即 409，不拿旧地址的内容对新条目校验。"""
    try:
        fetched = await service.fetch_definition(source_id, slug)
    except (MarketEntryNotFoundError, MarketSourceDisabledError, MarketAssetFetchError, MarketAssetInvalidError) as exc:
        raise _entry_api_error(exc) from exc
    source = await _require_source(MarketSourceRepository(session), source_id)
    entry = find_entry(source, slug)
    if entry is None:
        raise NotFoundError("market_entry_not_found")
    if entry != fetched.entry or source.index_url != fetched.index_url:
        raise ConflictError("market_entry_changed_during_fetch")
    return _CheckedDefinition(
        source=source,
        entry=entry,
        definition=fetched.definition,
        issues=check_entry_definition(entry, fetched.definition, definition_file=entry.path),
    )


@router.get("/sources/{source_id}/entries/{slug}/definition", response_model=MarketEntryDefinitionResponse)
async def get_entry_definition(
    source_id: int, slug: str, service: EntryService, session: AsyncSession = Depends(get_async_session)
) -> MarketEntryDefinitionResponse:
    checked = await _checked_definition(service, session, source_id, slug)
    return MarketEntryDefinitionResponse(
        definition=checked.definition,
        entry_matches_definition=checked.matches_entry,
        definition_digest=checked.digest,
    )


@router.get("/sources/{source_id}/entries/{slug}/icon", response_class=Response)
async def get_entry_icon(source_id: int, slug: str, service: EntryService) -> Response:
    try:
        icon = await service.fetch_icon(source_id, slug)
    except (MarketEntryNotFoundError, MarketSourceDisabledError, MarketAssetFetchError, MarketAssetInvalidError) as exc:
        raise _entry_api_error(exc) from exc
    return Response(
        content=icon.content,
        media_type=icon.media_type,
        headers={
            "Cache-Control": ICON_CACHE_CONTROL,
            "Content-Security-Policy": ICON_CONTENT_SECURITY_POLICY,
            "X-Content-Type-Options": "nosniff",
        },
    )


def _report_install(
    background_tasks: BackgroundTasks,
    official: OfficialService,
    source: MarketSource,
    entry: MarketIndexEntry,
    app_version: str | None,
    *,
    first_install: bool,
) -> None:
    if first_install and source.kind == OFFICIAL_KIND and app_version:
        background_tasks.add_task(
            official.report_install,
            EntryRef(type=entry.type, source=source.canonical_key, slug=entry.slug),
            version=entry.version,
            app_version=app_version,
        )


class InstallMarketEntryRequest(BaseModel):
    definition_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    overwrite_endpoint_id: int | None = Field(default=None, gt=0)


class InstallMarketEntryResponse(BaseModel):
    endpoint: CustomEndpointResponse
    installation: EntryInstallationResponse


@router.post("/sources/{source_id}/entries/{slug}/install", response_model=InstallMarketEntryResponse)
async def install_entry(
    source_id: int,
    slug: str,
    body: InstallMarketEntryRequest,
    service: EntryService,
    official: OfficialService,
    background_tasks: BackgroundTasks,
    read_app_version: AppVersionReader,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> InstallMarketEntryResponse:
    """官方市场源的首次安装在事务提交后以后台任务上报官方服务；更新（已有安装记录）与第三方源不上报。"""
    checked = await _checked_definition(service, session, source_id, slug)
    source, entry, definition = checked.source, checked.entry, checked.definition
    if not source.is_enabled:
        raise ConflictError("market_source_disabled")
    if checked.digest is not None and checked.digest != body.definition_digest:
        raise ConflictError("market_entry_definition_changed")
    if not checked.matches_entry:
        raise UnprocessableError("market_entry_definition_mismatch")
    if entry.min_app_version is not None and not meets_min_app_version(
        entry.min_app_version, _app_version(read_app_version) or ""
    ):
        raise UnprocessableError("market_entry_requires_newer_app", version=entry.min_app_version)
    if checked.issues or not isinstance(definition, dict):
        raise UnprocessableError("custom_endpoint_definition_invalid").with_diagnostic(
            validate_definition(definition).to_payload(_t)
        )
    first_install = await entry_installation(session, SourcedEntry(source=source, entry=entry)) is None
    try:
        endpoint = await write_installation(
            session,
            source_key=source.canonical_key,
            slug=slug,
            definition=definition,
            overwrite_endpoint_id=body.overwrite_endpoint_id,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("market_entry_already_installed") from exc
    from server.services.tasks.generation_context import invalidate_backend_cache

    invalidate_backend_cache()
    await session.refresh(endpoint)
    installation = await entry_installation(session, SourcedEntry(source=source, entry=entry))
    if installation is None:
        raise NotFoundError("custom_endpoint_not_found")
    app_version = _app_version(read_app_version)
    _report_install(background_tasks, official, source, entry, app_version, first_install=first_install)
    return InstallMarketEntryResponse(
        endpoint=endpoint_response(endpoint, await endpoint_installation(session, endpoint.id)),
        installation=installation,
    )


@router.put("/sources/{source_id}/entries/{slug}/rating", status_code=204)
async def rate_entry(
    source_id: int,
    slug: str,
    body: RateMarketEntryRequest,
    read_app_version: AppVersionReader,
    official: OfficialService,
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    """经官方服务提交或修改评分；只有官方市场源的条目可评分。官方服务的错误码与状态码原样落到本地响应。"""
    source = await _require_source(MarketSourceRepository(session), source_id)
    entry = find_entry(source, slug)
    if entry is None:
        raise NotFoundError("market_entry_not_found")
    if source.kind != OFFICIAL_KIND:
        raise ConflictError("market_entry_rating_unofficial")
    if isinstance(entry, SkillIndexEntry) and not source.is_enabled:
        raise ConflictError("market_source_disabled")
    records, scopes = await _installations(session, [SourcedEntry(source, entry)], body.project)
    if (source.canonical_key, slug) not in records and (source_identity(source.canonical_key), slug) not in scopes:
        raise ConflictError("market_entry_rating_not_installed")
    client = await official.require()
    ref = EntryRef(type=entry.type, source=source.canonical_key, slug=entry.slug)
    try:
        await client.rate(ref, body.stars)
    except OfficialServiceError as exc:
        if exc.status_code != 409 or exc.code != "not_installed":
            raise
        record = records.get((source.canonical_key, slug))
        await client.report_install(
            ref,
            version=record.installed_version if record else entry.version,
            app_version=_app_version(read_app_version) or "0.0.0",
        )
        await client.rate(ref, body.stars)
    settings = SystemSettingRepository(session)
    await settings.insert_if_absent(RATINGS_SETTING, "{}")
    await session.execute(select(SystemSetting.id).where(SystemSetting.key == RATINGS_SETTING).with_for_update())
    if await settings.get(INSTANCE_ID_SETTING) == client.instance_id:
        ratings = await _ratings(settings, client.instance_id)
        ratings[f"{entry.type}/{source.canonical_key}/{slug}"] = body.stars
        await settings.set(RATINGS_SETTING, json.dumps({"instance_id": client.instance_id, "ratings": ratings}))
        await session.commit()
    return Response(status_code=204)


class SkillPreviewResponse(BaseModel):
    icon: str | None = None
    content: str
    files: list[FilePreview]
    installed_anywhere: bool
    has_scripts: bool
    digest: str
    version: str


class InstallMarketSkillRequest(BaseModel):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    project: str | None = None
    confirm_overwrite: bool = False


async def _checked_skill(
    service: MarketEntryService,
    session: AsyncSession,
    source_id: int,
    slug: str,
    project: str | None,
) -> tuple[MarketSource, SkillIndexEntry, Skill]:
    try:
        index_url, entry, files = await service.fetch_skill(source_id, slug)
    except (MarketEntryNotFoundError, MarketSourceDisabledError, MarketAssetFetchError, MarketAssetInvalidError) as exc:
        raise _entry_api_error(exc) from exc
    source = await _require_source(MarketSourceRepository(session), source_id)
    if not source.is_enabled:
        raise ConflictError("market_source_disabled")
    if source.index_url != index_url or find_entry(source, slug) != entry:
        raise ConflictError("market_entry_changed_during_fetch")
    skill = Skill(
        slug,
        files,
        "project" if project is not None else "global",
        {
            "sourceType": "market",
            "source": source.canonical_key,
            "slug": slug,
            "skillVersion": entry.version,
        },
    )
    return source, entry, skill


@router.get("/sources/{source_id}/entries/{slug}/skill")
async def preview_market_skill(
    source_id: int,
    slug: str,
    service: EntryService,
    session: AsyncSession = Depends(get_async_session),
) -> SkillPreviewResponse:
    source, entry, skill = await _checked_skill(service, session, source_id, slug, None)
    return SkillPreviewResponse(
        icon=(await asyncio.to_thread(skill.metadata)).icon,
        content=skill.files["SKILL.md"].decode("utf-8-sig"),
        files=await asyncio.to_thread(file_previews, skill.files),
        installed_anywhere=(source_identity(source.canonical_key), slug)
        in await run_skill_action(None, installed_scopes),
        has_scripts=entry.has_scripts,
        digest=await asyncio.to_thread(lambda: skill.digest),
        version=entry.version,
    )


@router.post("/sources/{source_id}/entries/{slug}/skill")
async def install_market_skill(
    source_id: int,
    slug: str,
    body: InstallMarketSkillRequest,
    service: EntryService,
    official: OfficialService,
    background_tasks: BackgroundTasks,
    read_app_version: AppVersionReader,
    session: AsyncSession = Depends(get_async_session),
) -> SkillInstallation:
    source, entry, skill = await _checked_skill(service, session, source_id, slug, body.project)
    if await asyncio.to_thread(lambda: skill.digest) != body.digest:
        raise ConflictError("skill_preview_changed")
    app_version = _app_version(read_app_version)
    if entry.min_app_version and not meets_min_app_version(entry.min_app_version, app_version or ""):
        raise UnprocessableError("market_entry_requires_newer_app", version=entry.min_app_version)

    def install(manager: SkillManager) -> bool:
        first_install = (source_identity(source.canonical_key), skill.name) not in installed_scopes(manager)
        manager.change("install", skill.scope, [skill.name], packages=[skill], confirm_overwrite=body.confirm_overwrite)
        return first_install

    first_install = await run_skill_action(body.project, install)
    _report_install(background_tasks, official, source, entry, app_version, first_install=first_install)
    return SkillInstallation(entry.version, InstallationState.CURRENT, False)
