"""Shared Agent Client Protocol (ACP) engine driver covering Antigravity and custom local ACP agents."""

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import re
import shutil
import sys
import tempfile
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Literal

from lib.agent.acp_registry import ACP_CUSTOM_PRESET_ID, ANTIGRAVITY_PRESET_ID, get_acp_registry_entry
from lib.agent.cli_lifecycle import (
    CliLease,
    CliPathInvalidError,
    CliPathUnsafeError,
    resolve_cli_executable,
    validate_literal_argv,
)
from lib.agent.permissions import (
    PERMISSION_MODES,
    PermissionMode,
    PermissionModeUnsupportedError,
    classify_tool_approval_category,
    resolve_effective_permission_mode,
)
from lib.infra.async_thread import run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.logging_utils import redact_diagnostic_text
from lib.mcp_registry.models import RESERVED_MCP_SERVER_NAMES
from server.agent_runtime.cli_manager import CliLifecycleManager, get_cli_lifecycle_manager
from server.agent_runtime.driver import (
    AccountLimitWindow,
    ApprovalRequest,
    ApprovalResolution,
    CapabilityUnsupportedError,
    EngineAuthProbe,
    EngineCapabilities,
    EngineCLINotFoundError,
    EngineConnectionError,
    EngineInputNotSentError,
    EngineProcessError,
    EngineSessionSpec,
    InputReceipt,
    OAuthLoginStart,
)
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_runtime.process_env import build_agent_cli_env
from server.agent_toolset.toolset import REVIEW_ROLE_TOOL_IDS

logger = logging.getLogger(__name__)

_ARCREEL_SOURCE_ROOT = Path(__file__).resolve().parents[3]
ISOLATED_SESSION_MCP_BRIDGE_ARGS: tuple[str, ...] = (
    "-I",
    "-c",
    f"import sys; sys.path.insert(0, {str(_ARCREEL_SOURCE_ROOT)!r}); "
    "from server.mcp.session_mcp_stdio_bridge import main; raise SystemExit(main())",
)
ISOLATED_MCP_STDIO_LAUNCHER_ARGS: tuple[str, ...] = (
    "-I",
    "-c",
    f"import sys; sys.path.insert(0, {str(_ARCREEL_SOURCE_ROOT)!r}); "
    "from server.mcp.mcp_stdio_launcher import main; raise SystemExit(main())",
)

_CLI_STDOUT_BUFFER_LIMIT = 32 * 1024 * 1024
_RPC_INIT_TIMEOUT_S = 30.0
_RPC_CONTROL_TIMEOUT_S = 30.0
_CANCEL_REPLY_TIMEOUT_S = 1.0
_PROBE_TIMEOUT_S = 15.0
_URL_RE = re.compile(r"https://[^\s\"'<>]+")
_ANTIGRAVITY_BINARY_STEMS = frozenset({"agy", "antigravity"})
ACP_BASE_CAPABILITIES = EngineCapabilities(
    engine_kind="acp",
    supported_permission_modes=["approval-required", "auto-accept-edits", "auto", "full-access"],
    enforces_approval_required=True,
    supports_input_receipt=True,
    supports_queue_withdrawal=False,
    supports_interrupt=True,
    supports_cold_resume=True,
    supports_native_fork=False,
    supports_questions=True,
    supports_approvals=True,
    supports_hot_model_switch=True,
    supports_context_usage=False,
    usage_reporting="per_turn",
    supports_account_limits=False,
)


@dataclass(frozen=True, slots=True)
class AcpNegotiatedFeatures:
    """Protocol features negotiated from ACP ``initialize`` and ``session/new`` responses."""

    supports_http_mcp: bool = False
    supports_load_session: bool = False
    supports_resume_session: bool = False
    supports_fork_session: bool = False
    supports_antigravity_system_prompt_append: bool = False
    supports_set_model: bool = False
    available_mode_ids: tuple[str, ...] | None = None
    current_mode_id: str | None = None
    available_models: tuple[dict[str, Any], ...] = ()
    agent_name: str | None = None
    agent_version: str | None = None
    auth_methods: tuple[dict[str, Any], ...] = ()


class _AcpJsonRpcError(EngineConnectionError):
    """Structured JSON-RPC error returned by an ACP server."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code = code
        self.rpc_message = message
        self.data = data
        super().__init__(f"ACP JSON-RPC error {code}: {message}")


def _is_antigravity_target(
    *,
    preset_id: str | None,
    executable_path: str | None,
) -> bool:
    if preset_id == ANTIGRAVITY_PRESET_ID:
        return True
    if preset_id == ACP_CUSTOM_PRESET_ID:
        return False
    if preset_id and get_acp_registry_entry(preset_id) is not None:
        return False
    if executable_path:
        return Path(executable_path).stem.lower() in _ANTIGRAVITY_BINARY_STEMS
    return True


def _extract_dict(mapping: Mapping[str, Any], *keys: str) -> dict[str, Any]:
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, dict):
            return val
    return {}


def _extract_bool(mapping: Mapping[str, Any], *keys: str) -> bool | None:
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, bool):
            return val
    return None


def _parse_supported_modes_list(raw: Any) -> list[PermissionMode] | None:
    if not isinstance(raw, list):
        return None
    return [mode for mode in PERMISSION_MODES if mode in raw]


def negotiate_acp_capabilities(
    init_result: Mapping[str, Any],
    session_result: Mapping[str, Any] | None = None,
) -> tuple[EngineCapabilities, AcpNegotiatedFeatures]:
    """Derive ``EngineCapabilities`` and ACP transport features from protocol handshake payloads."""
    agent_caps = _extract_dict(init_result, "agentCapabilities", "agent_capabilities")
    mcp_caps = _extract_dict(agent_caps, "mcpCapabilities", "mcp_capabilities")
    session_caps = _extract_dict(agent_caps, "sessionCapabilities", "session_capabilities")
    meta = _extract_dict(agent_caps, "_meta")
    agent_info = _extract_dict(init_result, "agentInfo", "agent_info")

    supports_http_mcp = bool(mcp_caps.get("http") is True)
    supports_load_session = bool(
        agent_caps.get("loadSession") is True
        or agent_caps.get("load_session") is True
        or isinstance(session_caps.get("load"), dict)
    )
    supports_resume_session = isinstance(session_caps.get("resume"), dict)
    supports_fork_session = isinstance(session_caps.get("fork"), dict)
    supports_cold_resume = supports_load_session or supports_resume_session

    antigravity_meta = _extract_dict(meta, "antigravity")
    sys_prompt_meta = _extract_dict(antigravity_meta, "systemPrompt", "system_prompt")
    supports_ag_sys_append = bool(sys_prompt_meta.get("append") is True)

    raw_auth_methods = init_result.get("authMethods") or init_result.get("auth_methods")
    auth_methods = (
        tuple(m for m in raw_auth_methods if isinstance(m, dict)) if isinstance(raw_auth_methods, list) else ()
    )

    enforces_approval_required = True
    supported_modes: list[PermissionMode] = list(PERMISSION_MODES)

    perm_raw = (
        agent_caps.get("permissionCapabilities")
        if "permissionCapabilities" in agent_caps
        else agent_caps.get("permission_capabilities", agent_caps.get("permissions"))
    )
    if perm_raw is False:
        enforces_approval_required = False
    elif isinstance(perm_raw, dict):
        flag = _extract_bool(
            perm_raw,
            "enforcesApprovalRequired",
            "enforces_approval_required",
            "approvalRequired",
            "approval_required",
            "requestPermission",
            "request_permission",
            "supported",
        )
        if flag is False:
            enforces_approval_required = False
        parsed_modes = _parse_supported_modes_list(
            perm_raw.get("supportedPermissionModes") or perm_raw.get("supported_permission_modes")
        )
        if parsed_modes is not None:
            supported_modes = parsed_modes

    for container in (
        agent_caps,
        meta,
        _extract_dict(meta, "arcreel"),
        _extract_dict(meta, "acp"),
        _extract_dict(meta, "permissions"),
    ):
        flag = _extract_bool(
            container,
            "enforcesApprovalRequired",
            "enforces_approval_required",
            "supportsPermissionRequests",
            "supports_permission_requests",
            "approvalRequired",
            "approval_required",
        )
        if flag is False:
            enforces_approval_required = False
        parsed_modes = _parse_supported_modes_list(
            container.get("supportedPermissionModes") or container.get("supported_permission_modes")
        )
        if parsed_modes is not None:
            supported_modes = parsed_modes

    available_mode_ids: tuple[str, ...] | None = None
    current_mode_id: str | None = None
    available_models: list[dict[str, Any]] = []
    supports_set_model = isinstance(session_caps.get("setModel"), dict) or isinstance(
        session_caps.get("set_model"), dict
    )
    if isinstance(session_result, Mapping):
        modes_obj = _extract_dict(session_result, "modes")
        if "availableModes" in modes_obj or "available_modes" in modes_obj:
            raw_modes = modes_obj.get("availableModes", modes_obj.get("available_modes"))
            available_mode_ids = tuple(
                item["id"].strip()
                for item in (raw_modes if isinstance(raw_modes, list) else [])
                if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip()
            )
        raw_current_mode = modes_obj.get("currentModeId") or modes_obj.get("current_mode_id")
        if isinstance(raw_current_mode, str) and raw_current_mode.strip():
            current_mode_id = raw_current_mode.strip()
        models_obj = _extract_dict(session_result, "models")
        raw_models = models_obj.get("availableModels") or models_obj.get("available_models")
        if isinstance(raw_models, list):
            available_models = [dict(item) for item in raw_models if isinstance(item, dict)]
            if available_models:
                supports_set_model = True
        if isinstance(session_result.get("configOptions"), list):
            for opt in session_result["configOptions"]:
                if isinstance(opt, dict) and opt.get("id") == "model":
                    supports_set_model = True

        if available_mode_ids is not None and _select_acp_mode_id("approval-required", available_mode_ids) is None:
            enforces_approval_required = False

    if not enforces_approval_required:
        supported_modes = [mode for mode in supported_modes if mode != "approval-required"]
    elif "approval-required" not in supported_modes:
        enforces_approval_required = False

    caps = EngineCapabilities(
        engine_kind="acp",
        supported_permission_modes=supported_modes,
        enforces_approval_required=enforces_approval_required,
        supports_input_receipt=True,
        supports_queue_withdrawal=False,
        supports_interrupt=True,
        supports_cold_resume=supports_cold_resume,
        supports_native_fork=False,
        supports_questions=True,
        supports_approvals=enforces_approval_required,
        supports_hot_model_switch=supports_set_model,
        supports_context_usage=False,
        usage_reporting="per_turn",
        supports_account_limits=False,
    )
    features = AcpNegotiatedFeatures(
        supports_http_mcp=supports_http_mcp,
        supports_load_session=supports_load_session,
        supports_resume_session=supports_resume_session,
        supports_fork_session=supports_fork_session,
        supports_antigravity_system_prompt_append=supports_ag_sys_append,
        supports_set_model=supports_set_model,
        available_mode_ids=available_mode_ids,
        current_mode_id=current_mode_id,
        available_models=tuple(available_models),
        agent_name=str(agent_info["name"]).strip() if isinstance(agent_info.get("name"), str) else None,
        agent_version=str(agent_info["version"]).strip() if isinstance(agent_info.get("version"), str) else None,
        auth_methods=auth_methods,
    )
    return caps, features


def build_acp_mcp_servers(
    spec: EngineSessionSpec,
    *,
    supports_http_mcp: bool,
) -> list[dict[str, Any]]:
    """Build ACP ``mcpServers`` array for ``session/new`` or ``session/load``.

    - Built-in ``arcreel`` prefers direct loopback Streamable HTTP with revocable Bearer header
      when the ACP agent advertises ``mcpCapabilities.http``; otherwise automatically falls back
      to ``server/mcp/session_mcp_stdio_bridge.py`` over stdio (token passed via env, never argv).
    - ``role="review"`` strictly mounts ONLY read-only ``arcreel`` and omits all third-party MCPs.
    - Third-party stdio MCP servers run through ``server/mcp/mcp_stdio_launcher.py`` so their
      subprocess environment uses ``build_third_party_mcp_env`` isolation.
    """
    servers: list[dict[str, Any]] = []

    if spec.mcp_url and spec.mcp_bearer_token:
        if supports_http_mcp:
            servers.append(
                {
                    "type": "http",
                    "name": "arcreel",
                    "url": spec.mcp_url,
                    "headers": [{"name": "Authorization", "value": f"Bearer {spec.mcp_bearer_token}"}],
                }
            )
        else:
            servers.append(
                {
                    "name": "arcreel",
                    "command": sys.executable,
                    "args": list(ISOLATED_SESSION_MCP_BRIDGE_ARGS),
                    "env": [
                        {"name": "ARCREEL_SESSION_MCP_URL", "value": spec.mcp_url},
                        {"name": "ARCREEL_SESSION_MCP_TOKEN", "value": spec.mcp_bearer_token},
                    ],
                }
            )

    if spec.role == "review":
        return servers

    for index, srv in enumerate(spec.mcp_servers, start=1):
        if not srv.enabled or srv.name.lower() in RESERVED_MCP_SERVER_NAMES:
            continue
        if srv.transport == "stdio" and srv.command:
            payload_var = f"ARCREEL_MCP_STDIO_PAYLOAD_{index}"
            payload = {"command": srv.command, "args": srv.args, "cwd": srv.cwd, "env": srv.env}
            encoded = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
            servers.append(
                {
                    "name": srv.name,
                    "command": sys.executable,
                    "args": [*ISOLATED_MCP_STDIO_LAUNCHER_ARGS, "--payload-env", payload_var],
                    "env": [{"name": payload_var, "value": encoded}],
                }
            )
        elif srv.transport == "http" and srv.url:
            if not supports_http_mcp:
                logger.warning("Skipping HTTP MCP server %s because ACP agent only supports stdio MCP", srv.name)
                continue
            if any("${" in value for value in (srv.url, *srv.headers, *srv.headers.values())):
                logger.warning("Skipping MCP server %s with unresolved HTTP configuration", srv.name)
                continue
            servers.append(
                {
                    "type": "http",
                    "name": srv.name,
                    "url": srv.url,
                    "headers": [{"name": k, "value": v} for k, v in srv.headers.items()],
                }
            )

    return servers


def resolve_acp_cli_path(
    explicit_path: str | None = None,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
) -> str | None:
    """Resolve Antigravity / ACP binary: explicit path > ArcReel managed dir > login shell PATH."""
    return resolve_cli_executable(
        "acp",
        explicit_path=explicit_path,
        data_root=data_root,
        project_cwd=project_cwd,
    ).executable_path


def _resolve_acp_launch_argv(
    spec: EngineSessionSpec,
    *,
    default_cli_path: str | None,
) -> tuple[str, list[str], bool]:
    """Resolve literal ``(executable, args, is_antigravity)`` without any shell expansion."""
    conn = spec.connection
    preset_id = conn.preset_id if conn is not None else None
    conn_cli_path = (conn.cli_path or "").strip() if conn is not None and conn.cli_path else None
    conn_cli_args = list(conn.cli_args) if conn is not None and conn.cli_args is not None else None
    fallback_explicit = spec.explicit_cli_path or default_cli_path

    if conn_cli_path:
        try:
            executable, literal_args = validate_literal_argv(
                [conn_cli_path, *(conn_cli_args or [])],
                data_root=spec.data_root,
                project_cwd=spec.project_cwd,
                require_exists=True,
            )
        except CliPathUnsafeError as exc:
            raise EngineConnectionError(str(exc)) from exc
        except CliPathInvalidError as exc:
            if exc.message_key == "cli_path_missing":
                raise EngineCLINotFoundError(str(exc)) from exc
            raise EngineConnectionError(str(exc)) from exc
    else:
        try:
            resolved = resolve_cli_executable(
                "acp",
                explicit_path=fallback_explicit,
                data_root=spec.data_root,
                project_cwd=spec.project_cwd,
            )
        except CliPathUnsafeError as exc:
            raise EngineConnectionError(str(exc)) from exc
        if not resolved.executable_path:
            raise EngineCLINotFoundError(
                "Antigravity / ACP CLI not found. Install Antigravity CLI (`agy`) or configure a local ACP command."
            )
        executable = resolved.executable_path
        literal_args = list(conn_cli_args) if conn_cli_args is not None else []

    is_antigravity = _is_antigravity_target(preset_id=preset_id, executable_path=executable)
    if not is_antigravity and not literal_args:
        entry = get_acp_registry_entry(preset_id)
        if entry is not None:
            literal_args = list(entry.args)

    if is_antigravity or spec.role == "review":
        filtered = []
        skip_dir_value = False
        for arg in literal_args:
            if skip_dir_value:
                skip_dir_value = False
                if not arg.startswith("--"):
                    continue
            flag, separator, _ = arg.partition("=")
            if flag == "--dangerously-skip-permissions":
                continue
            if is_antigravity and flag in {"--gemini-dir", "--gemini_dir"}:
                skip_dir_value = not separator
                continue
            filtered.append(arg)
        literal_args = filtered

    if is_antigravity:
        owned_args = []
        if not literal_args:
            literal_args = ["acp", "--stdio", "--process-per-session"]
        elif literal_args[0] == "acp" and "--process-per-session" not in literal_args:
            owned_args.append("--process-per-session")
        if conn and conn.state_dir and conn.state_dir.strip():
            owned_args.extend(["--gemini-dir", conn.state_dir.strip()])
        if spec.role != "review" and spec.permission_mode == "full-access":
            owned_args.append("--dangerously-skip-permissions")
        boundary = literal_args.index("--") if "--" in literal_args else len(literal_args)
        literal_args[boundary:boundary] = owned_args

    return executable, literal_args, is_antigravity


def _content_to_acp_blocks(content: str | list[dict[str, Any]], *, prefix: str = "") -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if prefix.strip():
        blocks.append({"type": "text", "text": prefix.strip()})

    if isinstance(content, str):
        blocks.append({"type": "text", "text": content})
        return blocks

    for item in content:
        item_type = item.get("type")
        if item_type == "text":
            blocks.append({"type": "text", "text": str(item.get("text") or "")})
        elif item_type == "image":
            source = item.get("source")
            if isinstance(source, dict) and source.get("type") == "base64":
                blocks.append(
                    {
                        "type": "image",
                        "data": str(source.get("data") or ""),
                        "mimeType": str(source.get("media_type") or "image/png"),
                    }
                )
            elif isinstance(item.get("data"), str):
                blocks.append(
                    {
                        "type": "image",
                        "data": item["data"],
                        "mimeType": str(item.get("mimeType") or item.get("media_type") or "image/png"),
                    }
                )
    if not blocks:
        blocks.append({"type": "text", "text": ""})
    return blocks


def _extract_chunk_text(update: Mapping[str, Any]) -> str:
    content = update.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if isinstance(content.get("text"), str):
            return content["text"]
        if isinstance(content.get("thinking"), str):
            return content["thinking"]
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    if isinstance(update.get("text"), str):
        return update["text"]
    return ""


def _extract_tool_output_text(update: Mapping[str, Any]) -> str:
    raw_output = update.get("rawOutput")
    if isinstance(raw_output, str):
        return raw_output
    if raw_output is not None:
        with contextlib.suppress(TypeError):
            return json.dumps(raw_output, ensure_ascii=False)
    content = update.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            inner = item.get("content")
            if isinstance(inner, dict) and isinstance(inner.get("text"), str):
                parts.append(inner["text"])
            elif isinstance(item.get("text"), str):
                parts.append(item["text"])
        if parts:
            return "\n".join(parts)
    if isinstance(content, str):
        return content
    return ""


def _normalize_usage_dict(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, Mapping):
        return None

    def _int_val(*keys: str) -> int:
        for key in keys:
            val = raw.get(key)
            if isinstance(val, int | float) and not isinstance(val, bool) and val >= 0:
                return int(val)
        return 0

    inp = _int_val("input_tokens", "inputTokens", "prompt_tokens", "promptTokens")
    out = _int_val("output_tokens", "outputTokens", "completion_tokens", "completionTokens")
    cache_read = _int_val("cache_read_input_tokens", "cacheReadInputTokens", "cachedInputTokens", "cached_tokens")
    cache_write = _int_val("cache_creation_input_tokens", "cacheCreationInputTokens")
    if not any((inp, out, cache_read, cache_write)):
        return None
    usage: dict[str, int] = {"input_tokens": inp, "output_tokens": out}
    if cache_read:
        usage["cache_read_input_tokens"] = cache_read
    if cache_write:
        usage["cache_creation_input_tokens"] = cache_write
    return usage


def _infer_acp_permission_mode(mode_id: str | None) -> PermissionMode | None:
    if not mode_id:
        return None
    normalized = mode_id.strip().lower()
    if normalized in ("approval-required", "manual", "ask", "default", "plan", "approval_required", "interactive"):
        return "approval-required"
    if normalized in ("auto-accept-edits", "accept-edits", "acceptedits", "code"):
        return "auto-accept-edits"
    if normalized == "auto":
        return "auto"
    if normalized in ("full-access", "bypass", "bypasspermissions", "yolo"):
        return "full-access"
    return None


def _remote_startup_permission_baseline(features: AcpNegotiatedFeatures) -> PermissionMode | None:
    """以 agent 声明的当前模式（或无当前模式时可用模式集合的最宽松上界）作为启动收紧比较基线。"""
    if features.current_mode_id is not None:
        return _infer_acp_permission_mode(features.current_mode_id) or "full-access"
    if features.available_mode_ids:
        inferred: list[PermissionMode] = [
            _infer_acp_permission_mode(mid) or "full-access" for mid in features.available_mode_ids
        ]
        return max(inferred, key=PERMISSION_MODES.index)
    return None


def _select_acp_mode_id(mode: PermissionMode, available_mode_ids: Sequence[str]) -> str | None:
    if not available_mode_ids:
        return None
    by_lower = {item.lower(): item for item in available_mode_ids}
    preferences: dict[PermissionMode, tuple[str, ...]] = {
        "approval-required": (
            "approval-required",
            "manual",
            "ask",
            "default",
            "plan",
            "approval_required",
            "interactive",
        ),
        "auto-accept-edits": ("auto-accept-edits", "accept-edits", "acceptedits", "code", "default"),
        "auto": ("auto", "default"),
        "full-access": ("full-access", "bypass", "bypasspermissions", "yolo", "auto"),
    }
    for candidate in preferences[mode]:
        if candidate in by_lower:
            return by_lower[candidate]
    return None


_REVIEW_MCP_NAMES = frozenset(
    prefix + tool_id for prefix in ("mcp__arcreel__", "mcp_arcreel_") for tool_id in REVIEW_ROLE_TOOL_IDS
)


def _review_allows_tool_call(tool_call: Mapping[str, Any]) -> bool:
    kind = tool_call.get("kind")
    read_kind = kind in ("read", "search", "think", "fetch")
    if not read_kind and kind not in (None, "other"):
        return False
    names = [tool_call[key] for key in ("toolName", "name") if tool_call.get(key) is not None]
    if not names:
        names = [tool_call.get("title", "")]
    if any(isinstance(name, str) and name.startswith("mcp_") for name in names):
        return all(isinstance(name, str) and name in _REVIEW_MCP_NAMES for name in names)
    return read_kind


def _select_permission_option_id(
    options: Sequence[Mapping[str, Any]],
    *,
    decision: str,
) -> str | None:
    if not options:
        return None
    kind_preferences: dict[str, tuple[str, ...]] = {
        "allow_once": ("allow_once",),
        "allow_session": ("allow_once",),
        "allow_always": ("allow_always", "allow_once"),
        "deny": ("reject_once", "reject_always"),
        "deny_with_feedback": ("reject_once", "reject_always"),
    }
    preferred_kinds = kind_preferences.get(decision, ("reject_once", "reject_always"))
    for kind in preferred_kinds:
        for opt in options:
            if str(opt.get("kind") or "").lower() == kind and isinstance(opt.get("optionId"), str):
                return opt["optionId"]
    if not decision.startswith("allow"):
        for opt in options:
            if "reject" in str(opt.get("kind") or "").lower() and isinstance(opt.get("optionId"), str):
                return opt["optionId"]
    return None


def _derive_acp_account_ref(
    *,
    is_antigravity: bool,
    state_dir: str | None,
    session_result: Mapping[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    meta = _extract_dict(session_result or {}, "_meta")
    account = _extract_dict(meta, "account")
    email = str(account.get("email") or meta.get("email") or "").strip()
    if email:
        digest = hashlib.sha256(email.lower().encode("utf-8")).hexdigest()[:12]
        prefix = "google:antigravity" if is_antigravity else "acp"
        return f"{prefix}:{digest}", email
    if is_antigravity:
        scope = (state_dir or "default").strip()
        digest = hashlib.sha256(scope.encode("utf-8")).hexdigest()[:12]
        return f"google:antigravity:{digest}", "Google (Antigravity)"
    return None, None


async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
    try:
        async with asyncio.timeout(2.0):
            await proc.wait()
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()


@dataclass
class _TurnAccumulator:
    message_uuid: str
    message_id: str
    started_stream: bool = False
    blocks: list[dict[str, Any]] = field(default_factory=list)
    emitted_tool_ids: set[str] = field(default_factory=set)
    completed_tool_ids: set[str] = field(default_factory=set)
    usage: dict[str, int] | None = None


class AcpSessionHandle:
    """Live JSON-RPC 2.0 ACP session driving Antigravity or any custom local ACP subprocess."""

    def __init__(
        self,
        *,
        spec: EngineSessionSpec,
        default_cli_path: str | None = None,
        cli_manager: CliLifecycleManager | None = None,
    ) -> None:
        self._spec = spec
        self._default_cli_path = default_cli_path
        self._cli_manager = cli_manager if cli_manager is not None else get_cli_lifecycle_manager()
        self._cli_lease: CliLease | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._incoming_tasks: dict[str, asyncio.Task[None]] = {}
        self._turn_tasks: set[asyncio.Task[None]] = set()
        self._turn_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._rpc_id = 0
        self._pending_rpc: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._event_queue: asyncio.Queue[dict[str, Any] | BaseException | None] = asyncio.Queue()
        self._closed = False
        self._suppressing_replay = False
        self._is_antigravity = False
        self._capabilities: EngineCapabilities = ACP_BASE_CAPABILITIES
        self._features: AcpNegotiatedFeatures = AcpNegotiatedFeatures()
        self._effective_permission_mode = self._resolve_permission_mode(spec.permission_mode)
        self._engine_thread_id: str | None = spec.resume_thread_id
        self._account_ref: str | None = None
        self._active_model: str | None = spec.model
        self._active_turn: _TurnAccumulator | None = None
        self._system_prompt_pending: bool = bool(spec.append_system_prompt and not spec.resume_thread_id)
        self._injected_mcp_servers: list[dict[str, Any]] = []
        self._spawned_argv: tuple[str, ...] = ()

    @property
    def engine_thread_id(self) -> str | None:
        return self._engine_thread_id

    @property
    def account_ref(self) -> str | None:
        return self._account_ref

    @property
    def capabilities(self) -> EngineCapabilities:
        return self._capabilities

    @property
    def negotiated_features(self) -> AcpNegotiatedFeatures:
        return self._features

    @property
    def injected_mcp_servers(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._injected_mcp_servers)

    @property
    def spawned_argv(self) -> tuple[str, ...]:
        return self._spawned_argv

    async def start(self) -> None:
        try:
            await self._start()
        except BaseException:
            await self.close()
            raise

    async def _start(self) -> None:
        lease_manager = self._cli_manager.leases

        def resolve_and_acquire() -> tuple[str, list[str], bool]:
            with lease_manager.transaction():
                exe, args, is_ag = _resolve_acp_launch_argv(
                    self._spec,
                    default_cli_path=self._default_cli_path,
                )
                self._cli_lease = lease_manager.acquire(
                    engine_kind="acp",
                    executable_path=exe,
                    session_id=self._spec.session_id,
                )
                return exe, args, is_ag

        executable, literal_args, is_antigravity = await run_sync_transaction(resolve_and_acquire)
        self._is_antigravity = is_antigravity
        self._spawned_argv = (executable, *literal_args)

        def build_env() -> dict[str, str]:
            env = build_agent_cli_env()
            env.update(self._spec.env_overrides)
            env["PWD"] = str(self._spec.project_cwd)
            return env

        env = await asyncio.to_thread(build_env)
        try:
            proc = await asyncio.create_subprocess_exec(
                executable,
                *literal_args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self._spec.project_cwd),
                env=env,
                limit=_CLI_STDOUT_BUFFER_LIMIT,
            )
        except FileNotFoundError as exc:
            raise EngineCLINotFoundError(f"ACP executable not found at {executable!r}") from exc
        except (OSError, NotImplementedError) as exc:
            raise EngineConnectionError(f"Failed to spawn ACP process: {exc}") from exc

        self._process = proc
        self._stdout_task = asyncio.create_task(self._read_stdout(), name=f"acp-stdout-{self._spec.session_id}")
        self._stderr_task = asyncio.create_task(self._read_stderr(), name=f"acp-stderr-{self._spec.session_id}")

        init_result = await self._send_rpc(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
                "clientInfo": {"name": "arcreel", "version": "1.0.0"},
            },
            timeout_s=_RPC_INIT_TIMEOUT_S,
        )
        self._capabilities, self._features = negotiate_acp_capabilities(init_result)
        self._effective_permission_mode = self._resolve_permission_mode(self._spec.permission_mode)

        mcp_servers = build_acp_mcp_servers(
            self._spec,
            supports_http_mcp=self._features.supports_http_mcp,
        )
        self._injected_mcp_servers = mcp_servers

        if self._spec.resume_thread_id:
            if not self._capabilities.supports_cold_resume:
                raise CapabilityUnsupportedError("cold_resume", engine_kind="acp")
            resume_method = "session/load" if self._features.supports_load_session else "session/resume"
            self._suppressing_replay = True
            try:
                session_result = await self._send_rpc(
                    resume_method,
                    {
                        "sessionId": self._spec.resume_thread_id,
                        "cwd": str(self._spec.project_cwd),
                        "mcpServers": mcp_servers,
                    },
                    timeout_s=_RPC_INIT_TIMEOUT_S,
                )
            finally:
                self._suppressing_replay = False
            self._engine_thread_id = str(session_result.get("sessionId") or self._spec.resume_thread_id)
        else:
            new_params: dict[str, Any] = {
                "cwd": str(self._spec.project_cwd),
                "mcpServers": mcp_servers,
            }
            if self._spec.append_system_prompt and self._features.supports_antigravity_system_prompt_append:
                new_params["_meta"] = {
                    "antigravity": {
                        "systemPrompt": {"append": self._spec.append_system_prompt},
                    }
                }
                self._system_prompt_pending = False
            session_result = await self._send_rpc(
                "session/new",
                new_params,
                timeout_s=_RPC_INIT_TIMEOUT_S,
            )
            sid = session_result.get("sessionId")
            if not isinstance(sid, str) or not sid.strip():
                raise EngineConnectionError("ACP session/new response missing sessionId")
            self._engine_thread_id = sid.strip()

        self._capabilities, self._features = negotiate_acp_capabilities(init_result, session_result)
        remote_baseline = _remote_startup_permission_baseline(self._features)
        if remote_baseline is not None:
            self._effective_permission_mode = remote_baseline
        await self.set_permission_mode(self._spec.permission_mode)

        acct_ref, _ = _derive_acp_account_ref(
            is_antigravity=self._is_antigravity,
            state_dir=self._spec.connection.state_dir if self._spec.connection else None,
            session_result=session_result,
        )
        if acct_ref is not None:
            self._account_ref = acct_ref

        if self._spec.model and self._spec.model.strip() and self._capabilities.supports_hot_model_switch:
            with contextlib.suppress(_AcpJsonRpcError):
                await self.set_model(self._spec.model.strip())

    async def _write_json_line(self, payload: Mapping[str, Any]) -> None:
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            proc = self._process
            if proc is None or proc.stdin is None or proc.stdin.is_closing() or proc.returncode is not None:
                raise EngineInputNotSentError("ACP subprocess stdin is closed")
            try:
                proc.stdin.write(data)
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise EngineInputNotSentError("ACP subprocess stdin rejected input") from exc
            await proc.stdin.drain()

    async def _send_rpc(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout_s: float | None = _RPC_CONTROL_TIMEOUT_S,
    ) -> dict[str, Any]:
        self._rpc_id += 1
        req_id = self._rpc_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_rpc[req_id] = fut
        try:
            await self._write_json_line({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            if timeout_s is None:
                return await fut
            async with asyncio.timeout(timeout_s):
                return await fut
        finally:
            self._pending_rpc.pop(req_id, None)

    async def _send_notification(self, method: str, params: dict[str, Any]) -> None:
        await self._write_json_line({"jsonrpc": "2.0", "method": method, "params": params})

    async def _send_rpc_result(self, req_id: Any, result: dict[str, Any]) -> None:
        await self._write_json_line({"jsonrpc": "2.0", "id": req_id, "result": result})

    async def _send_rpc_error(self, req_id: Any, code: int, message: str) -> None:
        await self._write_json_line({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    async def _read_stderr(self) -> None:
        proc = self._process
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    continue
                if self._spec.on_stderr is not None:
                    self._spec.on_stderr(line)
                else:
                    logger.debug("acp stderr: %s", redact_diagnostic_text(line))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("acp stderr reader exited", exc_info=True)

    async def _read_stdout(self) -> None:
        proc = self._process
        if proc is None or proc.stdout is None:
            self._event_queue.put_nowait(None)
            return
        try:
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    frame = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("Skipping invalid JSON line from ACP agent")
                    continue
                if not isinstance(frame, dict):
                    continue

                if "method" in frame and "id" in frame and frame["id"] is not None:
                    task_key = str(frame["id"])
                    if not self._closed and task_key not in self._incoming_tasks:
                        task = asyncio.create_task(self._handle_incoming_request(frame))
                        self._incoming_tasks[task_key] = task
                        task.add_done_callback(partial(self._forget_incoming, task_key))
                    continue

                if "id" in frame and frame["id"] is not None and "method" not in frame:
                    self._handle_rpc_response(frame)
                    continue

                if frame.get("method") == "session/update":
                    self._handle_session_update(frame.get("params"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail_pending_rpc(exc)
            self._event_queue.put_nowait(exc)
        finally:
            rc = await proc.wait()
            if rc not in (0, None) and not self._closed:
                err = EngineProcessError(f"ACP agent exited with code {rc}", exit_code=rc)
                self._fail_pending_rpc(err)
                self._event_queue.put_nowait(err)
            elif not self._closed:
                self._fail_pending_rpc(EngineConnectionError("ACP agent closed stdout"))
            self._event_queue.put_nowait(None)

    def _forget_incoming(self, key: str, _task: asyncio.Task[None]) -> None:
        self._incoming_tasks.pop(key, None)

    def _fail_pending_rpc(self, exc: BaseException) -> None:
        for fut in list(self._pending_rpc.values()):
            if not fut.done():
                fut.set_exception(exc)

    def _handle_rpc_response(self, frame: dict[str, Any]) -> None:
        req_id = frame.get("id")
        if not isinstance(req_id, int):
            return
        fut = self._pending_rpc.get(req_id)
        if fut is None or fut.done():
            return
        if "error" in frame and isinstance(frame["error"], dict):
            err = frame["error"]
            code = int(err.get("code", -32000))
            msg = str(err.get("message") or "ACP request failed")
            fut.set_exception(_AcpJsonRpcError(code, msg, err.get("data")))
        else:
            res = frame.get("result")
            fut.set_result(res if isinstance(res, dict) else {})

    async def _handle_incoming_request(self, frame: dict[str, Any]) -> None:
        req_id = frame.get("id")
        method = str(frame.get("method") or "")
        raw_params = frame.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        try:
            if method == "session/request_permission":
                result = await self._handle_permission_request(params)
                await self._send_rpc_result(req_id, result)
                return
            if method in {"session/request_user_input", "ask_user_question", "elicitation/create"}:
                result = await self._handle_question_request(params)
                await self._send_rpc_result(req_id, result)
                return
            await self._send_rpc_error(req_id, -32601, f"Method not supported by ArcReel ACP client: {method}")
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                if method == "session/request_permission":
                    async with asyncio.timeout(_CANCEL_REPLY_TIMEOUT_S):
                        await self._send_rpc_result(req_id, {"outcome": {"outcome": "cancelled"}})
            raise
        except Exception as exc:
            with contextlib.suppress(Exception):
                await self._send_rpc_error(req_id, -32000, redact_diagnostic_text(exc))

    async def _handle_permission_request(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_options = params.get("options")
        options = [opt for opt in raw_options if isinstance(opt, dict)] if isinstance(raw_options, list) else []
        raw_tool_call = params.get("toolCall")
        tool_call: dict[str, Any] = raw_tool_call if isinstance(raw_tool_call, dict) else {}
        tool_name = str(tool_call.get("title") or tool_call.get("toolName") or tool_call.get("kind") or "tool")
        raw_input_obj = tool_call.get("rawInput")
        raw_input: dict[str, Any] = raw_input_obj if isinstance(raw_input_obj, dict) else {}

        if self._spec.role == "review":
            read_only = _review_allows_tool_call(tool_call)
            if read_only:
                options = [opt for opt in options if opt.get("kind") == "allow_once"]
            decision = "allow_once" if read_only else "deny"
        elif self._effective_permission_mode == "full-access":
            decision = "allow_always"
        elif self._spec.on_approval is None:
            decision = "deny"
        else:
            category_hint = str(tool_call.get("kind") or tool_name)
            category = (
                "command"
                if category_hint in {"execute", "command", "terminal"}
                else "file_read"
                if category_hint in {"read", "search"}
                else "file_write"
                if category_hint in {"edit", "write", "delete", "move"}
                else classify_tool_approval_category(tool_name)
            )
            approval = ApprovalRequest(
                approval_id=f"apr-{uuid.uuid4().hex[:12]}",
                session_id=self._spec.session_id,
                category=category,
                tool_name=tool_name,
                title=str(tool_call.get("title") or tool_name),
                description=str(params.get("description") or ""),
                tool_input=raw_input,
                tool_use_id=str(tool_call.get("toolCallId")) if tool_call.get("toolCallId") else None,
                created_at=utc_now_iso(),
            )
            resolution: ApprovalResolution = await self._spec.on_approval(approval)
            decision = resolution.decision

        selected = _select_permission_option_id(options, decision=decision)
        if selected is not None:
            return {"outcome": {"outcome": "selected", "optionId": selected}}
        return {"outcome": {"outcome": "cancelled"}}

    async def _handle_question_request(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._spec.on_question is None:
            raise EngineConnectionError("Interactive user questions are unavailable in this session")
        answers = await self._spec.on_question(params)
        return {"answers": answers}

    def _ensure_stream_started(self, turn: _TurnAccumulator) -> None:
        if turn.started_stream:
            return
        turn.started_stream = True
        self._event_queue.put_nowait(
            {
                "type": "stream_event",
                "event": {
                    "type": "message_start",
                    "message": {
                        "id": turn.message_id,
                        "role": "assistant",
                        "model": self._active_model or self._features.agent_name or "acp",
                    },
                },
            }
        )

    def _handle_session_update(self, params: Any) -> None:
        if self._suppressing_replay or not isinstance(params, dict):
            return
        turn = self._active_turn
        if turn is None:
            return
        raw_update = params.get("update")
        update: dict[str, Any] = raw_update if isinstance(raw_update, dict) else params
        kind = str(update.get("sessionUpdate") or update.get("type") or "")

        if kind == "agent_message_chunk":
            chunk = _extract_chunk_text(update)
            if not chunk:
                return
            self._ensure_stream_started(turn)
            if not turn.blocks or turn.blocks[-1].get("type") != "text":
                idx = len(turn.blocks)
                turn.blocks.append({"type": "text", "text": ""})
                self._event_queue.put_nowait(
                    {
                        "type": "stream_event",
                        "event": {
                            "type": "content_block_start",
                            "index": idx,
                            "content_block": {"type": "text", "text": ""},
                        },
                    }
                )
            idx = len(turn.blocks) - 1
            turn.blocks[idx]["text"] = f"{turn.blocks[idx].get('text', '')}{chunk}"
            self._event_queue.put_nowait(
                {
                    "type": "stream_event",
                    "event": {
                        "type": "content_block_delta",
                        "index": idx,
                        "delta": {"type": "text_delta", "text": chunk},
                    },
                }
            )
            return

        if kind == "agent_thought_chunk":
            chunk = _extract_chunk_text(update)
            if not chunk:
                return
            self._ensure_stream_started(turn)
            if not turn.blocks or turn.blocks[-1].get("type") != "thinking":
                idx = len(turn.blocks)
                turn.blocks.append({"type": "thinking", "thinking": ""})
                self._event_queue.put_nowait(
                    {
                        "type": "stream_event",
                        "event": {
                            "type": "content_block_start",
                            "index": idx,
                            "content_block": {"type": "thinking", "thinking": ""},
                        },
                    }
                )
            idx = len(turn.blocks) - 1
            turn.blocks[idx]["thinking"] = f"{turn.blocks[idx].get('thinking', '')}{chunk}"
            self._event_queue.put_nowait(
                {
                    "type": "stream_event",
                    "event": {
                        "type": "content_block_delta",
                        "index": idx,
                        "delta": {"type": "thinking_delta", "thinking": chunk},
                    },
                }
            )
            return

        if kind in {"tool_call", "tool_call_update"}:
            tool_id = str(update.get("toolCallId") or f"tool-{uuid.uuid4().hex[:8]}")
            title = str(update.get("title") or update.get("toolName") or update.get("kind") or "tool")
            raw_input_val = update.get("rawInput")
            raw_input: dict[str, Any] = raw_input_val if isinstance(raw_input_val, dict) else {}
            if tool_id not in turn.emitted_tool_ids:
                turn.emitted_tool_ids.add(tool_id)
                self._ensure_stream_started(turn)
                idx = len(turn.blocks)
                tool_block = {"type": "tool_use", "id": tool_id, "name": title, "input": raw_input}
                turn.blocks.append(tool_block)
                self._event_queue.put_nowait(
                    {
                        "type": "stream_event",
                        "event": {
                            "type": "content_block_start",
                            "index": idx,
                            "content_block": tool_block,
                        },
                    }
                )
            status = str(update.get("status") or "").lower()
            if status in {"completed", "failed"} and tool_id not in turn.completed_tool_ids:
                turn.completed_tool_ids.add(tool_id)
                self._event_queue.put_nowait(
                    {
                        "type": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": tool_id,
                                "content": _extract_tool_output_text(update),
                                "is_error": status == "failed",
                            }
                        ],
                        "uuid": f"tr-{uuid.uuid4().hex[:8]}",
                        "timestamp": utc_now_iso(),
                    }
                )
            return

        if kind == "usage_update" or "usage" in update:
            normalized = _normalize_usage_dict(update.get("usage") or update)
            if normalized is not None:
                turn.usage = normalized

    async def send_message(
        self,
        content: str | list[dict[str, Any]],
        *,
        message_uuid: str,
        priority: Literal["now"] | None = None,
    ) -> InputReceipt:
        del priority
        if self._closed or self._process is None or self._process.returncode is not None:
            raise EngineInputNotSentError("ACP session is closed")
        if not self._engine_thread_id:
            raise EngineInputNotSentError("ACP session has not been initialized")

        queued = self._turn_lock.locked()
        task = asyncio.create_task(
            self._run_prompt_turn(content, message_uuid=message_uuid),
            name=f"acp-turn-{message_uuid[:8]}",
        )
        self._turn_tasks.add(task)
        task.add_done_callback(self._turn_tasks.discard)
        return InputReceipt(message_uuid=message_uuid, accepted_by_engine=True, queued=queued)

    async def _run_prompt_turn(self, content: str | list[dict[str, Any]], *, message_uuid: str) -> None:
        async with self._turn_lock:
            if self._closed:
                return
            turn = _TurnAccumulator(
                message_uuid=message_uuid,
                message_id=f"acp-msg-{uuid.uuid4().hex[:10]}",
            )
            self._active_turn = turn
            self._event_queue.put_nowait({"type": "system", "subtype": "session_state_changed", "state": "running"})
            self._event_queue.put_nowait(
                {"type": "command_lifecycle", "command_uuid": message_uuid, "state": "started"}
            )
            self._event_queue.put_nowait(
                {
                    "type": "user",
                    "uuid": message_uuid,
                    "content": content,
                    "timestamp": utc_now_iso(),
                }
            )

            prefix = ""
            if self._system_prompt_pending and self._spec.append_system_prompt:
                prefix = self._spec.append_system_prompt
                self._system_prompt_pending = False

            prompt_blocks = _content_to_acp_blocks(content, prefix=prefix)
            model_name = self._active_model or self._features.agent_name or "acp"
            try:
                resp = await self._send_rpc(
                    "session/prompt",
                    {
                        "sessionId": self._engine_thread_id,
                        "prompt": prompt_blocks,
                    },
                    timeout_s=None,
                )
            except asyncio.CancelledError:
                self._active_turn = None
                raise
            except Exception as exc:
                self._active_turn = None
                if not self._closed:
                    self._event_queue.put_nowait(
                        {
                            "type": "result",
                            "subtype": "error_during_execution",
                            "is_error": True,
                            "result": redact_diagnostic_text(exc),
                            "session_id": self._engine_thread_id,
                            "timestamp": utc_now_iso(),
                        }
                    )
                    self._event_queue.put_nowait(
                        {"type": "system", "subtype": "session_state_changed", "state": "idle"}
                    )
                return

            self._active_turn = None
            resp_usage = _normalize_usage_dict(resp.get("usage") or _extract_dict(resp, "_meta").get("usage"))
            final_usage = resp_usage or turn.usage
            if not turn.blocks and isinstance(resp.get("output"), str) and resp["output"].strip():
                turn.blocks.append({"type": "text", "text": resp["output"].strip()})

            final_text = "\n".join(
                str(block.get("text") or "")
                for block in turn.blocks
                if block.get("type") == "text" and block.get("text")
            ).strip()

            if turn.blocks:
                assistant_frame: dict[str, Any] = {
                    "type": "assistant",
                    "message_id": turn.message_id,
                    "model": model_name,
                    "content": list(turn.blocks),
                    "uuid": f"asst-{uuid.uuid4().hex[:8]}",
                    "timestamp": utc_now_iso(),
                }
                if final_usage is not None:
                    assistant_frame["usage"] = final_usage
                self._event_queue.put_nowait(assistant_frame)

            stop_reason = str(resp.get("stopReason") or resp.get("stop_reason") or "end_turn").lower()
            if stop_reason == "cancelled":
                result_frame: dict[str, Any] = {
                    "type": "result",
                    "subtype": "interrupted",
                    "session_status": "interrupted",
                    "is_error": False,
                    "result": final_text,
                    "session_id": self._engine_thread_id,
                    "timestamp": utc_now_iso(),
                }
            else:
                result_frame = {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": final_text,
                    "session_id": self._engine_thread_id,
                    "timestamp": utc_now_iso(),
                }
            if final_usage is not None:
                result_frame["model_usage"] = {
                    model_name: {
                        "inputTokens": final_usage.get("input_tokens", 0),
                        "outputTokens": final_usage.get("output_tokens", 0),
                        "cacheReadInputTokens": final_usage.get("cache_read_input_tokens", 0),
                        "cacheCreationInputTokens": final_usage.get("cache_creation_input_tokens", 0),
                    }
                }
            self._event_queue.put_nowait(result_frame)
            self._event_queue.put_nowait({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    async def cancel_queued_message(self, message_uuid: str) -> bool:
        del message_uuid
        return False

    async def interrupt(self) -> None:
        if self._engine_thread_id and self._process is not None and self._process.returncode is None:
            with contextlib.suppress(EngineInputNotSentError):
                await self._send_notification("session/cancel", {"sessionId": self._engine_thread_id})

    async def set_model(self, model: str | None) -> None:
        if not model or not model.strip() or not self._engine_thread_id:
            return
        cleaned = model.strip()
        try:
            await self._send_rpc(
                "session/set_model",
                {"sessionId": self._engine_thread_id, "modelId": cleaned},
                timeout_s=_RPC_CONTROL_TIMEOUT_S,
            )
            self._active_model = cleaned
            return
        except _AcpJsonRpcError as exc:
            if exc.code != -32601:
                raise
        await self._send_rpc(
            "session/set_config_option",
            {"sessionId": self._engine_thread_id, "configId": "model", "value": cleaned},
            timeout_s=_RPC_CONTROL_TIMEOUT_S,
        )
        self._active_model = cleaned

    def _resolve_permission_mode(self, mode: PermissionMode) -> PermissionMode:
        if self._spec.role == "review":
            if not self._capabilities.enforces_approval_required:
                raise EngineConnectionError("ACP review session requires an agent that enforces approval-required")
            return "approval-required"
        if (
            mode == "approval-required"
            and self._features.available_mode_ids is not None
            and not self._capabilities.enforces_approval_required
        ):
            raise EngineConnectionError("ACP agent does not offer an enforceable approval-required mode")
        return resolve_effective_permission_mode(
            mode,
            engine_kind="acp",
            supported_modes=self._capabilities.supported_permission_modes,
            enforces_approval_required=self._capabilities.enforces_approval_required,
        )

    async def set_permission_mode(self, mode: PermissionMode) -> None:
        effective = self._resolve_permission_mode(mode)
        tightening = effective == "approval-required" or (
            PERMISSION_MODES.index(effective) < PERMISSION_MODES.index(self._effective_permission_mode)
        )
        if self._engine_thread_id and self._features.available_mode_ids:
            target_mode = _select_acp_mode_id(effective, self._features.available_mode_ids)
            if target_mode is None and tightening:
                raise EngineConnectionError(f"ACP agent exposes no session mode for {effective}")
            if target_mode is not None:
                try:
                    await self._send_rpc(
                        "session/set_mode",
                        {"sessionId": self._engine_thread_id, "modeId": target_mode},
                        timeout_s=_RPC_CONTROL_TIMEOUT_S,
                    )
                except Exception as exc:
                    if tightening:
                        raise EngineConnectionError(f"ACP agent failed to enter {effective} mode") from exc
                    if not isinstance(exc, _AcpJsonRpcError):
                        raise
        self._effective_permission_mode = effective

    async def get_context_usage(self) -> dict[str, Any] | None:
        return None

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            item = await self._event_queue.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def close(self, *, interrupt_first: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        if interrupt_first and self._process is not None and self._process.returncode is None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(2.0):
                    await self.interrupt()

        for task in list(self._incoming_tasks.values()):
            if not task.done():
                task.cancel()
        if self._incoming_tasks:
            await asyncio.gather(*self._incoming_tasks.values(), return_exceptions=True)
        self._incoming_tasks.clear()

        for task in list(self._turn_tasks):
            if not task.done():
                task.cancel()
        if self._turn_tasks:
            await asyncio.gather(*self._turn_tasks, return_exceptions=True)
        self._turn_tasks.clear()

        proc = self._process
        if proc is not None:
            if proc.stdin is not None and not proc.stdin.is_closing():
                with contextlib.suppress(Exception):
                    proc.stdin.close()
            try:
                async with asyncio.timeout(2.0):
                    await proc.wait()
            except TimeoutError:
                await _terminate_process(proc)

        for reader in (self._stdout_task, self._stderr_task):
            if reader is not None and not reader.done():
                reader.cancel()
                with contextlib.suppress(BaseException):
                    await reader

        self._fail_pending_rpc(EngineConnectionError("ACP session closed"))
        self._event_queue.put_nowait(None)
        if self._cli_lease is not None:
            lease = self._cli_lease
            self._cli_lease = None
            await self._cli_manager.release_lease(lease)


@dataclass
class _AcpOAuthLoginProcess:
    login_id: str
    mode: Literal["browser", "remote_callback"]
    cli_path: str
    state_dir: str | None
    process: asyncio.subprocess.Process | None = None
    status: Literal["pending", "completed", "failed"] = "pending"
    authorize_url: str | None = None
    error: str | None = None
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    reader_task: asyncio.Task[None] | None = None


class AcpEngineDriver:
    """Shared ``AgentEngineDriver`` for Antigravity and custom local ACP agents."""

    def __init__(
        self,
        *,
        default_cli_path: str | None = None,
        oauth_timeout: float = 600,
        oauth_retention: float = 300,
        cli_manager: CliLifecycleManager | None = None,
    ) -> None:
        self._default_cli_path = default_cli_path
        self._oauth_timeout = oauth_timeout
        self._oauth_retention = oauth_retention
        self._cli_manager = cli_manager
        self._oauth_logins: dict[str, _AcpOAuthLoginProcess] = {}

    def _active_cli_manager(self) -> CliLifecycleManager:
        return self._cli_manager if self._cli_manager is not None else get_cli_lifecycle_manager()

    @property
    def engine_kind(self) -> str:
        return "acp"

    @property
    def capabilities(self) -> EngineCapabilities:
        return ACP_BASE_CAPABILITIES

    async def open_session(self, spec: EngineSessionSpec) -> AcpSessionHandle:
        return AcpSessionHandle(
            spec=spec,
            default_cli_path=self._default_cli_path,
            cli_manager=self._active_cli_manager(),
        )

    async def probe_auth(
        self,
        *,
        cli_path: str | None = None,
        state_dir: str | None = None,
        cli_args: Sequence[str] | None = None,
    ) -> EngineAuthProbe:
        data_root = (await asyncio.to_thread(DataRootLayout.current)).root
        target_cli = (cli_path or "").strip() or self._default_cli_path
        literal_args: list[str] = list(cli_args) if cli_args is not None else []
        try:
            if target_cli and cli_args is not None:
                resolved_exe, literal_args = await asyncio.to_thread(
                    validate_literal_argv,
                    [target_cli, *literal_args],
                    data_root=data_root,
                    require_exists=True,
                )
            else:
                resolved = await asyncio.to_thread(
                    resolve_cli_executable,
                    "acp",
                    explicit_path=target_cli,
                    data_root=data_root,
                )
                resolved_exe = resolved.executable_path
        except CliPathUnsafeError, CliPathInvalidError:
            return EngineAuthProbe(engine_kind="acp", cli_installed=False)

        if not resolved_exe:
            return EngineAuthProbe(engine_kind="acp", cli_installed=False)

        is_ag = _is_antigravity_target(preset_id=None, executable_path=resolved_exe) and cli_args is None
        probe_args = list(literal_args)
        if is_ag:
            probe_args = ["acp", "--stdio", "--process-per-session"]
            if state_dir and state_dir.strip():
                probe_args.extend(["--gemini-dir", state_dir.strip()])

        env = await asyncio.to_thread(build_agent_cli_env)
        cli_version: str | None = None
        if is_ag:
            try:
                ver_proc = await asyncio.create_subprocess_exec(
                    resolved_exe,
                    "--version",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                )
                async with asyncio.timeout(5.0):
                    ver_out, _ = await ver_proc.communicate()
                text = ver_out.decode("utf-8", errors="replace").strip()
                if text:
                    cli_version = text.splitlines()[0].strip()[:120]
            except Exception:
                cli_version = None

        tmp_dir_holder: list[str] = []

        def _create_probe_dir() -> str:
            path = tempfile.mkdtemp(prefix="arcreel-acp-probe-")
            tmp_dir_holder.append(path)
            return path

        def _cleanup_probe_dir() -> None:
            while tmp_dir_holder:
                shutil.rmtree(tmp_dir_holder.pop(), ignore_errors=True)  # hard-delete: temp -- 清理 ACP 探测临时目录

        try:
            tmp_dir = await run_sync_transaction(_create_probe_dir)
            try:
                proc = await asyncio.create_subprocess_exec(
                    resolved_exe,
                    *probe_args,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=tmp_dir,
                    env=env,
                    limit=_CLI_STDOUT_BUFFER_LIMIT,
                )
            except OSError:
                return EngineAuthProbe(
                    engine_kind="acp",
                    cli_installed=False,
                    cli_path=resolved_exe,
                    state_dir=state_dir,
                )

            try:
                assert proc.stdin is not None
                assert proc.stdout is not None
                init_req = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": 1,
                        "clientCapabilities": {},
                        "clientInfo": {"name": "arcreel-probe", "version": "1.0.0"},
                    },
                }
                proc.stdin.write((json.dumps(init_req) + "\n").encode("utf-8"))
                await proc.stdin.drain()
                init_frame = await self._read_rpc_response_for(proc.stdout, target_id=1, timeout_s=_PROBE_TIMEOUT_S)
                raw_init_res = init_frame.get("result")
                init_result: dict[str, Any] = raw_init_res if isinstance(raw_init_res, dict) else {}
                _, features = negotiate_acp_capabilities(init_result)
                cli_version = cli_version or features.agent_version

                new_req = {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "session/new",
                    "params": {"cwd": tmp_dir, "mcpServers": []},
                }
                proc.stdin.write((json.dumps(new_req) + "\n").encode("utf-8"))
                await proc.stdin.drain()
                new_frame = await self._read_rpc_response_for(proc.stdout, target_id=2, timeout_s=_PROBE_TIMEOUT_S)
                if "error" in new_frame and isinstance(new_frame["error"], dict):
                    return EngineAuthProbe(
                        engine_kind="acp",
                        cli_installed=True,
                        cli_path=resolved_exe,
                        cli_version=cli_version,
                        logged_in=False,
                        auth_method="oauth-personal" if is_ag else "acp",
                        state_dir=state_dir,
                    )

                raw_session_res = new_frame.get("result")
                session_result: dict[str, Any] = raw_session_res if isinstance(raw_session_res, dict) else {}
                _, post_features = negotiate_acp_capabilities(init_result, session_result)
                acct_ref, acct_label = _derive_acp_account_ref(
                    is_antigravity=is_ag,
                    state_dir=state_dir,
                    session_result=session_result,
                )
                return EngineAuthProbe(
                    engine_kind="acp",
                    cli_installed=True,
                    cli_path=resolved_exe,
                    cli_version=cli_version,
                    logged_in=True,
                    auth_method="oauth-personal" if is_ag else "local_acp",
                    account_ref=acct_ref,
                    account_label=acct_label or features.agent_name or Path(resolved_exe).name,
                    state_dir=state_dir,
                    available_models=list(post_features.available_models),
                )
            except Exception:
                return EngineAuthProbe(
                    engine_kind="acp",
                    cli_installed=True,
                    cli_path=resolved_exe,
                    cli_version=cli_version,
                    logged_in=False,
                    state_dir=state_dir,
                )
            finally:
                await _terminate_process(proc)
        finally:
            await run_sync_transaction(_cleanup_probe_dir)

    @staticmethod
    async def _read_rpc_response_for(
        stdout: asyncio.StreamReader,
        *,
        target_id: int,
        timeout_s: float,
    ) -> dict[str, Any]:
        async with asyncio.timeout(timeout_s):
            while True:
                raw = await stdout.readline()
                if not raw:
                    raise EngineConnectionError("ACP process closed stdout during probe")
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("{"):
                    continue
                try:
                    frame = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(frame, dict) and frame.get("id") == target_id:
                    return frame

    async def start_oauth_login(
        self,
        *,
        mode: Literal["browser", "remote_callback"] = "browser",
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> OAuthLoginStart:
        data_root = (await asyncio.to_thread(DataRootLayout.current)).root
        try:
            resolved = await asyncio.to_thread(
                resolve_cli_executable,
                "acp",
                explicit_path=(cli_path or "").strip() or self._default_cli_path,
                data_root=data_root,
            )
        except CliPathUnsafeError as exc:
            raise EngineConnectionError(str(exc)) from exc
        if not resolved.executable_path:
            raise EngineCLINotFoundError("Antigravity CLI (`agy`) not found.")

        env = await asyncio.to_thread(build_agent_cli_env)
        if mode == "remote_callback":
            env["BROWSER"] = "/bin/echo" if sys.platform != "win32" else "echo"
            env["NO_BROWSER"] = "1"

        cmd = [resolved.executable_path, "acp", "--login"]
        if state_dir and state_dir.strip():
            cmd.extend(["--gemini-dir", state_dir.strip()])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        login_id = f"acp-oauth-{uuid.uuid4().hex[:12]}"
        state = _AcpOAuthLoginProcess(
            login_id=login_id,
            mode=mode,
            cli_path=resolved.executable_path,
            state_dir=state_dir,
            process=proc,
        )
        self._oauth_logins[login_id] = state
        url_ready = asyncio.Event()

        async def _monitor() -> None:
            try:
                async with asyncio.timeout(self._oauth_timeout):
                    assert proc.stdout is not None
                    while True:
                        raw = await proc.stdout.readline()
                        if not raw:
                            break
                        text = raw.decode("utf-8", errors="replace").strip()
                        if text:
                            match = _URL_RE.search(text)
                            if match and state.authorize_url is None:
                                state.authorize_url = match.group(0).rstrip(").,]")
                                url_ready.set()
                    rc = await proc.wait()
                    probe = await self.probe_auth(cli_path=state.cli_path, state_dir=state_dir)
                    if rc == 0 and probe.logged_in:
                        state.status = "completed"
                        state.account_ref = probe.account_ref
                        state.account_label = probe.account_label
                        state.plan_tier = probe.plan_tier
                    else:
                        state.status = "failed"
                        state.error = f"Antigravity login exited with code {rc}"
            except TimeoutError:
                state.status = "failed"
                state.error = "OAuth login expired"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                state.status = "failed"
                state.error = redact_diagnostic_text(exc)
            finally:
                await _terminate_process(proc)
                state.process = None
                url_ready.set()
                asyncio.get_running_loop().call_later(self._oauth_retention, self._oauth_logins.pop, login_id, None)

        state.reader_task = asyncio.create_task(_monitor(), name=f"acp-oauth-{login_id}")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(url_ready.wait(), timeout=5.0)
        return self._to_oauth_response(state)

    async def poll_oauth_login(self, login_id: str) -> OAuthLoginStart:
        state = self._oauth_logins.get(login_id)
        if state is None:
            raise EngineConnectionError(f"oauth login session not found: {login_id}")
        return self._to_oauth_response(state)

    async def complete_oauth_callback(
        self,
        login_id: str,
        *,
        callback_url: str | None = None,
        code: str | None = None,
    ) -> OAuthLoginStart:
        state = self._oauth_logins.get(login_id)
        if state is None:
            raise EngineConnectionError(f"oauth login session not found: {login_id}")
        if state.status != "pending":
            return self._to_oauth_response(state)

        submission = (callback_url or "").strip() or (code or "").strip()
        if not submission:
            raise EngineConnectionError("either callback_url or code is required")

        proc = state.process
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            raise EngineConnectionError("Antigravity login process is no longer accepting input")
        proc.stdin.write((submission + "\n").encode("utf-8"))
        await proc.stdin.drain()

        if state.reader_task is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(state.reader_task), timeout=15.0)
        return await self.poll_oauth_login(login_id)

    async def get_account_limits(
        self,
        *,
        account_ref: str | None = None,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> list[AccountLimitWindow]:
        del account_ref, cli_path, state_dir
        return []

    @staticmethod
    def _to_oauth_response(state: _AcpOAuthLoginProcess) -> OAuthLoginStart:
        return OAuthLoginStart(
            login_id=state.login_id,
            engine_kind="acp",
            mode=state.mode,
            status=state.status,
            authorize_url=state.authorize_url,
            account_ref=state.account_ref,
            account_label=state.account_label,
            plan_tier=state.plan_tier,
            error=state.error,
        )


__all__ = [
    "ACP_BASE_CAPABILITIES",
    "ISOLATED_SESSION_MCP_BRIDGE_ARGS",
    "AcpEngineDriver",
    "AcpNegotiatedFeatures",
    "AcpSessionHandle",
    "PermissionModeUnsupportedError",
    "build_acp_mcp_servers",
    "negotiate_acp_capabilities",
    "resolve_acp_cli_path",
]
