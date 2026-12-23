"""Direct Codex CLI engine driver over ``codex app-server --stdio`` JSON-RPC."""

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import tomllib
import uuid
import webbrowser
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from arcreel_catalog_core import ReasoningEffort
from lib.agent.cli_lifecycle import CliPathInvalidError, resolve_cli_executable
from lib.agent.permissions import (
    PermissionMode,
    resolve_effective_permission_mode,
)
from lib.agent.pricing import UpstreamApiBinding
from lib.agent.protocols import validate_state_namespace
from lib.db.models.agent import Agent
from lib.infra.async_thread import run_sync_transaction
from lib.infra.logging_utils import redact_diagnostic_text
from lib.mcp_registry.models import RESERVED_MCP_SERVER_NAMES
from server.agent_runtime.cli_manager import CliLifecycleManager, get_cli_lifecycle_manager
from server.agent_runtime.driver import (
    AccountLimitWindow,
    ApprovalRequest,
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
    close_subprocess_stdin,
    fail_pending_futures,
    iter_json_object_lines,
    probe_cli_version,
    shutdown_subprocess,
    spawn_cli,
    terminate_subprocess,
)
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_runtime.oauth_callback import forward_callback
from server.agent_runtime.process_env import build_agent_cli_env
from server.agent_runtime.slash_commands import is_non_steerable_command, parse_compact_command, translate_skill_command

logger = logging.getLogger(__name__)

_CLI_STDOUT_BUFFER_LIMIT = 32 * 1024 * 1024
_RPC_TIMEOUT_S = 60.0
_PROBE_TIMEOUT_S = 15.0
_DEVICE_CODE_UNAVAILABLE = re.compile(
    r"device code login is not enabled|device code request failed with status 40[34]\b|"
    r"unknown variant.*chatgptDeviceCode|unsupported.*device",
    re.IGNORECASE,
)
_TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")

CODEX_CAPABILITIES = EngineCapabilities(
    engine_kind="codex",
    native_auto=True,
    supported_permission_modes=["approval-required", "auto-accept-edits", "auto", "full-access"],
    enforces_approval_required=True,
    supports_input_receipt=True,
    supports_steer=True,
    supports_interrupt=True,
    supports_cold_resume=True,
    supports_native_fork=False,
    supports_questions=True,
    supports_approvals=True,
    supports_hot_model_switch=True,
    supports_hot_effort_switch=True,
    supports_context_usage=True,
    usage_reporting="per_turn",
    supports_account_limits=True,
)


@dataclass(frozen=True, slots=True)
class CodexPolicyMapping:
    """Independent sandbox and approval policies sent to Codex app-server."""

    effective_mode: PermissionMode
    sandbox_mode: Literal["read-only", "workspace-write", "danger-full-access"]
    sandbox_policy: dict[str, Any]
    approval_policy: str | dict[str, Any]

    @property
    def reviewer(self) -> str:
        return "auto_review" if self.effective_mode == "auto" else "user"


def map_codex_policies(
    requested: PermissionMode,
    *,
    project_cwd: Path,
    role: Literal["main", "general", "probe"] = "main",
    supported_modes: list[PermissionMode] | None = None,
    enforces_approval_required: bool = True,
) -> CodexPolicyMapping:
    """Independently map ArcReel's permission level to Codex ``sandboxPolicy`` and ``approvalPolicy``.

    In ``full-access`` mode, uses a granular ``approvalPolicy`` with ``mcp_elicitations=True``
    so MCP elicitation prompts remain interactive while command/file approvals are bypassed.
    """
    effective = resolve_effective_permission_mode(
        requested,
        engine_kind="codex",
        supported_modes=supported_modes
        if supported_modes is not None
        else CODEX_CAPABILITIES.supported_permission_modes,
        enforces_approval_required=enforces_approval_required,
    )
    if role == "probe":
        return CodexPolicyMapping(
            effective_mode="approval-required",
            sandbox_mode="read-only",
            sandbox_policy={"type": "readOnly", "networkAccess": False},
            approval_policy={
                "granular": {
                    "sandbox_approval": False,
                    "rules": False,
                    "mcp_elicitations": False,
                    "request_permissions": False,
                    "skill_approval": False,
                }
            },
        )

    cwd_str = os.path.abspath(project_cwd)
    if effective == "approval-required":
        return CodexPolicyMapping(
            effective_mode=effective,
            sandbox_mode="read-only",
            sandbox_policy={"type": "readOnly", "networkAccess": False},
            approval_policy="untrusted",
        )
    if effective == "auto-accept-edits":
        return CodexPolicyMapping(
            effective_mode=effective,
            sandbox_mode="workspace-write",
            sandbox_policy={
                "type": "workspaceWrite",
                "writableRoots": [cwd_str],
                "networkAccess": False,
            },
            approval_policy="on-request",
        )
    if effective == "auto":
        return CodexPolicyMapping(
            effective_mode=effective,
            sandbox_mode="workspace-write",
            sandbox_policy={
                "type": "workspaceWrite",
                "writableRoots": [cwd_str],
                "networkAccess": True,
            },
            approval_policy="on-request",
        )
    return CodexPolicyMapping(
        effective_mode=effective,
        sandbox_mode="danger-full-access",
        sandbox_policy={"type": "dangerFullAccess"},
        approval_policy={
            "granular": {
                "sandbox_approval": False,
                "rules": False,
                "mcp_elicitations": True,
                "request_permissions": False,
                "skill_approval": False,
            }
        },
    )


def resolve_codex_cli_path(
    explicit_path: str | None = None,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
) -> str | None:
    """Resolve Codex CLI binary: explicit path > ArcReel managed dir > login shell PATH."""
    return resolve_cli_executable(
        "codex",
        explicit_path=explicit_path,
        data_root=data_root,
        project_cwd=project_cwd,
    ).executable_path


def _require_codex_cli_path(
    explicit_path: str | None,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
) -> str:
    try:
        path = resolve_codex_cli_path(explicit_path, data_root=data_root, project_cwd=project_cwd)
    except CliPathInvalidError as exc:
        raise EngineConnectionError(str(exc)) from exc
    if not path:
        raise EngineCLINotFoundError(
            "Codex CLI not found. Install Codex via Settings or `npm install -g @openai/codex`, "
            "or specify the CLI path in connection settings."
        )
    return path


def _oauth_codex_home(state_dir: str | None) -> Path | None:
    configured = (state_dir or "").strip()
    if not configured:
        return None
    path = Path(configured).expanduser().resolve()
    return None if path == (Path.home() / ".codex").resolve() else path


def _api_codex_home(state_namespace: str, data_root: Path) -> Path:
    safe_ns = validate_state_namespace(state_namespace)
    expected = data_root.resolve() / "runtime" / "codex-api-state" / safe_ns
    if expected.resolve() != expected or expected.is_relative_to((Path.home() / ".codex").resolve()):
        raise ValueError("The Codex API state directory is outside managed storage")
    return expected


def _session_codex_home(
    connection: Agent | None,
    api_binding: UpstreamApiBinding | None,
    data_root: Path,
) -> Path | None:
    if api_binding is not None:
        return _api_codex_home(api_binding.state_namespace, data_root)
    return _oauth_codex_home(connection.state_dir if connection else None)


def _codex_env(codex_home: Path | None, overrides: Mapping[str, str] | None = None) -> dict[str, str]:
    env = build_agent_cli_env()
    if overrides:
        env.update(overrides)
    env.pop("CODEX_HOME", None)
    if codex_home is not None:
        env["CODEX_HOME"] = str(codex_home)
    return env


def _normalize_openai_responses_base_url(raw: str) -> str:
    """Codex 的 Responses 根地址：去掉路径末尾的 ``/responses``，空路径补 ``/v1``，保留查询串与显式路径。"""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    path = parsed.path.rstrip("/")
    if path.endswith("/responses"):
        path = path[: -len("/responses")].rstrip("/")
    if not path:
        path = "/v1"
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def _toml_key(segment: str) -> str:
    if _TOML_BARE_KEY_RE.fullmatch(segment):
        return segment
    return json.dumps(segment)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        items = ", ".join(f"{_toml_key(str(k))}={_toml_value(v)}" for k, v in value.items())
        return "{" + items + "}"
    return json.dumps(str(value))


def _discover_configured_mcp_names(codex_home: Path | None, project_cwd: Path) -> set[str]:
    names: set[str] = set()
    candidates = [
        (codex_home or (Path.home() / ".codex")) / "config.toml",
        project_cwd / ".codex" / "config.toml",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        with contextlib.suppress(OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            parsed = tomllib.loads(path.read_text(encoding="utf-8"))
            servers = parsed.get("mcp_servers")
            if isinstance(servers, dict):
                names.update(str(name) for name in servers if isinstance(name, str) and name.strip())
    return names


def _account_ref_from_codex_account(account: Mapping[str, Any] | None) -> tuple[str | None, str | None, str | None]:
    if not isinstance(account, Mapping):
        return None, None, None
    acct_type = str(account.get("type") or "").strip()
    if acct_type != "chatgpt":
        return None, None, None
    email = str(account.get("email") or "").strip()
    workspace = str(account.get("workspaceName") or "").strip()
    plan_tier = str(account.get("planType") or "").strip() or None
    seed = f"{email.lower()}:{workspace.lower()}" if (email or workspace) else "chatgpt"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    account_ref = f"chatgpt:{digest}"
    account_label = email or workspace or "ChatGPT Subscription"
    return account_ref, account_label, plan_tier


def _format_unix_reset(ts: Any) -> str | None:
    if isinstance(ts, bool) or not isinstance(ts, int | float):
        return None
    if ts <= 0:
        return None
    return datetime.fromtimestamp(float(ts), tz=UTC).isoformat()


def _parse_codex_rate_limits(payload: Mapping[str, Any] | None) -> list[AccountLimitWindow]:
    if not isinstance(payload, Mapping):
        return []
    snapshot = payload.get("rateLimits")
    if not isinstance(snapshot, Mapping):
        snapshot = payload
    windows: list[AccountLimitWindow] = []
    for slot_key, default_label in (("primary", "primary"), ("secondary", "secondary")):
        raw_win = snapshot.get(slot_key)
        if not isinstance(raw_win, Mapping):
            continue
        used = raw_win.get("usedPercent")
        pct: float | None = None
        if isinstance(used, int | float) and not isinstance(used, bool):
            pct = round(max(0.0, min(100.0, float(used))), 1)
        duration_mins = raw_win.get("windowDurationMins")
        if isinstance(duration_mins, int) and duration_mins > 0:
            if duration_mins % (60 * 24) == 0:
                days = duration_mins // (60 * 24)
                window_id = f"{days}d"
                label = f"{days}d"
            elif duration_mins % 60 == 0:
                hours = duration_mins // 60
                window_id = f"{hours}h"
                label = f"{hours}h"
            else:
                window_id = f"{duration_mins}m"
                label = f"{duration_mins}m"
        else:
            window_id = default_label
            label = default_label

        status: Literal["ok", "warning", "limited", "unknown"]
        if pct is None:
            status = "unknown"
        elif pct >= 100.0:
            status = "limited"
        elif pct >= 80.0:
            status = "warning"
        else:
            status = "ok"

        windows.append(
            AccountLimitWindow(
                window_id=window_id,
                label=label,
                utilization_percent=pct,
                resets_at=_format_unix_reset(raw_win.get("resetsAt")),
                status=status,
            )
        )
    return windows


def _codex_reasoning_effort(effort: str | None) -> str | None:
    if not effort:
        return None
    cleaned = effort.strip().lower()
    if cleaned == "off":
        return None
    if cleaned == "max":
        return "xhigh"
    return cleaned


def _content_to_codex_inputs(content: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    items: list[dict[str, Any]] = []
    for block in content:
        btype = block.get("type")
        if btype == "text":
            text = str(block.get("text") or "")
            if text:
                items.append({"type": "text", "text": text})
        elif btype == "image":
            source = block.get("source")
            if isinstance(source, dict) and source.get("type") == "base64":
                media_type = str(source.get("media_type") or "image/png")
                data = str(source.get("data") or "")
                if data:
                    items.append({"type": "image", "url": f"data:{media_type};base64,{data}"})
    return items or [{"type": "text", "text": ""}]


def _normalize_codex_usage(breakdown: Mapping[str, Any] | None) -> dict[str, int] | None:
    if not isinstance(breakdown, Mapping):
        return None
    raw_input = int(breakdown.get("inputTokens") or 0)
    cached = int(breakdown.get("cachedInputTokens") or 0)
    cache_write = int(breakdown.get("cacheWriteInputTokens") or 0)
    output = int(breakdown.get("outputTokens") or 0)
    uncached = max(raw_input - cached, 0)
    if uncached == 0 and cached == 0 and cache_write == 0 and output == 0:
        return None
    return {
        "input_tokens": uncached,
        "cache_read_input_tokens": max(cached, 0),
        "cache_creation_input_tokens": max(cache_write, 0),
        "output_tokens": max(output, 0),
    }


def _codex_tool_name(item: Mapping[str, Any]) -> str:
    item_type = str(item.get("type") or "")
    if item_type == "mcpToolCall":
        server = str(item.get("server") or "mcp")
        tool = str(item.get("tool") or "tool")
        return f"mcp__{server}__{tool}"
    if item_type == "commandExecution":
        return "bash"
    if item_type == "fileChange":
        return "edit"
    if item_type == "webSearch":
        return "web_search"
    return str(item.get("tool") or item.get("name") or item_type or "tool")


def _codex_tool_input(item: Mapping[str, Any]) -> dict[str, Any]:
    item_type = str(item.get("type") or "")
    if item_type == "mcpToolCall":
        args = item.get("arguments")
        return dict(args) if isinstance(args, Mapping) else {}
    if item_type == "commandExecution":
        out: dict[str, Any] = {}
        if item.get("command") is not None:
            out["command"] = item["command"]
        if item.get("cwd") is not None:
            out["cwd"] = item["cwd"]
        return out
    if item_type == "fileChange":
        changes = item.get("changes")
        return {"changes": changes} if isinstance(changes, list) else {}
    if item_type == "webSearch":
        return {"query": str(item.get("query") or "")}
    args = item.get("arguments")
    return dict(args) if isinstance(args, Mapping) else {}


def _codex_tool_result_text(item: Mapping[str, Any]) -> tuple[str, bool]:
    item_type = str(item.get("type") or "")
    is_error = str(item.get("status") or "").lower() in {"failed", "declined"} or item.get("error") is not None
    if item_type == "mcpToolCall":
        error = item.get("error")
        if isinstance(error, Mapping) and error.get("message"):
            return str(error["message"]), True
        result = item.get("result")
        if isinstance(result, Mapping):
            content = result.get("content")
            if isinstance(content, list):
                texts = [
                    str(block.get("text") or "")
                    for block in content
                    if isinstance(block, Mapping) and block.get("type") == "text"
                ]
                joined = "\n".join(t for t in texts if t)
                if joined:
                    return joined, is_error
            return json.dumps(result, ensure_ascii=False), is_error
        return "", is_error
    if item_type == "commandExecution":
        output = str(item.get("aggregatedOutput") or "")
        exit_code = item.get("exitCode")
        if isinstance(exit_code, int) and exit_code != 0:
            is_error = True
        return output, is_error
    if item_type == "fileChange":
        changes = item.get("changes")
        if isinstance(changes, list):
            summary = ", ".join(str(c.get("path") or "") for c in changes if isinstance(c, Mapping) and c.get("path"))
            return summary or "applied", is_error
        return "applied", is_error
    return json.dumps(item, ensure_ascii=False), is_error


_terminate_process = terminate_subprocess


async def _probe_version(cli_path: str, env: dict[str, str]) -> str | None:
    return await probe_cli_version(cli_path, env, timeout_seconds=5.0)


@dataclass
class _CodexOAuthLoginProcess:
    login_id: str
    codex_login_id: str | None
    mode: Literal["browser", "remote_callback"]
    cli_path: str
    state_dir: str | None
    process: asyncio.subprocess.Process | None = None
    status: Literal["pending", "verifying", "completed", "failed"] = "pending"
    interaction_kind: Literal["device_code", "paste_callback_url", "browser_only"] | None = None
    status_message: str | None = None
    authorize_url: str | None = None
    user_code: str | None = None
    error: str | None = None
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    reader_task: asyncio.Task[None] | None = None


class CodexSessionHandle(SubprocessSessionHandleBase):
    """Live JSON-RPC session driving one ``codex app-server --stdio`` subprocess."""

    engine_label = "Codex"
    stderr_log_prefix = "codex"

    def __init__(
        self,
        *,
        spec: EngineSessionSpec,
        cli_path: str | None,
        limits_cache: dict[str, list[AccountLimitWindow]],
        cli_manager: CliLifecycleManager | None = None,
    ) -> None:
        self._spec = spec
        self._cli_path = cli_path
        self._limits_cache = limits_cache
        self._cli_manager = cli_manager if cli_manager is not None else get_cli_lifecycle_manager()
        self._process: asyncio.subprocess.Process | None = None
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._server_req_tasks: dict[str, asyncio.Task[None]] = {}
        self._write_lock = asyncio.Lock()
        self._pending_rpc: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._rpc_id = 0
        self._event_queue: asyncio.Queue[dict[str, Any] | BaseException | None] = asyncio.Queue()
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None
        self._engine_thread_id: str | None = spec.resume_thread_id
        self._account_ref: str | None = None
        self._current_model: str | None = spec.model.strip() if spec.model and spec.model.strip() else None
        self._current_effort: ReasoningEffort | None = spec.reasoning_effort
        self._active_turn_id: str | None = None
        self._finished_turn_ids: set[str] = set()
        self._turn_usage_breakdown: dict[str, Any] | None = None
        self._total_usage_breakdown: dict[str, Any] | None = None
        self._billed_thread_total: dict[str, int] | None = None
        self._model_cumulative_usage: dict[str, dict[str, int]] = {}
        self._model_context_window: int | None = None
        self._stream_started_items: set[str] = set()
        self._emitted_tool_starts: set[str] = set()
        self._mcp_env_vars: dict[str, str] = {}
        self._capabilities = CODEX_CAPABILITIES
        self._policy_mapping: CodexPolicyMapping = map_codex_policies(
            spec.permission_mode,
            project_cwd=spec.project_cwd,
            role=spec.role,
            supported_modes=self.capabilities.supported_permission_modes,
            enforces_approval_required=CODEX_CAPABILITIES.enforces_approval_required,
        )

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
    def active_reasoning_effort(self) -> ReasoningEffort | None:
        return self._current_effort

    @property
    def policy_mapping(self) -> CodexPolicyMapping:
        return self._policy_mapping

    def _build_config_overrides_and_env(self) -> tuple[list[str], dict[str, str]]:
        conn = self._spec.connection
        api_binding = self._spec.api_binding
        codex_home = _session_codex_home(conn, api_binding, self._spec.data_root)
        if codex_home is not None:
            codex_home.mkdir(parents=True, exist_ok=True)

        overrides: list[str] = []
        extra_env: dict[str, str] = {}

        if api_binding is not None:
            api_key = api_binding.api_key.strip()
            base_url = _normalize_openai_responses_base_url(api_binding.base_url)
            if api_key:
                extra_env["ARCREEL_CODEX_API_KEY"] = api_key
            overrides.extend(
                [
                    "-c",
                    'model_provider="arcreel_openai"',
                    "-c",
                    'model_providers.arcreel_openai.name="ArcReel OpenAI"',
                    "-c",
                    f"model_providers.arcreel_openai.base_url={_toml_value(base_url)}",
                    "-c",
                    'model_providers.arcreel_openai.env_key="ARCREEL_CODEX_API_KEY"',
                    "-c",
                    'model_providers.arcreel_openai.wire_api="responses"',
                ]
            )

        if self._spec.mcp_url and self._spec.mcp_bearer_token:
            extra_env["ARCREEL_SESSION_MCP_TOKEN"] = self._spec.mcp_bearer_token
            overrides.extend(
                [
                    "-c",
                    f"mcp_servers.arcreel.url={_toml_value(self._spec.mcp_url)}",
                    "-c",
                    'mcp_servers.arcreel.bearer_token_env_var="ARCREEL_SESSION_MCP_TOKEN"',
                    "-c",
                    "mcp_servers.arcreel.enabled=true",
                ]
            )

        if self._spec.role == "probe":
            overrides.extend(
                ["-c", "features.shell_tool=false", "-c", 'web_search="disabled"', "-c", "features.multi_agent=false"]
            )
            for existing_name in sorted(_discover_configured_mcp_names(codex_home, self._spec.project_cwd)):
                overrides.extend(["-c", f"mcp_servers.{_toml_key(existing_name)}.enabled=false"])
        else:
            for index, srv in enumerate(self._spec.mcp_servers, start=1):
                if not srv.enabled or srv.name.lower() in RESERVED_MCP_SERVER_NAMES:
                    continue
                key = _toml_key(srv.name)
                if srv.transport == "stdio" and srv.command:
                    overrides.extend(
                        [
                            "-c",
                            f"mcp_servers.{key}.command={_toml_value(srv.command)}",
                            "-c",
                            f"mcp_servers.{key}.args={_toml_value(list(srv.args))}",
                            "-c",
                            f"mcp_servers.{key}.enabled=true",
                        ]
                    )
                    if srv.cwd:
                        overrides.extend(["-c", f"mcp_servers.{key}.cwd={_toml_value(srv.cwd)}"])
                    if srv.env:
                        forwarded_vars: list[str] = []
                        inline_env: dict[str, str] = {}
                        for env_k, env_v in srv.env.items():
                            upper_k = env_k.upper()
                            reserved = (
                                not env_k
                                or upper_k.startswith(("OPENAI_", "CODEX_", "ARCREEL_"))
                                or upper_k
                                in {
                                    "HOME",
                                    "PATH",
                                    "PWD",
                                    "SHELL",
                                    "USER",
                                    "LOGNAME",
                                    "TMPDIR",
                                    "TEMP",
                                    "TMP",
                                    "SSL_CERT_FILE",
                                    "REQUESTS_CA_BUNDLE",
                                }
                                or env_k in self._spec.env_overrides
                                or (env_k in extra_env and extra_env[env_k] != env_v)
                            )
                            if reserved:
                                inline_env[env_k] = env_v
                            else:
                                extra_env[env_k] = env_v
                                forwarded_vars.append(env_k)
                        if forwarded_vars:
                            overrides.extend(["-c", f"mcp_servers.{key}.env_vars={_toml_value(forwarded_vars)}"])
                        if inline_env:
                            overrides.extend(["-c", f"mcp_servers.{key}.env={_toml_value(inline_env)}"])
                elif srv.transport == "http" and srv.url:
                    if any("${" in value for value in (srv.url, *srv.headers, *srv.headers.values())):
                        logger.warning("Skipping MCP server %s with unresolved HTTP configuration", srv.name)
                        continue
                    overrides.extend(
                        [
                            "-c",
                            f"mcp_servers.{key}.url={_toml_value(srv.url)}",
                            "-c",
                            f"mcp_servers.{key}.enabled=true",
                        ]
                    )
                    if srv.headers:
                        header_env_map: dict[str, str] = {}
                        for number, (header_name, header_val) in enumerate(srv.headers.items()):
                            env_name = f"ARCREEL_MCP_HDR_{index}_{number}"
                            extra_env[env_name] = header_val
                            header_env_map[header_name] = env_name
                        overrides.extend(
                            [
                                "-c",
                                f"mcp_servers.{key}.env_http_headers={_toml_value(header_env_map)}",
                            ]
                        )

        self._mcp_env_vars = extra_env
        merged_overrides = dict(self._spec.env_overrides)
        merged_overrides.update(extra_env)
        env = _codex_env(codex_home, merged_overrides)
        env["PWD"] = str(self._spec.project_cwd)
        return overrides, env

    async def start(self) -> None:
        try:
            await self._start()
        except BaseException:
            await self.close()
            raise

    async def _start(self) -> None:
        if self._spec.fork_from_thread_id is not None and self._spec.fork_anchor_uuid is not None:
            raise EngineConnectionError("Codex does not support native forks at message anchors")
        cli_path = await run_sync_transaction(
            _require_codex_cli_path,
            self._cli_path,
            data_root=self._spec.data_root,
            project_cwd=self._spec.project_cwd,
        )

        config_overrides, env = await run_sync_transaction(self._build_config_overrides_and_env)
        cmd = [cli_path, "app-server", "--stdio", *config_overrides]

        try:
            proc = await spawn_cli(
                *cmd,
                engine="codex",
                spec=self._spec,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self._spec.project_cwd),
                env=env,
                limit=_CLI_STDOUT_BUFFER_LIMIT,
            )
        except FileNotFoundError as exc:
            raise EngineCLINotFoundError(f"Codex CLI not found at {cli_path!r}") from exc
        except (OSError, NotImplementedError) as exc:
            raise EngineConnectionError(f"Failed to spawn Codex CLI: {exc}") from exc

        self._process = proc
        self._stdout_task = asyncio.create_task(self._read_stdout(), name=f"codex-stdout-{self._spec.session_id}")
        self._stderr_task = asyncio.create_task(self._read_stderr(), name=f"codex-stderr-{self._spec.session_id}")

        await self._rpc_call(
            "initialize",
            {
                "clientInfo": {"name": "arcreel", "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            },
        )
        await self._write_json_line({"jsonrpc": "2.0", "method": "initialized", "params": {}})

        is_oauth = self._spec.connection is not None and self._spec.connection.source_kind == "oauth"
        if is_oauth:
            try:
                acct_resp = await self._rpc_call("account/read", {"refreshToken": False}, deadline_seconds=10.0)
                ref, _label, _tier = _account_ref_from_codex_account(acct_resp.get("account"))
                if ref is not None:
                    self._account_ref = ref
            except EngineError, OSError, TimeoutError, ValueError, KeyError, TypeError:
                logger.debug("codex account/read skipped during session start", exc_info=True)
            try:
                limits_resp = await self._rpc_call("account/rateLimits/read", None, deadline_seconds=10.0)
                windows = _parse_codex_rate_limits(limits_resp)
                acct_key = self._account_ref or self._spec.verified_account_ref
                if acct_key and windows:
                    self._limits_cache[acct_key] = windows
            except EngineError, OSError, TimeoutError, ValueError, KeyError, TypeError:
                logger.debug("codex account/rateLimits/read skipped during session start", exc_info=True)

        thread_config: dict[str, Any] = {}
        if self._spec.role == "probe":
            try:
                cfg_resp = await self._rpc_call("config/read", {"includeLayers": False}, deadline_seconds=10.0)
            except Exception as exc:
                raise EngineConnectionError("Codex connection probe could not verify its MCP server set") from exc
            cfg = cfg_resp.get("config")
            mcp_map = cfg.get("mcp_servers") if isinstance(cfg, Mapping) else None
            if isinstance(mcp_map, Mapping):
                disabled = {name: {"enabled": False} for name in mcp_map if isinstance(name, str)}
                if disabled:
                    thread_config["mcp_servers"] = disabled

        thread_params: dict[str, Any] = {
            "cwd": str(self._spec.project_cwd),
            "sandbox": self._policy_mapping.sandbox_mode,
            "approvalPolicy": self._policy_mapping.approval_policy,
            "approvalsReviewer": self._policy_mapping.reviewer,
        }
        if self._current_model:
            thread_params["model"] = self._current_model
        if self._spec.append_system_prompt:
            thread_params["developerInstructions"] = self._spec.append_system_prompt
        if thread_config:
            thread_params["config"] = thread_config

        if self._spec.fork_from_thread_id:
            thread_params["threadId"] = self._spec.fork_from_thread_id
            resp = await self._rpc_call("thread/fork", thread_params)
        elif self._spec.resume_thread_id:
            thread_params["threadId"] = self._spec.resume_thread_id
            resp = await self._rpc_call("thread/resume", thread_params)
        else:
            resp = await self._rpc_call("thread/start", thread_params)

        if "approvalsReviewer" not in resp or (
            self._policy_mapping.reviewer == "auto_review"
            and resp.get("approvalsReviewer") not in ("auto_review", "guardian_subagent")
        ):
            self._capabilities = self.capabilities.without_permission_mode("auto")
            await self.set_permission_mode(self._policy_mapping.effective_mode)
        thread_obj = resp.get("thread")
        if isinstance(thread_obj, Mapping) and isinstance(thread_obj.get("id"), str) and thread_obj["id"].strip():
            self._engine_thread_id = thread_obj["id"].strip()
        elif isinstance(resp.get("threadId"), str) and resp["threadId"].strip():
            self._engine_thread_id = resp["threadId"].strip()
        if not self._engine_thread_id:
            raise EngineConnectionError("Codex app-server did not return a thread id")

    async def _rpc_call(
        self,
        method: str,
        params: dict[str, Any] | None,
        *,
        deadline_seconds: float = _RPC_TIMEOUT_S,
    ) -> dict[str, Any]:
        self._rpc_id += 1
        req_id = self._rpc_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_rpc[req_id] = fut
        frame: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            frame["params"] = params
        try:
            await self._write_json_line(frame)
            async with asyncio.timeout(deadline_seconds):
                return await fut
        finally:
            self._pending_rpc.pop(req_id, None)

    async def _read_stdout(self) -> None:
        proc = self._process
        if proc is None or proc.stdout is None:
            self._event_queue.put_nowait(None)
            return
        try:
            async for frame in iter_json_object_lines(proc.stdout, logger=logger, label="Codex app-server"):
                if "id" in frame and "method" not in frame:
                    self._handle_rpc_response(frame)
                    continue
                if "id" in frame and "method" in frame:
                    req_key = str(frame["id"])
                    if not self._closed and req_key not in self._server_req_tasks:
                        task = asyncio.create_task(self._handle_server_request(frame))
                        self._server_req_tasks[req_key] = task
                        task.add_done_callback(partial(self._forget_server_req, req_key))
                    continue
                if "method" in frame:
                    self._handle_notification(frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail_pending_rpc(exc)
            self._event_queue.put_nowait(exc)
        finally:
            rc = await proc.wait()
            if rc not in (0, None) and not self._closed:
                err = EngineProcessError(f"Codex CLI exited with code {rc}", exit_code=rc)
                self._fail_pending_rpc(err)
                self._event_queue.put_nowait(err)
            self._event_queue.put_nowait(None)

    def _forget_server_req(self, req_key: str, _task: asyncio.Task[None]) -> None:
        self._server_req_tasks.pop(req_key, None)

    def _fail_pending_rpc(self, exc: BaseException) -> None:
        fail_pending_futures(self._pending_rpc, exc)

    def _handle_rpc_response(self, frame: dict[str, Any]) -> None:
        raw_id = frame.get("id")
        if not isinstance(raw_id, int):
            return
        fut = self._pending_rpc.get(raw_id)
        if fut is None or fut.done():
            return
        if "error" in frame and frame["error"] is not None:
            err_obj = frame["error"]
            msg = err_obj.get("message") if isinstance(err_obj, Mapping) else str(err_obj)
            fut.set_exception(EngineConnectionError(str(msg or "Codex RPC request failed")))
        else:
            result = frame.get("result")
            fut.set_result(dict(result) if isinstance(result, Mapping) else {})

    def _ensure_stream_started(self, item_id: str, block_type: Literal["text", "thinking"]) -> None:
        if item_id in self._stream_started_items:
            return
        self._stream_started_items.add(item_id)
        self._event_queue.put_nowait(
            {
                "type": "stream_event",
                "event": {"type": "message_start", "message": {"id": item_id}},
            }
        )
        content_block = (
            {"type": "thinking", "thinking": ""} if block_type == "thinking" else {"type": "text", "text": ""}
        )
        self._event_queue.put_nowait(
            {
                "type": "stream_event",
                "event": {"type": "content_block_start", "index": 0, "content_block": content_block},
            }
        )

    def _handle_notification(self, frame: dict[str, Any]) -> None:
        method = str(frame.get("method") or "")
        raw_params = frame.get("params")
        params: dict[str, Any] = dict(raw_params) if isinstance(raw_params, Mapping) else {}

        if method == "account/rateLimits/updated":
            windows = _parse_codex_rate_limits(params)
            acct_key = self._account_ref or self._spec.verified_account_ref
            if acct_key and windows:
                self._limits_cache[acct_key] = windows
            return

        if method == "thread/tokenUsage/updated":
            token_usage = params.get("tokenUsage")
            if isinstance(token_usage, Mapping):
                last = token_usage.get("last")
                total = token_usage.get("total")
                if isinstance(last, Mapping):
                    self._turn_usage_breakdown = dict(last)
                if isinstance(total, Mapping):
                    self._total_usage_breakdown = dict(total)
                ctx_win = token_usage.get("modelContextWindow")
                if isinstance(ctx_win, int) and ctx_win > 0:
                    self._model_context_window = ctx_win
            return

        if method == "turn/started":
            turn = params.get("turn")
            if isinstance(turn, Mapping) and isinstance(turn.get("id"), str):
                self._active_turn_id = turn["id"]
            self._turn_usage_breakdown = None
            self._stream_started_items.clear()
            self._emitted_tool_starts.clear()
            self._event_queue.put_nowait({"type": "system", "subtype": "session_state_changed", "state": "running"})
            return

        if method == "item/agentMessage/delta":
            item_id = str(params.get("itemId") or f"codex-msg-{uuid.uuid4().hex[:8]}")
            delta = str(params.get("delta") or "")
            if delta:
                self._ensure_stream_started(item_id, "text")
                self._event_queue.put_nowait(
                    {
                        "type": "stream_event",
                        "event": {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": {"type": "text_delta", "text": delta},
                        },
                    }
                )
            return

        if method in ("item/reasoning/textDelta", "item/reasoning/summaryTextDelta"):
            item_id = str(params.get("itemId") or f"codex-think-{uuid.uuid4().hex[:8]}")
            delta = str(params.get("delta") or "")
            if delta:
                self._ensure_stream_started(item_id, "thinking")
                self._event_queue.put_nowait(
                    {
                        "type": "stream_event",
                        "event": {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": {"type": "thinking_delta", "thinking": delta},
                        },
                    }
                )
            return

        if method == "item/started":
            item = params.get("item")
            if isinstance(item, Mapping):
                self._emit_item_started(item)
            return

        if method == "item/completed":
            item = params.get("item")
            if isinstance(item, Mapping):
                self._emit_item_completed(item)
            return

        if method == "turn/completed":
            turn = params.get("turn")
            turn_map = turn if isinstance(turn, Mapping) else {}
            status = str(turn_map.get("status") or "completed")
            error = turn_map.get("error")
            error_msg = error.get("message") if isinstance(error, Mapping) else None
            is_error = status == "failed" or bool(error_msg)
            subtype = "interrupted" if status == "interrupted" else ("error" if is_error else "success")

            model_usage = self._attribute_thread_usage(self._current_model or "codex")

            result_frame: dict[str, Any] = {
                "type": "result",
                "subtype": subtype,
                "is_error": is_error,
                "session_id": self._engine_thread_id,
                "stop_reason": status,
            }
            if error_msg:
                result_frame["result"] = str(error_msg)
            if model_usage is not None:
                result_frame["model_usage"] = model_usage

            finished_id = turn_map.get("id")
            if isinstance(finished_id, str):
                self._finished_turn_ids.add(finished_id)
            self._active_turn_id = None
            self._event_queue.put_nowait(result_frame)
            self._event_queue.put_nowait({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    def _emit_item_started(self, item: Mapping[str, Any]) -> None:
        item_type = str(item.get("type") or "")
        item_id = str(item.get("id") or f"tool-{uuid.uuid4().hex[:8]}")
        if item_type not in {"commandExecution", "fileChange", "mcpToolCall", "webSearch", "dynamicToolCall"}:
            return
        self._emitted_tool_starts.add(item_id)
        self._event_queue.put_nowait(
            {
                "type": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": item_id,
                        "name": _codex_tool_name(item),
                        "input": _codex_tool_input(item),
                    }
                ],
                "model": self._current_model or "codex",
                "message_id": f"tooluse-{item_id}",
                "timestamp": utc_now_iso(),
            }
        )

    def _emit_item_completed(self, item: Mapping[str, Any]) -> None:
        item_type = str(item.get("type") or "")
        item_id = str(item.get("id") or f"item-{uuid.uuid4().hex[:8]}")

        if item_type == "contextCompaction":
            summary = str(item.get("summary") or item.get("text") or "").strip()
            self._event_queue.put_nowait(
                {
                    "type": "user",
                    "is_compact_summary": True,
                    "content": summary,
                    "uuid": f"compact-{item_id}",
                    "timestamp": utc_now_iso(),
                }
            )
            return

        if item_type == "agentMessage":
            text = str(item.get("text") or "")
            if not text:
                return
            msg: dict[str, Any] = {
                "type": "assistant",
                "content": [{"type": "text", "text": text}],
                "model": self._current_model or "codex",
                "message_id": item_id,
                "timestamp": utc_now_iso(),
            }
            normalized_usage = _normalize_codex_usage(self._turn_usage_breakdown)
            if normalized_usage is not None:
                msg["usage"] = normalized_usage
            self._event_queue.put_nowait(msg)
            return

        if item_type == "reasoning":
            parts = item.get("summary") or item.get("content")
            if isinstance(parts, list):
                joined = "\n".join(str(p) for p in parts if isinstance(p, str) and p.strip())
                if joined:
                    self._event_queue.put_nowait(
                        {
                            "type": "assistant",
                            "content": [{"type": "thinking", "thinking": joined}],
                            "model": self._current_model or "codex",
                            "message_id": item_id,
                            "timestamp": utc_now_iso(),
                        }
                    )
            return

        if item_type in {"commandExecution", "fileChange", "mcpToolCall", "webSearch", "dynamicToolCall"}:
            if item_id not in self._emitted_tool_starts:
                self._emit_item_started(item)
            result_text, is_error = _codex_tool_result_text(item)
            self._event_queue.put_nowait(
                {
                    "type": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": item_id,
                            "content": result_text,
                            "is_error": is_error,
                        }
                    ],
                    "timestamp": utc_now_iso(),
                }
            )

    async def _handle_server_request(self, frame: dict[str, Any]) -> None:
        req_id = frame.get("id")
        method = str(frame.get("method") or "")
        raw_params = frame.get("params")
        params: dict[str, Any] = dict(raw_params) if isinstance(raw_params, Mapping) else {}
        try:
            result = await self._dispatch_server_request(method, params)
            await self._write_json_line({"jsonrpc": "2.0", "id": req_id, "result": result})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            with contextlib.suppress(EngineError, OSError, RuntimeError):
                await self._write_json_line(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": str(exc)},
                    }
                )

    async def _dispatch_server_request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "item/tool/requestUserInput":
            return await self._handle_user_input_request(params)
        if method == "mcpServer/elicitation/request":
            return await self._handle_mcp_elicitation(params)
        if method in ("item/commandExecution/requestApproval", "execCommandApproval"):
            return await self._handle_command_approval(method, params)
        if method in ("item/fileChange/requestApproval", "applyPatchApproval"):
            return await self._handle_file_change_approval(method, params)
        if method == "item/permissions/requestApproval":
            return await self._handle_permissions_approval(params)
        return {}

    async def _handle_user_input_request(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._spec.on_question is None:
            return {"answers": {}}
        raw_questions = params.get("questions")
        questions_list: list[dict[str, Any]] = []
        id_by_question: dict[str, str] = {}
        if isinstance(raw_questions, list):
            for idx, q in enumerate(raw_questions):
                if not isinstance(q, Mapping):
                    continue
                qid = str(q.get("id") or f"q_{idx}")
                text = str(q.get("question") or q.get("header") or qid)
                id_by_question[text] = qid
                options = []
                if isinstance(q.get("options"), list):
                    options.extend(
                        {
                            "label": str(opt.get("label") or ""),
                            "description": str(opt.get("description") or ""),
                        }
                        for opt in q["options"]
                        if isinstance(opt, Mapping)
                    )
                questions_list.append(
                    {
                        "question": text,
                        "header": str(q.get("header") or ""),
                        "options": options,
                        "multiSelect": False,
                    }
                )
        answers = await self._spec.on_question({"questions": questions_list})
        codex_answers: dict[str, dict[str, list[str]]] = {}
        for key, value in answers.items():
            qid = id_by_question.get(key, key)
            codex_answers[qid] = {"answers": [str(value)]}
        return {"answers": codex_answers}

    async def _handle_mcp_elicitation(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_meta = params.get("_meta")
        meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
        is_mcp_tool_approval = meta.get("codex_approval_kind") == "mcp_tool_call"
        if is_mcp_tool_approval and self._policy_mapping.effective_mode == "full-access":
            return {"action": "accept"}
        if self._spec.on_approval is None:
            return {"action": "decline"}
        server_name = str(params.get("serverName") or "mcp")
        message = str(params.get("message") or "")
        raw_tool_name = str(meta.get("tool_name") or "").strip() if is_mcp_tool_approval else ""
        tool_name = f"mcp__{server_name}__{raw_tool_name}" if raw_tool_name else f"mcp__{server_name}__elicitation"
        tool_input = (
            dict(meta["tool_params"])
            if is_mcp_tool_approval and isinstance(meta.get("tool_params"), Mapping)
            else dict(params)
        )
        approval = ApprovalRequest(
            approval_id=f"apr-{uuid.uuid4().hex[:12]}",
            session_id=self._spec.session_id,
            category="mcp_elicitation",
            tool_name=tool_name,
            title=message if is_mcp_tool_approval and message else f"MCP elicitation ({server_name})",
            description=str(meta.get("tool_description") or "") if is_mcp_tool_approval else message,
            tool_input=tool_input,
            created_at=utc_now_iso(),
        )
        resolution = await self._spec.on_approval(approval)
        if resolution.decision in ("allow_once", "allow_session"):
            if is_mcp_tool_approval:
                return {"action": "accept"}
            content: dict[str, Any] = {}
            if resolution.feedback:
                with contextlib.suppress(json.JSONDecodeError):
                    parsed = json.loads(resolution.feedback)
                    if isinstance(parsed, dict):
                        content = parsed
            return {"action": "accept", "content": content}
        return {"action": "decline"}

    async def _handle_command_approval(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._policy_mapping.effective_mode == "full-access":
            return {"decision": "approved" if method == "execCommandApproval" else "accept"}
        if self._spec.on_approval is None:
            return {"decision": "denied" if method == "execCommandApproval" else "decline"}
        command = params.get("command")
        command_str = " ".join(str(x) for x in command) if isinstance(command, list) else str(command or "")
        approval = ApprovalRequest(
            approval_id=f"apr-{uuid.uuid4().hex[:12]}",
            session_id=self._spec.session_id,
            category="command",
            tool_name="bash",
            title=command_str or "Run command",
            description=str(params.get("reason") or ""),
            tool_input={"command": command_str, "cwd": params.get("cwd")},
            decision_reason=str(params["reason"]) if params.get("reason") else None,
            tool_use_id=str(params["itemId"]) if params.get("itemId") else None,
            created_at=utc_now_iso(),
        )
        resolution = await self._spec.on_approval(approval)
        if method == "execCommandApproval":
            return {"decision": "approved" if resolution.decision in ("allow_once", "allow_session") else "denied"}
        return {"decision": "accept" if resolution.decision in ("allow_once", "allow_session") else "decline"}

    async def _handle_file_change_approval(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._policy_mapping.effective_mode == "full-access":
            return {"decision": "approved" if method == "applyPatchApproval" else "accept"}
        if self._spec.on_approval is None:
            return {"decision": "denied" if method == "applyPatchApproval" else "decline"}
        approval = ApprovalRequest(
            approval_id=f"apr-{uuid.uuid4().hex[:12]}",
            session_id=self._spec.session_id,
            category="file_write",
            tool_name="edit",
            title="Apply file changes",
            description=str(params.get("reason") or ""),
            tool_input=dict(params),
            blocked_path=str(params["grantRoot"]) if params.get("grantRoot") else None,
            decision_reason=str(params["reason"]) if params.get("reason") else None,
            tool_use_id=str(params["itemId"]) if params.get("itemId") else None,
            created_at=utc_now_iso(),
        )
        resolution = await self._spec.on_approval(approval)
        if method == "applyPatchApproval":
            return {"decision": "approved" if resolution.decision in ("allow_once", "allow_session") else "denied"}
        return {"decision": "accept" if resolution.decision in ("allow_once", "allow_session") else "decline"}

    async def _handle_permissions_approval(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("permissions")
        req_map = dict(requested) if isinstance(requested, Mapping) else {}
        if self._policy_mapping.effective_mode == "full-access":
            return {"permissions": req_map, "scope": "turn"}
        if self._spec.on_approval is None:
            return {"permissions": {}, "scope": "turn"}
        fs_perm = req_map.get("fileSystem")
        category: Literal["file_read", "file_write", "generic"] = "generic"
        # A file grant must never authorize an additional capability (e.g. network).
        if isinstance(fs_perm, Mapping) and not any(v for k, v in req_map.items() if k != "fileSystem"):
            if fs_perm.get("write"):
                category = "file_write"
            elif fs_perm.get("read"):
                category = "file_read"
        approval = ApprovalRequest(
            approval_id=f"apr-{uuid.uuid4().hex[:12]}",
            session_id=self._spec.session_id,
            category=category,
            tool_name="permissions",
            title="Additional permissions requested",
            description=str(params.get("reason") or ""),
            tool_input=req_map,
            decision_reason=str(params["reason"]) if params.get("reason") else None,
            tool_use_id=str(params["itemId"]) if params.get("itemId") else None,
            created_at=utc_now_iso(),
        )
        resolution = await self._spec.on_approval(approval)
        if resolution.decision in ("allow_once", "allow_session"):
            return {"permissions": req_map, "scope": "turn"}
        return {"permissions": {}, "scope": "turn"}

    async def send_message(
        self,
        content: str | list[dict[str, Any]],
        *,
        message_uuid: str,
        priority: Literal["now"] | None = None,
    ) -> InputReceipt:
        if priority == "now" and is_non_steerable_command(content, engine_kind="codex"):
            raise EngineInputNotSentError("Codex /compact cannot steer into an active turn")
        if not self._engine_thread_id:
            raise EngineInputNotSentError("Codex thread is not initialized")
        wire_content = translate_skill_command(content, engine_kind="codex")
        inputs = _content_to_codex_inputs(wire_content)
        if priority == "now":
            active_turn = self._active_turn_id
            if active_turn is None:
                raise EngineInputNotSentError("Codex turn has already ended")
            # An RPC failure does not prove that the steer was rejected.
            await self._rpc_call(
                "turn/steer",
                {"threadId": self._engine_thread_id, "expectedTurnId": active_turn, "input": inputs},
            )
            self._event_queue.put_nowait(
                {"type": "command_lifecycle", "command_uuid": message_uuid, "state": "accepted"}
            )
            return InputReceipt(message_uuid=message_uuid, accepted_by_engine=True)

        compact, _ = parse_compact_command(content, engine_kind="codex")
        if compact:
            resp = await self._rpc_call("thread/compact/start", {"threadId": self._engine_thread_id})
        else:
            resp = await self._start_prompt(inputs)
        turn = resp.get("turn")
        if isinstance(turn, Mapping) and isinstance(turn.get("id"), str) and turn["id"] not in self._finished_turn_ids:
            self._active_turn_id = turn["id"]
        self._event_queue.put_nowait({"type": "command_lifecycle", "command_uuid": message_uuid, "state": "started"})
        self._event_queue.put_nowait(
            {"type": "user", "uuid": message_uuid, "content": content, "timestamp": utc_now_iso()}
        )
        return InputReceipt(message_uuid=message_uuid, accepted_by_engine=True, queued=False)

    async def _start_prompt(self, inputs: list[dict[str, Any]]) -> dict[str, Any]:
        turn_params: dict[str, Any] = {
            "threadId": self._engine_thread_id,
            "input": inputs,
            "cwd": str(self._spec.project_cwd),
            "approvalPolicy": self._policy_mapping.approval_policy,
            "sandboxPolicy": self._policy_mapping.sandbox_policy,
            "approvalsReviewer": self._policy_mapping.reviewer,
        }
        if self._current_model:
            turn_params["model"] = self._current_model
        effort = _codex_reasoning_effort(self._current_effort)
        if effort:
            turn_params["effort"] = effort
        try:
            resp = await self._rpc_call("turn/start", turn_params)
        except EngineConnectionError as exc:
            if not effort or "effort" not in str(exc).lower():
                raise
            # The RPC rejected turn/start before accepting input. Never replay an accepted turn.
            del turn_params["effort"]
            resp = await self._rpc_call("turn/start", turn_params)
            self._current_effort = None
        return resp

    async def interrupt(self) -> None:
        if not self._engine_thread_id or not self._active_turn_id:
            return
        await self._rpc_call(
            "turn/interrupt",
            {"threadId": self._engine_thread_id, "turnId": self._active_turn_id},
            deadline_seconds=10.0,
        )

    async def set_model(self, model: str | None) -> None:
        self._current_model = model.strip() if model and model.strip() else None

    async def set_reasoning_effort(self, effort: ReasoningEffort | None) -> None:
        self._current_effort = effort

    async def set_permission_mode(self, mode: PermissionMode) -> None:
        self._policy_mapping = map_codex_policies(
            mode,
            project_cwd=self._spec.project_cwd,
            role=self._spec.role,
            supported_modes=self.capabilities.supported_permission_modes,
            enforces_approval_required=CODEX_CAPABILITIES.enforces_approval_required,
        )

    def _attribute_thread_usage(self, model_name: str) -> dict[str, dict[str, Any]] | None:
        """把线程累计用量的本轮增量记到本轮模型名下，返回各模型自己的累计值。

        Codex 只报告整个线程的累计值；热切换模型后若直接把它记到新模型名下，按模型维护差分基线的
        计量会把旧模型已结算的用量再按新模型结算一次。首次观测（新会话或冷恢复）整段计入当前模型：
        冷恢复时计量的基线为空，只记基线不计费。累计值回落时按单轮值计入。
        """
        if not isinstance(self._total_usage_breakdown, Mapping):
            return None
        raw_input = int(self._total_usage_breakdown.get("inputTokens") or 0)
        cached = int(self._total_usage_breakdown.get("cachedInputTokens") or 0)
        current = {
            "inputTokens": max(raw_input - cached, 0),
            "cacheReadInputTokens": max(cached, 0),
            "cacheCreationInputTokens": max(int(self._total_usage_breakdown.get("cacheWriteInputTokens") or 0), 0),
            "outputTokens": max(int(self._total_usage_breakdown.get("outputTokens") or 0), 0),
        }
        previous = self._billed_thread_total
        if previous is None or any(current[key] < previous.get(key, 0) for key in current):
            delta = current
        else:
            delta = {key: current[key] - previous.get(key, 0) for key in current}
        self._billed_thread_total = current
        cumulative = self._model_cumulative_usage.setdefault(model_name, dict.fromkeys(current, 0))
        for key, value in delta.items():
            cumulative[key] = cumulative.get(key, 0) + value
        model_usage: dict[str, dict[str, Any]] = {
            name: dict(totals) for name, totals in self._model_cumulative_usage.items()
        }
        if self._model_context_window is not None:
            model_usage[model_name]["contextWindow"] = self._model_context_window
        return model_usage

    async def get_context_usage(self) -> dict[str, Any] | None:
        breakdown = self._turn_usage_breakdown or self._total_usage_breakdown
        if not isinstance(breakdown, Mapping) or self._model_context_window is None or self._model_context_window <= 0:
            return None
        used = int(breakdown.get("totalTokens") or breakdown.get("inputTokens") or 0)
        if used < 0:
            return None
        pct = round(min(max((used / self._model_context_window) * 100.0, 0.0), 100.0), 2)
        return {
            "totalTokens": used,
            "maxTokens": self._model_context_window,
            "percentage": pct,
            "model": self._current_model or "codex",
        }

    async def close(self, *, interrupt_first: bool = False) -> None:
        async def _do_close() -> None:
            try:
                try:
                    if interrupt_first and self._active_turn_id is not None:
                        await self._interrupt_best_effort(timeout_seconds=3.0)
                finally:
                    await cancel_and_drain_tasks(list(self._server_req_tasks.values()))
                    self._server_req_tasks.clear()

                    await shutdown_subprocess(self._process, terminate_grace=2.0)
                    await cancel_and_drain_tasks((self._stdout_task, self._stderr_task))
            finally:
                self._fail_pending_rpc(EngineConnectionError("Codex session closed"))
                self._event_queue.put_nowait(None)

        await self._run_close_once(_do_close)


@contextlib.asynccontextmanager
async def _codex_probe_session(cli_path: str, env: dict[str, str], deadline_seconds: float):
    proc = await spawn_cli(
        cli_path,
        "app-server",
        "--stdio",
        stdin=asyncio.subprocess.PIPE,
        engine="codex",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
        limit=_CLI_STDOUT_BUFFER_LIMIT,
    )
    try:
        async with asyncio.timeout(deadline_seconds):
            stdin = proc.stdin
            stdout = proc.stdout
            assert stdin is not None
            assert stdout is not None

            async def send(obj: dict[str, Any]) -> None:
                stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
                await stdin.drain()

            async def wait_id(target_id: int) -> dict[str, Any]:
                while True:
                    raw = await stdout.readline()
                    if not raw:
                        return {}
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("{"):
                        continue
                    with contextlib.suppress(json.JSONDecodeError):
                        frame = json.loads(line)
                        if isinstance(frame, dict) and frame.get("id") == target_id:
                            res = frame.get("result")
                            return dict(res) if isinstance(res, Mapping) else {}

            await send(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "clientInfo": {"name": "arcreel", "version": "1.0.0"},
                        "capabilities": {"experimentalApi": True},
                    },
                }
            )
            init_res = await wait_id(1)
            await send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
            yield send, wait_id, init_res
    finally:
        close_subprocess_stdin(proc)
        await _terminate_process(proc)


async def list_codex_skills(cli_path: str, env: dict[str, str], project: Path, fresh: bool) -> dict[str, Any]:
    async with _codex_probe_session(cli_path, env, 4) as (send, wait_id, _):
        await send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "skills/list",
                "params": {"cwds": [str(project)], "forceReload": fresh},
            }
        )
        return await wait_id(2)


async def _run_codex_rpc_probe(
    cli_path: str,
    *,
    env: dict[str, str],
    deadline_seconds: float = _PROBE_TIMEOUT_S,
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    """Run a short-lived ``codex app-server`` handshake to read account and rate-limit windows."""
    async with _codex_probe_session(cli_path, env, deadline_seconds) as (send, wait_id, init_res):
        await send({"jsonrpc": "2.0", "id": 2, "method": "account/read", "params": {"refreshToken": False}})
        acct_res = await wait_id(2)
        limits_res: dict[str, Any] = {}
        if isinstance(acct_res.get("account"), Mapping):
            await send({"jsonrpc": "2.0", "id": 3, "method": "account/rateLimits/read"})
            limits_res = await wait_id(3)
        codex_home = str(init_res.get("codexHome") or "") or None
        return acct_res, limits_res, codex_home


class CodexDriver:
    """``AgentEngineDriver`` implementation backed directly by the official ``codex`` CLI."""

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
        self._limits_cache: dict[str, list[AccountLimitWindow]] = {}
        self._oauth_logins: dict[str, _CodexOAuthLoginProcess] = {}

    def _active_cli_manager(self) -> CliLifecycleManager:
        return self._cli_manager if self._cli_manager is not None else get_cli_lifecycle_manager()

    @property
    def engine_kind(self) -> str:
        return "codex"

    @property
    def capabilities(self) -> EngineCapabilities:
        return CODEX_CAPABILITIES

    def _find_cli_or_raise(self, explicit_path: str | None = None, *, data_root: Path | None = None) -> str:
        return _require_codex_cli_path(explicit_path or self._default_cli_path, data_root=data_root)

    async def open_session(self, spec: EngineSessionSpec) -> CodexSessionHandle:
        explicit = (
            spec.connection.cli_path
            if spec.connection is not None and spec.connection.cli_path
            else spec.explicit_cli_path
        )
        return CodexSessionHandle(
            spec=spec,
            cli_path=explicit or self._default_cli_path,
            limits_cache=self._limits_cache,
            cli_manager=self._active_cli_manager(),
        )

    async def probe_auth(
        self,
        *,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> EngineAuthProbe:
        try:
            resolved = await asyncio.to_thread(resolve_codex_cli_path, cli_path or self._default_cli_path)
        except CliPathInvalidError:
            return EngineAuthProbe(engine_kind="codex", cli_installed=False)
        if not resolved:
            return EngineAuthProbe(engine_kind="codex", cli_installed=False)

        codex_home = await asyncio.to_thread(_oauth_codex_home, state_dir)
        if codex_home is not None and not await asyncio.to_thread(codex_home.is_dir):
            env = await asyncio.to_thread(_codex_env, None)
            cli_version = await _probe_version(resolved, env)
            return EngineAuthProbe(
                engine_kind="codex",
                cli_installed=True,
                cli_path=resolved,
                cli_version=cli_version,
                logged_in=False,
                state_dir=state_dir,
            )

        env = await asyncio.to_thread(_codex_env, codex_home)
        cli_version = await _probe_version(resolved, env)
        try:
            acct_res, limits_res, reported_home = await _run_codex_rpc_probe(resolved, env=env)
        except (OSError, TimeoutError, EngineError, ValueError, RuntimeError) as exc:
            logger.debug("Codex RPC auth probe failed for %s: %s", resolved, exc)
            return EngineAuthProbe(
                engine_kind="codex",
                cli_installed=True,
                cli_path=resolved,
                cli_version=cli_version,
                logged_in=False,
                state_dir=state_dir,
            )

        account_ref, account_label, plan_tier = _account_ref_from_codex_account(acct_res.get("account"))
        logged_in = account_ref is not None
        windows = _parse_codex_rate_limits(limits_res)
        if account_ref and windows:
            self._limits_cache[account_ref] = windows
        cached_limits = list(self._limits_cache.get(account_ref, [])) if account_ref else []
        return EngineAuthProbe(
            engine_kind="codex",
            cli_installed=True,
            cli_path=resolved,
            cli_version=cli_version,
            logged_in=logged_in,
            auth_method="chatgpt" if logged_in else None,
            account_ref=account_ref,
            account_label=account_label,
            plan_tier=plan_tier,
            state_dir=state_dir or reported_home,
            limits=cached_limits,
        )

    async def start_oauth_login(
        self,
        *,
        mode: Literal["browser", "remote_callback"] = "browser",
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> OAuthLoginStart:
        resolved = await asyncio.to_thread(self._find_cli_or_raise, cli_path)
        codex_home = await asyncio.to_thread(_oauth_codex_home, state_dir)
        if codex_home is not None:
            await asyncio.to_thread(codex_home.mkdir, parents=True, exist_ok=True)
        env = await asyncio.to_thread(_codex_env, codex_home)

        proc = await spawn_cli(
            resolved,
            "app-server",
            "--stdio",
            stdin=asyncio.subprocess.PIPE,
            engine="codex",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            limit=_CLI_STDOUT_BUFFER_LIMIT,
        )
        login_id = f"codex-oauth-{uuid.uuid4().hex[:12]}"
        state = _CodexOAuthLoginProcess(
            login_id=login_id,
            codex_login_id=None,
            mode=mode,
            cli_path=resolved,
            state_dir=state_dir,
            process=proc,
        )
        self._oauth_logins[login_id] = state
        ready = asyncio.Event()

        async def _send_rpc(obj: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
            await proc.stdin.drain()

        async def _request_login(request_id: int, login_type: str) -> None:
            await _send_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "account/login/start",
                    "params": {"type": login_type},
                }
            )

        async def _monitor() -> None:
            try:
                async with asyncio.timeout(self._oauth_timeout):
                    assert proc.stdout is not None
                    await _send_rpc(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {
                                "clientInfo": {"name": "arcreel", "version": "1.0.0"},
                                "capabilities": {"experimentalApi": True},
                            },
                        }
                    )
                    login_request_id: int | None = None
                    device_login = mode == "remote_callback"
                    while True:
                        raw = await proc.stdout.readline()
                        if not raw:
                            break
                        line = raw.decode("utf-8", errors="replace").strip()
                        if not line.startswith("{"):
                            continue
                        try:
                            frame = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(frame, dict):
                            continue

                        if frame.get("id") == 1 and login_request_id is None:
                            login_request_id = 2
                            await _send_rpc({"jsonrpc": "2.0", "method": "initialized", "params": {}})
                            await _request_login(login_request_id, "chatgptDeviceCode" if device_login else "chatgpt")
                            continue

                        if login_request_id is not None and frame.get("id") == login_request_id:
                            if err := frame.get("error"):
                                message = redact_diagnostic_text(
                                    err.get("message") if isinstance(err, Mapping) else err
                                )
                                if device_login and _DEVICE_CODE_UNAVAILABLE.search(message):
                                    device_login = False
                                    login_request_id = 3
                                    state.status_message = f"Device login unavailable ({message}). Use browser sign-in."
                                    await _request_login(login_request_id, "chatgpt")
                                    continue
                                state.status = "failed"
                                state.error = message
                                ready.set()
                                return
                            res = frame.get("result")
                            if not isinstance(res, Mapping):
                                raise EngineConnectionError("Invalid Codex login response")
                            state.codex_login_id = str(res.get("loginId") or "") or None
                            if device_login:
                                user_code = res.get("userCode") or res.get("user_code")
                                if not isinstance(user_code, str) or not user_code.strip():
                                    raise EngineConnectionError("Codex device login response missing user code")
                                state.user_code = user_code.strip()
                                auth_url = (
                                    res.get("verificationUrl")
                                    or res.get("verificationUri")
                                    or res.get("authUrl")
                                    or "https://auth.openai.com/codex/device"
                                )
                                state.interaction_kind = "device_code"
                            else:
                                auth_url = res.get("authUrl") or res.get("verificationUrl")
                                state.interaction_kind = "browser_only" if mode == "browser" else "paste_callback_url"
                            if not isinstance(auth_url, str) or not auth_url.strip():
                                raise EngineConnectionError("Codex login response missing authorization URL")
                            state.authorize_url = auth_url.strip()
                            if mode == "browser":
                                with contextlib.suppress(OSError, webbrowser.Error):
                                    await asyncio.to_thread(webbrowser.open, state.authorize_url)
                            ready.set()
                            continue

                        if frame.get("method") == "account/login/completed":
                            params = frame.get("params")
                            if isinstance(params, Mapping) and params.get("success") is True:
                                probe = await self.probe_auth(cli_path=resolved, state_dir=state_dir)
                                if probe.logged_in:
                                    state.status = "completed"
                                    state.account_ref = probe.account_ref
                                    state.account_label = probe.account_label
                                    state.plan_tier = probe.plan_tier
                                else:
                                    state.status = "failed"
                                    state.error = "Codex login finished but account verification failed"
                            else:
                                err_text = params.get("error") if isinstance(params, Mapping) else None
                                state.status = "failed"
                                state.error = redact_diagnostic_text(err_text or "Codex OAuth login failed")
                            return

                    if state.status in ("pending", "verifying"):
                        probe = await self.probe_auth(cli_path=resolved, state_dir=state_dir)
                        if probe.logged_in:
                            state.status = "completed"
                            state.account_ref = probe.account_ref
                            state.account_label = probe.account_label
                            state.plan_tier = probe.plan_tier
                        else:
                            state.status = "failed"
                            state.error = "Codex OAuth login process exited before completion"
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
                ready.set()
                asyncio.get_running_loop().call_later(self._oauth_retention, self._oauth_logins.pop, login_id, None)

        state.reader_task = asyncio.create_task(_monitor(), name=f"codex-oauth-{login_id}")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(ready.wait(), timeout=10.0)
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

        if callback_url and callback_url.strip():
            await forward_callback(state.authorize_url, callback_url)
        elif code and code.strip():
            raise ValueError("Codex remote callback requires pasting the full localhost callback URL")
        else:
            raise ValueError("callback_url is required")

        if state.status == "pending":
            state.status = "verifying"
            state.status_message = "Callback received; waiting for OpenAI confirmation."
        if state.reader_task is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(state.reader_task), timeout=10.0)
        return await self.poll_oauth_login(login_id)

    async def get_account_limits(
        self,
        *,
        account_ref: str | None = None,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> list[AccountLimitWindow]:
        if account_ref is None or account_ref not in self._limits_cache:
            probe = await self.probe_auth(cli_path=cli_path, state_dir=state_dir)
            if account_ref is None:
                account_ref = probe.account_ref
        if not account_ref:
            return []
        return [
            window.model_copy(update={"account_ref": account_ref}) for window in self._limits_cache.get(account_ref, [])
        ]

    @staticmethod
    def _to_oauth_response(state: _CodexOAuthLoginProcess) -> OAuthLoginStart:
        return OAuthLoginStart(
            login_id=state.login_id,
            engine_kind="codex",
            mode=state.mode,
            status=state.status,
            status_message=state.status_message if state.status in ("pending", "verifying") else None,
            interaction=OAuthInteraction(
                kind=state.interaction_kind, authorize_url=state.authorize_url, user_code=state.user_code
            )
            if state.interaction_kind is not None
            else None,
            authorize_url=state.authorize_url,
            user_code=state.user_code,
            account_ref=state.account_ref,
            account_label=state.account_label,
            plan_tier=state.plan_tier,
            error=state.error,
        )


__all__ = [
    "CODEX_CAPABILITIES",
    "CodexDriver",
    "CodexPolicyMapping",
    "CodexSessionHandle",
    "map_codex_policies",
    "resolve_codex_cli_path",
]
