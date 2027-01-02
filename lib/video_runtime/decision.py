import asyncio
import hashlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import DecisionFacts
from lib.backends.builtin_endpoints import builtin_model_endpoint
from lib.backends.decision_backends import DecisionBackend, VertexDecisionBackend, clamp_decision_facts, create_backend
from lib.catalog import query as catalog
from lib.config.resolver import ProviderModel
from lib.custom_provider.default_models import model_lifecycle
from lib.custom_provider.endpoints import ProviderConnectionSnapshot, get_endpoint_spec
from lib.custom_provider.path_overrides import effective_path_overrides
from lib.db.models.builtin_provider_model import BuiltinProviderModelState
from lib.db.models.credential import ProviderCredential
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.repositories.builtin_provider_model_repo import BuiltinProviderModelRepository
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository

logger = logging.getLogger(__name__)

EffectiveDecisionCapabilities = DecisionFacts


@dataclass(frozen=True)
class EffectiveDecisionTarget(ProviderModel):
    endpoint: str
    capabilities: EffectiveDecisionCapabilities
    transport_id: str = ""


def _transport_id(base_url: str | None) -> str:
    # Targets are included in system config responses. Keep private URLs out of them.
    return hashlib.sha256((base_url or "").strip().rstrip("/").encode()).hexdigest()


async def decision_backends(
    session: AsyncSession,
    *,
    active_credentials: Mapping[str, ProviderCredential] | None = None,
    builtin_model_rows: Sequence[BuiltinProviderModelState] | None = None,
    custom_providers_with_models: Sequence[tuple[CustomProvider, list[CustomProviderModel]]] | None = None,
) -> dict[EffectiveDecisionTarget, DecisionBackend]:
    from lib.backends.builtin_endpoints import CUSTOM_ENDPOINT_KEYS_BY_MEDIA_TYPE

    backends: dict[EffectiveDecisionTarget, DecisionBackend] = {}
    credentials = (
        active_credentials
        if active_credentials is not None
        else await CredentialRepository(session).get_active_credentials_bulk()
    )
    all_builtin_rows = (
        builtin_model_rows
        if builtin_model_rows is not None
        else await BuiltinProviderModelRepository(session).list_all()
    )
    disabled = {(row.provider_id, row.model_id) for row in all_builtin_rows if not row.enabled}
    for provider_id, credential in credentials.items():
        for model_id, facts, state in catalog.provider_decision_models(provider_id):
            if state.discontinued or (provider_id, model_id) in disabled:
                continue
            try:
                endpoint = builtin_model_endpoint(provider_id, "decision", model_id)
                clamped_facts = clamp_decision_facts(facts, endpoint)
                target = EffectiveDecisionTarget(
                    provider_id, model_id, endpoint, clamped_facts, _transport_id(credential.base_url)
                )
                if endpoint == "gemini-vertex-decisions":
                    path = await asyncio.to_thread(credential.credentials_file)
                    if path and await asyncio.to_thread(Path(path).is_file):
                        backends[target] = VertexDecisionBackend(
                            model=model_id,
                            credentials_path=path,
                            base_url=credential.base_url,
                            facts=clamped_facts,
                        )
                elif credential.api_key and credential.api_key.strip():
                    backends[target] = create_backend(
                        endpoint,
                        model=model_id,
                        provider_id=provider_id,
                        api_key=credential.api_key,
                        base_url=credential.base_url,
                        facts=clamped_facts,
                    )
            except ValueError:
                logger.warning("Skipping invalid decision backend %s/%s", provider_id, model_id)
                continue

    if custom_providers_with_models is not None:
        decision_endpoints = frozenset(CUSTOM_ENDPOINT_KEYS_BY_MEDIA_TYPE.get("decision", ()))
        providers = {p.id: p for p, _ in custom_providers_with_models}
        decision_rows = sorted(
            (
                row
                for _, models in custom_providers_with_models
                for row in models
                if row.is_enabled and row.endpoint in decision_endpoints
            ),
            key=lambda r: r.id,
        )
    else:
        repo = CustomProviderRepository(session)
        providers = {p.id: p for p in await repo.list_providers()}
        decision_rows = await repo.list_enabled_models_by_media_type("decision")

    for row in decision_rows:
        provider = providers.get(row.provider_id)
        if not provider or not provider.base_url.strip() or not provider.api_key.strip():
            continue
        if model_lifecycle(row, "decision").discontinued:
            continue
        try:
            spec = get_endpoint_spec(row.endpoint)
            connection = ProviderConnectionSnapshot(
                provider.id,
                provider.provider_id,
                provider.base_url,
                provider.api_key,
                row.entry_binding,
                row.capability_overrides,
            )
            backend = spec.build_backend(
                connection, row.model_id, effective_path_overrides(row.path_overrides, spec.requests)
            )
            if not isinstance(backend, DecisionBackend):
                raise ValueError(f"Expected a decision endpoint: {row.endpoint}")
        except ValueError:
            logger.warning("Skipping invalid decision backend %s/%s", provider.provider_id, row.model_id)
            continue
        target = EffectiveDecisionTarget(
            provider.provider_id, row.model_id, row.endpoint, backend.facts, _transport_id(backend.base_url)
        )
        backends[target] = backend
    return backends
