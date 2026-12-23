"""Shared Agent Client Protocol (ACP) engine driver covering Antigravity and custom local ACP agents."""

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import shutil
import sys
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, Literal

from arcreel_catalog_core import ReasoningEffort
from lib.agent.acp_registry import (
    ACP_CUSTOM_PRESET_ID,
    ANTIGRAVITY_PRESET_ID,
    get_acp_registry_entry,
    is_antigravity_preset_id,
)
from lib.agent.cli_lifecycle import (
    CliPathInvalidError,
    resolve_cli_executable,
    validate_literal_argv,
)
from lib.agent.permissions import (
    PERMISSION_MODES,
    PermissionMode,
    PermissionModeUnsupportedError,
    classify_tool_approval_category,
)
from lib.agent.session_config import set_cached_acp_models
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
    EngineError,
    EngineInputNotSentError,
    EngineProcessError,
    EngineSessionSpec,
    InputReceipt,
    OAuthInteraction,
    OAuthLoginStart,
)
from server.agent_runtime.drivers.base import (
    SubprocessSessionHandleBase,
    cancel_and_drain_tasks,
    fail_pending_futures,
    iter_json_object_lines,
    probe_cli_version,
    shutdown_subprocess,
    spawn_cli,
    terminate_subprocess,
)
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_runtime.oauth_callback import has_loopback_callback
from server.agent_runtime.process_env import build_agent_cli_env
from server.agent_runtime.skill_discovery import record_commands
from server.agent_runtime.slash_commands import is_non_steerable_command, translate_skill_command

logger = logging.getLogger(__name__)

_ARCREEL_SOURCE_ROOT = Path(__file__).resolve().parents[3]
ISOLATED_SESSION_MCP_BRIDGE_ARGS: tuple[str, ...] = (
    "-I",
    "-c",
    f"import sys; sys.path.insert(0, {str(_ARCREEL_SOURCE_ROOT)!r}); "
    "from server.mcp.session_mcp_stdio_bridge import main; raise SystemExit(main())",
)

_CLI_STDOUT_BUFFER_LIMIT = 32 * 1024 * 1024
_RPC_INIT_TIMEOUT_S = 30.0
_RPC_CONTROL_TIMEOUT_S = 30.0
_CANCEL_REPLY_TIMEOUT_S = 1.0
_PROBE_TIMEOUT_S = 15.0
_ANTIGRAVITY_FAST_PROBE_TIMEOUT_S = 5.0
_URL_RE = re.compile(r"https://[^\s\"'<>]+")
_ANTIGRAVITY_BINARY_STEMS = frozenset({"agy", "antigravity"})
ACP_BASE_CAPABILITIES = EngineCapabilities(
    engine_kind="acp",
    supported_permission_modes=["approval-required", "auto-accept-edits", "auto", "full-access"],
    enforces_approval_required=True,
    supports_input_receipt=True,
    supports_steer=False,
    supports_interrupt=True,
    supports_cold_resume=True,
    supports_native_fork=False,
    supports_questions=True,
    supports_approvals=True,
    supports_hot_model_switch=True,
    supports_context_usage=True,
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
    supports_native_set_model: bool = False
    model_config_id: str | None = None
    available_mode_ids: tuple[str, ...] | None = None
    current_mode_id: str | None = None
    available_models: tuple[dict[str, Any], ...] = ()
    reasoning_config_id: str | None = None
    reasoning_option_values: tuple[str, ...] = ()
    config_options: tuple[dict[str, Any], ...] = ()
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


def _cache_antigravity_models(features: AcpNegotiatedFeatures) -> None:
    model_ids = []
    for model in features.available_models:
        model_id = model.get("modelId") or model.get("model_id") or model.get("id")
        if isinstance(model_id, str) and model_id.strip():
            model_ids.append(model_id.strip())
    if model_ids:
        set_cached_acp_models(ANTIGRAVITY_PRESET_ID, model_ids)


def _is_antigravity_target(
    *,
    preset_id: str | None,
    executable_path: str | None,
    data_root: Path | None = None,
    load_from_disk: bool = False,
) -> bool:
    if is_antigravity_preset_id(preset_id):
        return True
    if preset_id == ACP_CUSTOM_PRESET_ID:
        return False
    if preset_id and get_acp_registry_entry(preset_id, data_root=data_root, load_from_disk=load_from_disk) is not None:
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


_REASONING_CONFIG_IDS = frozenset({"thought_level", "reasoning_effort", "thinking_level", "effort", "thinking"})


def _extract_config_option_values(opt: Mapping[str, Any]) -> tuple[str, ...]:
    raw_options = opt.get("options")
    if not isinstance(raw_options, list):
        return ()
    values: list[str] = []
    for item in raw_options:
        if not isinstance(item, Mapping):
            continue
        nested = item.get("options")
        if isinstance(nested, list):
            values.extend(
                sub["value"].strip()
                for sub in nested
                if isinstance(sub, Mapping) and isinstance(sub.get("value"), str) and sub["value"].strip()
            )
        elif isinstance(item.get("value"), str) and item["value"].strip():
            values.append(item["value"].strip())
    return tuple(dict.fromkeys(values))


def _parse_acp_config_options(
    raw_options: Any,
) -> tuple[bool, str | None, str | None, tuple[str, ...], tuple[dict[str, Any], ...]]:
    if not isinstance(raw_options, list):
        return False, None, None, (), ()
    supports_model = False
    model_config_id: str | None = None
    reasoning_config_id: str | None = None
    reasoning_values: tuple[str, ...] = ()
    parsed: list[dict[str, Any]] = []
    for opt in raw_options:
        if not isinstance(opt, Mapping):
            continue
        parsed.append(dict(opt))
        opt_id = str(opt.get("id") or "").strip()
        opt_cat = str(opt.get("category") or "").strip().lower()
        if opt_id == "model" or opt_cat == "model":
            supports_model = True
            if model_config_id is None and opt_id:
                model_config_id = opt_id
        if reasoning_config_id is None and (
            opt_id.lower() in _REASONING_CONFIG_IDS or opt_cat in _REASONING_CONFIG_IDS
        ):
            reasoning_config_id = opt_id or opt_cat
            reasoning_values = _extract_config_option_values(opt)
    return supports_model, model_config_id, reasoning_config_id, reasoning_values, tuple(parsed)


_ACP_EFFORT_NAMES: dict[ReasoningEffort, tuple[str, ...]] = {
    "off": ("off", "none", "disabled", "0"),
    "low": ("low", "minimal", "min"),
    "medium": ("medium", "med", "normal", "default"),
    "high": ("high",),
    "xhigh": ("xhigh", "extra_high", "very_high"),
    "max": ("max",),
}


def _native_efforts(values: Sequence[str]) -> dict[ReasoningEffort, str] | None:
    if not values:
        return None
    by_name = {value.lower(): value for value in values}
    levels = {}
    for effort, names in _ACP_EFFORT_NAMES.items():
        for name in names:
            if name in by_name:
                levels[effort] = by_name[name]
                break
    return levels


def _antigravity_state_args(state_dir: str | None) -> list[str]:
    cleaned = (state_dir or "").strip()
    if not cleaned:
        return []
    return ["--gemini-dir", cleaned, "--app-data-dir", str(Path(cleaned) / "app-data")]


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
    supported_modes: list[PermissionMode] | None = None
    native_auto = False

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

    for container in (
        agent_caps,
        perm_raw if isinstance(perm_raw, dict) else {},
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
        native_auto |= _extract_bool(container, "nativeAuto", "native_auto") is True
        parsed_modes = _parse_supported_modes_list(
            container.get("supportedPermissionModes", container.get("supported_permission_modes"))
        )
        if parsed_modes is not None:
            supported_modes = parsed_modes

    available_mode_ids: tuple[str, ...] | None = None
    current_mode_id: str | None = None
    available_models: list[dict[str, Any]] = []
    model_config_id: str | None = None
    reasoning_config_id: str | None = None
    reasoning_option_values: tuple[str, ...] = ()
    config_options: tuple[dict[str, Any], ...] = ()
    supports_native_set_model = isinstance(session_caps.get("setModel"), dict) or isinstance(
        session_caps.get("set_model"), dict
    )
    supports_set_model = supports_native_set_model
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
                supports_native_set_model = True
                supports_set_model = True
        cfg_model, model_config_id, reasoning_config_id, reasoning_option_values, config_options = (
            _parse_acp_config_options(session_result.get("configOptions"))
        )
        if cfg_model:
            supports_set_model = True

    resolved_modes: list[PermissionMode] = (
        list(supported_modes) if supported_modes is not None else list(PERMISSION_MODES)
    )
    if available_mode_ids is not None:
        matched_modes: list[PermissionMode] = [
            mode for mode in resolved_modes if _select_acp_mode_id(mode, available_mode_ids)
        ]
        if matched_modes:
            resolved_modes = matched_modes
    if not enforces_approval_required:
        resolved_modes = [mode for mode in resolved_modes if mode == "full-access"]
    enforces_approval_required = "approval-required" in resolved_modes

    caps = EngineCapabilities(
        engine_kind="acp",
        supported_permission_modes=resolved_modes,
        native_auto=native_auto and "auto" in resolved_modes,
        enforces_approval_required=enforces_approval_required,
        supports_input_receipt=True,
        supports_steer=False,
        supports_interrupt=True,
        supports_cold_resume=supports_cold_resume,
        supports_native_fork=False,
        supports_questions=True,
        supports_approvals=enforces_approval_required,
        supports_hot_model_switch=supports_set_model,
        supports_hot_effort_switch=bool(reasoning_config_id),
        native_reasoning_efforts=_native_efforts(reasoning_option_values),
        supports_context_usage=True,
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
        supports_native_set_model=supports_native_set_model,
        model_config_id=model_config_id,
        available_mode_ids=available_mode_ids,
        current_mode_id=current_mode_id,
        available_models=tuple(available_models),
        reasoning_config_id=reasoning_config_id,
        reasoning_option_values=reasoning_option_values,
        config_options=config_options,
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
    - ``role="probe"`` mounts no MCPs.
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

    if spec.role == "probe":
        return servers

    for srv in spec.mcp_servers:
        if not srv.enabled or srv.name.lower() in RESERVED_MCP_SERVER_NAMES:
            continue
        if srv.transport == "stdio" and srv.command:
            servers.append(
                {
                    "name": srv.name,
                    "command": srv.command,
                    "args": list(srv.args),
                    "env": [{"name": k, "value": v} for k, v in srv.env.items()],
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
        except CliPathInvalidError as exc:
            if exc.message_key == "cli_path_missing":
                raise EngineCLINotFoundError(str(exc)) from exc
            raise EngineConnectionError(str(exc)) from exc
    else:
        resolved = resolve_cli_executable(
            "acp",
            explicit_path=fallback_explicit,
            data_root=spec.data_root,
            project_cwd=spec.project_cwd,
        )
        if not resolved.executable_path:
            raise EngineCLINotFoundError(
                "Antigravity / ACP CLI not found. Install Antigravity CLI (`agy`) or configure a local ACP command."
            )
        executable = resolved.executable_path
        literal_args = list(conn_cli_args) if conn_cli_args is not None else []

    is_antigravity = _is_antigravity_target(
        preset_id=preset_id,
        executable_path=executable,
        data_root=spec.data_root,
        load_from_disk=True,
    )
    if not is_antigravity and not literal_args:
        entry = get_acp_registry_entry(preset_id, data_root=spec.data_root, load_from_disk=True)
        if entry is not None:
            literal_args = list(entry.args)

    # Never bypass prompts at process launch, before session mode negotiation.
    filtered = []
    skip_dir_value = False
    for arg in literal_args:
        if skip_dir_value:
            skip_dir_value = False
            if not arg.startswith("--"):
                continue
        flag, separator, _ = arg.partition("=")
        if is_antigravity and flag in {"--gemini-dir", "--gemini_dir", "--app-data-dir", "--app_data_dir"}:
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
            owned_args.extend(_antigravity_state_args(conn.state_dir))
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
        "auto-accept-edits": ("auto-accept-edits", "accept-edits", "acceptedits"),
        "auto": ("auto",),
        "full-access": ("full-access", "bypass", "bypasspermissions", "yolo"),
    }
    for candidate in preferences[mode]:
        if candidate in by_lower:
            return by_lower[candidate]
    return None


@dataclass(frozen=True, slots=True)
class _ResolvedAcpToolCall:
    tool_name: str
    title: str
    tool_input: dict[str, Any]
    mcp_category: Literal["mcp_elicitation", "generic"] | None = None


def _resolve_acp_tool_call(tool_call: Mapping[str, Any]) -> _ResolvedAcpToolCall:
    name = str(
        tool_call.get("toolName") or tool_call.get("name") or tool_call.get("title") or tool_call.get("kind") or "tool"
    )
    title = str(tool_call.get("title") or name)
    raw = tool_call.get("rawInput")
    tool_input: dict[str, Any] = dict(raw) if isinstance(raw, Mapping) else {}
    if name.strip().lower() != "call_mcp_tool":
        return _ResolvedAcpToolCall(name, title, tool_input)

    server = tool_input.get("ServerName", tool_input.get("serverName", tool_input.get("server_name")))
    inner = tool_input.get("ToolName", tool_input.get("toolName", tool_input.get("tool_name")))
    args = tool_input.get("Arguments", tool_input.get("arguments"))
    if (
        isinstance(server, str)
        and server.strip().lower() == "arcreel"
        and isinstance(inner, str)
        and re.fullmatch(r"\S+", inner.strip())
        and (args is None or isinstance(args, Mapping))
    ):
        name = f"mcp__arcreel__{inner.strip()}"
        return _ResolvedAcpToolCall(name, name, dict(args) if args is not None else {}, "mcp_elicitation")
    return _ResolvedAcpToolCall(name, title, tool_input, "generic")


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


_terminate_process = terminate_subprocess


@dataclass
class _TurnAccumulator:
    message_uuid: str
    message_id: str
    accepted: bool = False
    cancelled_before_send: bool = False
    started_stream: bool = False
    blocks: list[dict[str, Any]] = field(default_factory=list)
    pending_mcp_calls: dict[str, _ResolvedAcpToolCall] = field(default_factory=dict)
    emitted_tool_ids: set[str] = field(default_factory=set)
    completed_tool_ids: set[str] = field(default_factory=set)
    usage: dict[str, int] | None = None


class AcpSessionHandle(SubprocessSessionHandleBase):
    """Live JSON-RPC 2.0 ACP session driving Antigravity or any custom local ACP subprocess."""

    engine_label = "ACP subprocess"
    stderr_log_prefix = "acp"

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
        self._close_task: asyncio.Task[None] | None = None
        self._suppressing_replay = False
        self._is_antigravity = False
        self._capabilities: EngineCapabilities = ACP_BASE_CAPABILITIES
        self._features: AcpNegotiatedFeatures = AcpNegotiatedFeatures()
        self._effective_permission_mode = self._resolve_permission_mode(spec.permission_mode)
        self._engine_thread_id: str | None = spec.resume_thread_id
        self._account_ref: str | None = None
        self._active_model: str | None = spec.model
        self._active_reasoning_effort: ReasoningEffort | None = spec.reasoning_effort
        self._context_usage: dict[str, Any] | None = None
        self._active_turn: _TurnAccumulator | None = None
        self._system_prompt_pending: bool = bool(
            (spec.append_system_prompt or spec.deferred_system_prompt)
            and not spec.resume_thread_id
            and not spec.fork_from_thread_id
        )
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

    async def _resolve_system_prompt(self) -> str:
        if self._spec.deferred_system_prompt:
            return await asyncio.to_thread(self._spec.deferred_system_prompt)
        return self._spec.append_system_prompt

    async def start(self) -> None:
        try:
            await self._start()
        except BaseException:
            await self.close()
            raise

    async def _start(self) -> None:
        executable, literal_args, is_antigravity = await run_sync_transaction(
            _resolve_acp_launch_argv,
            self._spec,
            default_cli_path=self._default_cli_path,
        )
        self._is_antigravity = is_antigravity
        self._spawned_argv = (executable, *literal_args)

        def build_env() -> dict[str, str]:
            env = build_agent_cli_env()
            env.update(self._spec.env_overrides)
            if is_antigravity and self._spec.connection and (self._spec.connection.state_dir or "").strip():
                env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
            env["PWD"] = str(self._spec.project_cwd)
            return env

        env = await asyncio.to_thread(build_env)
        try:
            proc = await spawn_cli(
                executable,
                *literal_args,
                engine="acp",
                spec=self._spec,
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
        if self._spec.role != "probe":
            self._capabilities.resolve_permission_mode(self._spec.permission_mode)
        else:
            self._resolve_permission_mode(self._spec.permission_mode)

        mcp_servers = build_acp_mcp_servers(
            self._spec,
            supports_http_mcp=self._features.supports_http_mcp,
        )
        self._injected_mcp_servers = mcp_servers

        if self._spec.fork_from_thread_id:
            if not self._features.supports_fork_session or self._spec.fork_anchor_uuid:
                raise CapabilityUnsupportedError("native_fork", engine_kind="acp")
            fork_params: dict[str, Any] = {
                "sessionId": self._spec.fork_from_thread_id,
                "cwd": str(self._spec.project_cwd),
                "mcpServers": mcp_servers,
            }
            session_result = await self._send_rpc(
                "session/fork",
                fork_params,
                timeout_s=_RPC_INIT_TIMEOUT_S,
            )
            sid = session_result.get("sessionId")
            if not isinstance(sid, str) or not sid.strip():
                raise EngineConnectionError("ACP session/fork response missing sessionId")
            self._engine_thread_id = sid.strip()
        elif self._spec.resume_thread_id:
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
            if self._system_prompt_pending and self._features.supports_antigravity_system_prompt_append:
                new_params["_meta"] = {
                    "antigravity": {
                        "systemPrompt": {"append": await self._resolve_system_prompt()},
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
        if self._is_antigravity:
            _cache_antigravity_models(self._features)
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

        effort = self._spec.reasoning_effort
        levels = self.capabilities.native_reasoning_efforts
        if levels and effort not in levels:
            effort = "medium" if "medium" in levels else next(iter(levels))
        if self.can_hot_switch_reasoning_effort(effort):
            try:
                await self.set_reasoning_effort(effort)
            except _AcpJsonRpcError:
                self._active_reasoning_effort = None
        elif levels is not None:
            self._active_reasoning_effort = None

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

    async def _read_stdout(self) -> None:
        proc = self._process
        if proc is None or proc.stdout is None:
            self._event_queue.put_nowait(None)
            return
        try:
            async for frame in iter_json_object_lines(proc.stdout, logger=logger, label="ACP agent"):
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
        fail_pending_futures(self._pending_rpc, exc)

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
            with contextlib.suppress(EngineError, OSError, TimeoutError, RuntimeError):
                if method == "session/request_permission":
                    async with asyncio.timeout(_CANCEL_REPLY_TIMEOUT_S):
                        await self._send_rpc_result(req_id, {"outcome": {"outcome": "cancelled"}})
            raise
        except Exception as exc:
            with contextlib.suppress(EngineError, OSError, TimeoutError, RuntimeError):
                await self._send_rpc_error(req_id, -32000, redact_diagnostic_text(exc))

    async def _handle_permission_request(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_options = params.get("options")
        options = [opt for opt in raw_options if isinstance(opt, dict)] if isinstance(raw_options, list) else []
        raw_tool_call = params.get("toolCall") or _extract_dict(params, "subject").get("toolCall")
        tool_call: dict[str, Any] = raw_tool_call if isinstance(raw_tool_call, dict) else {}
        if self._spec.role == "probe":
            decision = "deny"
        elif self._effective_permission_mode == "full-access":
            decision = "allow_once"
        elif self._spec.on_approval is None:
            decision = "deny"
        else:
            call = _resolve_acp_tool_call(tool_call)
            category_hint = str(tool_call.get("kind") or call.tool_name)
            category = call.mcp_category or (
                "command"
                if category_hint in {"execute", "command", "terminal"}
                else "file_read"
                if category_hint in {"read", "search"}
                else "destructive"
                if category_hint == "delete"
                else "file_write"
                if category_hint in {"edit", "write", "move"}
                else classify_tool_approval_category(call.tool_name)
            )
            approval = ApprovalRequest(
                approval_id=f"apr-{uuid.uuid4().hex[:12]}",
                session_id=self._spec.session_id,
                category=category,
                tool_name=call.tool_name,
                title=call.title,
                description=str(params.get("description") or ""),
                tool_input=call.tool_input,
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

    def _confirm_prompt(self, turn: _TurnAccumulator) -> None:
        if not turn.accepted:
            turn.accepted = True
            self._event_queue.put_nowait(
                {"type": "command_lifecycle", "command_uuid": turn.message_uuid, "state": "accepted"}
            )

    def _handle_session_update(self, params: Any) -> None:
        if not isinstance(params, dict):
            return
        raw_update = params.get("update")
        update: dict[str, Any] = raw_update if isinstance(raw_update, dict) else params
        kind = str(update.get("sessionUpdate") or update.get("type") or "")

        if kind == "available_commands_update":
            record_commands(self._spec, update.get("availableCommands"), engine="acp")
            return
        if self._suppressing_replay:
            return
        if kind == "config_option_update":
            self._apply_config_options_snapshot(update.get("configOptions"))
            return

        if kind == "usage_update":
            self._record_context_usage_update(update)

        turn = self._active_turn
        if turn is None:
            return

        if kind in ("agent_message_chunk", "agent_thought_chunk", "tool_call"):
            self._confirm_prompt(turn)
        if kind == "agent_message_chunk":
            chunk = _extract_chunk_text(update)
            if not chunk:
                return
            self._flush_pending_mcp_calls(turn)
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
            self._flush_pending_mcp_calls(turn)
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
            status = str(update.get("status") or "").lower()
            terminal = status in {"completed", "failed"}
            if tool_id not in turn.emitted_tool_ids:
                # ACP updates can supply rawInput later without repeating the wrapper name.
                pending = turn.pending_mcp_calls.pop(tool_id, None)
                if pending is not None and not (update.get("toolName") or update.get("name")):
                    update = {**update, "toolName": pending.tool_name}
                call = _resolve_acp_tool_call(update)
                if call.mcp_category == "generic" and not call.tool_input and not terminal:
                    turn.pending_mcp_calls[tool_id] = call
                    return
                self._emit_tool_use(turn, tool_id, call)
            if terminal and tool_id not in turn.completed_tool_ids:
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

    def _flush_pending_mcp_calls(self, turn: _TurnAccumulator) -> None:
        for tool_id, call in turn.pending_mcp_calls.items():
            self._emit_tool_use(turn, tool_id, call)
        turn.pending_mcp_calls.clear()

    def _emit_tool_use(self, turn: _TurnAccumulator, tool_id: str, call: _ResolvedAcpToolCall) -> None:
        turn.emitted_tool_ids.add(tool_id)
        self._ensure_stream_started(turn)
        idx = len(turn.blocks)
        tool_block = {"type": "tool_use", "id": tool_id, "name": call.tool_name, "input": call.tool_input}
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

    def _record_context_usage_update(self, update: Mapping[str, Any]) -> None:
        raw_used = next(
            (
                update.get(k)
                for k in ("used", "contextUsed", "context_used", "totalTokens", "total_tokens")
                if k in update
            ),
            None,
        )
        raw_size = next(
            (update.get(k) for k in ("size", "contextSize", "context_size", "maxTokens", "max_tokens") if k in update),
            None,
        )
        if not isinstance(raw_used, int | float) or isinstance(raw_used, bool) or raw_used < 0:
            return
        used = int(raw_used)
        max_tokens = (
            int(raw_size)
            if isinstance(raw_size, int | float) and not isinstance(raw_size, bool) and raw_size > 0
            else None
        )
        percentage = round((used / max_tokens) * 100.0, 1) if max_tokens else None
        self._context_usage = {
            "totalTokens": used,
            "maxTokens": max_tokens,
            "percentage": percentage,
            "model": self._active_model or self._features.agent_name,
        }

    async def send_message(
        self,
        content: str | list[dict[str, Any]],
        *,
        message_uuid: str,
        priority: Literal["now"] | None = None,
    ) -> InputReceipt:
        if priority == "now" and is_non_steerable_command(content):
            raise EngineInputNotSentError("ACP /compact cannot steer into an active turn")
        if self._closed or self._process is None or self._process.returncode is not None:
            raise EngineInputNotSentError("ACP session is closed")
        if not self._engine_thread_id:
            raise EngineInputNotSentError("ACP session has not been initialized")

        task = asyncio.create_task(
            self._run_prompt_turn(content, message_uuid=message_uuid),
            name=f"acp-turn-{message_uuid[:8]}",
        )
        self._turn_tasks.add(task)
        task.add_done_callback(self._turn_tasks.discard)
        return InputReceipt(message_uuid=message_uuid, accepted_by_engine=False, queued=True)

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
            model_name = self._active_model or self._features.agent_name or "acp"
            try:
                prefix = await self._resolve_system_prompt() if self._system_prompt_pending else ""
                wire_content = translate_skill_command(content, engine_kind="acp")
                if turn.cancelled_before_send:
                    self._event_queue.put_nowait(
                        {"type": "command_lifecycle", "command_uuid": message_uuid, "state": "cancelled"}
                    )
                    resp = {"stopReason": "cancelled"}
                else:
                    self._system_prompt_pending = False
                    resp = await self._send_rpc(
                        "session/prompt",
                        {
                            "sessionId": self._engine_thread_id,
                            "prompt": _content_to_acp_blocks(wire_content, prefix=prefix),
                        },
                        timeout_s=None,
                    )
                    self._confirm_prompt(turn)
            except Exception as exc:
                if not self._closed:
                    self._flush_pending_mcp_calls(turn)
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

            finally:
                self._active_turn = None

            self._flush_pending_mcp_calls(turn)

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

    async def interrupt(self) -> None:
        if self._active_turn is not None and self._system_prompt_pending:
            self._active_turn.cancelled_before_send = True
            return
        if self._engine_thread_id and self._process is not None and self._process.returncode is None:
            with contextlib.suppress(EngineInputNotSentError):
                await self._send_notification("session/cancel", {"sessionId": self._engine_thread_id})

    def _apply_config_options_snapshot(self, raw_options: Any) -> None:
        if not isinstance(raw_options, list):
            return
        cfg_model, model_cfg_id, reasoning_id, reasoning_vals, cfg_opts = _parse_acp_config_options(raw_options)
        self._features = replace(
            self._features,
            supports_set_model=self._features.supports_native_set_model or cfg_model,
            model_config_id=model_cfg_id,
            reasoning_config_id=reasoning_id,
            reasoning_option_values=reasoning_vals,
            config_options=cfg_opts,
        )
        self._capabilities = self._capabilities.model_copy(
            update={
                "supports_hot_model_switch": self._features.supports_set_model,
                "supports_hot_effort_switch": bool(self._features.reasoning_config_id),
                "native_reasoning_efforts": _native_efforts(reasoning_vals),
            }
        )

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
        resp = await self._send_rpc(
            "session/set_config_option",
            {
                "sessionId": self._engine_thread_id,
                "configId": self._features.model_config_id or "model",
                "value": cleaned,
            },
            timeout_s=_RPC_CONTROL_TIMEOUT_S,
        )
        self._active_model = cleaned
        self._apply_config_options_snapshot(resp.get("configOptions"))

    def can_hot_switch_reasoning_effort(self, effort: ReasoningEffort | None) -> bool:
        if not self._engine_thread_id or not self._features.reasoning_config_id or effort is None:
            return False
        levels = self.capabilities.native_reasoning_efforts
        return levels is None or effort in levels

    async def set_reasoning_effort(self, effort: ReasoningEffort | None) -> None:
        config_id = self._features.reasoning_config_id
        if not self._engine_thread_id or not config_id or effort is None:
            raise CapabilityUnsupportedError("hot_effort_switch", engine_kind="acp")
        levels = self.capabilities.native_reasoning_efforts
        target_value = levels.get(effort) if levels is not None else effort
        if not target_value:
            raise CapabilityUnsupportedError("hot_effort_switch", engine_kind="acp")
        resp = await self._send_rpc(
            "session/set_config_option",
            {"sessionId": self._engine_thread_id, "configId": config_id, "value": target_value},
            timeout_s=_RPC_CONTROL_TIMEOUT_S,
        )
        self._active_reasoning_effort = effort
        self._apply_config_options_snapshot(resp.get("configOptions"))

    def _resolve_permission_mode(self, mode: PermissionMode) -> PermissionMode:
        if self._spec.role == "probe":
            if not self._capabilities.enforces_approval_required:
                raise EngineConnectionError("ACP connection probe requires an agent that enforces approval-required")
            return "approval-required"
        if (
            mode == "approval-required"
            and self._features.available_mode_ids is not None
            and not self._capabilities.enforces_approval_required
        ):
            raise EngineConnectionError("ACP agent does not offer an enforceable approval-required mode")
        try:
            return self._capabilities.resolve_permission_mode(mode)
        except PermissionModeUnsupportedError as exc:
            raise EngineConnectionError(str(exc)) from exc

    async def set_permission_mode(self, mode: PermissionMode) -> None:
        effective = self._resolve_permission_mode(mode)
        available = self._features.available_mode_ids
        while self._engine_thread_id and available:
            target = _select_acp_mode_id(effective, available)
            if not target:
                logger.debug("ACP agent exposes no matching session mode for %s; keeping default mode", effective)
                break
            try:
                await self._send_rpc(
                    "session/set_mode",
                    {"sessionId": self._engine_thread_id, "modeId": target},
                    timeout_s=_RPC_CONTROL_TIMEOUT_S,
                )
                break
            except _AcpJsonRpcError as exc:
                if effective == "approval-required":
                    raise EngineConnectionError(f"ACP agent failed to enter {effective} mode") from exc
                self._capabilities = self.capabilities.without_permission_mode(effective)
                effective = self._resolve_permission_mode(mode)
        self._effective_permission_mode = effective

    async def get_context_usage(self) -> dict[str, Any] | None:
        return dict(self._context_usage) if self._context_usage is not None else None

    async def close(self, *, interrupt_first: bool = False) -> None:
        async def _do_close() -> None:
            try:
                try:
                    if interrupt_first and self._process is not None and self._process.returncode is None:
                        await self._interrupt_best_effort(timeout_seconds=2.0)
                finally:
                    await cancel_and_drain_tasks(list(self._incoming_tasks.values()))
                    self._incoming_tasks.clear()

                    await cancel_and_drain_tasks(list(self._turn_tasks))
                    self._turn_tasks.clear()

                    await shutdown_subprocess(self._process, close_stdin_wait=2.0, terminate_grace=2.0)
                    await cancel_and_drain_tasks((self._stdout_task, self._stderr_task))
            finally:
                self._fail_pending_rpc(EngineConnectionError("ACP session closed"))
                self._event_queue.put_nowait(None)

        await self._run_close_once(_do_close)


@dataclass
class _AcpOAuthLoginProcess:
    login_id: str
    mode: Literal["browser", "remote_callback"]
    cli_path: str
    state_dir: str | None
    process: asyncio.subprocess.Process | None = None
    status: Literal["pending", "verifying", "completed", "failed"] = "pending"
    interaction_kind: Literal["paste_code", "paste_callback_url", "browser_only"] | None = None
    status_message: str | None = None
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
        antigravity_fast_probe_timeout_s: float = _ANTIGRAVITY_FAST_PROBE_TIMEOUT_S,
        cli_manager: CliLifecycleManager | None = None,
    ) -> None:
        self._default_cli_path = default_cli_path
        self._oauth_timeout = oauth_timeout
        self._oauth_retention = oauth_retention
        self._antigravity_fast_probe_timeout_s = antigravity_fast_probe_timeout_s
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
        fast_probe: bool = True,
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
        except CliPathInvalidError:
            return EngineAuthProbe(engine_kind="acp", cli_installed=False)

        if not resolved_exe:
            return EngineAuthProbe(engine_kind="acp", cli_installed=False)

        is_ag = _is_antigravity_target(preset_id=None, executable_path=resolved_exe) and cli_args is None
        probe_args = list(literal_args)
        if is_ag:
            probe_args = ["acp", "--stdio", "--process-per-session"]
            probe_args.extend(_antigravity_state_args(state_dir))

        env = await asyncio.to_thread(build_agent_cli_env)
        if is_ag and state_dir and state_dir.strip():
            env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
        cli_version: str | None = None
        if is_ag:
            cli_version = await probe_cli_version(resolved_exe, env, timeout_seconds=2.0)

        tmp_dir_holder: list[str] = []

        def _create_probe_dir() -> str:
            path = tempfile.mkdtemp(prefix="arcreel-acp-probe-")
            tmp_dir_holder.append(path)
            return path

        def _cleanup_probe_dir() -> None:
            while tmp_dir_holder:
                shutil.rmtree(tmp_dir_holder.pop(), ignore_errors=True)

        try:
            tmp_dir = await run_sync_transaction(_create_probe_dir)
            try:
                proc = await spawn_cli(
                    resolved_exe,
                    *probe_args,
                    stdin=asyncio.subprocess.PIPE,
                    engine="acp",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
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
                probe_budget = self._antigravity_fast_probe_timeout_s if (is_ag and fast_probe) else None
                async with asyncio.timeout(probe_budget):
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
                if is_ag:
                    _cache_antigravity_models(post_features)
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
            except (OSError, TimeoutError, ValueError, RuntimeError, EngineError) as exc:
                logger.debug("ACP auth probe failed for %s: %s", resolved_exe, exc)
                unchecked = is_ag and isinstance(exc, TimeoutError)
                return EngineAuthProbe(
                    auth_status="unchecked" if unchecked else "unauthenticated",
                    auth_method="oauth-personal" if is_ag else None,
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
        resolved = await asyncio.to_thread(
            resolve_cli_executable,
            "acp",
            explicit_path=(cli_path or "").strip() or self._default_cli_path,
            data_root=data_root,
        )
        if not resolved.executable_path:
            raise EngineCLINotFoundError("Antigravity CLI (`agy`) not found.")

        env = await asyncio.to_thread(build_agent_cli_env)
        if state_dir and state_dir.strip():
            env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
        if mode == "remote_callback":
            env["BROWSER"] = "/bin/echo" if sys.platform != "win32" else "echo"
            env["NO_BROWSER"] = "1"

        cmd = [resolved.executable_path, "acp", "--login"]
        cmd.extend(_antigravity_state_args(state_dir))

        proc = await spawn_cli(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            engine="acp",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        login_id = f"acp-oauth-{uuid.uuid4().hex[:12]}"
        state = _AcpOAuthLoginProcess(
            interaction_kind="browser_only" if mode == "browser" else "paste_code",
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
                                if mode == "browser":
                                    state.interaction_kind = "browser_only"
                                elif has_loopback_callback(state.authorize_url):
                                    state.interaction_kind = "paste_callback_url"
                                else:
                                    state.interaction_kind = "paste_code"
                                url_ready.set()
                    rc = await proc.wait()
                    if rc != 0:
                        state.status = "failed"
                        state.error = f"Antigravity login exited with code {rc}"
                        return
                    probe = await self.probe_auth(cli_path=state.cli_path, state_dir=state_dir, fast_probe=False)
                    if probe.logged_in:
                        state.status = "completed"
                        state.account_ref = probe.account_ref
                        state.account_label = probe.account_label
                        state.plan_tier = probe.plan_tier
                    else:
                        state.status = "failed"
                        state.error = (
                            "Antigravity login finished but account verification timed out"
                            if probe.auth_status == "unchecked"
                            else "Antigravity login finished but account verification failed"
                        )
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
            raise KeyError(f"oauth login session not found: {login_id}")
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
            raise KeyError(f"oauth login session not found: {login_id}")
        if state.status not in ("pending", "verifying"):
            return self._to_oauth_response(state)

        submission = (callback_url or "").strip() or (code or "").strip()
        if not submission:
            raise EngineConnectionError("either callback_url or code is required")

        proc = state.process
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            raise EngineConnectionError("Antigravity login process is no longer accepting input")
        proc.stdin.write((submission + "\n").encode("utf-8"))
        await proc.stdin.drain()

        if state.status == "pending":
            state.status = "verifying"
            state.status_message = "Authorization submitted; waiting for Antigravity confirmation."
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
            status_message=state.status_message if state.status in ("pending", "verifying") else None,
            interaction=OAuthInteraction(kind=state.interaction_kind, authorize_url=state.authorize_url)
            if state.interaction_kind is not None
            else None,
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
