"""Agent runtime data models."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from arcreel_catalog_core import REASONING_EFFORTS, ReasoningEffort
from lib.agent.permissions import DEFAULT_PERMISSION_MODE, PermissionMode
from lib.agent.protocols import AgentCredentialType, AgentSourceKind, WireProtocol
from lib.db.base import DEFAULT_USER_ID
from server.agent_runtime.driver import EngineCapabilities

SessionStatus = Literal["idle", "running", "completed", "error", "interrupted", "closed"]
ContextUsageSource = Literal["sdk_context_usage", "main_turn_fallback"]


class ContextUsageSnapshot(BaseModel):
    """Single-source context window usage snapshot for an agent session."""

    source: ContextUsageSource
    model: str | None = None
    used_tokens: int = Field(ge=0)
    max_tokens: int | None = Field(default=None, gt=0)
    percentage: float | None = Field(default=None, ge=0.0, le=100.0)
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SubscriptionReady:
    """First event of a session message stream marking subscription establishment."""


@dataclass(frozen=True, slots=True)
class LiveMessage:
    """Live message broadcast after the subscription barrier."""

    message: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Heartbeat:
    """Periodic heartbeat emitted when no live messages arrive within idle_timeout."""


@dataclass(slots=True)
class InFlightInput:
    """Correlation for an in-flight command. Pending user inputs live in SessionInputs."""

    entry: dict[str, Any]
    cli_uuid: str
    client_key: str
    wakeup: bool = False
    logged: bool = False

    @property
    def id(self) -> str:
        return str(self.entry["uuid"])


SessionStreamEvent = SubscriptionReady | LiveMessage | Heartbeat


SessionAttention = Literal["approval", "question"]
"""驻留会话里等待用户处理的事项，审批优先；只在列表与项目事件中投影，不落库。"""


TurnOutcome = Literal["completed", "error", "interrupted"]


def turn_outcome(status: SessionStatus) -> TurnOutcome | None:
    return status if status in ("completed", "error", "interrupted") else None


class SessionState(BaseModel):
    """Independent runtime dimensions. Legacy status remains on the wire for older clients."""

    activity: Literal["idle", "running", "waiting"] = "idle"
    last_outcome: TurnOutcome | None = None
    process_status: Literal["detached", "starting", "resident"] = "detached"


class ActiveSession(SessionState):
    """大厅只读投影，不包含引擎配置、消息和凭据。"""

    id: str
    project_name: str
    episode_id: int | None
    title: str
    status: SessionStatus
    attention: SessionAttention | None
    updated_at: datetime


class SessionMeta(SessionState):
    """Session metadata persisted by ArcReel."""

    episode_id: int | None = None

    id: str
    project_name: str
    user_id: str = Field(default=DEFAULT_USER_ID, exclude=True)
    title: str = ""
    status: SessionStatus = "idle"
    superseded_by: str | None = None
    fork_parent_session_id: str | None = None
    fork_anchor_uuid: str | None = None
    source_kind: AgentSourceKind = "direct"
    engine_kind: str = "claude_code"
    agent_id: int | None = None
    provider_id: str | None = None
    credential_type: AgentCredentialType | None = None
    credential_id: int | None = None
    wire_protocol: WireProtocol | None = None
    state_namespace: str | None = None
    engine_thread_id: str | None = None
    account_ref: str | None = None
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE
    permission_fallback_reason: str | None = None
    archived_readonly: bool = False
    migration_status: str | None = None
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = None
    connection_missing: bool = False
    account_changed: bool = False
    capabilities: EngineCapabilities | None = None
    reasoning_efforts_known: bool = False
    allowed_reasoning_efforts: list[ReasoningEffort] = Field(default_factory=lambda: list(REASONING_EFFORTS))
    hide_reasoning_effort: bool = False
    context_usage: ContextUsageSnapshot | None = None
    attention: SessionAttention | None = None
    created_at: datetime
    updated_at: datetime

    def config_payload(self) -> dict[str, Any]:
        """Fields shared by initial SSE snapshots and driver renegotiation on resume."""
        return self.model_dump(
            mode="json",
            include={
                "source_kind",
                "engine_kind",
                "agent_id",
                "provider_id",
                "credential_type",
                "credential_id",
                "wire_protocol",
                "model",
                "reasoning_effort",
                "permission_mode",
                "permission_fallback_reason",
                "connection_missing",
                "account_changed",
                "archived_readonly",
                "capabilities",
                "reasoning_efforts_known",
                "allowed_reasoning_efforts",
                "hide_reasoning_effort",
            },
        )
