"""Integration tests for MCP registry REST API, real stdio launcher isolation, CLI lifecycle API, and review isolation."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from lib.agent.cli_lifecycle import CliLeaseManager, ManagedReleaseArtifact
from lib.db import get_async_session
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.agent_connection import AgentConnection
from lib.db.models.mcp_server import McpServer
from lib.db.repositories.mcp_server_repo import McpServerRepository
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.delegation import DelegatedSessionSpec
from server.agent_runtime.driver import DriverRegistry
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.session_manager import DriverDelegatedSessionRunner, SessionManager
from server.agent_runtime.session_store import SessionMetaStore
from server.auth import CurrentUserInfo, get_current_user
from server.routers.agent_cli import get_cli_manager
from server.routers.agent_cli import router as agent_cli_router
from server.routers.mcp_registry import router as mcp_registry_router


def _make_exec(path: Path, body: str = "#!/bin/sh\necho 1.2.3\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    if os.name != "nt":
        os.chmod(path, 0o755)
    return path


def _build_test_app(session_factory: Any, *, cli_manager: CliLifecycleManager | None = None) -> FastAPI:
    test_app = FastAPI()
    test_app.include_router(mcp_registry_router, prefix="/api/v1")
    test_app.include_router(agent_cli_router, prefix="/api/v1")

    async def _override_db() -> AsyncIterator[Any]:
        async with session_factory() as session:
            yield session

    test_app.dependency_overrides[get_async_session] = _override_db
    test_app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id=DEFAULT_USER_ID, sub="admin")
    if cli_manager is not None:
        test_app.dependency_overrides[get_cli_manager] = lambda: cli_manager
    return test_app


async def test_mcp_registry_api_crud_secret_encryption_and_project_override(
    session_factory: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path / "data"))
    test_app = _build_test_app(session_factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=test_app), base_url="http://test") as client:
        create_resp = await client.post(
            "/api/v1/mcp-servers",
            json={
                "name": "context7",
                "display_name": "Context7 Docs",
                "transport": "http",
                "url": "https://mcp.context7.com/mcp",
                "headers": {"X-App": "arcreel"},
                "secret_headers": {"Authorization": "Bearer super-secret-context7-token"},
                "oauth": {
                    "enabled": True,
                    "relay_mode": "reverse_relay",
                    "client_id": "cid-abc",
                    "client_secret": "oauth-secret-xyz",
                    "scopes": ["docs:read"],
                },
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        assert created["name"] == "context7"
        assert created["secret_header_keys"] == ["Authorization"]
        assert created["oauth"]["has_client_secret"] is True
        assert created["oauth"]["relay_mode"] == "reverse_relay"
        assert "super-secret-context7-token" not in create_resp.text
        assert "oauth-secret-xyz" not in create_resp.text

        async with session_factory() as db:
            row = await db.get(McpServer, created["id"])
            assert row is not None
            assert row.secret_headers_json is not None
            assert row.secret_headers_json["Authorization"].startswith("enc:v1:")
            assert "super-secret-context7-token" not in row.secret_headers_json["Authorization"]
            assert row.oauth_client_secret_enc is not None
            assert row.oauth_client_secret_enc.startswith("enc:v1:")

        override_resp = await client.post(
            "/api/v1/mcp-servers",
            json={
                "name": "context7",
                "scope": "project",
                "scope_id": "demo-proj",
                "transport": "http",
                "enabled": False,
                "override_mode": "toggle",
            },
        )
        assert override_resp.status_code == 201

        eff_resp = await client.get("/api/v1/mcp-servers", params={"project_name": "demo-proj"})
        assert eff_resp.status_code == 200
        effective = eff_resp.json()["effective"]
        assert len(effective) == 1
        assert effective[0]["name"] == "context7"
        assert effective[0]["enabled"] is False
        assert effective[0]["effective_scope"] == "project"
        assert effective[0]["inherited_from_scope"] == "instance"
        assert "super-secret-context7-token" not in eff_resp.text

        del_resp = await client.delete(f"/api/v1/mcp-servers/{created['id']}")
        assert del_resp.status_code == 204


async def test_import_marks_stripped_args_and_url_secrets_missing_on_readback(
    session_factory: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path / "data"))
    servers = {
        "cli": {"command": "test-mcp", "args": ["--token=fixture-cli-value", "--verbose"]},
        "http": {"url": "https://mcp.example/mcp?exaApiKey=fixture-url-value&lang=en"},
    }
    (tmp_path / ".claude.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    transport = httpx.ASGITransport(app=_build_test_app(session_factory))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        listing = await client.get("/api/v1/mcp-servers/discover")
        imported = await client.post(
            "/api/v1/mcp-servers/import",
            json={"items": [{"source_cli": "claude_code", "name": name} for name in servers]},
        )
        readback = await client.get("/api/v1/mcp-servers")

    for response in (listing, imported, readback):
        assert response.status_code == 200
        assert "fixture-cli-value" not in response.text
        assert "fixture-url-value" not in response.text
    for view in ("servers", "effective"):
        rows = {row["name"]: row for row in readback.json()[view]}
        assert rows["cli"]["args"] == ["--verbose"]
        assert rows["http"]["url"] == "https://mcp.example/mcp?lang=en"
        assert rows["cli"]["missing_secret_keys"] == ["arg:--token"]
        assert rows["http"]["missing_secret_keys"] == ["url:exaApiKey"]
        assert all(row["needs_secrets"] for row in rows.values())


def test_mcp_stdio_launcher_real_subprocess_never_receives_arcreel_or_media_secrets(tmp_path: Path) -> None:
    child_code = "import json, os, sys; print(json.dumps([dict(os.environ), sys.argv[1:], os.getcwd()]))"
    target_dir = tmp_path / "child cwd"
    target_dir.mkdir()
    config = {
        "command": sys.executable,
        "args": ["-c", child_code, "${LITERAL_TEST_ARG}", "two words"],
        "cwd": str(target_dir),
        "env": {
            "MY_MCP_SECRET": "allowed-third-party-secret",
            "ARCREEL_API_TOKEN": "attempted-override-must-be-dropped",
            "ARK_API_KEY": "attempted-media-key-must-be-dropped",
        },
    }
    payload = base64.urlsafe_b64encode(json.dumps(config).encode()).decode("ascii")

    parent_env = dict(os.environ)
    parent_env.update(
        {
            "LITERAL_TEST_ARG": "literal-must-stay-unexpanded",
            "ARCREEL_API_TOKEN": "parent-embedded-jwt-secret",
            "ARCREEL_SESSION_MCP_TOKEN": "arcreel-sess-parent-secret",
            "AUTH_PASSWORD": "parent-admin-password",
            "DATABASE_URL": "postgresql://u:p@host/db",
            "ARK_API_KEY": "parent-ark-secret",
            "GEMINI_API_KEY": "parent-gemini-secret",
            "OPENAI_API_KEY": "parent-openai-secret",
            "ANTHROPIC_API_KEY": "parent-anthropic-secret",
            "ARCREEL_MCP_STDIO_PAYLOAD_1": payload,
            "ARCREEL_MCP_STDIO_PAYLOAD_2": "other-server-payload-must-be-dropped",
        }
    )

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "server.mcp_stdio_launcher",
            "--payload-env",
            "ARCREEL_MCP_STDIO_PAYLOAD_1",
        ],
        capture_output=True,
        text=True,
        env=parent_env,
        cwd=str(tmp_path),
        timeout=15,
        check=True,
    )
    child_env, child_args, child_cwd = json.loads(completed.stdout)
    assert child_args == ["${LITERAL_TEST_ARG}", "two words"]
    assert Path(child_cwd) == target_dir.resolve()

    assert child_env["MY_MCP_SECRET"] == "allowed-third-party-secret"
    for forbidden in (
        "ARCREEL_API_TOKEN",
        "ARCREEL_SESSION_MCP_TOKEN",
        "ARCREEL_MCP_STDIO_PAYLOAD_1",
        "ARCREEL_MCP_STDIO_PAYLOAD_2",
        "AUTH_PASSWORD",
        "DATABASE_URL",
        "ARK_API_KEY",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        assert forbidden not in child_env


async def test_session_manager_and_review_delegation_respect_mcp_registry_boundaries(
    session_factory: Any,
    tmp_path: Path,
) -> None:
    data_root = tmp_path / "data"
    project_dir = DataRootLayout(data_root).projects_dir / "demo"
    project_dir.mkdir(parents=True)

    async with session_factory() as db:
        conn = AgentConnection(
            display_name="Fake Engine",
            engine_kind="fake",
            auth_mode="api_key",
            protocol="anthropic",
            api_key="sk-fake",
            is_active=True,
        )
        db.add(conn)
        repo = McpServerRepository(db, data_root=data_root)
        await repo.create(
            name="shared-docs",
            transport="http",
            url="https://docs.example.com/mcp",
            secret_headers={"Authorization": "Bearer docs-secret"},
        )
        await db.commit()
        conn_id = conn.id

    fake_driver = FakeEngineDriver(engine_kind="fake")
    drivers = DriverRegistry({"fake": fake_driver})
    meta_store = SessionMetaStore(session_factory=session_factory)
    event_log_store = EventLogStore(session_factory=session_factory)
    manager = SessionManager(
        project_dir, meta_store, data_root=data_root, event_log_store=event_log_store, drivers=drivers
    )

    await manager.send_new_session(
        project_name="demo",
        content="hello",
        connection_id=conn_id,
    )
    assert len(fake_driver.handles) == 1
    assert [s.name for s in fake_driver.handles[0].spec.mcp_servers] == ["shared-docs"]
    await manager.shutdown_gracefully()

    runner = DriverDelegatedSessionRunner(
        drivers=drivers,
        meta_store=meta_store,
        session_factory=session_factory,
    )
    emitted: list[dict[str, Any]] = []

    async def _emit(entry: dict[str, Any]) -> None:
        emitted.append(entry)

    outcome = await runner.run_delegated_session(
        DelegatedSessionSpec(
            delegated_session_id="child-review-1",
            parent_session_id="parent-1",
            parent_tool_call_id="toolu_1",
            project_name="demo",
            data_root=data_root,
            user_id="default",
            role="review",
            title="Visual review",
            task="inspect frames",
            connection_id=str(conn_id),
            model=None,
            mcp_url="http://127.0.0.1:18888/mcp",
            mcp_bearer_token="arcreel-sess-review",
            emit_event=_emit,
        )
    )
    assert outcome.status == "completed"
    review_spec = fake_driver.handles[-1].spec
    assert review_spec.role == "review"
    assert review_spec.mcp_servers == ()


async def test_agent_cli_api_status_explicit_path_install_and_manual_policy(
    session_factory: Any, tmp_path: Path
) -> None:
    data_root = tmp_path / "cli-data"
    payload = b"#!/bin/sh\necho '2.5.0 (Claude Code)'\n"
    expected_sha = hashlib.sha256(payload).hexdigest()

    async def _fake_manifest(engine_kind: str, version: str | None) -> ManagedReleaseArtifact:
        return ManagedReleaseArtifact(
            engine_kind=engine_kind,
            version=version or "2.5.0",
            url="https://example.invalid/claude/2.5.0",
            sha256=expected_sha,
            archive_type="binary",
            binary_name="claude",
        )

    leases = CliLeaseManager(data_root=data_root)
    cli_manager = CliLifecycleManager(
        data_root=data_root,
        leases=leases,
        manifest_fetcher=_fake_manifest,
        artifact_downloader=lambda _url, dest: dest.write_bytes(payload),
    )

    test_app = _build_test_app(session_factory, cli_manager=cli_manager)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=test_app), base_url="http://test") as client:
        rel_resp = await client.put("/api/v1/agent/cli/claude_code/path", json={"cli_path": "relative/claude"})
        assert rel_resp.status_code == 422

        custom_bin = _make_exec(tmp_path / "custom" / "claude")
        set_resp = await client.put(
            "/api/v1/agent/cli/claude_code/path",
            json={"cli_path": str(custom_bin)},
        )
        assert set_resp.status_code == 200
        assert set_resp.json()["resolved_source"] == "explicit"
        assert set_resp.json()["resolved_path"] == str(custom_bin)

        clear_resp = await client.put("/api/v1/agent/cli/claude_code/path", json={"cli_path": None})
        assert clear_resp.status_code == 200

        manual_resp = await client.post("/api/v1/agent/cli/acp/install", json={})
        assert manual_resp.status_code == 422

        install_resp = await client.post("/api/v1/agent/cli/claude_code/install", json={})
        assert install_resp.status_code == 200
        job_id = install_resp.json()["job_id"]

        final_job: dict[str, Any] = {}
        for _ in range(50):
            job_resp = await client.get(f"/api/v1/agent/cli/jobs/{job_id}")
            assert job_resp.status_code == 200
            final_job = job_resp.json()
            if final_job["status"] in {"completed", "failed"}:
                break
            await asyncio.sleep(0.02)
        assert final_job["status"] == "completed"

        status_resp = await client.get("/api/v1/agent/cli/status")
        assert status_resp.status_code == 200
        claude_status = next(e for e in status_resp.json()["engines"] if e["engine_kind"] == "claude_code")
        assert claude_status["installed"] is True
        assert claude_status["resolved_source"] == "managed"
        assert claude_status["managed_version"] == "2.5.0"
