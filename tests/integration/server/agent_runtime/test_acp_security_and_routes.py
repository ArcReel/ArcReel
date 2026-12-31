"""Integration tests for Stage 3 carry-over CLI path safety (4824742904), ACP routes, and embedded-agent 403 guards."""

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from lib.agent.acp_registry import (
    _MEM_CACHE_BY_PATH,
    ACP_CUSTOM_PRESET_ID,
    ANTIGRAVITY_PRESET_ID,
    save_cached_acp_registry,
)
from lib.db import get_async_session
from lib.db.base import DEFAULT_USER_ID
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.driver import DriverRegistry
from server.agent_runtime.drivers.acp import AcpEngineDriver
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.http.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.agent.agent_cli import get_cli_manager
from server.routers.agent.agent_cli import router as agent_cli_router
from server.routers.agent.agent_config import get_driver_registry
from server.routers.agent.agent_config import router as agent_config_router


@pytest.fixture(autouse=True)
def _bind_runtime_session(session_factory, monkeypatch):
    from tests.fakes import bind_session_factory

    bind_session_factory(monkeypatch, session_factory)


def _make_exec(path: Path, body: str = "#!/bin/sh\necho 1.0.0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    if os.name != "nt":
        os.chmod(path, 0o755)
    return path


def _build_app(
    session_factory: Any,
    *,
    data_root: Path,
    sub: str = "creator",
) -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(agent_cli_router, prefix="/api/v1")
    app.include_router(agent_config_router, prefix="/api/v1")

    cli_manager = CliLifecycleManager(data_root=data_root)
    registry = DriverRegistry({"claude_code": ClaudeCodeDriver(), "acp": AcpEngineDriver(cli_manager=cli_manager)})

    async def _override_db() -> AsyncIterator[Any]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_db
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id=DEFAULT_USER_ID, sub=sub)
    app.dependency_overrides[get_cli_manager] = lambda: cli_manager
    app.dependency_overrides[get_driver_registry] = lambda: registry
    return app


async def test_cli_path_validation_and_local_acp_creation(
    session_factory: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_root = tmp_path / "data"
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    safe_external = _make_exec(tmp_path / "external" / "safe-cli")

    app = _build_app(session_factory, data_root=data_root)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        for invalid_path in ("relative/cli", str(tmp_path / "missing-cli")):
            r_cli = await client.put("/api/v1/agent/cli/acp/path", json={"cli_path": invalid_path})
            assert r_cli.status_code == 422

        ok_external = await client.put("/api/v1/agent/cli/acp/path", json={"cli_path": str(safe_external)})
        assert ok_external.status_code == 200
        assert ok_external.json()["resolved_source"] == "explicit"

        created = await client.post(
            "/api/v1/agent/agents",
            json={
                "source_kind": "local_acp",
                "engine_kind": "acp",
                "preset_id": ACP_CUSTOM_PRESET_ID,
                "display_name": "Safe Local ACP",
                "cli_path": str(safe_external),
                "cli_args": ["--stdio", "$(echo literal)"],
            },
        )
        assert created.status_code == 201
        body = created.json()
        assert body["engine_kind"] == "acp"
        assert body["cli_path"] == str(safe_external)
        assert body["cli_args"] == ["--stdio", "$(echo literal)"]

        bad_patch = await client.patch(
            f"/api/v1/agent/agents/{body['id']}",
            json={"cli_path": "relative/not-allowed"},
        )
        assert bad_patch.status_code == 422


async def test_acp_registry_controlled_install_and_embedded_agent_403_guards(
    session_factory: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_root = tmp_path / "data"
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    safe_bin = _make_exec(tmp_path / "external" / "local-acp")

    creator_app = _build_app(session_factory, data_root=data_root, sub="creator")
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=creator_app), base_url="http://test") as client:
        reg = await client.get("/api/v1/agent/acp/registry")
        assert reg.status_code == 200
        entries = {e["entry_id"]: e for e in reg.json()["entries"]}
        assert ANTIGRAVITY_PRESET_ID in entries
        assert entries[ANTIGRAVITY_PRESET_ID]["has_verified_checksum"] is True
        assert entries["gemini-cli-acp"]["allow_silent_auto_update"] is False
        assert entries["gemini-cli-acp"]["requires_explicit_confirmation"] is True

        unconfirmed = await client.post("/api/v1/agent/acp/registry/gemini-cli-acp/install", json={"confirmed": False})
        assert unconfirmed.status_code == 422

        confirmed = await client.post("/api/v1/agent/acp/registry/gemini-cli-acp/install", json={"confirmed": True})
        assert confirmed.status_code == 200
        assert confirmed.json()["status"] == "manual_confirmed"
        assert confirmed.json()["allow_silent_auto_update"] is False

        # Cold-cache creation of a cached official preset resolves cli_path/cli_args from disk,
        # and npx/uvx registry distributions are never flagged installed purely from runner presence.
        save_cached_acp_registry(
            {
                "agents": [
                    {
                        "id": "goose-test",
                        "name": "Goose Test",
                        "version": "1.0.0",
                        "distribution": {"npx": {"package": "@block/goose-acp", "args": ["acp"]}},
                    }
                ]
            },
            data_root=data_root,
        )
        _MEM_CACHE_BY_PATH.clear()
        created = await client.post(
            "/api/v1/agent/agents",
            json={"source_kind": "local_acp", "engine_kind": "acp", "preset_id": "goose-test"},
        )
        assert created.status_code == 201
        assert created.json()["cli_path"] == "npx"
        assert created.json()["cli_args"] == ["-y", "@block/goose-acp", "acp"]

        reg_cached = await client.get("/api/v1/agent/acp/registry")
        assert reg_cached.status_code == 200
        cached_entries = {e["entry_id"]: e for e in reg_cached.json()["entries"]}
        assert cached_entries["goose-test"]["installed"] is False

    embedded_app = _build_app(session_factory, data_root=data_root, sub=EMBEDDED_AGENT_SUB)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=embedded_app), base_url="http://test") as client:
        checks = [
            ("GET", "/api/v1/agent/acp/registry", None),
            ("POST", "/api/v1/agent/acp/registry/gemini-cli-acp/install", {"confirmed": True}),
            ("PUT", "/api/v1/agent/cli/acp/path", {"cli_path": str(safe_bin)}),
            (
                "POST",
                "/api/v1/agent/agents",
                {
                    "source_kind": "local_acp",
                    "engine_kind": "acp",
                    "preset_id": ACP_CUSTOM_PRESET_ID,
                    "cli_path": str(safe_bin),
                    "cli_args": ["--acp"],
                },
            ),
        ]
        for method, url, payload in checks:
            resp = await client.request(method, url, json=payload)
            assert resp.status_code == 403, f"{method} {url} returned {resp.status_code}"


async def test_antigravity_slow_probe_is_unchecked_and_reaped(tmp_path, monkeypatch):
    agy = _make_exec(
        tmp_path / "agy",
        f"""#!{sys.executable}
import sys
if "--version" in sys.argv:
    print("agy-stub")
else:
    for line in sys.stdin:
        pass
""",
    )
    children = []
    spawn = asyncio.create_subprocess_exec

    async def track(*args, **kwargs):
        proc = await spawn(*args, **kwargs)
        children.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", track)
    driver = AcpEngineDriver(default_cli_path=str(agy), antigravity_fast_probe_timeout_s=0.05)
    async with asyncio.timeout(3):
        probe = await driver.probe_auth()
    assert probe.cli_installed
    assert not probe.logged_in
    assert probe.auth_status == "unchecked"
    assert probe.auth_method == "oauth-personal"
    assert probe.cli_version == "agy-stub"
    assert len(children) == 2
    assert all(p.returncode is not None for p in children)


async def test_antigravity_post_login_verification_exceeds_fast_probe_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path / "data"))
    agy = _make_exec(
        tmp_path / "agy",
        f"""#!{sys.executable}
import json, sys, time
if "--version" in sys.argv:
    print("agy-stub")
elif "--login" in sys.argv:
    print("https://accounts.google.com/o/oauth2/auth?state=s1", flush=True)
    sys.stdin.readline()
else:
    for line in sys.stdin:
        msg = json.loads(line)
        if msg["method"] == "initialize":
            time.sleep(0.15)
            resp = {{"jsonrpc": "2.0", "id": msg["id"], "result": {{"agentInfo": {{"name": "Antigravity", "version": "1.6.2"}}}}}}
        else:
            resp = {{"jsonrpc": "2.0", "id": msg["id"], "result": {{"sessionId": "s-1", "accountEmail": "slow@example.com"}}}}
        print(json.dumps(resp), flush=True)
""",
    )
    driver = AcpEngineDriver(default_cli_path=str(agy), antigravity_fast_probe_timeout_s=0.05)
    fast = await driver.probe_auth()
    assert not fast.logged_in
    assert fast.auth_status == "unchecked"

    started = await driver.start_oauth_login(mode="remote_callback")
    await driver.complete_oauth_callback(started.login_id, code="ok-code")
    task = driver._oauth_logins[started.login_id].reader_task
    assert task is not None
    await task
    finished = await driver.poll_oauth_login(started.login_id)
    assert finished.status == "completed"
    assert finished.account_ref
    assert finished.account_label == "Google (Antigravity)"


async def test_expired_antigravity_login(session_factory, tmp_path):
    app = _build_app(session_factory, data_root=tmp_path)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        url = "/api/v1/agent/oauth/login/expired"
        assert (await client.get(url, params={"engine_kind": "acp"})).status_code == 404
        response = await client.post(url + "/callback", json={"engine_kind": "acp", "code": "test"})
        assert response.status_code == 404
