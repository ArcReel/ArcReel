"""供应商模型管理、定价与连通性检查共用的配置读取。"""

import asyncio
from collections.abc import Callable

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from lib.config.registry import PROVIDER_REGISTRY
from lib.config.service import ConfigService
from lib.custom_provider import parse_provider_id
from lib.db.models.credential import ProviderCredential
from lib.db.models.custom_provider import CustomProvider
from lib.db.repositories.custom_provider_repo import CustomProviderRepository


async def require_custom_provider(session: AsyncSession, provider_id: str, _t: Callable[..., str]) -> CustomProvider:
    try:
        db_id = parse_provider_id(provider_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=_t("provider_not_found")) from exc
    provider = await CustomProviderRepository(session).get_provider(db_id)
    if provider is None:
        raise HTTPException(status_code=404, detail=_t("provider_not_found"))
    return provider


async def builtin_credential_config(
    session: AsyncSession, provider_id: str, credential: ProviderCredential
) -> dict[str, str]:
    config = await ConfigService(session).get_provider_config(provider_id)
    await asyncio.to_thread(credential.overlay_config, config)
    if not config.get("base_url") and (meta := PROVIDER_REGISTRY.get(provider_id)) and meta.default_base_url:
        config["base_url"] = meta.default_base_url
    return config
