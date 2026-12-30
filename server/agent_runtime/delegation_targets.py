"""Selectable child routes from the same user-scoped catalog as the session picker."""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from arcreel_catalog_core import ReasoningEffort
from lib.agent.permissions import PermissionMode
from lib.agent.protocols import AgentCredentialType, WireProtocol
from lib.agent.session_config import (
    AgentModelOptions,
    AgentSessionConfig,
    InvalidAgentSelectionError,
    ResolvedRuntimeSource,
)
from server.agent_runtime.driver import DriverRegistry, EngineCapabilities
from server.agent_runtime.models import SessionMeta


class DelegateTaskTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True, str_min_length=1)

    agent_id: int | None = Field(default=None, gt=0)
    provider_id: str | None = None
    credential_type: AgentCredentialType | None = None
    credential_id: int | None = Field(default=None, gt=0)
    wire_protocol: WireProtocol | None = None
    engine_kind: str | None = None
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = None


@dataclass(frozen=True, slots=True)
class DelegatedRuntime:
    source: ResolvedRuntimeSource
    capabilities: EngineCapabilities
    reasoning_effort: ReasoningEffort | None
    explicit_cli_path: str | None


def capability_listing(
    parent: SessionMeta,
    mode: PermissionMode,
    options: AgentModelOptions,
    drivers: DriverRegistry,
    search: str | None,
) -> dict[str, Any]:
    query = (search or "").strip().casefold()
    agents: list[dict[str, Any]] = []
    providers: list[dict[str, Any]] = []
    truncated = False

    def add(rows: list[dict[str, Any]], models: list[str], engine_kind: str, **fields: Any) -> None:
        nonlocal truncated
        if query and not any(query in str(value).casefold() for value in (engine_kind, *fields.values())):
            models = [model for model in models if query in model.casefold()]
            if not models:
                return
        if len(rows) >= 12:
            truncated = True
            return
        truncated |= len(models) > 12
        rows.append(
            dict(
                fields,
                engine_kind=engine_kind,
                models=models[:12],
                supported_permission_modes=drivers.require(engine_kind).capabilities.supported_permission_modes,
            )
        )

    for option in options.agents:
        if option.health_status == "ready":
            agent = option.agent
            add(
                agents,
                list(option.eligible_models),
                agent.engine_kind,
                agent_id=agent.id,
                name=agent.display_name,
                health_status=option.health_status,
            )
    for group in options.provider_groups:
        routes: dict[tuple[str, str], list[str]] = {}
        for model in group.models:
            for route in model.all_routes:
                routes.setdefault((route.engine_kind, route.wire_protocol), []).append(model.model_id)
        for (engine, protocol), models in routes.items():
            add(
                providers,
                models,
                engine,
                provider_id=group.provider_id,
                credential_type=group.credential_type,
                credential_id=group.credential_id,
                wire_protocol=protocol,
            )
    inherited = parent.model_dump(
        include={"source_kind", "engine_kind", "agent_id", "provider_id", "model", "reasoning_effort"}
    )
    return {
        "inherited": {**inherited, "permission_mode": mode},
        "agents": agents,
        "providers": providers,
        "truncated": truncated,
    }


def select_child_config(
    parent: SessionMeta, target: DelegateTaskTarget, options: AgentModelOptions
) -> AgentSessionConfig:
    if target.agent_id is not None and target.provider_id is not None:
        raise InvalidAgentSelectionError("Choose agent_id or provider_id, not both")
    agent_id = None if target.provider_id else target.agent_id or parent.agent_id
    same = (
        agent_id == parent.agent_id
        and target.provider_id in (None, parent.provider_id)
        and target.credential_id in (None, parent.credential_id)
    )
    provider = target.provider_id or (parent.provider_id if agent_id == parent.agent_id else None)
    model = target.model or (parent.model if same else None)
    engine = target.engine_kind or (parent.engine_kind if same else None)
    protocol = target.wire_protocol or (parent.wire_protocol if same and engine == parent.engine_kind else None)
    effort = target.reasoning_effort or (parent.reasoning_effort if same else None)
    if agent_id is not None:
        option = next((o for o in options.agents if o.agent.id == agent_id), None)
        if option is None or option.health_status != "ready":
            raise InvalidAgentSelectionError(f"Agent {agent_id} is unavailable")
        agent = option.agent
        if engine and engine != agent.engine_kind:
            raise InvalidAgentSelectionError(f"Agent {agent_id} requires engine {agent.engine_kind}")
        if protocol and agent.wire_protocol and protocol != agent.wire_protocol:
            raise InvalidAgentSelectionError(f"Agent {agent_id} requires protocol {agent.wire_protocol}")
        if same and provider != agent.provider_id:
            raise InvalidAgentSelectionError("Parent Agent binding changed")
        provider, engine = agent.provider_id, agent.engine_kind
        protocol = protocol or agent.wire_protocol
        if model and option.eligible_models and model not in option.eligible_models:
            raise InvalidAgentSelectionError(f"Model {model!r} is unavailable on Agent {agent_id}")
        if not model and option.eligible_models and not same:
            model = option.eligible_models[0]

    if not provider:
        if protocol or target.credential_type or target.credential_id or (same and engine != parent.engine_kind):
            raise InvalidAgentSelectionError("Choose an available agent_id or provider_id for this route")
        return AgentSessionConfig(agent_id=agent_id, engine_kind=engine, model=model, reasoning_effort=effort)

    group = next((g for g in options.provider_groups if g.provider_id == provider), None)
    if (
        group is None
        or target.credential_type not in (None, group.credential_type)
        or target.credential_id not in (None, group.credential_id)
    ):
        raise InvalidAgentSelectionError(f"Provider {provider!r} or its credential is unavailable")
    for candidate in group.models:
        if model and candidate.model_id != model:
            continue
        for route in candidate.all_routes:
            if (engine and engine != route.engine_kind) or (protocol and protocol != route.wire_protocol):
                continue
            return AgentSessionConfig(
                source_kind="provider",
                agent_id=agent_id,
                provider_id=provider,
                credential_type=group.credential_type,
                credential_id=parent.credential_id if same else group.credential_id,
                state_namespace=parent.state_namespace if same else None,
                wire_protocol=route.wire_protocol,
                engine_kind=route.engine_kind,
                model=candidate.model_id,
                reasoning_effort=effort,
            )
    raise InvalidAgentSelectionError(f"No enabled route for {provider!r}, model {model!r}, engine {engine!r}")
