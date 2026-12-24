"""Direct Claude Code CLI engine driver over NDJSON stream-json stdio (zero SDK dependency)."""

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import tempfile
import uuid
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Literal

from arcreel_catalog_core import ReasoningEffort
from lib.agent.cli_lifecycle import get_engine_cli_spec, resolve_cli_executable
from lib.agent.permissions import (
    PermissionMode,
    classify_tool_approval_category,
)
from lib.agent.pricing import UpstreamApiBinding
from lib.agent.protocols import validate_state_namespace
from lib.agent.session_config import claude_reasoning_cli_args
from lib.db.models.agent import Agent
from lib.infra.async_thread import run_sync_transaction
from lib.infra.logging_utils import redact_diagnostic_text
from lib.mcp_registry.models import RESERVED_MCP_SERVER_NAMES
from server.agent_runtime.cli_manager import CliLifecycleManager, get_cli_lifecycle_manager
from server.agent_runtime.driver import (
    AccountLimitWindow,
    ApprovalRequest,
    ApprovalResolution,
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
    shutdown_subprocess,
    spawn_cli,
    terminate_subprocess,
)
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_runtime.oauth_callback import forward_callback, has_loopback_callback
from server.agent_runtime.process_env import build_claude_cli_env
from server.agent_runtime.skill_discovery import record_commands
from server.agent_runtime.slash_commands import is_non_steerable_command, translate_skill_command

logger = logging.getLogger(__name__)

_CLI_STDOUT_BUFFER_LIMIT = 32 * 1024 * 1024
_INITIALIZE_TIMEOUT_S = 60.0
_CONTROL_REQUEST_TIMEOUT_S = 30.0
_URL_RE = re.compile(r"https://[^\s\"'<>]+")


_CLAUDE_PERMISSION_MODE_MAP: dict[PermissionMode, str] = {
    "approval-required": "manual",
    "auto-accept-edits": "acceptEdits",
    "auto": "auto",
    "full-access": "bypassPermissions",
}

CLAUDE_CODE_CAPABILITIES = EngineCapabilities(
    engine_kind="claude_code",
    native_auto=True,
    supported_permission_modes=["approval-required", "auto-accept-edits", "auto", "full-access"],
    enforces_approval_required=True,
    supports_input_receipt=True,
    supports_steer=True,
    supports_interrupt=True,
    supports_cold_resume=True,
    supports_native_fork=True,
    supports_questions=True,
    supports_approvals=True,
    supports_hot_model_switch=True,
    supports_context_usage=True,
    usage_reporting="per_request",
    supports_account_limits=True,
)


def _is_running_as_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _claude_code_capabilities() -> EngineCapabilities:
    if _is_running_as_root():
        return CLAUDE_CODE_CAPABILITIES.model_copy(
            update={
                "supported_permission_modes": ["approval-required", "auto-accept-edits", "auto"],
                "root_prohibits_full_access": True,
            }
        )
    return CLAUDE_CODE_CAPABILITIES


def resolve_claude_cli_path(
    explicit_path: str | None = None,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
) -> str | None:
    """Resolve Claude Code CLI binary: explicit path > ArcReel managed dir > login shell PATH."""
    return resolve_cli_executable(
        "claude_code",
        explicit_path=explicit_path,
        data_root=data_root,
        project_cwd=project_cwd,
    ).executable_path


def _require_claude_cli_path(
    explicit_path: str | None,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
) -> str:
    path = resolve_claude_cli_path(explicit_path, data_root=data_root, project_cwd=project_cwd)
    if not path:
        raise EngineCLINotFoundError(
            "Claude Code CLI not found. Install Claude Code in the ArcReel runtime environment "
            f"(`{get_engine_cli_spec('claude_code').manual_install_hint}`), then refresh status or specify its path in Settings."
        )
    return path


def _account_ref_from_auth(
    *,
    org_id: str | None,
    email: str | None,
    auth_method: str | None = None,
) -> str | None:
    org = (org_id or "").strip()
    mail = (email or "").strip().lower()
    if not org and not mail:
        return None
    digest = hashlib.sha256(mail.encode("utf-8")).hexdigest()[:12] if mail else "anon"
    prefix = (auth_method or "claude.ai").strip().lower() or "claude.ai"
    return f"{prefix}:{org or 'personal'}:{digest}"


def _cli_env(config_dir: Path | None, overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = build_claude_cli_env()
    if overrides:
        env.update(overrides)
    env.pop("CLAUDE_CONFIG_DIR", None)
    if config_dir is not None:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    return env


def _oauth_config_dir(state_dir: str | None) -> Path | None:
    configured = (state_dir or "").strip()
    if not configured:
        return None
    path = Path(configured).expanduser().resolve()
    return None if path == (Path.home() / ".claude").resolve() else path


def _oauth_env(state_dir: str | None) -> dict[str, str]:
    return _cli_env(_oauth_config_dir(state_dir))


def _api_state_dir(state_namespace: str, data_root: Path) -> Path:
    safe_ns = validate_state_namespace(state_namespace)
    expected = data_root.resolve() / "runtime" / "claude-api-state" / safe_ns
    if expected.resolve() != expected or expected.is_relative_to((Path.home() / ".claude").resolve()):
        raise ValueError("The Claude API state directory is outside managed storage")
    return expected


def _session_config_dir(
    connection: Agent | None,
    api_binding: UpstreamApiBinding | None,
    data_root: Path,
) -> Path | None:
    if api_binding is not None:
        return _api_state_dir(api_binding.state_namespace, data_root)
    return _oauth_config_dir(connection.state_dir if connection else None)


def copy_claude_thread_for_switch(
    source: Agent | UpstreamApiBinding | str | None,
    target: Agent | UpstreamApiBinding | None,
    *,
    data_root: Path,
    project_cwd: Path,
    thread_id: str | None,
    has_history: bool,
) -> None:
    """Copy the native thread into the target API state dir; a ``str`` source names a deleted API namespace."""
    if isinstance(source, str):
        old = _api_state_dir(source, data_root)
        if not old.is_dir() and (thread_id is not None or has_history):
            raise ValueError("The deleted source's Claude state is unavailable")
    elif isinstance(source, UpstreamApiBinding):
        old = _api_state_dir(source.state_namespace, data_root)
    else:
        old = _oauth_config_dir(source.state_dir if source else None)

    if isinstance(target, UpstreamApiBinding):
        new = _api_state_dir(target.state_namespace, data_root)
    else:
        new = _oauth_config_dir(target.state_dir if target else None)
    if old == new:
        return
    if new is None or not isinstance(target, UpstreamApiBinding):
        raise ValueError("Switching state directories requires an ArcReel-managed API provider binding")
    if thread_id is None and not has_history:
        return
    if not thread_id or str(uuid.UUID(thread_id)) != thread_id:
        raise ValueError("The original Claude thread has no confirmed native binding")
    cwd = str(project_cwd.resolve()).encode("utf-16-le")
    encoded = "".join(
        chr(unit) if unit < 128 and chr(unit).isalnum() else "-" for (unit,) in struct.iter_unpack("<H", cwd)
    )
    project = encoded if len(encoded) <= 200 else encoded[:200] + "-*"
    source_dir = old or (Path.home() / ".claude").resolve()
    matches = list((source_dir / "projects").glob(f"{project}/{thread_id}.jsonl"))
    if len(matches) != 1 or matches[0].resolve() != matches[0] or not matches[0].is_file():
        raise ValueError("The original Claude transcript is unavailable")
    transcript = matches[0]
    destination = new / "projects" / transcript.parent.name
    if destination.resolve() != destination:
        raise ValueError("The destination project is outside managed storage")
    destination.mkdir(parents=True, exist_ok=True)
    siblings = transcript.with_suffix("")
    with tempfile.TemporaryDirectory(dir=destination) as temporary:
        stage = Path(temporary)
        shutil.copy2(transcript, stage / transcript.name)
        if siblings.is_symlink():
            raise ValueError("Invalid Claude thread directory")
        if siblings.exists():
            if any(path.is_symlink() for path in siblings.rglob("*")):
                raise ValueError("Invalid Claude thread file")
            shutil.copytree(siblings, stage / thread_id)
        previous = stage / "previous"
        installed = destination / thread_id
        if installed.exists() or installed.is_symlink():
            installed.replace(previous)
        try:
            if siblings.exists():
                (stage / thread_id).replace(installed)
            (stage / transcript.name).replace(destination / transcript.name)
        except BaseException:
            if installed.exists():
                installed.replace(stage / thread_id)
            if previous.exists() or previous.is_symlink():
                previous.replace(installed)
            raise


def _normalize_cli_message(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize raw Claude CLI NDJSON frame into ArcReel's runtime message dict shape."""
    msg_type = raw.get("type")
    if msg_type == "assistant":
        raw_inner = raw.get("message")
        inner: dict[str, Any] = raw_inner if isinstance(raw_inner, dict) else {}
        out: dict[str, Any] = {
            "type": "assistant",
            "content": inner.get("content", raw.get("content", [])),
            "model": inner.get("model") or raw.get("model"),
            "message_id": inner.get("id") or raw.get("message_id"),
            "usage": inner.get("usage") or raw.get("usage"),
            "uuid": raw.get("uuid"),
            "timestamp": raw.get("timestamp") or utc_now_iso(),
            "parent_tool_use_id": raw.get("parent_tool_use_id"),
        }
        if raw.get("error") is not None:
            out["error"] = raw.get("error")
        return out

    if msg_type == "user":
        raw_inner = raw.get("message")
        inner = raw_inner if isinstance(raw_inner, dict) else {}
        out = {
            "type": "user",
            "engine_receipt": True,
            "content": inner.get("content", raw.get("content", "")),
            "uuid": raw.get("uuid"),
            "timestamp": raw.get("timestamp") or utc_now_iso(),
            "parent_tool_use_id": raw.get("parent_tool_use_id"),
        }
        if isinstance(raw.get("tool_use_result"), dict):
            out["tool_use_result"] = raw["tool_use_result"]
        elif isinstance(raw.get("toolUseResult"), dict):
            out["tool_use_result"] = raw["toolUseResult"]
        if raw.get("isCompactSummary") is True or raw.get("is_compact_summary") is True:
            out["is_compact_summary"] = True
        return out

    if msg_type == "result":
        out = dict(raw)
        if "modelUsage" in raw and "model_usage" not in raw:
            out["model_usage"] = raw["modelUsage"]
        if "session_id" not in out and raw.get("sessionId"):
            out["session_id"] = raw["sessionId"]
        return out

    if msg_type == "stream_event":
        return dict(raw)

    return dict(raw)


def _parse_rate_limit_windows(frame: dict[str, Any]) -> list[AccountLimitWindow]:
    """Extract account-level rate limit windows from Claude CLI ``rate_limit_event`` frames."""
    raw_info = frame.get("rate_limit_info")
    info: dict[str, Any] = raw_info if isinstance(raw_info, dict) else frame
    windows: list[AccountLimitWindow] = []
    rate_limit_type = str(info.get("rateLimitType") or info.get("rate_limit_type") or "session")
    raw_status = str(info.get("status") or "unknown").lower()
    status: Literal["ok", "warning", "limited", "unknown"]
    if raw_status in {"allowed", "ok"}:
        status = "ok"
    elif raw_status in {"allowed_warning", "warning"}:
        status = "warning"
    elif raw_status in {"rejected", "limited"}:
        status = "limited"
    else:
        status = "unknown"

    util = info.get("utilization")
    pct: float | None = None
    if isinstance(util, int | float) and not isinstance(util, bool):
        pct = round(float(util) * 100.0 if util <= 1.0 else float(util), 1)
    resets_at = info.get("resetsAt") or info.get("resets_at")
    windows.append(
        AccountLimitWindow(
            window_id=rate_limit_type,
            label=rate_limit_type,
            utilization_percent=pct,
            resets_at=str(resets_at) if resets_at is not None else None,
            status=status,
        )
    )
    return windows


@dataclass
class _OAuthLoginProcess:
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


class ClaudeCodeSessionHandle(SubprocessSessionHandleBase):
    """Live bidirectional stream-json session driving one ``claude`` CLI subprocess."""

    engine_label = "Claude Code"
    stderr_log_prefix = "claude"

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
        self._temp_dir: Path | None = None
        self._mcp_env_vars: dict[str, str] = {}
        self._event_queue: asyncio.Queue[dict[str, Any] | BaseException | None] = asyncio.Queue()
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._control_tasks: dict[str, asyncio.Task[None]] = {}
        self._write_lock = asyncio.Lock()
        self._pending_controls: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._req_counter = 0
        self._effort_rejected = False
        self._active_reasoning_effort: ReasoningEffort | None = spec.reasoning_effort
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None
        self._engine_thread_id: str | None = spec.resume_thread_id
        self._account_ref: str | None = None
        self._capabilities = _claude_code_capabilities()
        self._effective_permission_mode: PermissionMode = self.capabilities.resolve_permission_mode(
            "approval-required" if spec.role == "probe" else spec.permission_mode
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

    def _prepare_temp_mcp_config(self) -> Path | None:
        servers: dict[str, dict[str, Any]] = {}
        mcp_env: dict[str, str] = {}

        if self._spec.mcp_url and self._spec.mcp_bearer_token:
            mcp_env["ARCREEL_SESSION_MCP_TOKEN"] = self._spec.mcp_bearer_token
            servers["arcreel"] = {
                "type": "http",
                "url": self._spec.mcp_url,
                "headers": {
                    "Authorization": "Bearer ${ARCREEL_SESSION_MCP_TOKEN}",
                },
            }

        if self._spec.role != "probe":
            for index, srv in enumerate(self._spec.mcp_servers, start=1):
                if not srv.enabled or srv.name.lower() in RESERVED_MCP_SERVER_NAMES:
                    continue
                if srv.transport == "stdio" and srv.command:
                    stdio_entry: dict[str, Any] = {
                        "type": "stdio",
                        "command": srv.command,
                        "args": list(srv.args),
                    }
                    if srv.cwd:
                        stdio_entry["cwd"] = srv.cwd
                    if srv.env:
                        env_refs: dict[str, str] = {}
                        for number, (env_k, env_v) in enumerate(srv.env.items()):
                            env_name = f"ARCREEL_MCP_ENV_{index}_{number}"
                            mcp_env[env_name] = env_v
                            env_refs[env_k] = f"${{{env_name}}}"
                        stdio_entry["env"] = env_refs
                    servers[srv.name] = stdio_entry
                elif srv.transport == "http" and srv.url:
                    if any("${" in value for value in (srv.url, *srv.headers, *srv.headers.values())):
                        logger.warning("Skipping MCP server %s with unresolved HTTP configuration", srv.name)
                        continue
                    url_var = f"ARCREEL_MCP_URL_{index}"
                    mcp_env[url_var] = srv.url
                    http_entry: dict[str, Any] = {"type": "http", "url": f"${{{url_var}}}"}
                    if srv.headers:
                        headers = {}
                        for number, (name, value) in enumerate(srv.headers.items()):
                            env_name = f"ARCREEL_MCP_HDR_{index}_{number}"
                            mcp_env[env_name] = value
                            headers[name] = f"${{{env_name}}}"
                        http_entry["headers"] = headers
                    servers[srv.name] = http_entry

        self._mcp_env_vars = mcp_env
        if not servers and not self._spec.mcp_servers and self._spec.role != "probe":
            return None
        tmp_dir = Path(tempfile.mkdtemp(prefix="arcreel-claude-mcp-"))
        self._temp_dir = tmp_dir
        cfg_path = tmp_dir / "mcp-config.json"
        cfg_path.write_text(json.dumps({"mcpServers": servers}, ensure_ascii=False), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(cfg_path, 0o600)
        return cfg_path

    def _build_env(self) -> dict[str, str]:
        conn = self._spec.connection
        api_binding = self._spec.api_binding
        config_dir = _session_config_dir(conn, api_binding, self._spec.data_root)
        if config_dir is not None and api_binding is not None:
            config_dir.mkdir(parents=True, exist_ok=True)
        merged_overrides = dict(self._spec.env_overrides)
        merged_overrides.update(self._mcp_env_vars)
        env = _cli_env(config_dir, merged_overrides)
        env["CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS"] = "1"
        env["CLAUDE_CODE_SDK_READS_SESSION_STATE"] = "1"
        env["PWD"] = str(self._spec.project_cwd)
        return env

    def _build_command(self, cli_path: str, mcp_config_path: Path | None) -> list[str]:
        cmd = [
            cli_path,
            "--output-format",
            "stream-json",
            "--verbose",
            "--input-format",
            "stream-json",
            "--include-partial-messages",
            "--replay-user-messages",
            "--permission-prompt-tool",
            "stdio",
            "--setting-sources=project" if self._spec.role == "probe" else "--setting-sources=user,project",
        ]

        cli_perm = _CLAUDE_PERMISSION_MODE_MAP[self._effective_permission_mode]
        cmd.extend(["--permission-mode", cli_perm])
        if self._effective_permission_mode == "full-access":
            cmd.append("--allow-dangerously-skip-permissions")

        if self._spec.append_system_prompt:
            cmd.extend(["--append-system-prompt", self._spec.append_system_prompt])

        if self._spec.model and self._spec.model.strip():
            cmd.extend(["--model", self._spec.model.strip()])

        thinking_opt, effort_opt = claude_reasoning_cli_args(self._spec.reasoning_effort)
        if thinking_opt is not None and thinking_opt.get("type") == "disabled":
            cmd.extend(["--thinking", "disabled"])
        if effort_opt is not None:
            cmd.extend(["--effort", effort_opt])

        if self._spec.max_turns is not None:
            cmd.extend(["--max-turns", str(self._spec.max_turns)])

        if mcp_config_path is not None:
            cmd.extend(["--mcp-config", str(mcp_config_path), "--strict-mcp-config"])
        if self._spec.role == "probe":
            cmd.extend(["--tools", ""])

        if not self._spec.resume_thread_id or self._spec.fork_from_thread_id:
            self._engine_thread_id = str(uuid.uuid4())
            cmd.append(f"--session-id={self._engine_thread_id}")
        if self._spec.fork_from_thread_id:
            cmd.append(f"--resume={self._spec.fork_from_thread_id}")
            cmd.append("--fork-session")
            if self._spec.fork_anchor_uuid:
                cmd.append(f"--resume-session-at={self._spec.fork_anchor_uuid}")
        elif self._spec.resume_thread_id:
            cmd.append(f"--resume={self._spec.resume_thread_id}")

        return cmd

    async def start(self) -> None:
        try:
            await self._start()
        except BaseException:
            await self.close()
            raise

    async def _start(self) -> None:
        cli_path = await run_sync_transaction(
            _require_claude_cli_path,
            self._cli_path,
            data_root=self._spec.data_root,
            project_cwd=self._spec.project_cwd,
        )
        mcp_path = await run_sync_transaction(self._prepare_temp_mcp_config)
        env = await run_sync_transaction(self._build_env)
        cmd = self._build_command(cli_path, mcp_path)
        try:
            await self._initialize(cmd, env)
        except (EngineConnectionError, EngineProcessError) as exc:
            if self._stderr_task is not None:
                await asyncio.wait({self._stderr_task}, timeout=0.5)
            if not self._spec.reasoning_effort or not (self._effort_rejected or self._rejects_effort(str(exc))):
                raise
            await shutdown_subprocess(self._process, close_stdin_wait=1.0)
            await cancel_and_drain_tasks((self._stdout_task, self._stderr_task))
            self._event_queue = asyncio.Queue()
            flag = "--thinking" if self._spec.reasoning_effort == "off" else "--effort"
            index = cmd.index(flag)
            del cmd[index : index + 2]
            self._active_reasoning_effort = None
            await self._initialize(cmd, env)

    @staticmethod
    def _rejects_effort(message: str) -> bool:
        return bool(
            re.search(r"(?:--thinking|effort)", message, re.I)
            and re.search(r"unknown|invalid|unsupported|not supported|does not support|unrecognized", message, re.I)
        )

    def _observe_stderr(self, line: str) -> None:
        if self._rejects_effort(line):
            self._effort_rejected = True

    async def _initialize(self, cmd: list[str], env: dict[str, str]) -> None:
        try:
            proc = await spawn_cli(
                *cmd,
                engine="claude_code",
                spec=self._spec,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self._spec.project_cwd),
                env=env,
                limit=_CLI_STDOUT_BUFFER_LIMIT,
            )
        except FileNotFoundError as exc:
            raise EngineCLINotFoundError(f"Claude Code CLI not found at {cmd[0]!r}") from exc
        except (OSError, NotImplementedError) as exc:
            raise EngineConnectionError(f"Failed to spawn Claude Code CLI: {exc}") from exc

        self._process = proc
        self._stdout_task = asyncio.create_task(self._read_stdout(), name=f"claude-stdout-{self._spec.session_id}")
        self._stderr_task = asyncio.create_task(
            self._read_stderr(self._observe_stderr), name=f"claude-stderr-{self._spec.session_id}"
        )

        try:
            async with asyncio.timeout(_INITIALIZE_TIMEOUT_S):
                init_resp = await self._send_control_request(
                    {"subtype": "initialize", "hooks": None, "systemPromptSnapshot": True},
                )
        except Exception as exc:
            if isinstance(exc, EngineConnectionError | EngineProcessError | EngineCLINotFoundError | TimeoutError):
                raise
            raise EngineConnectionError(f"Claude Code initialize failed: {exc}") from exc

        current = init_resp.get("current_permission_mode")
        if self._effective_permission_mode == "auto" and current and current != "auto":
            self._capabilities = self.capabilities.without_permission_mode("auto")
            await self.set_permission_mode("auto-accept-edits")

        account = init_resp.get("account")
        if isinstance(account, dict):
            org_id = (
                init_resp.get("stored_login_organization_uuid")
                or account.get("organizationUuid")
                or account.get("orgId")
            )
            email = account.get("email")
            ref = _account_ref_from_auth(
                org_id=str(org_id) if org_id else None,
                email=str(email) if email else None,
                auth_method="claude.ai" if account.get("subscriptionType") else None,
            )
            if ref is not None:
                self._account_ref = ref

    async def _send_control_request(
        self,
        request: dict[str, Any],
        *,
        deadline_seconds: float = _CONTROL_REQUEST_TIMEOUT_S,
    ) -> dict[str, Any]:
        self._req_counter += 1
        req_id = f"req_{self._req_counter}_{uuid.uuid4().hex[:8]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_controls[req_id] = fut
        try:
            await self._write_json_line(
                {
                    "type": "control_request",
                    "request_id": req_id,
                    "request": request,
                }
            )
            async with asyncio.timeout(deadline_seconds):
                return await fut
        finally:
            self._pending_controls.pop(req_id, None)

    async def _read_stdout(self) -> None:
        proc = self._process
        if proc is None or proc.stdout is None:
            self._event_queue.put_nowait(None)
            return
        try:
            async for frame in iter_json_object_lines(proc.stdout, logger=logger, label="Claude CLI"):
                sid = frame.get("session_id")
                if isinstance(sid, str) and sid.strip() and not self._engine_thread_id:
                    self._engine_thread_id = sid.strip()

                frame_type = frame.get("type")
                if frame_type == "system" and frame.get("subtype") == "init":
                    record_commands(
                        self._spec, frame.get("slash_commands") or frame.get("commands", []), engine="claude_code"
                    )
                if frame_type == "control_response":
                    self._handle_control_response(frame)
                    continue
                if frame_type == "control_request":
                    request_id = frame.get("request_id")
                    if not self._closed and isinstance(request_id, str) and request_id not in self._control_tasks:
                        task = asyncio.create_task(self._handle_incoming_control(frame))
                        self._control_tasks[request_id] = task
                        task.add_done_callback(partial(self._forget_control, request_id))
                    continue
                if frame_type == "control_cancel_request":
                    request_id = frame.get("request_id")
                    if isinstance(request_id, str) and (task := self._control_tasks.get(request_id)) is not None:
                        task.cancel()
                    continue
                if frame_type == "rate_limit_event":
                    windows = _parse_rate_limit_windows(frame)
                    account_ref = self._account_ref or self._spec.verified_account_ref
                    if account_ref and windows:
                        self._limits_cache[account_ref] = windows
                    continue

                self._event_queue.put_nowait(_normalize_cli_message(frame))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail_pending_controls(exc)
            self._event_queue.put_nowait(exc)
        finally:
            rc = await proc.wait()
            if rc not in (0, None) and not self._closed:
                err = EngineProcessError(f"Claude Code CLI exited with code {rc}", exit_code=rc)
                self._fail_pending_controls(err)
                self._event_queue.put_nowait(err)
            self._event_queue.put_nowait(None)

    def _forget_control(self, request_id: str, _task: asyncio.Task[None]) -> None:
        self._control_tasks.pop(request_id, None)

    def _fail_pending_controls(self, exc: BaseException) -> None:
        for fut in list(self._pending_controls.values()):
            if not fut.done():
                fut.set_exception(exc)

    def _handle_control_response(self, frame: dict[str, Any]) -> None:
        response = frame.get("response")
        if not isinstance(response, dict):
            return
        req_id = response.get("request_id")
        if not isinstance(req_id, str):
            return
        fut = self._pending_controls.get(req_id)
        if fut is None or fut.done():
            return
        if response.get("subtype") == "error":
            fut.set_exception(EngineConnectionError(str(response.get("error") or "control request failed")))
        else:
            payload = response.get("response")
            fut.set_result(payload if isinstance(payload, dict) else {})

    async def _handle_incoming_control(self, frame: dict[str, Any]) -> None:
        req_id = str(frame.get("request_id") or "")
        req_data = frame.get("request")
        if not isinstance(req_data, dict):
            return
        subtype = req_data.get("subtype")
        try:
            if subtype == "can_use_tool":
                response_data = await self._handle_can_use_tool(req_data)
            else:
                response_data = {"behavior": "allow"}
            await self._write_json_line(
                {
                    "type": "control_response",
                    "response": {
                        "subtype": "success",
                        "request_id": req_id,
                        "response": response_data,
                    },
                }
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            with contextlib.suppress(EngineError, OSError, RuntimeError):
                await self._write_json_line(
                    {
                        "type": "control_response",
                        "response": {
                            "subtype": "error",
                            "request_id": req_id,
                            "error": str(exc),
                        },
                    }
                )

    async def _handle_can_use_tool(self, req_data: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(req_data.get("tool_name") or "")
        raw_tool_input = req_data.get("input")
        tool_input: dict[str, Any] = raw_tool_input if isinstance(raw_tool_input, dict) else {}

        if self._spec.role == "probe":
            return {"behavior": "deny", "message": "Connection probes cannot use tools"}
        if tool_name == "AskUserQuestion":
            if self._spec.on_question is None:
                return {"behavior": "deny", "message": "Interactive user questions are unavailable in this session"}
            answers = await self._spec.on_question(tool_input)
            return {
                "behavior": "allow",
                "updatedInput": {**tool_input, "answers": answers},
            }

        if self._effective_permission_mode == "full-access":
            return {"behavior": "allow", "updatedInput": tool_input}

        if self._spec.on_approval is None:
            return {"behavior": "deny", "message": "Approval handler unavailable"}

        approval = ApprovalRequest(
            approval_id=f"apr-{uuid.uuid4().hex[:12]}",
            session_id=self._spec.session_id,
            category=classify_tool_approval_category(tool_name),
            tool_name=tool_name,
            title=str(req_data.get("title") or req_data.get("display_name") or tool_name),
            description=str(req_data.get("description") or ""),
            tool_input=tool_input,
            blocked_path=str(req_data["blocked_path"]) if req_data.get("blocked_path") else None,
            decision_reason=str(req_data["decision_reason"]) if req_data.get("decision_reason") else None,
            tool_use_id=str(req_data["tool_use_id"]) if req_data.get("tool_use_id") else None,
            created_at=utc_now_iso(),
        )
        resolution: ApprovalResolution = await self._spec.on_approval(approval)
        if resolution.decision in ("allow_once", "allow_session"):
            return {"behavior": "allow", "updatedInput": tool_input}
        msg = (resolution.feedback or "").strip() or "User denied the requested action."
        return {"behavior": "deny", "message": msg}

    async def send_message(
        self,
        content: str | list[dict[str, Any]],
        *,
        message_uuid: str,
        priority: Literal["now"] | None = None,
    ) -> InputReceipt:
        if priority == "now" and is_non_steerable_command(content):
            raise EngineInputNotSentError("Claude Code /compact cannot steer into an active turn")
        frame: dict[str, Any] = {
            "type": "user",
            "message": {
                "role": "user",
                "content": translate_skill_command(content, engine_kind="claude_code"),
            },
            "parent_tool_use_id": None,
            "uuid": message_uuid,
            "session_id": self._engine_thread_id or "default",
        }
        if priority is not None:
            frame["priority"] = priority
        await self._write_json_line(frame)
        return InputReceipt(message_uuid=message_uuid, accepted_by_engine=False, queued=True)

    async def interrupt(self) -> None:
        await self._send_control_request({"subtype": "interrupt"})

    async def set_model(self, model: str | None) -> None:
        await self._send_control_request({"subtype": "set_model", "model": model})

    async def set_reasoning_effort(self, effort: ReasoningEffort | None) -> None:
        del effort
        raise EngineConnectionError("Claude Code requires reconnecting to change reasoning effort")

    async def set_permission_mode(self, mode: PermissionMode) -> None:
        effective = self.capabilities.resolve_permission_mode(
            "approval-required" if self._spec.role == "probe" else mode
        )
        cli_mode = _CLAUDE_PERMISSION_MODE_MAP[effective]
        try:
            reply = await self._send_control_request({"subtype": "set_permission_mode", "mode": cli_mode})
        except EngineConnectionError:
            if effective != "auto":
                raise
            reply = {"mode": "unavailable"}
        if effective == "auto" and reply.get("mode", cli_mode) != cli_mode:
            await self.set_permission_mode("auto-accept-edits")
            self._capabilities = self.capabilities.without_permission_mode("auto")
            return
        self._effective_permission_mode = effective

    async def get_context_usage(self) -> dict[str, Any] | None:
        resp = await self._send_control_request(
            {"subtype": "get_context_usage"},
            deadline_seconds=5.0,
        )
        return resp or None

    async def close(self, *, interrupt_first: bool = False) -> None:
        async def _do_close() -> None:
            try:
                try:
                    if interrupt_first and self._process is not None and self._process.returncode is None:
                        await self._interrupt_best_effort(timeout_seconds=3.0)
                finally:
                    await cancel_and_drain_tasks(list(self._control_tasks.values()))
                    self._control_tasks.clear()

                    await shutdown_subprocess(self._process, close_stdin_wait=3.0, terminate_grace=2.0)
                    await cancel_and_drain_tasks((self._stdout_task, self._stderr_task))
            finally:
                fail_pending_futures(self._pending_controls, EngineConnectionError("Claude Code session closed"))
                self._event_queue.put_nowait(None)
                await run_sync_transaction(self._cleanup_temp_dir)

        await self._run_close_once(_do_close)


_terminate_process = terminate_subprocess


async def _probe_output(*cmd: str, env: dict[str, str], deadline_seconds: float) -> bytes:
    proc = await spawn_cli(
        *cmd, engine="claude_code", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env
    )
    try:
        async with asyncio.timeout(deadline_seconds):
            stdout, _ = await proc.communicate()
        return stdout
    finally:
        await _terminate_process(proc)


class ClaudeCodeDriver:
    """``AgentEngineDriver`` implementation backed directly by the local ``claude`` CLI."""

    def __init__(
        self,
        *,
        default_cli_path: str | None = None,
        oauth_timeout: float = 600,
        oauth_retention: float = 300,
        cli_manager: CliLifecycleManager | None = None,
    ) -> None:
        self._oauth_timeout = oauth_timeout
        self._oauth_retention = oauth_retention
        self._default_cli_path = default_cli_path
        self._cli_manager = cli_manager
        self._limits_cache: dict[str, list[AccountLimitWindow]] = {}
        self._oauth_logins: dict[str, _OAuthLoginProcess] = {}

    def _active_cli_manager(self) -> CliLifecycleManager:
        return self._cli_manager if self._cli_manager is not None else get_cli_lifecycle_manager()

    @property
    def engine_kind(self) -> str:
        return "claude_code"

    @property
    def capabilities(self) -> EngineCapabilities:
        return _claude_code_capabilities()

    def _find_cli_or_raise(self, explicit_path: str | None = None, *, data_root: Path | None = None) -> str:
        return _require_claude_cli_path(explicit_path or self._default_cli_path, data_root=data_root)

    async def open_session(self, spec: EngineSessionSpec) -> ClaudeCodeSessionHandle:
        explicit = (
            spec.connection.cli_path
            if spec.connection is not None and spec.connection.cli_path
            else spec.explicit_cli_path
        )
        return ClaudeCodeSessionHandle(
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
        resolved = await asyncio.to_thread(resolve_claude_cli_path, cli_path or self._default_cli_path)
        if not resolved:
            return EngineAuthProbe(engine_kind="claude_code", cli_installed=False)

        env = await asyncio.to_thread(_oauth_env, state_dir)

        cli_version: str | None = None
        try:
            ver_out = await _probe_output(resolved, "--version", env=env, deadline_seconds=5)
            cli_version = ver_out.decode("utf-8", errors="replace").strip() or None
        except (OSError, TimeoutError, EngineError, ValueError) as exc:
            logger.debug("Claude CLI --version probe failed for %s: %s", resolved, exc)
            cli_version = None

        try:
            stdout = await _probe_output(resolved, "auth", "status", "--json", env=env, deadline_seconds=10)
        except (OSError, TimeoutError, EngineError, ValueError) as exc:
            logger.debug("Claude CLI auth status probe failed for %s: %s", resolved, exc)
            return EngineAuthProbe(
                engine_kind="claude_code",
                cli_installed=True,
                cli_path=resolved,
                cli_version=cli_version,
                logged_in=False,
                state_dir=state_dir,
            )

        raw_text = stdout.decode("utf-8", errors="replace").strip()
        start_idx = raw_text.find("{")
        end_idx = raw_text.rfind("}")
        parsed: dict[str, Any] = {}
        if start_idx >= 0 and end_idx > start_idx:
            with contextlib.suppress(json.JSONDecodeError):
                candidate = json.loads(raw_text[start_idx : end_idx + 1])
                if isinstance(candidate, dict):
                    parsed = candidate

        logged_in = bool(parsed.get("loggedIn"))
        org_id = parsed.get("storedLoginOrganizationUuid") or parsed.get("orgId")
        email = parsed.get("email")
        auth_method = parsed.get("authMethod")
        plan_tier = parsed.get("planTier") or parsed.get("subscriptionType")
        account_ref = (
            _account_ref_from_auth(
                org_id=str(org_id) if org_id else None,
                email=str(email) if email else None,
                auth_method=str(auth_method) if auth_method else None,
            )
            if logged_in
            else None
        )
        account_label: str | None = None
        if logged_in:
            if email:
                account_label = str(email)
            elif parsed.get("orgName"):
                account_label = str(parsed["orgName"])
            else:
                account_label = "Claude Subscription"

        limits = list(self._limits_cache.get(account_ref, [])) if account_ref else []
        return EngineAuthProbe(
            engine_kind="claude_code",
            cli_installed=True,
            cli_path=resolved,
            cli_version=cli_version,
            logged_in=logged_in,
            auth_method=str(auth_method) if auth_method else None,
            account_ref=account_ref,
            account_label=account_label,
            plan_tier=str(plan_tier) if plan_tier else None,
            state_dir=str(parsed.get("configDirectory") or state_dir or "") or None,
            limits=limits,
        )

    async def start_oauth_login(
        self,
        *,
        mode: Literal["browser", "remote_callback"] = "browser",
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> OAuthLoginStart:
        resolved = await asyncio.to_thread(self._find_cli_or_raise, cli_path)
        env = await asyncio.to_thread(_oauth_env, state_dir)
        if mode == "remote_callback":
            env["BROWSER"] = "echo"
            env["NO_BROWSER"] = "1"

        proc = await spawn_cli(
            resolved,
            "auth",
            "login",
            "--claudeai",
            stdin=asyncio.subprocess.PIPE,
            engine="claude_code",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        login_id = f"oauth-{uuid.uuid4().hex[:12]}"
        state = _OAuthLoginProcess(
            login_id=login_id,
            mode=mode,
            cli_path=resolved,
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
                    probe = await self.probe_auth(cli_path=resolved, state_dir=state_dir)
                    if rc == 0 and probe.logged_in:
                        state.status = "completed"
                        state.account_ref = probe.account_ref
                        state.account_label = probe.account_label
                        state.plan_tier = probe.plan_tier
                    else:
                        state.status = "failed"
                        state.error = f"claude auth login exited with code {rc}"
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

        state.reader_task = asyncio.create_task(_monitor(), name=f"claude-oauth-{login_id}")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(url_ready.wait(), timeout=3.0)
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
        """Complete a remote/headless OAuth flow by forwarding a loopback callback URL or pasting code."""
        state = self._oauth_logins.get(login_id)
        if state is None:
            raise KeyError(f"oauth login session not found: {login_id}")

        if state.status not in ("pending", "verifying"):
            return self._to_oauth_response(state)

        if callback_url and callback_url.strip():
            await forward_callback(state.authorize_url, callback_url)
        elif code and code.strip():
            proc = state.process
            if proc is None or proc.stdin is None or proc.stdin.is_closing():
                raise EngineConnectionError("Claude login process is no longer accepting input")
            proc.stdin.write((code.strip() + "\n").encode("utf-8"))
            await proc.stdin.drain()
        else:
            raise ValueError("either callback_url or code is required")

        if state.status == "pending":
            state.status = "verifying"
            state.status_message = "Verification submitted; waiting for Claude confirmation."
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
        if account_ref is None:
            probe = await self.probe_auth(cli_path=cli_path, state_dir=state_dir)
            account_ref = probe.account_ref
        if not account_ref:
            return []
        return [
            window.model_copy(update={"account_ref": account_ref}) for window in self._limits_cache.get(account_ref, [])
        ]

    @staticmethod
    def _to_oauth_response(state: _OAuthLoginProcess) -> OAuthLoginStart:
        return OAuthLoginStart(
            login_id=state.login_id,
            engine_kind="claude_code",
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


__all__ = ["CLAUDE_CODE_CAPABILITIES", "ClaudeCodeDriver", "ClaudeCodeSessionHandle", "resolve_claude_cli_path"]
