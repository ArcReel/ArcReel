"""Server-owned registry for explicitly selected local image agents."""

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from lib.backends.generation_type_buckets import image_bucket_fit
from lib.backends.providers import agent_provider_id, parse_agent_provider_id
from lib.config.recommended_models import needs_default_model_seed, seed_default_model_if_empty
from lib.config.repository import SystemSettingRepository
from lib.config.resolver import ProviderModel
from lib.db.models.agent import Agent
from lib.db.repositories.agent_repo import AgentRepository
from lib.video_runtime.image_assembly import AgentImageSpec
from lib.video_runtime.image_resolution import ImageGenerationType
from server.agent_runtime.cli_manager import get_explicit_cli_paths_from_settings

from .antigravity import AntigravityImageAdapter
from .backend import AgentImageBackend
from .base import AgentImageAdapter, AgentImageUnavailableError
from .codex import CodexImageAdapter

if TYPE_CHECKING:
    from server.services.model_candidates import ModelCandidate

codex_images = CodexImageAdapter()
antigravity_images = AntigravityImageAdapter()
AGENT_IMAGE_ADAPTERS: tuple[AgentImageAdapter, ...] = (codex_images, antigravity_images)


def invalidate_agent_image_adapters() -> None:
    for adapter in AGENT_IMAGE_ADAPTERS:
        adapter.invalidate()


def get_adapter_for_agent(agent: Agent) -> AgentImageAdapter | None:
    return next((a for a in AGENT_IMAGE_ADAPTERS if a.supports_agent(agent)), None)


async def seed_agent_image_default_if_empty(session: AsyncSession, agent_id: int) -> bool:
    """Seed global default_image_backend when a saved subscription image Agent is available and empty."""
    if not await needs_default_model_seed(session, "image"):
        return False
    row = await AgentRepository(session).get(agent_id)
    connections = await _connections(session, [row] if row else [])
    if not connections:
        return False
    agent, adapter = connections[0]
    descriptors = adapter.models_for_agent(agent)
    if not descriptors:
        return False
    adapter.invalidate()
    if not await adapter.check_available(agent):
        return False
    return await seed_default_model_if_empty(session, "image", agent_provider_id(agent.id), descriptors[0].model_id)


async def _connections(session: AsyncSession, agents: list[Agent]) -> list[tuple[Agent, AgentImageAdapter]]:
    paths = None
    connections = []
    for agent in agents:
        adapter = get_adapter_for_agent(agent)
        if adapter is None:
            continue
        if not agent.cli_path and paths is None:
            paths = get_explicit_cli_paths_from_settings(
                await SystemSettingRepository(session).get_prefixed("agent_cli_path_")
            )
        # The backend outlives the session. Freeze the selected CLI and account without mutating ORM rows.
        connection = Agent(
            id=agent.id,
            user_id=agent.user_id,
            engine_kind=agent.engine_kind,
            source_kind=agent.source_kind,
            billing_mode=agent.billing_mode,
            cli_path=agent.cli_path or (paths or {}).get(agent.engine_kind),
            state_dir=agent.state_dir,
            account_ref=agent.account_ref,
            plan_tier=agent.plan_tier,
            preset_id=agent.preset_id,
            display_name=agent.display_name,
        )
        connections.append((connection, adapter))
    return connections


async def list_agent_image_candidates(
    session: AsyncSession,
    locale: str,
    *,
    agents: Sequence[Agent] | None = None,
) -> tuple[list[ModelCandidate], dict[str, str]]:
    from server.services.model_candidates import ModelCandidate

    agent_rows = list(agents) if agents is not None else await AgentRepository(session).list_for_user()
    connections = await _connections(session, agent_rows)
    ready = await asyncio.gather(*(adapter.check_available(agent) for agent, adapter in connections))
    candidates = []
    names = {}
    for (agent, adapter), available in zip(connections, ready, strict=True):
        if not available:
            continue
        provider = agent_provider_id(agent.id)
        for descriptor in adapter.models_for_agent(agent):
            names[provider] = f"Agent · {agent.display_name}"
            candidates.append(
                ModelCandidate(
                    option=f"{provider}/{descriptor.model_id}",
                    media_type="image",
                    display_name=descriptor.display_name,
                    fit=image_bucket_fit(descriptor.capability_snapshot(provider)),
                )
            )
    return candidates, names


async def resolve_agent_image_spec(
    session: AsyncSession, selected: ProviderModel, bucket: ImageGenerationType
) -> AgentImageSpec:
    row = await AgentRepository(session).get(parse_agent_provider_id(selected.provider_id))
    connections = await _connections(session, [row] if row else [])
    if not connections:
        raise AgentImageUnavailableError(selected.provider_id)
    agent, adapter = connections[0]
    descriptor = next(
        (
            d
            for d in adapter.models_for_agent(agent)
            if d.model_id == selected.model_id and bucket in d.supported_buckets
        ),
        None,
    )
    if descriptor is None or not await adapter.check_available(agent):
        raise AgentImageUnavailableError(selected.provider_id)
    return AgentImageSpec(
        snapshot=descriptor.capability_snapshot(selected.provider_id),
        agent_id=agent.id,
        engine_kind=agent.engine_kind,
        build_backend=lambda: AgentImageBackend(agent, adapter, descriptor),
        cache_fingerprint=(
            agent.cli_path,
            agent.state_dir,
            agent.account_ref,
            agent.plan_tier,
            agent.source_kind,
            agent.engine_kind,
            agent.preset_id,
        ),
    )
