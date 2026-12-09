"""Run the production ASGI app and worker with deterministic local transport stubs."""

import argparse
import asyncio
import base64
import hashlib
import io
import json
import os
import signal
import socket
import tempfile
import threading
import uuid
import wave
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import FrameType
from typing import Any, Literal, Never

import httpx2
import uvicorn
from PIL import Image
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

HISTORY_COUNT = 205
DEFAULT_AUTH_USERNAME = "e2e-admin"
DEFAULT_AUTH_PASSWORD = "e2e-live-secret-password"
DEFAULT_AUTH_TOKEN_SECRET = "e2e-live-auth-token-secret-not-for-prod"

_MP4_FIXTURE_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom\x00\x00\x00\x08free"


def _tiny_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(48, 96, 144)).save(buf, format="PNG")
    return buf.getvalue()


class Release(BaseModel):
    task_ids: list[str]
    outcome: Literal["success", "failure"] = "success"


class TextResponses(BaseModel):
    responses: list[str]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument(
        "--port-file",
        default=None,
        help="Optional path where the bound TCP port is written once listening socket is created",
    )
    parser.add_argument(
        "--auth-enabled", action="store_true", help="Run isolated production app with AUTH_ENABLED=true"
    )
    parser.add_argument("--auth-username", default=DEFAULT_AUTH_USERNAME)
    parser.add_argument("--auth-password", default=DEFAULT_AUTH_PASSWORD)
    parser.add_argument("--auth-token-secret", default=DEFAULT_AUTH_TOKEN_SECRET)
    args = parser.parse_args()

    for key in (
        "DATABASE_URL",
        "AI_ANIME_PROJECTS",
        "AUTH_ENABLED",
        "AUTH_USERNAME",
        "AUTH_PASSWORD",
        "AUTH_TOKEN_SECRET",
        "CLAUDE_CODE_OAUTH_TOKEN",
    ):
        os.environ.pop(key, None)

    def terminate(signum: int, _frame: FrameType | None) -> Never:
        """Let the temporary directory unwind when Uvicorn replays SIGTERM after shutdown."""
        signal.signal(signum, signal.SIG_IGN)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)
    prefix = "arcreel-playwright-live-auth-" if args.auth_enabled else "arcreel-playwright-live-"
    with tempfile.TemporaryDirectory(prefix=prefix) as temp_root:
        data_dir = str(Path(temp_root) / "data")
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        env_updates = {
            "ARCREEL_DATA_DIR": data_dir,
            "HOME": temp_root,
            "USERPROFILE": temp_root,
            "CLAUDE_CONFIG_DIR": str(Path(temp_root) / ".claude"),
            "ARCREEL_SKIP_CATALOG_SYNC": "1",
            "ARCREEL_SKIP_LEGACY_LOG_MIGRATION": "1",
            "AUTH_ENABLED": "true" if args.auth_enabled else "false",
            "PYTHON_DOTENV_DISABLED": "1",
        }
        if args.auth_enabled:
            env_updates.update(
                AUTH_USERNAME=args.auth_username,
                AUTH_PASSWORD=args.auth_password,
                AUTH_TOKEN_SECRET=args.auth_token_secret,
            )
        os.environ.update(env_updates)
        serve(args.port, data_dir, auth_enabled=args.auth_enabled, port_file=args.port_file)


def _run_uvicorn_with_bound_socket(app: Any, port: int, port_file: str | None) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    actual_port = int(sock.getsockname()[1])
    if port_file:
        target = Path(port_file)
        tmp = target.with_suffix(f"{target.suffix}.tmp")
        tmp.write_text(str(actual_port), encoding="utf-8")
        os.replace(tmp, target)
    try:
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=actual_port))
        server.run(sockets=[sock])
    finally:
        sock.close()


def serve(port: int, data_dir: str, *, auth_enabled: bool = False, port_file: str | None = None) -> None:
    from fastapi import APIRouter, FastAPI, HTTPException

    from lib.config.env_keys import PROVIDER_SECRET_KEYS

    for key in PROVIDER_SECRET_KEYS:
        os.environ.pop(key, None)

    from lib.infra.app_data_dir import app_data_dir
    from server import app as backend

    if app_data_dir() != Path(data_dir).resolve():
        raise RuntimeError("Playwright backend data directory is not isolated")

    if auth_enabled:
        # Independent real-auth instance: pure production app with zero bypass/control routes.
        _run_uvicorn_with_bound_socket(backend.app, port, port_file)
        return

    from lib.db import async_session_factory
    from lib.db.base import DEFAULT_USER_ID
    from lib.db.models.task import Task
    from lib.generation.generation_worker import GenerationWorker
    from lib.project.project_manager import get_project_manager
    from server.agent_runtime.fake_driver import FakeEngineDriver, FakeTurnContext
    from server.agent_runtime.message_serialization import utc_now_iso
    from server.routers.agent.agent_config import get_driver_registry
    from server.services.tasks.generation_tasks import voice_sample_resource_id
    from server.services.tasks.text_tasks import execute_queued_text_task

    releases: dict[str, asyncio.Future[str]] = {}
    script_plan_register_gates: dict[str, tuple[threading.Event, threading.Event]] = {}
    text_responses: deque[str] = deque()
    s3_objects: dict[tuple[str, str], tuple[bytes, str, str]] = {}
    png_bytes = _tiny_png_bytes()
    png_b64 = base64.b64encode(png_bytes).decode("ascii")
    trial_job_counter = 0

    control = APIRouter(prefix="/__playwright", include_in_schema=False)

    @control.post("/script-plan-register-gate/{project_name}")
    async def arm_script_plan_register_gate(project_name: str) -> None:
        previous = script_plan_register_gates.pop(project_name, None)
        if previous is not None:
            previous[1].set()
        script_plan_register_gates[project_name] = (threading.Event(), threading.Event())

    @control.post("/script-plan-register-gate/{project_name}/wait-entered")
    async def wait_script_plan_register_gate(project_name: str) -> None:
        gate = script_plan_register_gates.get(project_name)
        if gate is None:
            raise HTTPException(status_code=404, detail=f"No script_plan register gate armed for {project_name}")
        entered, _release = gate
        if not await asyncio.to_thread(entered.wait, 15.0):
            raise HTTPException(
                status_code=504, detail=f"Timed out waiting for script_plan register gate: {project_name}"
            )

    @control.post("/script-plan-register-gate/{project_name}/release")
    async def release_script_plan_register_gate(project_name: str) -> None:
        gate = script_plan_register_gates.pop(project_name, None)
        if gate is not None:
            gate[1].set()

    @control.post("/text-responses/{project_name}")
    async def queue_text_responses(project_name: str, request: TextResponses) -> None:
        del project_name
        text_responses.clear()
        text_responses.extend(request.responses)

    @control.post("/gemini/v1beta/models/{model_action:path}")
    async def gemini_generate_content(model_action: str, payload: dict[str, Any]) -> Response:
        if not model_action.endswith(":streamGenerateContent"):
            raise HTTPException(status_code=404, detail=f"Unsupported Gemini action: {model_action}")
        if not payload.get("contents"):
            raise HTTPException(status_code=400, detail="Missing contents in Gemini request")
        if not text_responses:
            raise HTTPException(status_code=500, detail="No scripted Gemini text response queued")
        frame = {
            "candidates": [
                {
                    "content": {"role": "model", "parts": [{"text": text_responses.popleft()}]},
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 20,
                "candidatesTokenCount": 10,
                "totalTokenCount": 30,
            },
        }

        return Response(f"data: {json.dumps(frame)}\n\n", media_type="text/event-stream")

    # External model/media provider HTTP transport stub (OpenAI-compatible + declarative video/image).
    @control.get("/relay/v1/models")
    async def relay_list_models(request: Request) -> JSONResponse:
        auth = request.headers.get("authorization", "")
        if auth == "Bearer bad-key":
            return JSONResponse({"error": {"message": "invalid api key"}}, status_code=401)
        return JSONResponse(
            {
                "object": "list",
                "data": [
                    {"id": "live-video-1", "object": "model", "owned_by": "relay"},
                    {"id": "live-image-1", "object": "model", "owned_by": "relay"},
                    {"id": "live-chat-1", "object": "model", "owned_by": "relay"},
                ],
            }
        )

    @control.post("/relay/v1/video/create")
    async def relay_video_create() -> JSONResponse:
        nonlocal trial_job_counter
        trial_job_counter += 1
        return JSONResponse({"task_id": f"trial-job-{trial_job_counter}"})

    @control.get("/relay/v1/video/fetch/{job_id}")
    async def relay_video_fetch(job_id: str) -> JSONResponse:
        return JSONResponse(
            {
                "status": "completed",
                "video_url": f"http://127.0.0.1:{port}/__playwright/relay/files/{job_id}.mp4",
            }
        )

    @control.get("/relay/files/{filename}")
    async def relay_video_file(filename: str) -> Response:
        del filename
        return Response(content=_MP4_FIXTURE_BYTES, media_type="video/mp4")

    @control.post("/relay/v1/images/generations")
    async def relay_image_generate() -> JSONResponse:
        return JSONResponse({"data": [{"b64_json": png_b64}]})

    # External S3-compatible object storage HTTP transport stub (path-style).
    @control.head("/s3/{bucket}")
    async def s3_head_bucket(bucket: str) -> Response:
        if bucket.startswith("missing-"):
            return Response(status_code=404)
        return Response(status_code=200)

    @control.put("/s3/{bucket}/{object_key:path}")
    async def s3_put_object(bucket: str, object_key: str, request: Request) -> Response:
        if bucket.startswith("missing-"):
            return Response(status_code=404)
        body = await request.body()
        content_type = request.headers.get("content-type", "application/octet-stream")
        etag = f'"{hashlib.md5(body, usedforsecurity=False).hexdigest()}"'
        s3_objects[(bucket, object_key)] = (body, content_type, etag)
        return Response(status_code=200, headers={"ETag": etag})

    @control.head("/s3/{bucket}/{object_key:path}")
    async def s3_head_object(bucket: str, object_key: str) -> Response:
        stored = s3_objects.get((bucket, object_key))
        if stored is None:
            return Response(status_code=404)
        body, content_type, etag = stored
        return Response(
            status_code=200,
            headers={
                "Content-Length": str(len(body)),
                "Content-Type": content_type,
                "ETag": etag,
            },
        )

    @control.get("/s3/{bucket}/{object_key:path}")
    async def s3_get_object(bucket: str, object_key: str) -> Response:
        stored = s3_objects.get((bucket, object_key))
        if stored is None:
            return Response(status_code=404)
        body, content_type, etag = stored
        return Response(content=body, media_type=content_type, headers={"ETag": etag})

    @control.delete("/s3/{bucket}/{object_key:path}")
    async def s3_delete_object(bucket: str, object_key: str) -> Response:
        s3_objects.pop((bucket, object_key), None)
        return Response(status_code=204)

    @control.post("/history/{project_name}")
    async def seed_history(project_name: str) -> None:
        queued_at = datetime.now(UTC) - timedelta(days=1)
        updated_at = datetime.now(UTC) + timedelta(hours=1)
        async with async_session_factory() as session:
            session.add_all(
                Task(
                    task_id=f"{project_name}-history-{index}",
                    user_id=DEFAULT_USER_ID,
                    project_name=project_name,
                    task_type="character",
                    media_type="image",
                    resource_id=f"历史角色 {index}",
                    status="succeeded",
                    queued_at=queued_at,
                    finished_at=updated_at,
                    updated_at=updated_at,
                )
                for index in range(HISTORY_COUNT)
            )
            await session.commit()

    def release_signal(task_id: str) -> asyncio.Future[str]:
        if task_id not in releases:
            releases[task_id] = asyncio.get_running_loop().create_future()
        return releases[task_id]

    @control.post("/release")
    async def release(request: Release) -> None:
        for task_id in request.task_ids:
            release_signal(task_id).set_result(request.outcome)

    def write_voice_sample(project_name: str, resource_id: str, task_id: str) -> str:
        path = f"audio/{voice_sample_resource_id(resource_id, task_id)}.wav"
        destination = get_project_manager().get_project_path(project_name) / path
        destination.parent.mkdir(exist_ok=True)
        with wave.open(str(destination), "wb") as sample:
            sample.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            sample.writeframes(bytes(48_000))
        return path

    async def execute(task: dict[str, Any], *, claimed_provider_id: str) -> dict[str, Any]:
        del claimed_provider_id
        if str(task.get("task_type") or "").startswith("text_"):
            gate = script_plan_register_gates.get(str(task.get("project_name") or ""))

            def before_register() -> None:
                if gate is None:
                    return
                entered, allow = gate
                entered.set()
                allow.wait(timeout=30.0)

            return await execute_queued_text_task(
                task,
                before_script_plan_register=before_register if gate is not None else None,
            )
        task_id = task["task_id"]
        outcome = await release_signal(task_id)
        if outcome == "failure":
            raise RuntimeError("Local fixture generation failed")
        if task["task_type"] == "voice_sample":
            path = await asyncio.to_thread(write_voice_sample, task["project_name"], task["resource_id"], task_id)
            return {"file_path": path}
        return {}

    async def resume(_task: dict[str, Any], *, job_id: str) -> dict[str, Any]:
        raise AssertionError(f"Unexpected provider job in isolated smoke suite: {job_id}")

    async def _call_session_mcp_tool(
        mcp_url: str, bearer_token: str | None, tool_name: str, arguments: dict[str, Any]
    ) -> str:
        headers: dict[str, str] = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"
        async with httpx2.AsyncClient(timeout=15.0) as client:
            init_resp = await client.post(
                mcp_url,
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "arcreel-e2e-agent", "version": "1.0.0"},
                    },
                },
            )
            init_resp.raise_for_status()
            mcp_session_id = init_resp.headers.get("mcp-session-id")
            if mcp_session_id:
                headers["mcp-session-id"] = mcp_session_id
            call_resp = await client.post(
                mcp_url,
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": arguments},
                },
            )
            call_resp.raise_for_status()
            return call_resp.text

    async def live_agent_turn(ctx: FakeTurnContext) -> None:
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
        ctx.emit({"type": "command_lifecycle", "command_uuid": ctx.message_uuid, "state": "started"})
        ctx.emit({"type": "user", "uuid": ctx.message_uuid, "content": ctx.content, "timestamp": utc_now_iso()})
        prompt = ctx.content if isinstance(ctx.content, str) else json.dumps(ctx.content, ensure_ascii=False)
        model_name = ctx.handle.active_model or "claude-sonnet-4-6"
        reply_text = f"Agent reply: {prompt}"

        if prompt.startswith("MCP_WRITE_MEMORY:") and ctx.spec.mcp_url:
            spec_body = prompt.removeprefix("MCP_WRITE_MEMORY:")
            filename, _, content = spec_body.partition("|")
            tool_use_id = f"toolu_{uuid.uuid4().hex[:8]}"
            tool_args = {"filename": filename.strip(), "content": content, "mode": "replace"}
            ctx.emit(
                {
                    "type": "assistant",
                    "message_id": f"msg-{uuid.uuid4().hex[:8]}",
                    "model": model_name,
                    "content": [
                        {
                            "type": "tool_use",
                            "id": tool_use_id,
                            "name": "mcp__arcreel__write_project_memory",
                            "input": tool_args,
                        }
                    ],
                    "uuid": f"asst-{uuid.uuid4().hex[:8]}",
                    "timestamp": utc_now_iso(),
                }
            )
            raw_result = await _call_session_mcp_tool(
                ctx.spec.mcp_url, ctx.spec.mcp_bearer_token, "write_project_memory", tool_args
            )
            ctx.emit(
                {
                    "type": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_use_id,
                            "content": raw_result[:500],
                            "is_error": False,
                        }
                    ],
                    "uuid": f"tr-{uuid.uuid4().hex[:8]}",
                    "timestamp": utc_now_iso(),
                }
            )
            reply_text = f"Saved project memory {filename.strip()} via session MCP."

        ctx.emit(
            {
                "type": "assistant",
                "message_id": f"msg-{uuid.uuid4().hex[:8]}",
                "model": model_name,
                "content": [{"type": "text", "text": reply_text}],
                "usage": {"input_tokens": 12, "output_tokens": 8},
                "uuid": f"asst-{uuid.uuid4().hex[:8]}",
                "timestamp": utc_now_iso(),
            }
        )
        ctx.emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": reply_text,
                "session_id": ctx.handle.engine_thread_id,
                "model_usage": {
                    model_name: {
                        "inputTokens": 12,
                        "outputTokens": 8,
                        "contextWindow": 200_000,
                    }
                },
                "timestamp": utc_now_iso(),
            }
        )
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    get_driver_registry().register(FakeEngineDriver(engine_kind="claude_code", turn_handler=live_agent_turn))

    lifespan = backend.app.router.lifespan_context

    @asynccontextmanager
    async def fixture_lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with lifespan(app):
            try:
                yield
            finally:
                for _entered, allow in script_plan_register_gates.values():
                    allow.set()
                for signal_future in releases.values():
                    if not signal_future.done():
                        signal_future.set_result("failure")

    backend.app.router.lifespan_context = fixture_lifespan
    backend.app.include_router(control)
    backend.create_generation_worker = lambda: GenerationWorker(executor=execute, resume_executor=resume)
    uvicorn.run(backend.app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
