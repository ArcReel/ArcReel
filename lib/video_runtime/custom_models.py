"""自定义模型行的端点、目录与供应商解析，以及跨供应商默认模型选择。"""

from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import CatalogEntry
from lib.catalog import query as catalog
from lib.catalog.errors import ModelDiscontinuedError
from lib.config.resolver import NoAvailableProviderError
from lib.custom_provider import make_provider_id
from lib.custom_provider.endpoint_resolution import resolve_endpoint_spec
from lib.custom_provider.endpoints import EndpointSpec
from lib.custom_provider.model_facts import model_entry
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository


async def resolve_model_row(
    session: AsyncSession,
    provider_id: str,
    row: CustomProviderModel,
    media_type: str,
    *,
    submitted: bool = False,
) -> tuple[CustomProvider, EndpointSpec, CatalogEntry | None] | None:
    """已提交的视频续跑仍需要原通道，允许读取停用或下架的模型。"""
    try:
        endpoint = await resolve_endpoint_spec(row.endpoint, CustomEndpointRepository(session).get)
    except ValueError:
        return None
    if endpoint.media_type != media_type:
        return None
    entry = (
        None
        if endpoint.kind == "comfyui" and media_type in ("image", "video")
        else model_entry(row.model_id, media_type, row.entry_binding)
    )
    if not submitted:
        if entry is not None:
            catalog.reject_discontinued_entry(provider_id, row.model_id, media_type, entry)
        if not row.is_enabled:
            return None
    provider = await CustomProviderRepository(session).get_provider(row.provider_id)
    if provider is None:
        return None
    return provider, endpoint, entry


async def automatic_model_spec[T](
    session: AsyncSession,
    media_type: str,
    resolve: Callable[[AsyncSession, str, CustomProviderModel], Awaitable[T | None]],
    accepts: Callable[[T], bool] | None = None,
) -> T:
    for row in await CustomProviderRepository(session).list_enabled_models_by_media_type(media_type):
        if not row.is_default:
            continue
        try:
            spec = await resolve(session, make_provider_id(row.provider_id), row)
        except ModelDiscontinuedError:
            continue
        if spec is not None and (accepts is None or accepts(spec)):
            return spec
    raise NoAvailableProviderError(
        f"没有设置 {media_type} 默认模型。请在「全局设置 → 默认模型」中选择，或先在「全局设置 → 供应商」配置供应商。",
        media_type=media_type,
    )
