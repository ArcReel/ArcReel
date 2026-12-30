"""Workspace and terminal requests owned by one ACP session."""

import asyncio
import os
import shlex
import shutil
import signal
from itertools import islice
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from lib.agent.permissions import PermissionMode
from lib.infra.async_thread import run_sync_transaction
from lib.infra.json_io import atomic_write_bytes
from lib.project.reference_index import FileRole, ReferenceIndex
from server.agent_runtime.driver import ApprovalRequest, EngineSessionSpec
from server.agent_runtime.drivers.base import spawn_cli, terminate_subprocess
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_runtime.process_env import build_agent_cli_env, build_sanitized_host_env

_MAX_OUTPUT_BYTES = 1024 * 1024


def _workspace_path(root: Path, raw: object) -> Path:
    if not isinstance(raw, str) or not raw or ".." in Path(raw).parts:
        raise ValueError("Invalid workspace path")
    path = (root / raw).resolve()
    if not path.is_relative_to(root):
        raise PermissionError("Path outside project workspace")
    return path


def _read_text(root: Path, params: dict[str, Any]) -> str:
    path = _workspace_path(root, params.get("path"))
    line, limit = params.get("line", 1), params.get("limit")
    if not isinstance(line, int) or line < 1 or (limit is not None and (not isinstance(limit, int) or limit < 0)):
        raise ValueError("Invalid line range")
    if not path.is_file():
        raise FileNotFoundError("Expected a regular file")
    with path.open(encoding="utf-8") as stream:
        return "".join(islice(stream, line - 1, None if limit is None else line - 1 + limit))


def _write_text(root: Path, path: Path, content: str) -> None:
    if _workspace_path(root, str(path)) != path:
        raise PermissionError("Workspace path changed during approval")
    relative = path.relative_to(root)
    if relative.parts[0].casefold() in {"source", "scripts", "versions", "edit_timelines", "project.json"} or (
        ReferenceIndex.build(root).role_of(relative.as_posix()) != FileRole.UNREFERENCED
    ):
        raise PermissionError("Use ArcReel tools to update managed project data")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(path, content.encode(), journal=False)


class _Terminal:
    def __init__(self, process: asyncio.subprocess.Process, limit: int):
        self.process = process
        self.limit = limit
        self.output = bytearray()
        self.truncated = False
        self.finished = asyncio.create_task(self._drain())
        self._stop_lock = asyncio.Lock()

    async def _drain(self) -> dict[str, Any]:
        stream = self.process.stdout
        assert stream is not None
        while chunk := await stream.read(65536):
            self.output.extend(chunk)
            if len(self.output) > self.limit:
                del self.output[: len(self.output) - self.limit]
                while self.output and self.output[0] & 0xC0 == 0x80:
                    del self.output[0]
                self.truncated = True
        code = await self.process.wait()
        if code < 0:
            return {"signal": signal.Signals(-code).name}
        return {"exitCode": code}

    async def stop(self) -> None:
        async with self._stop_lock:
            await terminate_subprocess(self.process)
            await asyncio.shield(self.finished)


class AcpHost:
    def __init__(self, spec: EngineSessionSpec):
        self.spec = spec
        self.root = spec.project_cwd.resolve()
        self.terminals: dict[str, _Terminal] = {}

    async def _approve(
        self, mode: PermissionMode, category: Literal["command", "file_write"], params: dict[str, Any]
    ) -> None:
        if mode == "full-access" or (category == "file_write" and mode == "auto-accept-edits"):
            return
        if self.spec.on_approval:
            request = ApprovalRequest(
                session_id=self.spec.session_id,
                approval_id=f"apr-{uuid4().hex[:12]}",
                tool_name="terminal" if category == "command" else "write_file",
                category=category,
                tool_input=params,
                created_at=utc_now_iso(),
            )
            resolution = await self.spec.on_approval(request)
            if resolution.decision in {"allow_once", "allow_session"}:
                return
        raise PermissionError("User denied the requested action")

    async def request(self, method: str, params: dict[str, Any], mode: PermissionMode) -> dict[str, Any]:
        if method == "fs/read_text_file":
            return {"content": await asyncio.to_thread(_read_text, self.root, params)}
        if method == "fs/write_text_file":
            path = await asyncio.to_thread(_workspace_path, self.root, params.get("path"))
            content = params.get("content")
            if path == self.root or not isinstance(content, str):
                raise ValueError("Expected a file and text content")
            await self._approve(mode, "file_write", {"path": str(path), "content": content})
            await run_sync_transaction(_write_text, self.root, path, content)
            return {}
        if method == "terminal/create":
            return await self._create_terminal(params, mode)
        tid = params.get("terminalId")
        if not isinstance(tid, str) or tid not in self.terminals:
            raise ValueError("Unknown terminal")
        terminal = self.terminals[tid]
        if method == "terminal/output":
            result: dict[str, Any] = {
                "output": terminal.output.decode(errors="replace"),
                "truncated": terminal.truncated,
            }
            if terminal.finished.done():
                result["exitStatus"] = terminal.finished.result()
            return result
        if method == "terminal/wait_for_exit":
            return await asyncio.shield(terminal.finished)
        if method in {"terminal/kill", "terminal/release"}:
            await terminal.stop()
            if method == "terminal/release":
                self.terminals.pop(tid, None)
            return {}
        raise ValueError("Unknown terminal operation")

    async def _create_terminal(self, params: dict[str, Any], mode: PermissionMode) -> dict[str, str]:
        command, args = params.get("command"), params.get("args", [])
        if (
            not isinstance(command, str)
            or not command
            or not isinstance(args, list)
            or not all(isinstance(a, str) for a in args)
        ):
            raise ValueError("Expected a command and string arguments")
        if params.get("cwd") is not None and _workspace_path(self.root, params["cwd"]) != self.root:
            raise PermissionError("Terminal cwd must be the project workspace")
        limit = params.get("outputByteLimit", _MAX_OUTPUT_BYTES)
        if not isinstance(limit, int) or limit < 0:
            raise ValueError("Invalid outputByteLimit")
        extra = {item["name"]: item["value"] for item in params.get("env", [])}
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in extra.items()):
            raise ValueError("Expected string environment variables")
        await self._approve(mode, "command", {"command": shlex.join([command, *args]), "env": list(extra)})
        env = await asyncio.to_thread(build_agent_cli_env)
        env.update(build_sanitized_host_env(extra))
        env["PWD"] = str(self.root)
        if os.name == "nt":
            command = shutil.which(command, path=env["PATH"]) or command
        proc = await spawn_cli(
            command,
            *args,
            engine="acp",
            spec=self.spec,
            cwd=self.root,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        tid = uuid4().hex
        self.terminals[tid] = _Terminal(proc, min(limit, _MAX_OUTPUT_BYTES))
        return {"terminalId": tid}

    async def close(self) -> None:
        await asyncio.gather(*(terminal.stop() for terminal in self.terminals.values()))
        self.terminals.clear()
