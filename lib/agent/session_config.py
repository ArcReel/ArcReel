"""ArcReel Agent session configuration, capability evaluation, and new-session defaults."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import REASONING_EFFORTS, ReasoningEffort, TextFacts
from lib.agent.credential_tiers import agent_pricing, tier_models
from lib.agent.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionMode,
    normalize_permission_mode,
)
from lib.catalog import query as catalog
from lib.config.repository import SystemSettingRepository
from lib.db.models.agent_connection import AgentConnection
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository

DEFAULT_CONNECTION_SETTING_KEY = "agent_default_connection_id"
DEFAULT_MODEL_SETTING_KEY = "agent_default_model"
DEFAULT_REASONING_EFFORT_SETTING_KEY = "agent_default_reasoning_effort"
DEFAULT_PERMISSION_MODE_SETTING_KEY = "agent_default_permission_mode"

AgentEffortArg = Literal["low", "medium", "high", "xhigh", "max"]


class MissingAgentConnectionError(RuntimeError):
    """Session references an agent connection that has been deleted."""

    def __init__(self, connection_id: int) -> None:
        self.connection_id = connection_id
        super().__init__(f"agent connection {connection_id} not found")


class InvalidAgentConnectionSelectionError(ValueError):
    """Attempted to unbind connection_id when connections exist."""


class CrossEngineSwitchUnsupportedError(ValueError):
    """In-session switching across different engine kinds is not supported in 1.0.0-rc."""

    def __init__(self, *, current_engine: str, target_engine: str) -> None:
        self.current_engine = current_engine
        self.target_engine = target_engine
        super().__init__(
            f"cannot switch an active session from engine {current_engine!r} to {target_engine!r}; "
            "start a new session for another engine"
        )


class InvalidAgentReasoningEffortError(ValueError):
    """Reasoning effort value is not one of the canonical levels."""

    def __init__(self, value: str) -> None:
        self.value = value
        super().__init__(f"invalid reasoning effort: {value!r}")


class UnsupportedAgentReasoningEffortError(ValueError):
    """Known model does not support the requested explicit reasoning effort."""

    def __init__(self, *, effort: str, model: str, allowed: tuple[ReasoningEffort, ...]) -> None:
        self.effort = effort
        self.model = model
        self.allowed = allowed
        super().__init__(f"model {model!r} does not support reasoning effort {effort!r}")


@dataclass(frozen=True)
class AgentModelCapability:
    """Reasoning effort capability evaluation for an agent's main model."""

    effective_model: str | None
    entry_display_name: str | None
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: tuple[ReasoningEffort, ...]

    @property
    def hide_reasoning_effort(self) -> bool:
        return self.reasoning_efforts_known and len(self.allowed_reasoning_efforts) == 0


@dataclass(frozen=True)
class AgentSessionConfig:
    """Runtime configuration tuple for an agent session."""

    connection_id: int | None = None
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = None
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE

    @property
    def is_uninitialized(self) -> bool:
        return self.connection_id is None and self.model is None and self.reasoning_effort is None


@dataclass(frozen=True)
class ResolvedAgentSwitch:
    """Validated target configuration for a session switch or new session."""

    config: AgentSessionConfig
    capability: AgentModelCapability
    connection: AgentConnection | None
    reasoning_effort_reset: bool = False
    reasoning_effort_reset_from: ReasoningEffort | None = None


def normalize_agent_reasoning_effort(raw: str | None) -> ReasoningEffort | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned not in REASONING_EFFORTS:
        raise InvalidAgentReasoningEffortError(cleaned)
    return cast(ReasoningEffort, cleaned)


def claude_reasoning_cli_args(
    effort: ReasoningEffort | None,
) -> tuple[dict[str, str] | None, AgentEffortArg | None]:
    """Map canonical reasoning effort to Claude CLI ``(thinking, effort)`` parameters."""
    if effort is None:
        return None, None
    if effort == "off":
        return {"type": "disabled"}, None
    return None, cast(AgentEffortArg, effort)


def effective_main_model(
    connection: AgentConnection | None,
    model: str | None,
    settings: Mapping[str, str],
) -> str | None:
    explicit = (model or "").strip()
    if explicit:
        return explicit
    if connection is not None:
        return tier_models(connection, settings)["model"] or None
    return settings.get("anthropic_model", "").strip() or None


def evaluate_agent_model_capability(
    connection: AgentConnection | None,
    model: str | None,
    settings: Mapping[str, str],
) -> AgentModelCapability:
    effective = effective_main_model(connection, model, settings)
    if not effective:
        return AgentModelCapability(
            effective_model=None,
            entry_display_name=None,
            reasoning_efforts_known=False,
            allowed_reasoning_efforts=REASONING_EFFORTS,
        )

    binding_ref = agent_pricing(connection, settings).entry_binding_for(effective) if connection is not None else None
    entry = catalog.find_entry(
        effective,
        media_type="text",
        binding=catalog.binding_key(binding_ref, "text") if binding_ref else None,
    )
    if entry is None or not isinstance(entry.facts, TextFacts) or entry.facts.reasoning_efforts is None:
        return AgentModelCapability(
            effective_model=effective,
            entry_display_name=entry.display_name if entry is not None else None,
            reasoning_efforts_known=False,
            allowed_reasoning_efforts=REASONING_EFFORTS,
        )
    allowed = cast(
        tuple[ReasoningEffort, ...],
        tuple(level for level in entry.facts.reasoning_efforts if level in REASONING_EFFORTS),
    )
    return AgentModelCapability(
        effective_model=effective,
        entry_display_name=entry.display_name,
        reasoning_efforts_known=True,
        allowed_reasoning_efforts=allowed,
    )


def _parse_int_setting(raw: str) -> int | None:
    text = raw.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _safe_reasoning_effort(raw: str) -> ReasoningEffort | None:
    text = raw.strip()
    if text in REASONING_EFFORTS:
        return cast(ReasoningEffort, text)
    return None


def _safe_permission_mode(raw: str) -> PermissionMode:
    try:
        return normalize_permission_mode(raw, default=DEFAULT_PERMISSION_MODE)
    except ValueError:
        return DEFAULT_PERMISSION_MODE


async def resolve_agent_session_defaults(
    session: AsyncSession,
) -> tuple[AgentSessionConfig, AgentModelCapability, AgentConnection | None]:
    settings = await SystemSettingRepository(session).get_all()
    conn_repo = AgentConnectionRepository(session)

    saved_conn_id = _parse_int_setting(settings.get(DEFAULT_CONNECTION_SETTING_KEY, ""))
    saved_model = settings.get(DEFAULT_MODEL_SETTING_KEY, "").strip() or None
    saved_effort = _safe_reasoning_effort(settings.get(DEFAULT_REASONING_EFFORT_SETTING_KEY, ""))
    saved_permission = _safe_permission_mode(settings.get(DEFAULT_PERMISSION_MODE_SETTING_KEY, ""))

    conn: AgentConnection | None = None
    model: str | None = None
    effort: ReasoningEffort | None = saved_effort

    if saved_conn_id is not None:
        conn = await conn_repo.get(saved_conn_id)
        if conn is not None:
            model = saved_model or (tier_models(conn, settings)["model"] or None)
        else:
            conn = await conn_repo.get_active()
            model = (tier_models(conn, settings)["model"] or None) if conn is not None else None
    else:
        conn = await conn_repo.get_active()
        if conn is not None:
            model = saved_model or (tier_models(conn, settings)["model"] or None)
        else:
            model = saved_model or (settings.get("anthropic_model", "").strip() or None)

    cap = evaluate_agent_model_capability(conn, model, settings)
    if effort is not None and cap.reasoning_efforts_known and effort not in cap.allowed_reasoning_efforts:
        effort = None

    config = AgentSessionConfig(
        connection_id=conn.id if conn is not None else None,
        model=model,
        reasoning_effort=effort,
        permission_mode=saved_permission,
    )
    return config, cap, conn


async def save_agent_session_defaults(session: AsyncSession, config: AgentSessionConfig) -> None:
    repo = SystemSettingRepository(session)
    await repo.upsert(
        DEFAULT_CONNECTION_SETTING_KEY,
        str(config.connection_id) if config.connection_id is not None else "",
    )
    await repo.upsert(DEFAULT_MODEL_SETTING_KEY, (config.model or "").strip())
    await repo.upsert(DEFAULT_REASONING_EFFORT_SETTING_KEY, config.reasoning_effort or "")
    await repo.upsert(DEFAULT_PERMISSION_MODE_SETTING_KEY, config.permission_mode)


async def clear_agent_session_defaults(session: AsyncSession) -> None:
    repo = SystemSettingRepository(session)
    await repo.upsert(DEFAULT_CONNECTION_SETTING_KEY, "")
    await repo.upsert(DEFAULT_MODEL_SETTING_KEY, "")
    await repo.upsert(DEFAULT_REASONING_EFFORT_SETTING_KEY, "")


async def resolve_switch_target(
    session: AsyncSession,
    current: AgentSessionConfig,
    *,
    current_engine_kind: str | None = None,
    connection_id_provided: bool = False,
    connection_id: int | None = None,
    model_provided: bool = False,
    model: str | None = None,
    reasoning_effort_provided: bool = False,
    reasoning_effort: str | None = None,
    permission_mode_provided: bool = False,
    permission_mode: str | None = None,
) -> ResolvedAgentSwitch:
    settings = await SystemSettingRepository(session).get_all()
    conn_repo = AgentConnectionRepository(session)

    if connection_id_provided:
        if connection_id is None:
            if current.connection_id is not None or await conn_repo.get_active() is not None:
                raise InvalidAgentConnectionSelectionError("connection_id cannot be null when agent connections exist")
            target_conn_id = None
        else:
            target_conn_id = connection_id
    else:
        target_conn_id = current.connection_id
        if target_conn_id is None:
            active = await conn_repo.get_active()
            if active is not None:
                target_conn_id = active.id

    conn: AgentConnection | None = None
    if target_conn_id is not None:
        conn = await conn_repo.get(target_conn_id)
        if conn is None:
            raise MissingAgentConnectionError(target_conn_id)

    if (
        current_engine_kind is not None
        and conn is not None
        and current_engine_kind != "legacy_sdk"
        and conn.engine_kind != current_engine_kind
    ):
        raise CrossEngineSwitchUnsupportedError(
            current_engine=current_engine_kind,
            target_engine=conn.engine_kind,
        )

    conn_changed = target_conn_id != current.connection_id

    if model_provided:
        cleaned_model = (model or "").strip() or None
        if cleaned_model is None and conn is not None:
            target_model = tier_models(conn, settings)["model"] or None
        else:
            target_model = cleaned_model
    elif conn_changed and (connection_id_provided or current.model is None):
        target_model = (tier_models(conn, settings)["model"] or None) if conn is not None else None
    else:
        target_model = current.model

    model_changed = target_model != current.model

    if reasoning_effort_provided:
        target_effort = normalize_agent_reasoning_effort(reasoning_effort)
    else:
        target_effort = current.reasoning_effort

    if permission_mode_provided:
        target_permission = normalize_permission_mode(permission_mode, default=current.permission_mode)
    else:
        target_permission = current.permission_mode

    cap = evaluate_agent_model_capability(conn, target_model, settings)
    reset = False
    reset_from: ReasoningEffort | None = None

    if target_effort is not None and cap.reasoning_efforts_known and target_effort not in cap.allowed_reasoning_efforts:
        if conn_changed or model_changed or not reasoning_effort_provided:
            reset = True
            reset_from = target_effort
            target_effort = None
        else:
            raise UnsupportedAgentReasoningEffortError(
                effort=target_effort,
                model=cap.effective_model or "",
                allowed=cap.allowed_reasoning_efforts,
            )

    return ResolvedAgentSwitch(
        config=AgentSessionConfig(
            connection_id=target_conn_id,
            model=target_model,
            reasoning_effort=target_effort,
            permission_mode=target_permission,
        ),
        capability=cap,
        connection=conn,
        reasoning_effort_reset=reset,
        reasoning_effort_reset_from=reset_from,
    )
