"""Record committed provider configuration changes without retaining credentials."""

from collections.abc import Iterable
from contextlib import suppress
from typing import Literal

from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession

from lib.catalog.builtin_models import list_builtin_models
from lib.custom_provider import is_custom_provider, parse_provider_id
from lib.db.models.credential import ProviderCredential
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.telemetry.client import telemetry

type CustomSetupMethod = Literal["preset", "manual", "import", "unknown"]


def configuration_changed(row: ProviderCredential | CustomProvider, fields: Iterable[str]) -> bool:
    if telemetry.enabled:
        with suppress(Exception):
            attrs = inspect(row).attrs
            return any(attrs[key].history.has_changes() for key in fields)
    return False


def _record(provider_id: str, url: str | None, enabled: bool, method: CustomSetupMethod | Literal["builtin"]) -> None:
    telemetry.record(
        "provider_configured",
        {
            "provider_kind": "builtin" if method == "builtin" else "custom",
            "setup_method": method,
            "has_enabled_model": enabled,
            "provider_host": telemetry.provider_host(provider_id, url),
        },
    )


def record_custom_provider(
    provider: CustomProvider, models: list[CustomProviderModel], method: CustomSetupMethod
) -> None:
    if telemetry.enabled:
        with suppress(Exception):
            _record(provider.provider_id, provider.base_url, any(model.is_enabled for model in models), method)


async def enabled_models(session: AsyncSession, provider_id: str) -> set[str] | None:
    if telemetry.enabled:
        with suppress(Exception):
            if is_custom_provider(provider_id):
                rows = await CustomProviderRepository(session).list_models(parse_provider_id(provider_id))
                return {row.model_id for row in rows if row.is_enabled}
            return {item.view.model_id for item in await list_builtin_models(session, provider_id) if item.enabled}
    return None


async def record_builtin_provider(session: AsyncSession, credential: ProviderCredential) -> None:
    if telemetry.enabled:
        with suppress(Exception):
            models = await enabled_models(session, credential.provider)
            if models is not None:
                _record(credential.provider, credential.base_url, bool(models), "builtin")


async def record_model_changes(session: AsyncSession, provider_id: str, before: set[str] | None) -> None:
    if before is None or not telemetry.enabled:
        return
    with suppress(Exception):
        after = await enabled_models(session, provider_id)
        if after is None or before == after:
            return
        if is_custom_provider(provider_id):
            provider = await CustomProviderRepository(session).get_provider(parse_provider_id(provider_id))
            if provider is not None:
                _record(provider_id, provider.base_url, bool(after), "unknown")
        else:
            credential = await CredentialRepository(session).get_active(provider_id)
            _record(provider_id, credential.base_url if credential else None, bool(after), "builtin")
