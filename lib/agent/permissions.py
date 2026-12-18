"""Multi-engine ordered permission model and unified approval contracts."""

from collections.abc import Collection
from typing import Literal, cast

PermissionMode = Literal["approval-required", "auto-accept-edits", "auto", "full-access"]
PERMISSION_MODES: tuple[PermissionMode, ...] = (
    "approval-required",
    "auto-accept-edits",
    "auto",
    "full-access",
)
DEFAULT_PERMISSION_MODE: PermissionMode = "auto"

_PERMISSION_RANK: dict[PermissionMode, int] = {mode: idx for idx, mode in enumerate(PERMISSION_MODES)}

ApprovalCategory = Literal[
    "command", "file_read", "file_write", "mcp_elicitation", "generic", "read_only", "edit", "generate", "destructive"
]
SESSION_ALLOWABLE_CATEGORIES: frozenset[ApprovalCategory] = frozenset({"edit", "file_write"})
APPROVAL_CATEGORIES: tuple[ApprovalCategory, ...] = (
    "command",
    "file_read",
    "file_write",
    "mcp_elicitation",
    "generic",
    "read_only",
    "edit",
    "generate",
    "destructive",
)

ApprovalDecision = Literal[
    "allow_once",
    "allow_session",
    "deny",
    "deny_with_feedback",
]
APPROVAL_DECISIONS: tuple[ApprovalDecision, ...] = (
    "allow_once",
    "allow_session",
    "deny",
    "deny_with_feedback",
)


class InvalidPermissionModeError(ValueError):
    """Requested permission mode is not one of the 4 canonical levels."""

    def __init__(self, value: str) -> None:
        self.value = value
        super().__init__(f"invalid permission mode: {value!r}")


class PermissionModeUnsupportedError(RuntimeError):
    """Engine cannot enforce the requested permission mode (fail-closed)."""

    def __init__(
        self,
        *,
        engine_kind: str,
        requested: PermissionMode,
        reason: str,
    ) -> None:
        self.engine_kind = engine_kind
        self.requested = requested
        self.reason = reason
        super().__init__(f"engine {engine_kind!r} cannot satisfy permission mode {requested!r}: {reason}")


def normalize_permission_mode(raw: str | None, *, default: PermissionMode = DEFAULT_PERMISSION_MODE) -> PermissionMode:
    """Normalize a raw permission mode string to one of the 4 canonical values."""
    if raw is None:
        return default
    cleaned = raw.strip()
    if not cleaned:
        return default
    if cleaned not in _PERMISSION_RANK:
        raise InvalidPermissionModeError(cleaned)
    return cast(PermissionMode, cleaned)


def permission_fallback_reason(
    requested: PermissionMode,
    effective: PermissionMode,
    *,
    root_prohibits_full_access: bool = False,
) -> str | None:
    if requested == effective:
        return None
    if requested == "full-access" and root_prohibits_full_access:
        return "root_prohibits_full_access"
    return "unsupported_mode"


def resolve_effective_permission_mode(
    requested: PermissionMode,
    *,
    engine_kind: str,
    supported_modes: Collection[PermissionMode],
    enforces_approval_required: bool,
) -> PermissionMode:
    """Resolve effective permission mode with safe downgrade and fail-closed ``approval-required``.

    - If ``requested == "approval-required"`` and the engine cannot enforce approval prompts,
      refuse startup immediately (fail-closed).
    - If ``requested`` is supported, return it directly.
    - Otherwise downgrade to the highest supported mode strictly safer (lower rank) than ``requested``.
      Never upgrade to a more permissive mode.
    """
    supported = frozenset(supported_modes)
    if requested == "approval-required":
        if not enforces_approval_required or "approval-required" not in supported:
            raise PermissionModeUnsupportedError(
                engine_kind=engine_kind,
                requested=requested,
                reason="engine does not enforce approval-required interception",
            )
        return "approval-required"

    if requested in supported:
        return requested

    req_rank = _PERMISSION_RANK[requested]
    safer_candidates: list[PermissionMode] = [
        mode
        for mode in PERMISSION_MODES
        if _PERMISSION_RANK[mode] < req_rank
        and mode in supported
        and (mode != "approval-required" or enforces_approval_required)
    ]
    if safer_candidates:
        return safer_candidates[-1]

    raise PermissionModeUnsupportedError(
        engine_kind=engine_kind,
        requested=requested,
        reason="no safer supported permission mode available",
    )


def classify_tool_approval_category(tool_name: str) -> ApprovalCategory:
    """Map an engine tool name into an engine approval category."""
    lower = tool_name.strip().lower()
    if lower in {"bash", "shell", "exec", "command", "run_command", "terminal", "powershell"}:
        return "command"
    if lower in {"read", "glob", "grep", "ls", "list_dir", "view_file", "read_file", "notebookread"}:
        return "file_read"
    if lower in {"write", "edit", "multiedit", "notebookedit", "write_file", "edit_file", "apply_patch"}:
        return "file_write"
    if lower.startswith("mcp__") or "elicitation" in lower:
        return "mcp_elicitation"
    return "generic"


__all__ = [
    "APPROVAL_CATEGORIES",
    "APPROVAL_DECISIONS",
    "DEFAULT_PERMISSION_MODE",
    "PERMISSION_MODES",
    "SESSION_ALLOWABLE_CATEGORIES",
    "ApprovalCategory",
    "ApprovalDecision",
    "InvalidPermissionModeError",
    "PermissionMode",
    "PermissionModeUnsupportedError",
    "classify_tool_approval_category",
    "normalize_permission_mode",
    "permission_fallback_reason",
    "resolve_effective_permission_mode",
]
