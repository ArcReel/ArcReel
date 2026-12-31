import asyncio
import hashlib
import logging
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


async def decision_backends(session: AsyncSession) -> dict[EffectiveDecisionTarget, DecisionBackend]:
    backends: dict[EffectiveDecisionTarget, DecisionBackend] = {}
    credentials = await CredentialRepository(session).get_active_credentials_bulk()
    disabled = {
        (row.provider_id, row.model_id)
        for row in await BuiltinProviderModelRepository(session).list_all()
        if not row.enabled
    }
    for provider_id, credential in credentials.items():
        for view in catalog.provider_models(provider_id):
            facts = view.model.decision
            if facts is None or view.lifecycle.discontinued or (provider_id, view.model_id) in disabled:
                continue
            try:
                endpoint = builtin_model_endpoint(provider_id, "decision", view.model_id)
                clamped_facts = clamp_decision_facts(facts, endpoint)
                target = EffectiveDecisionTarget(
                    provider_id, view.model_id, endpoint, clamped_facts, _transport_id(credential.base_url)
                )
                if endpoint == "gemini-vertex-decisions":
                    path = await asyncio.to_thread(credential.credentials_file)
                    if path and await asyncio.to_thread(Path(path).is_file):
                        backends[target] = VertexDecisionBackend(
                            model=view.model_id,
                            credentials_path=path,
                            base_url=credential.base_url,
                            facts=clamped_facts,
                        )
                elif credential.api_key and credential.api_key.strip():
                    backends[target] = create_backend(
                        endpoint,
                        model=view.model_id,
                        provider_id=provider_id,
                        api_key=credential.api_key,
                        base_url=credential.base_url,
                        facts=clamped_facts,
                    )
            except ValueError:
                logger.warning("Skipping invalid decision backend %s/%s", provider_id, view.model_id)
                continue

    repo = CustomProviderRepository(session)
    providers = {p.id: p for p in await repo.list_providers()}
    for row in await repo.list_enabled_models_by_media_type("decision"):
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
