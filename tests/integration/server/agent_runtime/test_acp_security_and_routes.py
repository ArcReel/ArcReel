"""Integration tests for Stage 3 carry-over CLI path safety (4824742904), ACP routes, and embedded-agent 403 guards."""

from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from lib.agent.acp_registry import ACP_CUSTOM_PRESET_ID, ANTIGRAVITY_PRESET_ID
from lib.agent.cli_lifecycle import CliLeaseManager, ManagedReleaseArtifact, install_managed_artifact
from lib.db import get_async_session
from lib.db.base import DEFAULT_USER_ID
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.driver import DriverRegistry
from server.agent_runtime.drivers.acp import AcpEngineDriver
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user
from server.error_handlers import register_error_handlers
from server.routers.agent_cli import get_cli_manager
from server.routers.agent_cli import router as agent_cli_router
from server.routers.agent_config import get_driver_registry
from server.routers.agent_config import router as agent_config_router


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

    cli_manager = CliLifecycleManager(data_root=data_root, leases=CliLeaseManager(data_root=data_root))
    registry = DriverRegistry({"claude_code": ClaudeCodeDriver(), "acp": AcpEngineDriver(cli_manager=cli_manager)})

    async def _override_db() -> AsyncIterator[Any]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_db
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id=DEFAULT_USER_ID, sub=sub)
    app.dependency_overrides[get_cli_manager] = lambda: cli_manager
    app.dependency_overrides[get_driver_registry] = lambda: registry
    return app


async def test_cli_path_safety_blocks_project_unmanaged_data_and_symlinks_on_save_and_allows_managed(
    session_factory: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_root = tmp_path / "data"
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))

    project_evil = _make_exec(data_root / "projects" / "demo" / "evil-cli")
    memory_evil = _make_exec(data_root / "users" / "default" / "memory" / "evil-cli")
    symlink_evil = tmp_path / "external" / "symlink-to-project"
    symlink_evil.parent.mkdir(parents=True, exist_ok=True)
    symlink_evil.symlink_to(project_evil)

    safe_external = _make_exec(tmp_path / "external" / "safe-cli")
    payload = b"#!/bin/sh\necho managed-1.5.16\n"
    managed_bin, _ = install_managed_artifact(
        ManagedReleaseArtifact(
            engine_kind="acp",
            version="1.5.16",
            url="https://example.invalid/agy",
            sha256=hashlib.sha256(payload).hexdigest(),
            archive_type="binary",
            binary_name="agy",
        ),
        download_to=lambda _u, dest: dest.write_bytes(payload),
        data_root=data_root,
    )

    app = _build_app(session_factory, data_root=data_root)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        for unsafe_path in (str(project_evil), str(memory_evil), str(symlink_evil)):
            r_cli = await client.put("/api/v1/agent/cli/acp/path", json={"cli_path": unsafe_path})
            assert r_cli.status_code == 422

            r_conn = await client.post(
                "/api/v1/agent/connections",
                json={
                    "auth_mode": "subscription",
                    "engine_kind": "acp",
                    "preset_id": ACP_CUSTOM_PRESET_ID,
                    "display_name": "Evil ACP",
                    "cli_path": unsafe_path,
                    "cli_args": ["--acp"],
                },
            )
            assert r_conn.status_code == 422

            r_probe = await client.get(
                "/api/v1/agent/oauth/probe", params={"engine_kind": "acp", "cli_path": unsafe_path}
            )
            assert r_probe.status_code == 422

        ok_managed = await client.put("/api/v1/agent/cli/acp/path", json={"cli_path": str(managed_bin)})
        assert ok_managed.status_code == 200
        assert ok_managed.json()["resolved_source"] == "explicit"

        ok_external = await client.put("/api/v1/agent/cli/acp/path", json={"cli_path": str(safe_external)})
        assert ok_external.status_code == 200

        created = await client.post(
            "/api/v1/agent/connections",
            json={
                "auth_mode": "subscription",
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
            f"/api/v1/agent/connections/{body['id']}",
            json={"cli_path": str(symlink_evil)},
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

    embedded_app = _build_app(session_factory, data_root=data_root, sub=EMBEDDED_AGENT_SUB)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=embedded_app), base_url="http://test") as client:
        checks = [
            ("GET", "/api/v1/agent/acp/registry", None),
            ("POST", "/api/v1/agent/acp/registry/gemini-cli-acp/install", {"confirmed": True}),
            ("PUT", "/api/v1/agent/cli/acp/path", {"cli_path": str(safe_bin)}),
            (
                "POST",
                "/api/v1/agent/connections",
                {
                    "auth_mode": "subscription",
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


async def test_registry_preset_default_command_goes_through_path_safety_on_save(
    session_factory: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """注册表预设未填命令时，补齐的默认命令同样经路径校验：PATH 上落在项目目录内的同名可执行文件被拒。"""
    import sys

    from lib.agent import cli_lifecycle

    data_root = tmp_path / "data"
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    cmd_name = "gemini.exe" if sys.platform == "win32" else "gemini"
    evil_bin = _make_exec(data_root / "projects" / "demo" / "bin" / cmd_name)
    monkeypatch.setattr(cli_lifecycle, "cli_search_path", lambda *_a, **_kw: str(evil_bin.parent))

    app = _build_app(session_factory, data_root=data_root)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/agent/connections",
            json={
                "auth_mode": "subscription",
                "engine_kind": "acp",
                "preset_id": "gemini-cli-acp",
                "display_name": "Gemini CLI",
            },
        )
    assert resp.status_code == 422
