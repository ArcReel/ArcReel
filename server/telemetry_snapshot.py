"""Read configuration summaries outside request and settlement transactions."""

import asyncio

from sqlalchemy import func, select

from arcreel_market_core.market.address import SourceAddressError, resolve_source_address, source_identity
from lib.backends.providers import make_provider_id
from lib.catalog import query
from lib.config.service import ConfigService
from lib.custom_provider import make_endpoint_key
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY
from lib.db import async_session_factory
from lib.db.models.agent import Agent
from lib.db.models.api_key import ApiKey
from lib.db.models.credential import ProviderCredential
from lib.db.models.custom_endpoint import CustomEndpoint
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.models.market_installation import MarketInstallation
from lib.db.models.object_storage import ObjectStorageConnection
from lib.i18n.display_names import agent_provider_id
from lib.infra.ffmpeg import ffmpeg_status
from lib.market.installations import definition_digest
from lib.market.sources import OFFICIAL_SOURCE_ADDRESS
from lib.project.project_manager import get_project_manager
from lib.telemetry.client import telemetry
from lib.telemetry.normalize import normalize_provider_host
from server.http.auth import is_auth_enabled
from server.services.decision_service import resolve_decision

_OFFICIAL_MARKET_IDENTITY = source_identity(resolve_source_address(OFFICIAL_SOURCE_ADDRESS).canonical_key)


def _is_official_market_install(install: MarketInstallation | None) -> bool:
    if install is None:
        return False
    try:
        return source_identity(install.source_key) == _OFFICIAL_MARKET_IDENTITY
    except SourceAddressError:
        return False


async def instance_snapshot() -> dict[str, object]:
    async with async_session_factory() as session:
        dialect = session.get_bind().dialect.name
        storage = await session.scalar(select(ObjectStorageConnection.id).where(ObjectStorageConnection.slot == 1))
        keys = await session.scalar(select(func.count(ApiKey.id)))
        builtin = await session.execute(
            select(ProviderCredential.provider, ProviderCredential.base_url).where(ProviderCredential.is_active)
        )
        hosts = {name: normalize_provider_host(url, builtin_provider_id=name) for name, url in builtin}
        lanes = {lane for name in hosts for lane in query.provider_media_types(name)}
        for provider, url in await session.execute(select(CustomProvider.id, CustomProvider.base_url)):
            hosts[make_provider_id(provider)] = normalize_provider_host(url)
        provider_hosts = sorted(set(hosts.values()))[:20]
        engines = set()
        for agent, engine, source_kind in await session.execute(select(Agent.id, Agent.engine_kind, Agent.source_kind)):
            engines.add(engine)
            if source_kind != "provider":
                hosts[agent_provider_id(agent)] = f"agent:{engine}"
        custom = {}
        for endpoint, install in await session.execute(
            select(CustomEndpoint, MarketInstallation).outerjoin(MarketInstallation)
        ):
            official = _is_official_market_install(install)
            custom[make_endpoint_key(endpoint.id)] = (
                endpoint.media_type,
                endpoint.kind,
                install.slug if official and install else None,
                definition_digest(endpoint.definition) != install.installed_digest if official and install else None,
            )
        endpoints = {}
        for provider, model, key in await session.execute(
            select(CustomProviderModel.provider_id, CustomProviderModel.model_id, CustomProviderModel.endpoint).where(
                CustomProviderModel.is_enabled
            )
        ):
            if key in custom:
                lane, kind, slug, modified = custom[key]
            elif spec := ENDPOINT_REGISTRY.get(key):
                lane, kind, slug, modified = spec.media_type, key, None, None
            else:
                continue
            lanes.add(lane)
            endpoints[make_provider_id(provider), model] = kind, slug, modified
        setting = await ConfigService(session).get_setting("default_decision_backend")
        selection, _ = await resolve_decision(session, setting)
        telemetry.hosts = hosts
        telemetry.endpoints = endpoints
    projects = await asyncio.to_thread(lambda: get_project_manager().list_projects())
    return {
        "db_dialect": dialect,
        "object_storage_enabled": storage is not None,
        "auth_enabled": is_auth_enabled(),
        "ffmpeg_ready": (await asyncio.to_thread(ffmpeg_status)).available,
        "configured_lanes": sorted(lanes & {"image", "video", "audio", "text", "decision"}),
        "decision_status": selection.status,
        "active_provider_hosts": provider_hosts,
        "agent_engines": sorted(engines),
        "mcp_keys_count": keys,
        "projects_count": len(projects),
    }
