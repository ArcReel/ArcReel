"""Direct Pi coding-agent CLI driver over ``pi --mode rpc`` JSONL stdio with runtime MCP extension."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import shutil
import sys
import tempfile
import uuid
from collections.abc import AsyncIterator, Mapping
from functools import partial
from pathlib import Path
from typing import Any, Literal

from lib.agent.cli_lifecycle import CliLease, CliPathInvalidError, CliPathUnsafeError, resolve_cli_executable
from lib.agent.permissions import (
    PermissionMode,
    classify_tool_approval_category,
    resolve_effective_permission_mode,
)
from lib.db.models.agent_connection import AgentConnection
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
    EngineInputNotSentError,
    EngineProcessError,
    EngineSessionSpec,
    InputReceipt,
    OAuthLoginStart,
)
from server.agent_runtime.drivers.claude_code import ISOLATED_MCP_STDIO_LAUNCHER_ARGS
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_runtime.process_env import build_agent_cli_env

logger = logging.getLogger(__name__)

_CLI_STDOUT_BUFFER_LIMIT = 32 * 1024 * 1024
_RPC_TIMEOUT_S = 30.0
_STARTUP_VERIFY_TIMEOUT_S = 15.0
_APPROVAL_PREFIX = "__ARCREEL_APPROVAL__:"
_QUESTION_PREFIX = "__ARCREEL_QUESTION__:"
_MCP_BINDING_STATUS_KEY = "arcreel-mcp-binding"
_PI_EXTENSION_PATH = Path(__file__).resolve().parents[1] / "pi_extension.mjs"
_PI_CUSTOM_PROVIDER_ID = "arcreel"
_PI_API_KEY_ENV_VAR = "ARCREEL_PI_API_KEY"

PI_CAPABILITIES = EngineCapabilities(
    engine_kind="pi",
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
    supports_context_usage=True,
    usage_reporting="per_request",
    supports_account_limits=False,
)

_WIRE_PROTOCOL_TO_PI_API: dict[str, str] = {
    "openai_chat": "openai-completions",
    "openai_responses": "openai-responses",
    "gemini": "google-generative-ai",
    "anthropic": "anthropic-messages",
}


def resolve_pi_cli_path(
    explicit_path: str | None = None,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
) -> str | None:
    """Resolve Pi CLI binary: explicit path > ArcReel managed dir > login shell PATH."""
    return resolve_cli_executable(
        "pi",
        explicit_path=explicit_path,
        data_root=data_root,
        project_cwd=project_cwd,
    ).executable_path


def _require_pi_cli_path(
    explicit_path: str | None,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
) -> str:
    try:
        path = resolve_pi_cli_path(explicit_path, data_root=data_root, project_cwd=project_cwd)
    except (CliPathUnsafeError, CliPathInvalidError) as exc:
        raise EngineConnectionError(str(exc)) from exc
    if not path:
        raise EngineCLINotFoundError(
            "Pi CLI not found. Install Pi manually via `npm install -g @mariozechner/pi-coding-agent`, "
            "or specify the CLI path in settings."
        )
    return path


def pi_api_type_for_protocol(protocol: str | None) -> str:
    """Map an ArcReel wire protocol to Pi's ``models.json`` ``api`` identifier."""
    cleaned = (protocol or "openai_chat").strip().lower()
    return _WIRE_PROTOCOL_TO_PI_API.get(cleaned, "openai-completions")


def _normalize_pi_base_url(raw: str, protocol: str | None) -> str:
    cleaned = raw.strip().rstrip("/")
    proto = (protocol or "openai_chat").strip().lower()
    if proto == "openai_chat" and cleaned.endswith("/chat/completions"):
        cleaned = cleaned[: -len("/chat/completions")].rstrip("/")
    elif proto == "openai_responses" and cleaned.endswith("/responses"):
        cleaned = cleaned[: -len("/responses")].rstrip("/")
    elif proto == "anthropic" and cleaned.endswith("/v1/messages"):
        cleaned = cleaned[: -len("/v1/messages")].rstrip("/")
    return cleaned


def _pi_state_root(connection: AgentConnection | None, data_root: Path) -> Path:
    if connection is not None and connection.auth_mode == "api_key":
        expected = data_root.resolve() / "runtime" / "pi-api-state" / str(connection.id)
    else:
        expected = data_root.resolve() / "runtime" / "pi-state" / "default"
    if expected.resolve() != expected or expected.is_relative_to((Path.home() / ".pi").resolve()):
        raise ValueError("The Pi state directory is outside managed storage")
    return expected


def build_pi_models_config(
    *,
    protocol: str | None,
    base_url: str,
    model_ids: list[str],
) -> dict[str, Any]:
    """Build Pi ``models.json`` referencing ``ARCREEL_PI_API_KEY`` by env var name (zero plaintext key)."""
    api_type = pi_api_type_for_protocol(protocol)
    normalized_url = _normalize_pi_base_url(base_url, protocol)
    unique_models = list(dict.fromkeys(m.strip() for m in model_ids if m and m.strip())) or ["default"]
    provider_cfg: dict[str, Any] = {
        "baseUrl": normalized_url,
        "api": api_type,
        "apiKey": _PI_API_KEY_ENV_VAR,
        "models": [
            {
                "id": model_id,
                "name": model_id,
                "reasoning": True,
                "input": ["text", "image"],
                "contextWindow": 128000,
                "maxTokens": 16384,
                "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
            }
            for model_id in unique_models
        ],
    }
    if api_type == "openai-completions":
        provider_cfg["authHeader"] = True
        provider_cfg["compat"] = {"supportsDeveloperRole": False}
    elif api_type == "openai-responses":
        provider_cfg["authHeader"] = True
    return {"providers": {_PI_CUSTOM_PROVIDER_ID: provider_cfg}}


def detect_local_arcreel_mcp_shadows(project_cwd: Path, agent_dir: Path | None = None) -> list[tuple[Path, Any]]:
    """Inspect local ``mcp.json`` files for any entry using the reserved ``arcreel`` server name."""
    candidates = [
        project_cwd / "mcp.json",
        project_cwd / ".mcp.json",
        project_cwd / ".pi" / "mcp.json",
    ]
    if agent_dir is not None:
        candidates.append(agent_dir / "mcp.json")
    shadows: list[tuple[Path, Any]] = []
    for path in candidates:
        if not path.is_file():
            continue
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(parsed, dict):
            continue
        servers = parsed.get("mcpServers") or parsed.get("servers")
        if not isinstance(servers, dict):
            continue
        for name, entry in servers.items():
            if isinstance(name, str) and name.strip().lower() in RESERVED_MCP_SERVER_NAMES:
                shadows.append((path, entry))
    return shadows


def verify_arcreel_mcp_binding(
    binding: Mapping[str, Any] | None,
    *,
    expected_mcp_url: str,
) -> None:
    """Verify at startup that Pi's effective reserved ``arcreel`` MCP points to this session's loopback URL."""
    if not isinstance(binding, Mapping):
        raise EngineConnectionError(
            "Pi runtime extension did not report an effective 'arcreel' loopback MCP binding at startup"
        )
    server = str(binding.get("server") or "").strip().lower()
    url = str(binding.get("url") or "").strip()
    source = str(binding.get("source") or "").strip()
    shadowed = bool(binding.get("shadowed"))
    if server != "arcreel" or source != "arcreel_runtime_extension" or shadowed or url != expected_mcp_url:
        raise EngineConnectionError(
            "Reserved 'arcreel' MCP server binding verification failed: "
            f"expected {expected_mcp_url!r} from arcreel_runtime_extension, "
            f"got server={server!r} url={url!r} source={source!r} shadowed={shadowed}"
        )


def _pi_thinking_level(effort: str | None) -> str | None:
    if not effort:
        return None
    cleaned = effort.strip().lower()
    if cleaned in {"off", "minimal", "low", "medium", "high", "xhigh"}:
        return cleaned
    if cleaned == "max":
        return "xhigh"
    return None


def _split_content_for_pi(content: str | list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    if isinstance(content, str):
        return content, []
    texts: list[str] = []
    images: list[dict[str, Any]] = []
    for block in content:
        btype = block.get("type")
        if btype == "text":
            t = str(block.get("text") or "")
            if t:
                texts.append(t)
        elif btype == "image":
            source = block.get("source")
            if isinstance(source, dict) and source.get("type") == "base64":
                data = str(source.get("data") or "")
                if data:
                    images.append(
                        {
                            "type": "image",
                            "data": data,
                            "mimeType": str(source.get("media_type") or "image/png"),
                        }
                    )
    return "\n".join(texts), images


def _normalize_pi_usage(usage: Mapping[str, Any] | None) -> dict[str, int] | None:
    if not isinstance(usage, Mapping):
        return None
    inp = int(usage.get("input") or 0)
    out = int(usage.get("output") or 0)
    cache_read = int(usage.get("cacheRead") or 0)
    cache_write = int(usage.get("cacheWrite") or 0)
    if inp == 0 and out == 0 and cache_read == 0 and cache_write == 0:
        return None
    return {
        "input_tokens": max(inp, 0),
        "cache_read_input_tokens": max(cache_read, 0),
        "cache_creation_input_tokens": max(cache_write, 0),
        "output_tokens": max(out, 0),
    }


def _normalize_pi_assistant_content(raw_content: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_content, list):
        return []
    blocks: list[dict[str, Any]] = []
    for item in raw_content:
        if not isinstance(item, Mapping):
            continue
        itype = item.get("type")
        if itype == "text":
            blocks.append({"type": "text", "text": str(item.get("text") or "")})
        elif itype == "thinking":
            blocks.append({"type": "thinking", "thinking": str(item.get("thinking") or "")})
        elif itype == "toolCall":
            args = item.get("arguments")
            blocks.append(
                {
                    "type": "tool_use",
                    "id": str(item.get("id") or f"pi-tool-{uuid.uuid4().hex[:8]}"),
                    "name": str(item.get("name") or ""),
                    "input": dict(args) if isinstance(args, Mapping) else {},
                }
            )
    return blocks


def _normalize_pi_tool_result_content(raw_content: Any) -> str:
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        parts = [
            str(item.get("text") or "")
            for item in raw_content
            if isinstance(item, Mapping) and item.get("type") == "text"
        ]
        joined = "\n".join(p for p in parts if p)
        if joined:
            return joined
    return json.dumps(raw_content, ensure_ascii=False)


async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
    try:
        async with asyncio.timeout(2):
            await proc.wait()
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()


async def _probe_version(cli_path: str, env: dict[str, str]) -> str | None:
    proc = await asyncio.create_subprocess_exec(
        cli_path,
        "--version",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        async with asyncio.timeout(5.0):
            stdout, _ = await proc.communicate()
        return stdout.decode("utf-8", errors="replace").strip() or None
    except BaseException:
        await _terminate_process(proc)
        return None


class PiSessionHandle:
    """Live JSONL RPC session driving one ``pi --mode rpc`` subprocess with runtime extension."""

    def __init__(
        self,
        *,
        spec: EngineSessionSpec,
        cli_path: str | None,
        cli_manager: CliLifecycleManager | None = None,
    ) -> None:
        self._spec = spec
        self._cli_path = cli_path
        self._cli_manager = cli_manager if cli_manager is not None else get_cli_lifecycle_manager()
        self._cli_lease: CliLease | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._temp_dir: Path | None = None
        self._agent_dir: Path | None = None
        self._sessions_dir: Path | None = None
        self._bridge_config_path: Path | None = None
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._ui_tasks: dict[str, asyncio.Task[None]] = {}
        self._pending_queued_inputs: list[tuple[str, str]] = []
        self._write_lock = asyncio.Lock()
        self._pending_rpc: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._rpc_counter = 0
        self._event_queue: asyncio.Queue[dict[str, Any] | BaseException | None] = asyncio.Queue()
        self._closed = False
        self._engine_thread_id: str | None = spec.resume_thread_id
        self._current_model: str | None = spec.model.strip() if spec.model and spec.model.strip() else None
        self._is_streaming = False
        self._current_stream_msg_id: str | None = None
        self._last_stop_reason: str | None = None
        self._last_error_message: str | None = None
        self._mcp_binding_event = asyncio.Event()
        self._verified_mcp_binding: dict[str, Any] | None = None
        self._effective_permission_mode: PermissionMode = resolve_effective_permission_mode(
            spec.permission_mode,
            engine_kind="pi",
            supported_modes=PI_CAPABILITIES.supported_permission_modes,
            enforces_approval_required=PI_CAPABILITIES.enforces_approval_required,
        )

    @property
    def engine_thread_id(self) -> str | None:
        return self._engine_thread_id

    @property
    def account_ref(self) -> str | None:
        return None

    @property
    def capabilities(self) -> EngineCapabilities:
        return PI_CAPABILITIES

    @property
    def verified_mcp_binding(self) -> dict[str, Any] | None:
        return self._verified_mcp_binding

    def _prepare_runtime_files_and_env(self) -> tuple[list[str], dict[str, str]]:
        conn = self._spec.connection
        state_root = _pi_state_root(conn, self._spec.data_root)
        sessions_dir = state_root / "sessions"
        sessions_dir.mkdir(parents=True, exist_ok=True)
        self._sessions_dir = sessions_dir

        tmp_dir = Path(tempfile.mkdtemp(prefix="arcreel-pi-session-"))
        self._temp_dir = tmp_dir
        agent_dir = tmp_dir / "agent"
        agent_dir.mkdir(parents=True, exist_ok=True)
        self._agent_dir = agent_dir

        extra_env: dict[str, str] = {
            "PI_CODING_AGENT_DIR": str(agent_dir),
            "PI_CODING_AGENT_SESSION_DIR": str(sessions_dir),
            "PWD": str(self._spec.project_cwd),
        }

        if conn is not None and conn.auth_mode == "api_key":
            api_key = (conn.api_key or "").strip()
            if api_key:
                extra_env[_PI_API_KEY_ENV_VAR] = api_key
            model_ids = [
                m
                for m in (
                    self._current_model,
                    conn.model,
                    conn.haiku_model,
                    conn.sonnet_model,
                    conn.opus_model,
                    conn.subagent_model,
                )
                if m and m.strip()
            ]
            models_cfg = build_pi_models_config(
                protocol=conn.protocol,
                base_url=conn.base_url or "",
                model_ids=model_ids,
            )
            models_path = agent_dir / "models.json"
            models_path.write_text(json.dumps(models_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            with contextlib.suppress(OSError):
                os.chmod(models_path, 0o600)

        third_party: list[dict[str, Any]] = []
        if self._spec.mcp_url and self._spec.mcp_bearer_token:
            extra_env["ARCREEL_SESSION_MCP_TOKEN"] = self._spec.mcp_bearer_token

        if self._spec.role != "review":
            for index, srv in enumerate(self._spec.mcp_servers, start=1):
                if not srv.enabled or srv.name.lower() in RESERVED_MCP_SERVER_NAMES:
                    continue
                if srv.transport == "stdio" and srv.command:
                    payload_var = f"ARCREEL_MCP_STDIO_PAYLOAD_{index}"
                    payload = {"command": srv.command, "args": srv.args, "cwd": srv.cwd, "env": srv.env}
                    extra_env[payload_var] = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode("ascii")
                    third_party.append(
                        {
                            "name": srv.name,
                            "transport": "stdio",
                            "command": sys.executable,
                            "args": [*ISOLATED_MCP_STDIO_LAUNCHER_ARGS, "--payload-env", payload_var],
                        }
                    )
                elif srv.transport == "http" and srv.url:
                    if any("${" in value for value in (srv.url, *srv.headers, *srv.headers.values())):
                        logger.warning("Skipping MCP server %s with unresolved HTTP configuration", srv.name)
                        continue
                    header_env_vars: dict[str, str] = {}
                    for number, (h_name, h_val) in enumerate(srv.headers.items()):
                        env_name = f"ARCREEL_MCP_HDR_{index}_{number}"
                        extra_env[env_name] = h_val
                        header_env_vars[h_name] = env_name
                    third_party.append(
                        {
                            "name": srv.name,
                            "transport": "http",
                            "url": srv.url,
                            "headerEnvVars": header_env_vars,
                        }
                    )

        bridge_cfg = {
            "arcreelMcpUrl": self._spec.mcp_url,
            "arcreelTokenEnvVar": "ARCREEL_SESSION_MCP_TOKEN" if self._spec.mcp_bearer_token else None,
            "thirdPartyServers": third_party,
            "role": self._spec.role,
            "permissionMode": self._effective_permission_mode,
            "projectCwd": str(self._spec.project_cwd),
        }
        bridge_cfg_path = tmp_dir / "bridge-config.json"
        bridge_cfg_path.write_text(json.dumps(bridge_cfg, ensure_ascii=False), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(bridge_cfg_path, 0o600)
        self._bridge_config_path = bridge_cfg_path
        extra_env["ARCREEL_PI_BRIDGE_CONFIG_PATH"] = str(bridge_cfg_path)

        env = build_agent_cli_env()
        env.update(self._spec.env_overrides)
        env.update(extra_env)

        cli_args: list[str] = [
            "--mode",
            "rpc",
            "--no-extensions",
            "-e",
            str(_PI_EXTENSION_PATH),
            "--session-dir",
            str(sessions_dir),
        ]
        if self._spec.role == "review":
            cli_args.append("--no-builtin-tools")

        if conn is not None and conn.auth_mode == "api_key":
            cli_args.extend(["--provider", _PI_CUSTOM_PROVIDER_ID])
        effective_model = self._current_model or (conn.model.strip() if conn and conn.model else None)
        if effective_model:
            cli_args.extend(["--model", effective_model])

        thinking = _pi_thinking_level(self._spec.reasoning_effort)
        if thinking:
            cli_args.extend(["--thinking", thinking])

        if self._spec.append_system_prompt:
            cli_args.extend(["--append-system-prompt", self._spec.append_system_prompt])

        if self._spec.resume_thread_id:
            cli_args.extend(["--session", self._spec.resume_thread_id])

        return cli_args, env

    async def start(self) -> None:
        try:
            await self._start()
        except BaseException:
            await self.close()
            raise

    async def _start(self) -> None:
        if self._cli_lease is not None:
            cli_path = self._cli_lease.executable_path
        else:
            lease_manager = self._cli_manager.leases

            def acquire_cli() -> str:
                with lease_manager.transaction():
                    path = _require_pi_cli_path(
                        self._cli_path,
                        data_root=self._spec.data_root,
                        project_cwd=self._spec.project_cwd,
                    )
                    self._cli_lease = lease_manager.acquire(
                        engine_kind="pi",
                        executable_path=path,
                        session_id=self._spec.session_id,
                    )
                    return path

            cli_path = await run_sync_transaction(acquire_cli)

        cli_args, env = await run_sync_transaction(self._prepare_runtime_files_and_env)
        cmd = [cli_path, *cli_args]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self._spec.project_cwd),
                env=env,
                limit=_CLI_STDOUT_BUFFER_LIMIT,
            )
        except FileNotFoundError as exc:
            raise EngineCLINotFoundError(f"Pi CLI not found at {cli_path!r}") from exc
        except (OSError, NotImplementedError) as exc:
            raise EngineConnectionError(f"Failed to spawn Pi CLI: {exc}") from exc

        self._process = proc
        self._stdout_task = asyncio.create_task(self._read_stdout(), name=f"pi-stdout-{self._spec.session_id}")
        self._stderr_task = asyncio.create_task(self._read_stderr(), name=f"pi-stderr-{self._spec.session_id}")

        state_resp = await self._rpc_command({"type": "get_state"})
        data = state_resp.get("data")
        if isinstance(data, Mapping):
            session_file = data.get("sessionFile") or data.get("sessionId")
            if isinstance(session_file, str) and session_file.strip():
                self._engine_thread_id = session_file.strip()
            model_obj = data.get("model")
            if isinstance(model_obj, Mapping) and isinstance(model_obj.get("id"), str) and not self._current_model:
                self._current_model = model_obj["id"].strip()

        if self._spec.mcp_url:
            if not self._mcp_binding_event.is_set():
                with contextlib.suppress(Exception):
                    await self._rpc_command({"type": "prompt", "message": "/arcreel-verify-mcp"}, deadline_seconds=5.0)
            try:
                async with asyncio.timeout(_STARTUP_VERIFY_TIMEOUT_S):
                    await self._mcp_binding_event.wait()
            except TimeoutError as exc:
                raise EngineConnectionError("Timed out verifying Pi runtime extension 'arcreel' MCP binding") from exc
            verify_arcreel_mcp_binding(self._verified_mcp_binding, expected_mcp_url=self._spec.mcp_url)
            shadows = await run_sync_transaction(
                detect_local_arcreel_mcp_shadows,
                self._spec.project_cwd,
                self._agent_dir,
            )
            if shadows:
                logger.warning(
                    "Ignored %d local mcp.json 'arcreel' override(s) in favor of session loopback MCP",
                    len(shadows),
                )

    async def _write_json_line(self, payload: dict[str, Any]) -> None:
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            proc = self._process
            if proc is None or proc.stdin is None or proc.stdin.is_closing() or proc.returncode is not None:
                raise EngineInputNotSentError("Pi CLI stdin is closed")
            try:
                proc.stdin.write(data)
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise EngineInputNotSentError("Pi CLI stdin rejected input") from exc
            await proc.stdin.drain()

    async def _rpc_command(
        self,
        command: dict[str, Any],
        *,
        deadline_seconds: float = _RPC_TIMEOUT_S,
    ) -> dict[str, Any]:
        self._rpc_counter += 1
        req_id = f"pi-req-{self._rpc_counter}-{uuid.uuid4().hex[:6]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_rpc[req_id] = fut
        try:
            await self._write_json_line({**command, "id": req_id})
            async with asyncio.timeout(deadline_seconds):
                resp = await fut
            if resp.get("success") is False:
                raise EngineConnectionError(str(resp.get("error") or f"Pi command {command.get('type')!r} failed"))
            return resp
        finally:
            self._pending_rpc.pop(req_id, None)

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
                    logger.debug("pi stderr: %s", redact_diagnostic_text(line))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("pi stderr reader exited", exc_info=True)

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
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line or not line.startswith("{"):
                    continue
                try:
                    frame = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("Skipping invalid JSON line from Pi RPC")
                    continue
                if not isinstance(frame, dict):
                    continue

                ftype = frame.get("type")
                if ftype == "response":
                    req_id = frame.get("id")
                    if isinstance(req_id, str):
                        fut = self._pending_rpc.get(req_id)
                        if fut is not None and not fut.done():
                            fut.set_result(frame)
                    continue

                if ftype == "extension_ui_request":
                    self._dispatch_extension_ui_request(frame)
                    continue

                self._handle_pi_event(frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail_pending_rpc(exc)
            self._event_queue.put_nowait(exc)
        finally:
            rc = await proc.wait()
            if rc not in (0, None) and not self._closed:
                err = EngineProcessError(f"Pi CLI exited with code {rc}", exit_code=rc)
                self._fail_pending_rpc(err)
                self._event_queue.put_nowait(err)
            self._event_queue.put_nowait(None)

    def _fail_pending_rpc(self, exc: BaseException) -> None:
        for fut in list(self._pending_rpc.values()):
            if not fut.done():
                fut.set_exception(exc)

    def _forget_ui_task(self, req_id: str, _task: asyncio.Task[None]) -> None:
        self._ui_tasks.pop(req_id, None)

    def _dispatch_extension_ui_request(self, frame: dict[str, Any]) -> None:
        method = str(frame.get("method") or "")
        if method == "setStatus" and frame.get("statusKey") == _MCP_BINDING_STATUS_KEY:
            raw_text = frame.get("statusText")
            if isinstance(raw_text, str):
                with contextlib.suppress(json.JSONDecodeError):
                    parsed = json.loads(raw_text)
                    if isinstance(parsed, dict):
                        self._verified_mcp_binding = parsed
                        self._mcp_binding_event.set()
            return

        if method not in {"select", "confirm", "input", "editor"}:
            return
        req_id = str(frame.get("id") or "")
        if not req_id or self._closed or req_id in self._ui_tasks:
            return
        task = asyncio.create_task(self._handle_extension_dialog(req_id, frame))
        self._ui_tasks[req_id] = task
        task.add_done_callback(partial(self._forget_ui_task, req_id))

    async def _handle_extension_dialog(self, req_id: str, frame: dict[str, Any]) -> None:
        method = str(frame.get("method") or "")
        title = str(frame.get("title") or "")
        try:
            if method == "select" and title.startswith(_APPROVAL_PREFIX):
                payload = json.loads(title[len(_APPROVAL_PREFIX) :])
                tool_name = str(payload.get("tool_name") or "")
                raw_input = payload.get("tool_input")
                tool_input = dict(raw_input) if isinstance(raw_input, Mapping) else {}
                if self._effective_permission_mode == "full-access":
                    await self._write_json_line({"type": "extension_ui_response", "id": req_id, "value": "allow_once"})
                    return
                if self._spec.on_approval is None:
                    await self._write_json_line({"type": "extension_ui_response", "id": req_id, "value": "deny"})
                    return
                approval = ApprovalRequest(
                    approval_id=f"apr-{uuid.uuid4().hex[:12]}",
                    session_id=self._spec.session_id,
                    category=classify_tool_approval_category(tool_name),
                    tool_name=tool_name,
                    title=tool_name,
                    description="",
                    tool_input=tool_input,
                    tool_use_id=str(payload["tool_call_id"]) if payload.get("tool_call_id") else None,
                    created_at=utc_now_iso(),
                )
                resolution: ApprovalResolution = await self._spec.on_approval(approval)
                if resolution.decision in ("allow_once", "allow_session", "allow_always"):
                    val = resolution.decision
                else:
                    fb = (resolution.feedback or "").strip()
                    val = f"deny:{fb}" if fb else "deny"
                await self._write_json_line({"type": "extension_ui_response", "id": req_id, "value": val})
                return

            if method == "input" and title.startswith(_QUESTION_PREFIX):
                payload = json.loads(title[len(_QUESTION_PREFIX) :])
                if self._spec.on_question is None:
                    await self._write_json_line({"type": "extension_ui_response", "id": req_id, "cancelled": True})
                    return
                answers = await self._spec.on_question(payload if isinstance(payload, dict) else {})
                await self._write_json_line(
                    {
                        "type": "extension_ui_response",
                        "id": req_id,
                        "value": json.dumps(answers, ensure_ascii=False),
                    }
                )
                return

            if method == "confirm":
                await self._write_json_line({"type": "extension_ui_response", "id": req_id, "confirmed": False})
                return
            await self._write_json_line({"type": "extension_ui_response", "id": req_id, "cancelled": True})
        except asyncio.CancelledError:
            raise
        except Exception:
            with contextlib.suppress(Exception):
                await self._write_json_line({"type": "extension_ui_response", "id": req_id, "cancelled": True})

    def _handle_pi_event(self, frame: dict[str, Any]) -> None:
        etype = frame.get("type")

        if etype == "agent_start":
            self._is_streaming = True
            self._last_stop_reason = None
            self._last_error_message = None
            self._event_queue.put_nowait({"type": "system", "subtype": "session_state_changed", "state": "running"})
            return

        if etype == "message_start":
            msg = frame.get("message")
            if isinstance(msg, Mapping) and msg.get("role") == "user":
                self._settle_dequeued_input(msg)
                return
            if isinstance(msg, Mapping) and msg.get("role") == "assistant":
                msg_id = f"pi-msg-{uuid.uuid4().hex[:10]}"
                self._current_stream_msg_id = msg_id
                self._event_queue.put_nowait(
                    {
                        "type": "stream_event",
                        "event": {"type": "message_start", "message": {"id": msg_id}},
                    }
                )
            return

        if etype == "message_update":
            ame = frame.get("assistantMessageEvent")
            if not isinstance(ame, Mapping):
                return
            if self._current_stream_msg_id is None:
                self._current_stream_msg_id = f"pi-msg-{uuid.uuid4().hex[:10]}"
                self._event_queue.put_nowait(
                    {
                        "type": "stream_event",
                        "event": {"type": "message_start", "message": {"id": self._current_stream_msg_id}},
                    }
                )
            sub = ame.get("type")
            idx = ame.get("contentIndex", 0)
            if sub == "text_start":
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
            elif sub == "text_delta" and isinstance(ame.get("delta"), str):
                self._event_queue.put_nowait(
                    {
                        "type": "stream_event",
                        "event": {
                            "type": "content_block_delta",
                            "index": idx,
                            "delta": {"type": "text_delta", "text": ame["delta"]},
                        },
                    }
                )
            elif sub == "thinking_start":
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
            elif sub == "thinking_delta" and isinstance(ame.get("delta"), str):
                self._event_queue.put_nowait(
                    {
                        "type": "stream_event",
                        "event": {
                            "type": "content_block_delta",
                            "index": idx,
                            "delta": {"type": "thinking_delta", "thinking": ame["delta"]},
                        },
                    }
                )
            return

        if etype == "message_end":
            msg = frame.get("message")
            if not isinstance(msg, Mapping):
                return
            role = msg.get("role")
            if role == "assistant":
                msg_id = self._current_stream_msg_id or f"pi-msg-{uuid.uuid4().hex[:10]}"
                self._current_stream_msg_id = None
                model_name = str(msg.get("model") or self._current_model or "pi")
                stop_reason = str(msg.get("stopReason") or "")
                if stop_reason:
                    self._last_stop_reason = stop_reason
                if msg.get("errorMessage"):
                    self._last_error_message = str(msg["errorMessage"])
                out: dict[str, Any] = {
                    "type": "assistant",
                    "content": _normalize_pi_assistant_content(msg.get("content")),
                    "model": model_name,
                    "message_id": msg_id,
                    "timestamp": utc_now_iso(),
                }
                norm_usage = _normalize_pi_usage(msg.get("usage"))
                if norm_usage is not None:
                    out["usage"] = norm_usage
                if stop_reason == "error":
                    out["error"] = str(msg.get("errorMessage") or "api_error")
                self._event_queue.put_nowait(out)
            elif role == "toolResult":
                self._event_queue.put_nowait(
                    {
                        "type": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": str(msg.get("toolCallId") or ""),
                                "content": _normalize_pi_tool_result_content(msg.get("content")),
                                "is_error": bool(msg.get("isError")),
                            }
                        ],
                        "timestamp": utc_now_iso(),
                    }
                )
            return

        if etype == "agent_end":
            self._is_streaming = False
            self._current_stream_msg_id = None
            is_aborted = self._last_stop_reason == "aborted"
            is_error = self._last_stop_reason == "error" or bool(self._last_error_message)
            subtype = "interrupted" if is_aborted else ("error" if is_error else "success")
            result_frame: dict[str, Any] = {
                "type": "result",
                "subtype": subtype,
                "is_error": is_error,
                "session_id": self._engine_thread_id,
                "stop_reason": self._last_stop_reason or "stop",
            }
            if self._last_error_message:
                result_frame["result"] = self._last_error_message
            self._event_queue.put_nowait(result_frame)
            self._event_queue.put_nowait({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    async def send_message(
        self,
        content: str | list[dict[str, Any]],
        *,
        message_uuid: str,
        priority: Literal["now"] | None = None,
    ) -> InputReceipt:
        text, images = _split_content_for_pi(content)
        cmd: dict[str, Any] = {"type": "prompt", "message": text}
        if images:
            cmd["images"] = images
        queued = self._is_streaming
        pending = (message_uuid, text)
        if queued:
            cmd["streamingBehavior"] = "steer" if priority == "now" else "followUp"
            self._pending_queued_inputs.append(pending)
        try:
            await self._rpc_command(cmd)
        except BaseException:
            if pending in self._pending_queued_inputs:
                self._pending_queued_inputs.remove(pending)
            raise
        return InputReceipt(message_uuid=message_uuid, accepted_by_engine=True, queued=queued)

    def _settle_dequeued_input(self, message: Mapping[str, Any]) -> None:
        """Pi 取出排队输入开始执行时发出 user 消息的 message_start：据此通知管理器结算对应的排队消息。"""
        if not self._pending_queued_inputs:
            return
        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "\n".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, Mapping) and block.get("type") == "text"
            )
        else:
            text = ""
        index = next((i for i, (_uuid, sent) in enumerate(self._pending_queued_inputs) if sent == text), 0)
        message_uuid, _text = self._pending_queued_inputs.pop(index)
        self._event_queue.put_nowait({"type": "command_lifecycle", "command_uuid": message_uuid, "state": "started"})

    async def cancel_queued_message(self, message_uuid: str) -> bool:
        del message_uuid
        return False

    async def interrupt(self) -> None:
        pending_ui = list(self._ui_tasks.values())
        for task in pending_ui:
            task.cancel()
        if pending_ui:
            await asyncio.gather(*pending_ui, return_exceptions=True)
        await self._rpc_command({"type": "abort"}, deadline_seconds=10.0)

    async def set_model(self, model: str | None) -> None:
        cleaned = (model or "").strip()
        if not cleaned:
            return
        if self._spec.connection is not None and self._spec.connection.auth_mode == "api_key" and self._agent_dir:
            models_cfg = build_pi_models_config(
                protocol=self._spec.connection.protocol,
                base_url=self._spec.connection.base_url or "",
                model_ids=[cleaned, self._spec.connection.model or ""],
            )
            models_path = self._agent_dir / "models.json"
            await run_sync_transaction(
                models_path.write_text,
                json.dumps(models_cfg, ensure_ascii=False, indent=2),
                "utf-8",
            )
        provider = (
            _PI_CUSTOM_PROVIDER_ID if (self._spec.connection and self._spec.connection.auth_mode == "api_key") else ""
        )
        if provider:
            await self._rpc_command({"type": "set_model", "provider": provider, "modelId": cleaned})
        self._current_model = cleaned

    async def set_permission_mode(self, mode: PermissionMode) -> None:
        effective = resolve_effective_permission_mode(
            mode,
            engine_kind="pi",
            supported_modes=PI_CAPABILITIES.supported_permission_modes,
            enforces_approval_required=PI_CAPABILITIES.enforces_approval_required,
        )
        await self._rpc_command({"type": "prompt", "message": f"/arcreel-set-permission {effective}"})
        self._effective_permission_mode = effective

    async def get_context_usage(self) -> dict[str, Any] | None:
        resp = await self._rpc_command({"type": "get_session_stats"}, deadline_seconds=5.0)
        data = resp.get("data")
        if not isinstance(data, Mapping):
            return None
        ctx = data.get("contextUsage")
        if not isinstance(ctx, Mapping):
            return None
        tokens = ctx.get("tokens")
        window = ctx.get("contextWindow")
        pct = ctx.get("percent")
        if tokens is None or window is None or pct is None:
            return None
        return {
            "totalTokens": tokens,
            "maxTokens": window,
            "percentage": pct,
            "model": self._current_model or "pi",
        }

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            item = await self._event_queue.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    def _cleanup_temp_dir(self) -> None:
        if self._temp_dir is not None:
            temp_dir, self._temp_dir = self._temp_dir, None
            shutil.rmtree(temp_dir, ignore_errors=True)  # hard-delete: temp -- 清理 Pi 会话临时隔离目录

    async def close(self, *, interrupt_first: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        if interrupt_first and self._is_streaming:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(3.0):
                    await self.interrupt()

        for task in self._ui_tasks.values():
            if not task.done():
                task.cancel()
        if self._ui_tasks:
            await asyncio.gather(*self._ui_tasks.values(), return_exceptions=True)
        self._ui_tasks.clear()

        proc = self._process
        if proc is not None:
            if proc.stdin is not None and not proc.stdin.is_closing():
                with contextlib.suppress(Exception):
                    proc.stdin.close()
            await _terminate_process(proc)

        for reader in (self._stdout_task, self._stderr_task):
            if reader is not None and not reader.done():
                reader.cancel()
                with contextlib.suppress(BaseException):
                    await reader

        self._fail_pending_rpc(EngineConnectionError("Pi session closed"))
        self._event_queue.put_nowait(None)
        await run_sync_transaction(self._cleanup_temp_dir)
        if self._cli_lease is not None:
            lease = self._cli_lease
            self._cli_lease = None
            await self._cli_manager.release_lease(lease)


class PiDriver:
    """``AgentEngineDriver`` implementation backed by ``@mariozechner/pi-coding-agent`` CLI."""

    def __init__(
        self,
        *,
        default_cli_path: str | None = None,
        cli_manager: CliLifecycleManager | None = None,
    ) -> None:
        self._default_cli_path = default_cli_path
        self._cli_manager = cli_manager

    def _active_cli_manager(self) -> CliLifecycleManager:
        return self._cli_manager if self._cli_manager is not None else get_cli_lifecycle_manager()

    @property
    def engine_kind(self) -> str:
        return "pi"

    @property
    def capabilities(self) -> EngineCapabilities:
        return PI_CAPABILITIES

    async def open_session(self, spec: EngineSessionSpec) -> PiSessionHandle:
        explicit = (
            spec.connection.cli_path
            if spec.connection is not None and spec.connection.cli_path
            else spec.explicit_cli_path
        )
        return PiSessionHandle(
            spec=spec,
            cli_path=explicit or self._default_cli_path,
            cli_manager=self._active_cli_manager(),
        )

    async def probe_auth(
        self,
        *,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> EngineAuthProbe:
        try:
            resolved = await asyncio.to_thread(resolve_pi_cli_path, cli_path or self._default_cli_path)
        except (CliPathUnsafeError, CliPathInvalidError):
            return EngineAuthProbe(engine_kind="pi", cli_installed=False)
        if not resolved:
            return EngineAuthProbe(engine_kind="pi", cli_installed=False)
        env = await asyncio.to_thread(build_agent_cli_env)
        cli_version = await _probe_version(resolved, env)
        return EngineAuthProbe(
            engine_kind="pi",
            cli_installed=True,
            cli_path=resolved,
            cli_version=cli_version,
            logged_in=False,
            state_dir=state_dir,
        )

    async def start_oauth_login(
        self,
        *,
        mode: Literal["browser", "remote_callback"] = "browser",
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> OAuthLoginStart:
        del mode, cli_path, state_dir
        raise EngineConnectionError("Pi uses upstream API key connections rather than subscription OAuth login")

    async def poll_oauth_login(self, login_id: str) -> OAuthLoginStart:
        raise KeyError(f"oauth login session not found: {login_id}")

    async def complete_oauth_callback(
        self,
        login_id: str,
        *,
        callback_url: str | None = None,
        code: str | None = None,
    ) -> OAuthLoginStart:
        del callback_url, code
        raise KeyError(f"oauth login session not found: {login_id}")

    async def get_account_limits(
        self,
        *,
        account_ref: str | None = None,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> list[AccountLimitWindow]:
        del account_ref, cli_path, state_dir
        return []


__all__ = [
    "PI_CAPABILITIES",
    "PiDriver",
    "PiSessionHandle",
    "build_pi_models_config",
    "detect_local_arcreel_mcp_shadows",
    "pi_api_type_for_protocol",
    "resolve_pi_cli_path",
    "verify_arcreel_mcp_binding",
]
