"""Multi-engine AgentEngineDriver contract, capability matrix, and driver registry."""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from arcreel_catalog_core import ReasoningEffort
from lib.agent.permissions import (
    DEFAULT_PERMISSION_MODE,
    ApprovalCategory,
    ApprovalDecision,
    PermissionMode,
    PermissionModeUnsupportedError,
    permission_fallback_reason,
    resolve_effective_permission_mode,
)
from lib.agent.pricing import AgentPricing, UpstreamApiBinding
from lib.i18n import DEFAULT_LOCALE

if TYPE_CHECKING:
    from lib.db.models.agent import Agent
    from lib.mcp_registry.models import ResolvedMcpServer
    from server.agent_runtime.auth_probe_cache import AuthProbeCache


class EngineError(RuntimeError):
    """Base error raised by an AgentEngineDriver."""


class EngineCLINotFoundError(EngineError):
    """Engine CLI executable could not be located."""


class EngineConnectionError(EngineError):
    """Failed to connect to or initialize an engine session."""


class EngineCLIVersionUnknownError(EngineConnectionError):
    """The CLI did not report a version required to configure the session."""


class EngineInputNotSentError(EngineConnectionError):
    """Input failed before any byte reached the engine transport."""


class SkillUnavailableError(EngineInputNotSentError):
    """The live engine cannot expand the selected skill."""


class EngineProcessError(EngineError):
    """Engine subprocess exited unexpectedly."""

    def __init__(self, message: str, *, exit_code: int | None = None, stderr: str = "") -> None:
        self.exit_code = exit_code
        self.stderr = stderr
        super().__init__(message)


class EngineAccountMismatchError(EngineError):
    """Host/connection OAuth account identity changed since the session was created."""

    def __init__(self, *, expected_account_ref: str, actual_account_ref: str | None) -> None:
        self.expected_account_ref = expected_account_ref
        self.actual_account_ref = actual_account_ref
        super().__init__(
            f"session account identity mismatch: expected {expected_account_ref!r}, got {actual_account_ref!r}"
        )


class CapabilityUnsupportedError(EngineError):
    """Engine does not support a requested session operation declared in ``EngineCapabilities``."""

    def __init__(self, capability: str, *, engine_kind: str) -> None:
        self.capability = capability
        self.engine_kind = engine_kind
        super().__init__(f"agent engine {engine_kind!r} does not support capability {capability!r}")


def _default_permission_modes() -> list[PermissionMode]:
    return ["approval-required", "auto-accept-edits", "auto", "full-access"]


class EngineCapabilities(BaseModel):
    """Explicit observable capability matrix declared by each engine driver."""

    engine_kind: str
    supported_permission_modes: list[PermissionMode] = Field(default_factory=_default_permission_modes)
    native_auto: bool = False
    enforces_approval_required: bool = True
    supports_input_receipt: bool = True
    supports_steer: bool = False
    supports_interrupt: bool = True
    supports_cold_resume: bool = True
    supports_native_fork: bool = True
    supports_questions: bool = True
    supports_approvals: bool = True
    supports_hot_model_switch: bool = True
    supports_hot_effort_switch: bool = False
    native_reasoning_efforts: dict[ReasoningEffort, str] | None = None
    supports_context_usage: bool = True
    usage_reporting: Literal["per_request", "per_turn", "unavailable"] = "per_request"
    supports_account_limits: bool = False
    root_prohibits_full_access: bool = False

    def fallback_reason(self, requested: PermissionMode, effective: PermissionMode) -> str | None:
        return permission_fallback_reason(
            requested,
            effective,
            root_prohibits_full_access=self.root_prohibits_full_access,
        )

    def resolve_permission_mode(self, requested: PermissionMode) -> PermissionMode:
        return resolve_effective_permission_mode(
            requested,
            engine_kind=self.engine_kind,
            supported_modes=self.supported_permission_modes,
            enforces_approval_required=self.enforces_approval_required,
        )

    def without_permission_mode(self, rejected: PermissionMode) -> EngineCapabilities:
        """Keep negotiated capabilities consistent after a driver rejects a mode."""
        supported = [mode for mode in self.supported_permission_modes if mode != rejected]
        return self.model_copy(
            update={
                "supported_permission_modes": supported,
                "native_auto": self.native_auto and "auto" in supported,
            }
        )

    def display_permission_mode(self, configured: PermissionMode) -> PermissionMode:
        """Preview a safe downgrade while keeping unstartable configurations readable."""
        try:
            return self.resolve_permission_mode(configured)
        except PermissionModeUnsupportedError:
            return configured


class ApprovalRequest(BaseModel):
    """Unified approval prompt delivered to the owning session."""

    approval_id: str
    loopback: bool = Field(default=False, exclude=True)
    delegated_session_id: str | None = None
    parent_tool_use_id: str | None = None
    session_id: str
    category: ApprovalCategory
    tool_name: str
    title: str = ""
    description: str = ""
    tool_input: dict[str, Any] = Field(default_factory=dict)
    blocked_path: str | None = None
    decision_reason: str | None = None
    tool_use_id: str | None = None
    created_at: str = ""
    estimate_request: dict[str, Any] | None = None
    """付费生成审批用来报价的生成请求，与 POST generation/estimate 同形；无法对应时为空，价格显示未知。"""


class ApprovalResolution(BaseModel):
    """User's resolution for a pending approval request."""

    decision: ApprovalDecision
    feedback: str | None = None


@dataclass(frozen=True, slots=True)
class InputReceipt:
    """Explicit acknowledgement returned by an engine when accepting a user/wakeup turn."""

    message_uuid: str
    accepted_by_engine: bool
    queued: bool = False


class AccountLimitWindow(BaseModel):
    """Account-level quota / rate-limit window for subscription usage views."""

    window_id: str
    label: str
    utilization_percent: float | None = None
    resets_at: str | None = None
    status: Literal["ok", "warning", "limited", "unknown"] = "unknown"
    account_ref: str | None = None


class EngineAuthProbe(BaseModel):
    """Detected CLI installation and subscription OAuth login status for an engine."""

    engine_kind: str
    cli_installed: bool
    cli_path: str | None = None
    cli_version: str | None = None
    logged_in: bool = False
    supports_image_generation: bool | None = None
    auth_status: Literal["authenticated", "unauthenticated", "unchecked"] | None = None
    auth_method: str | None = None
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    state_dir: str | None = None
    limits: list[AccountLimitWindow] = Field(default_factory=list)
    available_models: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def default_auth_status(self) -> Self:
        if self.auth_status is None:
            self.auth_status = "authenticated" if self.logged_in else "unauthenticated"
        return self


class OAuthInteraction(BaseModel):
    kind: Literal["device_code", "paste_code", "paste_callback_url", "browser_only"]
    authorize_url: str | None = None
    user_code: str | None = None


class OAuthLoginStart(BaseModel):
    """State snapshot of an official CLI OAuth subscription login flow."""

    login_id: str
    engine_kind: str
    mode: Literal["browser", "remote_callback"]
    status: Literal["pending", "verifying", "completed", "failed"]
    interaction: OAuthInteraction | None = None
    status_message: str | None = None
    authorize_url: str | None = None
    user_code: str | None = None
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    error: str | None = None


async def _deny_probe_approval(_: ApprovalRequest) -> ApprovalResolution:
    return ApprovalResolution(decision="deny")


async def _decline_probe_question(_: dict) -> dict[str, str]:
    return {}


@dataclass
class EngineSessionSpec:
    """Complete self-contained specification handed to an ``AgentEngineDriver`` to open a session."""

    session_id: str
    project_name: str
    project_cwd: Path
    data_root: Path
    user_id: str
    role: Literal["main", "general", "probe", "image_gen"] = "main"
    connection: Agent | None = None
    api_binding: UpstreamApiBinding | None = None
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = None
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE
    locale: str = DEFAULT_LOCALE
    mcp_url: str | None = None
    mcp_bearer_token: str | None = None
    mcp_servers: tuple[ResolvedMcpServer, ...] = ()
    explicit_cli_path: str | None = None
    resume_thread_id: str | None = None
    fork_from_thread_id: str | None = None
    fork_anchor_uuid: str | None = None
    verified_account_ref: str | None = None
    append_system_prompt: str = ""
    # Some engines only accept the system prompt at the first turn, long after open.
    deferred_system_prompt: Callable[[], str] | None = None
    deferred_runtime_context: Callable[[], str] | None = None
    max_turns: int | None = None
    env_overrides: dict[str, str] = field(default_factory=dict)
    pricing: AgentPricing = field(default_factory=AgentPricing)
    agent_id: int | None = None
    on_stderr: Callable[[str], None] | None = None
    on_question: Callable[[dict[str, Any]], Awaitable[dict[str, str]]] | None = None
    on_approval: Callable[[ApprovalRequest], Awaitable[ApprovalResolution]] | None = None

    def __post_init__(self) -> None:
        if self.role in ("probe", "image_gen"):
            self.mcp_servers = ()
            self.mcp_url = self.mcp_bearer_token = None
            self.permission_mode = "approval-required"
            self.max_turns = 1
            self.on_approval = _deny_probe_approval
            self.on_question = _decline_probe_question


class SkillReference(BaseModel):
    """UTF-16 offsets in the submitted text, as used by textarea selections."""

    model_config = ConfigDict(extra="forbid", strict=True)
    skill_id: str = Field(min_length=1, max_length=128)
    start: int = Field(ge=0)
    end: int = Field(gt=0)


@dataclass(frozen=True, slots=True)
class SkillInvocation:
    name: str
    native_name: str
    start: int
    end: int
    path: str
    activation: Literal["activate_skill", "read_file"] | None = None


class EngineSessionHandle(Protocol):
    """Live session handle owned by ``SessionManager``."""

    @property
    def engine_thread_id(self) -> str | None: ...

    @property
    def account_ref(self) -> str | None: ...

    @property
    def capabilities(self) -> EngineCapabilities: ...

    async def start(self) -> None: ...

    async def send_message(
        self,
        content: str | list[dict[str, Any]],
        *,
        message_uuid: str,
        priority: Literal["now"] | None = None,
        skills: tuple[SkillInvocation, ...] = (),
    ) -> InputReceipt: ...

    async def interrupt(self) -> None: ...

    async def set_model(self, model: str | None) -> None: ...

    async def set_reasoning_effort(self, effort: ReasoningEffort | None) -> None: ...

    async def set_permission_mode(self, mode: PermissionMode) -> None: ...

    async def get_context_usage(self) -> dict[str, Any] | None: ...

    def events(self) -> AsyncIterator[dict[str, Any]]: ...

    async def close(self, *, interrupt_first: bool = False) -> None: ...


class AgentEngineDriver(Protocol):
    """Unified multi-engine runtime driver abstraction."""

    @property
    def engine_kind(self) -> str: ...

    @property
    def capabilities(self) -> EngineCapabilities: ...

    async def open_session(self, spec: EngineSessionSpec) -> EngineSessionHandle: ...

    async def probe_auth(
        self,
        *,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> EngineAuthProbe: ...

    async def start_oauth_login(
        self,
        *,
        mode: Literal["browser", "remote_callback"] = "browser",
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> OAuthLoginStart: ...

    async def poll_oauth_login(self, login_id: str) -> OAuthLoginStart: ...

    async def complete_oauth_callback(
        self,
        login_id: str,
        *,
        callback_url: str | None = None,
        code: str | None = None,
    ) -> OAuthLoginStart: ...

    async def get_account_limits(
        self,
        *,
        account_ref: str | None = None,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> list[AccountLimitWindow]: ...


class DriverRegistry:
    """Registry mapping ``engine_kind`` strings to concrete ``AgentEngineDriver`` instances."""

    def __init__(self, drivers: dict[str, AgentEngineDriver] | None = None) -> None:
        self._drivers: dict[str, AgentEngineDriver] = dict(drivers or {})
        self._auth_probe_cache: AuthProbeCache | None = None

    @property
    def auth_probe_cache(self) -> AuthProbeCache:
        if self._auth_probe_cache is None:
            from server.agent_runtime.auth_probe_cache import AuthProbeCache

            self._auth_probe_cache = AuthProbeCache()
        return self._auth_probe_cache

    def invalidate_auth_probe(self, engine_kind: str | None = None) -> None:
        if self._auth_probe_cache is not None:
            self._auth_probe_cache.invalidate(engine_kind)

    def register(self, driver: AgentEngineDriver) -> None:
        self._drivers[driver.engine_kind] = driver
        self.invalidate_auth_probe(driver.engine_kind)

    def get(self, engine_kind: str) -> AgentEngineDriver | None:
        return self._drivers.get(engine_kind)

    def require(self, engine_kind: str) -> AgentEngineDriver:
        driver = self._drivers.get(engine_kind)
        if driver is None:
            raise EngineConnectionError(f"agent engine {engine_kind!r} is not installed or enabled in this build")
        return driver

    def list_capabilities(self) -> list[EngineCapabilities]:
        return [driver.capabilities for driver in self._drivers.values()]

    @property
    def engine_kinds(self) -> frozenset[str]:
        return frozenset(self._drivers)


__all__ = [
    "AccountLimitWindow",
    "AgentEngineDriver",
    "ApprovalRequest",
    "ApprovalResolution",
    "CapabilityUnsupportedError",
    "DriverRegistry",
    "EngineAccountMismatchError",
    "EngineAuthProbe",
    "EngineCLINotFoundError",
    "EngineCLIVersionUnknownError",
    "EngineCapabilities",
    "EngineConnectionError",
    "EngineError",
    "EngineProcessError",
    "EngineSessionHandle",
    "EngineSessionSpec",
    "InputReceipt",
    "OAuthInteraction",
    "OAuthLoginStart",
]
