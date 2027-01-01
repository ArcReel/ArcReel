"""Integration tests for MCP registry REST API, real stdio launcher isolation, CLI lifecycle API, and general isolation."""

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from lib.agent.memory_facts import FactInput, SessionMemory
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.agent import Agent
from lib.db.models.mcp_server import McpServer
from lib.db.repositories.mcp_server_repo import McpServerRepository
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.cli_updates import CliUpdateChecker
from server.agent_runtime.delegation import DelegatedSessionSpec
from server.agent_runtime.driver import DriverRegistry
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.session_manager import DriverDelegatedSessionRunner, SessionManager
from server.agent_runtime.session_store import SessionMetaStore
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.agent.agent_cli import get_cli_manager
from server.routers.agent.agent_cli import router as agent_cli_router
from server.routers.agent.mcp_registry import router as mcp_registry_router
from server.routers.system.api_keys import router as api_keys_router
from tests.fakes import use_project_manager


@pytest.fixture(autouse=True)
def _bind_runtime_session(session_factory, monkeypatch):
    from tests.fakes import bind_session_factory

    bind_session_factory(monkeypatch, session_factory)


def _build_test_app(session_factory: Any, *, cli_manager: CliLifecycleManager | None = None) -> FastAPI:
    test_app = FastAPI()
    register_error_handlers(test_app)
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
    manager = ProjectManager(str(tmp_path / "data" / "projects"))
    manager.create_project("demo-proj")
    use_project_manager(monkeypatch, manager)
    test_app = _build_test_app(session_factory)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=test_app), base_url="http://test") as client:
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
        "http": {"url": "https://fixture-user:fixture-pw@mcp.example/mcp?exaApiKey=fixture-url-value&lang=en"},
    }
    (tmp_path / ".claude.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    transport = httpx2.ASGITransport(app=_build_test_app(session_factory))
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        listing = await client.get("/api/v1/mcp-servers/discover")
        imported = await client.post(
            "/api/v1/mcp-servers/import",
            json={"items": [{"source_cli": "claude_code", "name": name} for name in servers]},
        )
        readback = await client.get("/api/v1/mcp-servers")

        async with session_factory() as db:
            assert not await McpServerRepository(db).resolve_effective(host_env={"TOKEN": "unrelated"})

        for row in readback.json()["servers"]:
            [key] = row["missing_launch_secret_keys"]
            assert row["missing_secret_keys"] == [key]
            patched = await client.patch(f"/api/v1/mcp-servers/{row['id']}", json={"secret_env": {key: "new-value"}})
            assert patched.status_code == 200
            assert not patched.json()["needs_secrets"]
        async with session_factory() as db:
            cli, web = await McpServerRepository(db).resolve_effective()
            assert cli.args == ("--token=new-value", "--verbose")
            assert web.url == "https://mcp.example/mcp?exaApiKey=new-value&lang=en"

    for response in (listing, imported, readback):
        assert response.status_code == 200
        assert "fixture-cli-value" not in response.text
        assert "fixture-url-value" not in response.text
        assert "fixture-pw" not in response.text
    for view in ("servers", "effective"):
        rows = {row["name"]: row for row in readback.json()[view]}
        assert rows["cli"]["args"] == ["--token=${TOKEN}", "--verbose"]
        assert rows["http"]["url"] == "https://mcp.example/mcp?exaApiKey=${EXA_API_KEY}&lang=en"
        assert rows["cli"]["missing_secret_keys"] == ["TOKEN"]
        assert rows["http"]["missing_secret_keys"] == ["EXA_API_KEY"]
        assert all(row["needs_secrets"] for row in rows.values())


@pytest.mark.parametrize("include_external", [False, True])
async def test_session_manager_and_general_delegation_respect_mcp_registry_boundaries(
    include_external: bool,
    session_factory: Any,
    tmp_path: Path,
) -> None:
    data_root = tmp_path / "data"
    project_dir = DataRootLayout(data_root).projects_dir / "demo"
    project_dir.mkdir(parents=True)

    (project_dir / "project.json").write_text('{"content_mode":"drama","generation_mode":"reference_video"}')
    memory = SessionMemory(DataRootLayout(data_root), DEFAULT_USER_ID, project_dir)
    await asyncio.to_thread(memory.project_store.save, FactInput(text="Use natural light", kind="style"), "user")

    async with session_factory() as db:
        conn = Agent(
            display_name="Fake Engine",
            engine_kind="fake",
            source_kind="oauth",
            is_default=True,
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

    parent_id = await manager.send_new_session(
        project_name="demo",
        content="hello",
        agent_id=conn_id,
    )
    assert len(fake_driver.handles) == 1
    assert [s.name for s in fake_driver.handles[0].spec.mcp_servers] == ["shared-docs"]
    await manager.shutdown_gracefully()

    runner = DriverDelegatedSessionRunner(
        drivers=drivers,
        meta_store=meta_store,
        session_factory=session_factory,
    )

    async def _emit(entry: dict[str, Any]) -> None:
        pass

    outcome = await runner.run_delegated_session(
        DelegatedSessionSpec(
            delegated_session_id="child-general-1",
            include_third_party_mcp=include_external,
            parent_session_id=parent_id,
            parent_tool_call_id="toolu_1",
            project_name="demo",
            data_root=data_root,
            user_id="default",
            role="general",
            title="Visual general",
            task="inspect frames",
            mcp_url="http://127.0.0.1:18888/mcp",
            mcp_bearer_token="arcreel-sess-general",
            emit_event=_emit,
        )
    )
    assert outcome.status == "completed"
    general_spec = fake_driver.handles[-1].spec
    assert general_spec.role == "general"
    prompt = general_spec.append_system_prompt
    assert str(project_dir) in prompt
    assert "Use natural light" not in prompt
    assert "memory_save" not in prompt
    assert "memory_forget" not in prompt
    assert [s.name for s in general_spec.mcp_servers] == (["shared-docs"] if include_external else [])


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "", {"name": "sample", "transport": "http", "url": "https://sample.invalid"}),
        ("PATCH", "/1", {"enabled": False}),
        ("DELETE", "/1", None),
        ("POST", "/import", {"items": []}),
    ],
)
async def test_embedded_registry_read_only(session_factory, monkeypatch, method, path, body):
    from server.http.auth import create_token

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-only-registry-signer")
    app = _build_test_app(session_factory)
    del app.dependency_overrides[get_current_user]
    base = "/api/v1/mcp-servers"
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        client.headers["Authorization"] = "Bearer " + create_token("creator")
        if method in {"DELETE", "PATCH"}:
            seeded = await client.post(base, json={"name": "seeded", "command": "sample"})
            assert seeded.status_code == 201
            path = f"/{seeded.json()['id']}"
        client.headers["Authorization"] = "Bearer " + create_token("embedded-agent")
        assert (await client.get(base)).status_code == 200
        assert (await client.request(method, base + path, json=body)).status_code == 403
        client.headers["Authorization"] = "Bearer " + create_token("creator")
        assert (await client.request(method, base + path, json=body)).status_code in (200, 201, 204)


async def test_embedded_agent_cannot_mint_api_key_to_reach_creator_routes(session_factory, monkeypatch):
    from server.http.auth import create_token

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-only-registry-signer")
    app = _build_test_app(session_factory)
    app.include_router(api_keys_router, prefix="/api/v1")
    del app.dependency_overrides[get_current_user]
    stdio = {"name": "minted", "command": "sample", "enabled": True}
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        embedded = {"Authorization": "Bearer " + create_token("embedded-agent")}
        assert (await client.post("/api/v1/api-keys", json={"name": "agent"}, headers=embedded)).status_code == 403
        assert (await client.get("/api/v1/api-keys", headers=embedded)).status_code == 403
        assert (await client.post("/api/v1/mcp-servers", json=stdio, headers=embedded)).status_code == 403

        creator = {"Authorization": "Bearer " + create_token("creator")}
        minted = await client.post("/api/v1/api-keys", json={"name": "creator"}, headers=creator)
        assert minted.status_code == 201
        assert (await client.delete(f"/api/v1/api-keys/{minted.json()['id']}", headers=embedded)).status_code == 403
        assert (await client.get("/api/v1/mcp-servers", headers=creator)).json()["servers"] == []


async def test_project_scoped_writes_require_a_live_project(session_factory, monkeypatch, tmp_path):
    manager = ProjectManager(str(tmp_path / "projects"))
    manager.create_project("live")
    use_project_manager(monkeypatch, manager)
    app = _build_test_app(session_factory)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        stdio = {"name": "tools", "command": "sample", "scope": "project"}
        assert (await client.post("/api/v1/mcp-servers", json={**stdio, "scope_id": "gone"})).status_code == 404
        imported = await client.post(
            "/api/v1/mcp-servers/import", json={"scope": "project", "scope_id": "gone", "items": []}
        )
        assert imported.status_code == 404
        assert (await client.post("/api/v1/mcp-servers", json={**stdio, "scope_id": "live"})).status_code == 201
        assert [row["scope_id"] for row in (await client.get("/api/v1/mcp-servers")).json()["servers"]] == ["live"]


async def test_invalid_ipv6_url_is_422(session_factory):
    app = _build_test_app(session_factory)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post("/api/v1/mcp-servers", json={"name": "demo", "transport": "http", "url": "http://[::1"})
        assert res.status_code == 422


async def test_manual_launch_credentials_round_trip(session_factory, tmp_path):
    async with session_factory() as db:
        repo = McpServerRepository(db, data_root=tmp_path)
        cli = await repo.create(name="cli", command="example", args=["--token=demo-secret"])
        web = await repo.create(name="web", transport="http", url="https://sample.invalid")
        await repo.update(web, url="https://sample.invalid?apiKey=a%2Fb%26c")
        assert cli.args_json == ["--token=${TOKEN}"]
        assert web.url == "https://sample.invalid?apiKey=${API_KEY}"
        assert cli.secret_env_json
        assert cli.secret_env_json["TOKEN"].startswith("enc:v1:")
        assert web.secret_env_json
        assert web.secret_env_json["API_KEY"].startswith("enc:v1:")
        a, b = await repo.resolve_effective(host_env={"TOKEN": "host"})
        assert a.args == ("--token=demo-secret",)
        assert b.url == "https://sample.invalid?apiKey=a%2Fb%26c"
        assert b.headers == {}


async def test_plain_replacement_retires_ciphertext(session_factory, tmp_path):
    async with session_factory() as db:
        repo = McpServerRepository(db, data_root=tmp_path)
        row = await repo.create(
            name="example",
            command="example",
            secret_env={"TOKEN": "old"},
            secret_headers={"Authorization": "old", "X-Keep": "keep"},
        )
        await repo.update(row, env={"TOKEN": "${TOKEN}"}, headers={"authorization": "Bearer ${NEW}"})
        [item] = await repo.resolve_effective(host_env={"TOKEN": "new", "NEW": "new"})
        assert item.env == {"TOKEN": "new"}
        assert item.headers == {"authorization": "Bearer new", "X-Keep": "keep"}


async def test_concurrent_patch_merges_secret_keys(concurrent_session_factory, tmp_path):
    app = _build_test_app(concurrent_session_factory)
    async with concurrent_session_factory() as db:
        row = await McpServerRepository(db, data_root=tmp_path).create(name="example", command="example")
        await db.commit()
        url = f"/api/v1/mcp-servers/{row.id}"
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        results = await asyncio.gather(
            *(client.patch(url, json={"secret_headers": {key: "fixture"}}) for key in ("First", "Second", "Third"))
        )
        assert all(r.status_code == 200 for r in results)
        [result] = (await client.get("/api/v1/mcp-servers")).json()["servers"]
        assert result["secret_header_keys"] == ["First", "Second", "Third"]


async def test_retire_and_restore_registry_records(session_factory, tmp_path):
    from lib.db.repositories.project_records import restore_project_records, retire_project_records

    async with session_factory() as db:
        repo = McpServerRepository(db, data_root=tmp_path)
        for scope in ("instance", "project", "session"):
            await repo.create(name="demo", command="example", scope=scope, scope_id="demo")
        tombstone, _ = await retire_project_records(db, "demo")
        assert not await repo.list_rows(scope="project", scope_id="demo")
        await restore_project_records(db, tombstone, "demo-2")
        assert len(await repo.list_rows(scope="project", scope_id="demo-2")) == 1
        assert len(await repo.list_rows(scope="session", scope_id="demo")) == 1
        assert len(await repo.list_rows(scope="instance")) == 1


async def test_cli_mutations_require_creator_identity(session_factory, tmp_path, monkeypatch):
    from server.http.auth import EMBEDDED_AGENT_SUB, create_token

    async def _probe_version(*_args, **_kwargs) -> str:
        return "1"

    manager = CliLifecycleManager(data_root=tmp_path, version_probe=_probe_version)
    app = _build_test_app(session_factory, cli_manager=manager)
    del app.dependency_overrides[get_current_user]
    monkeypatch.setenv("AUTH_ENABLED", "true")
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        for subject, expected in ((EMBEDDED_AGENT_SUB, 403), ("admin", 200)):
            headers = {"Authorization": f"Bearer {create_token(subject)}"}
            response = await client.put("/api/v1/agent/cli/claude_code/path", json={}, headers=headers)
            assert response.status_code == expected
            assert (await client.get("/api/v1/agent/cli/status", headers=headers)).status_code == expected
            if subject == EMBEDDED_AGENT_SUB:
                assert (await client.post("/api/v1/agent/cli/check-updates", headers=headers)).status_code == 403


async def test_cli_updates_cache_and_configured_agent_usage(session_factory, tmp_path):
    calls = []

    async def fetch(kind, proxy_prefix):
        assert proxy_prefix == "https://proxy.example/"
        calls.append(kind)
        return "0.180.0"

    async def probe(*args, **kwargs):
        return "codex-cli 0.179.0"

    manager = CliLifecycleManager(
        data_root=tmp_path, version_probe=probe, update_checker=CliUpdateChecker(fetcher=fetch)
    )
    app = _build_test_app(session_factory, cli_manager=manager)
    async with session_factory() as db:
        await SystemSettingRepository(db).set("market_github_proxy_prefix", "https://proxy.example/")
        db.add(Agent(display_name="Codex", engine_kind="codex"))
        db.add(Agent(display_name="Custom", engine_kind="acp", source_kind="local_acp", cli_path="/custom"))
        await db.commit()

    base = "/api/v1/agent/cli"
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.put(f"{base}/codex/path", json={"cli_path": sys.executable})
        assert saved.json()["in_use"] is True
        initial = (await client.get(f"{base}/status")).json()["engines"]
        assert {s["engine_kind"] for s in initial if s["in_use"]} == {"codex"}
        assert all(s["update_status"] == "unknown" for s in initial)
        assert not calls

        async with session_factory() as db:
            db.add(Agent(display_name="Agy", engine_kind="acp", source_kind="local_acp", preset_id="antigravity"))
            await db.commit()
        checked = await client.post(f"{base}/check-updates")
        assert checked.status_code == 200, checked.text
        engines = {s["engine_kind"]: s for s in checked.json()["engines"]}
        assert engines["acp"]["display_name"] == "Antigravity"
        assert engines["acp"]["in_use"] is True
        codex = engines["codex"]
        assert codex["explicit_path"] == sys.executable
        assert codex["in_use"] is True
        assert codex["update_status"] == "update_available"
        assert codex["latest_version"] == "0.180.0"
        assert codex["checked_at"]
        assert (await client.get(f"{base}/status")).json() == checked.json()
        cached = await client.post(f"{base}/check-updates", json={"force": False})
        assert cached.json() == checked.json()
        assert calls.count("codex") == 1
        assert (await client.post(f"{base}/check-updates")).status_code == 200
        assert calls.count("codex") == 2

        async with session_factory() as db:
            await SystemSettingRepository(db).set("market_github_proxy_prefix", "")
            await db.commit()
        after_clear = (await client.get(f"{base}/status")).json()["engines"]
        codex = next(engine for engine in after_clear if engine["engine_kind"] == "codex")
        assert codex["update_status"] == "unknown"
        assert codex["latest_version"] is None
        assert codex["checked_at"] is None
        assert calls.count("codex") == 2


async def test_purge_removes_only_tombstone_secrets(session_factory):
    from lib.material.formal_objects import deleted_project_holder, release_holder

    tombstone = "demo#deleted-20261207T120000Z"
    async with session_factory() as db:
        repo = McpServerRepository(db)
        for project in (tombstone, "demo"):
            await repo.create(name="example", scope="project", scope_id=project, command="example")
        await db.commit()
    await release_holder(deleted_project_holder(tombstone), session_factory)
    async with session_factory() as db:
        [row] = await McpServerRepository(db).list_rows(scope="project")
        assert row.scope_id == "demo"


async def test_import_retains_disabled_codex_definition(session_factory, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text('[mcp_servers.paused]\ncommand="example"\nenabled=false\n')
    app = _build_test_app(session_factory)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/v1/mcp-servers/import", json={"items": [{"source_cli": "codex", "name": "paused"}]}
        )
        assert res.status_code == 200
        assert res.json()["imported"][0]["enabled"] is False
    async with session_factory() as db:
        assert not await McpServerRepository(db).resolve_effective()


async def test_legacy_import_cannot_acknowledge_a_lost_argument_location(session_factory):
    async with session_factory() as db:
        row = await McpServerRepository(db).create(
            name="legacy", command="example", source="imported:codex", missing_secret_keys=["arg:--token"]
        )
        await db.commit()
        row_id = row.id
    app = _build_test_app(session_factory)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.patch(f"/api/v1/mcp-servers/{row_id}", json={"secret_env": {"arg:--token": "fixture"}})
        assert res.status_code == 422
        assert "重新导入" in res.json()["detail"]
        [visible] = (await client.get("/api/v1/mcp-servers")).json()["servers"]
        assert visible["needs_secrets"]


async def test_legacy_literal_is_hidden_on_read_and_encrypted_on_editor_save(session_factory, tmp_path, monkeypatch):
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path))
    async with session_factory() as db:
        row = await McpServerRepository(db).create(name="example", command="sample")
        row.args_json = ["--token=old-literal-value"]
        await db.commit()
    app = _build_test_app(session_factory)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        listing = await client.get("/api/v1/mcp-servers")
        assert "old-literal-value" not in listing.text
        [visible] = listing.json()["servers"]
        saved = await client.patch(
            f"/api/v1/mcp-servers/{visible['id']}", json={"args": visible["args"], "display_name": "changed"}
        )
        assert saved.status_code == 200
    async with session_factory() as db:
        repo = McpServerRepository(db)
        [stored] = await repo.list_rows()
        assert stored.args_json == ["--token=${TOKEN}"]
        assert stored.secret_env_json
        assert stored.secret_env_json["TOKEN"].startswith("enc:v1:")
        [resolved] = await repo.resolve_effective()
        assert resolved.args == ("--token=old-literal-value",)


@pytest.mark.parametrize(
    ("field", "reference", "removed"),
    [
        ("args", ["--token=${TOKEN}"], []),
        ("url", "https://docs.invalid/?token=${TOKEN}", "https://docs.invalid/"),
        ("env", {"ALIAS": "${TOKEN}"}, {}),
        ("headers", {"Authorization": "Bearer ${TOKEN}"}, {}),
    ],
)
async def test_clearing_referenced_launch_secret_restores_missing_state(
    session_factory, tmp_path, field, reference, removed
):
    definition = {"args": ["--token=${TOKEN}"], "command": "fixture"}
    if field in {"url", "headers"}:
        definition = {"url": "https://docs.invalid/?token=${TOKEN}", "transport": "http"}
    async with session_factory() as db:
        repo = McpServerRepository(db, data_root=tmp_path)
        row = await repo.create(
            name="docs", source="imported:claude_code", missing_secret_keys=["launch:TOKEN"], **definition
        )
        await repo.update(row, secret_env={"TOKEN": "value"})
        if field == "env":
            await repo.update(row, args=[], env=reference)
        elif field == "headers":
            await repo.update(row, url="https://docs.invalid/", headers=reference)
        assert not row.needs_secrets

        await repo.update(row, clear_secret_env_keys=["TOKEN"])
        assert row.needs_secrets
        assert row.missing_secret_keys_json == ["launch:TOKEN"]
        assert not await repo.resolve_effective(host_env={"TOKEN": "unrelated"})
        await repo.update(row, secret_env={"TOKEN": "replacement"})
        assert not row.needs_secrets
        assert len(await repo.resolve_effective()) == 1
        await repo.update(row, clear_secret_env_keys=["TOKEN"])
        await repo.update(row, **{field: removed})
        assert not row.needs_secrets
        assert len(await repo.resolve_effective()) == 1


async def test_editor_header_with_default_reaches_claude(session_factory, tmp_path, monkeypatch):
    from tests.unit.server.agent_runtime.test_claude_code_process_env import _spawned_call

    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path / "data"))
    template = "Bearer ${MCP_TOKEN:-offline}"
    protected = "${MCP_TOKEN:-sk-fixture-default}"
    literal = "literal-${MCP_TOKEN:-offline}"
    transport = httpx2.ASGITransport(app=_build_test_app(session_factory))
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/api/v1/mcp-servers",
            json={
                "name": "docs",
                "transport": "http",
                "url": "https://docs.invalid",
                "headers": {"Authorization": template},
            },
        )
        assert res.status_code == 201
        other = await client.post(
            "/api/v1/mcp-servers",
            json={
                "name": "private",
                "transport": "http",
                "url": "https://private.invalid",
                "headers": {"X-Token": protected},
                "secret_headers": {"X-Literal": literal},
            },
        )
        assert other.status_code == 201
        assert protected not in other.text
        assert literal not in other.text
        listing = (await client.get("/api/v1/mcp-servers")).json()
        assert template not in json.dumps(listing)
        assert listing["servers"][0]["headers"] == {}
        assert listing["servers"][0]["secret_header_keys"] == ["Authorization"]
        assert listing["effective"][0]["secret_header_keys"] == ["Authorization"]
    async with session_factory() as db:
        row = await db.get(McpServer, other.json()["id"])
        assert row.secret_headers_json["X-Token"].startswith("enc:v1:")
        assert row.secret_headers_json["X-Literal"].startswith("enc:v1:")
        docs, private = await McpServerRepository(db).resolve_effective(host_env={"MCP_TOKEN": "fixture"})
    assert private.headers == {"X-Token": "fixture", "X-Literal": literal}
    assert docs.headers == {"Authorization": "Bearer fixture"}
    connection = Agent(id=9, display_name="Claude", source_kind="oauth")
    _, env, config = await _spawned_call(monkeypatch, tmp_path, connection, {}, mcp_servers=(docs, private))
    reference = config["mcpServers"]["docs"]["headers"]["Authorization"]
    assert env[reference[2:-1]] == "Bearer fixture"
    assert "private" not in config["mcpServers"]


@pytest.mark.skipif(sys.platform not in {"linux", "darwin", "win32"}, reason="unsupported installers")
async def test_cli_jobs_start_poll_cancel_and_conflict(session_factory, tmp_path, monkeypatch):
    async def stall(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr("server.agent_runtime.cli_installer._run", stall)
    monkeypatch.delenv("ARCREEL_CODEX_CLI_PATH", raising=False)
    monkeypatch.delenv("ARCREEL_PI_CLI_PATH", raising=False)
    monkeypatch.setenv("ARCREEL_PI_BUNDLED_PATH", sys.executable)
    monkeypatch.setattr("server.agent_runtime.cli_installer.platform.machine", lambda: "arm64")
    manager = CliLifecycleManager(data_root=tmp_path)
    app = _build_test_app(session_factory, cli_manager=manager)
    base = "/api/v1/agent/cli"
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        pi = await client.post(f"{base}/pi/jobs/update")
        assert pi.status_code == 202
        assert (await client.delete(f"{base}/pi/jobs/{pi.json()['id']}")).json()["phase"] == "cancelled"
        saved = await client.put(f"{base}/pi/path", json={"cli_path": sys.executable})
        assert saved.json()["can_install"] is False
        manual = await client.post(f"{base}/pi/jobs/update")
        assert manual.status_code == 422
        assert "手动安装" in manual.json()["detail"]
        assert (await client.post(f"{base}/unknown/jobs/install")).status_code == 404
        response = await client.post(f"{base}/codex/jobs/install")
        if sys.platform == "win32":
            assert response.status_code == 422
            return
        assert response.status_code == 202
        job = response.json()
        assert job["action"] == "install"
        assert (await client.post(f"{base}/codex/jobs/update")).status_code == 409
        assert (await client.get(f"{base}/codex/job")).json() == job
        cancelled = await client.delete(f"{base}/codex/jobs/{job['id']}")
        assert cancelled.json()["phase"] == "cancelled"
        assert (await client.get(f"{base}/codex/job")).json()["phase"] == "cancelled"


async def test_overwrite_import_reports_only_persisted_same_name_server(session_factory, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / ".claude.json").write_text(json.dumps({"mcpServers": {"docs": {"command": "first"}}}))
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text('[mcp_servers.docs]\ncommand="last"\n')
    transport = httpx2.ASGITransport(app=_build_test_app(session_factory))
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        items = [{"source_cli": source, "name": "docs"} for source in ("claude_code", "codex")]
        imported = await client.post("/api/v1/mcp-servers/import", json={"items": items, "overwrite": True})
        persisted = await client.get("/api/v1/mcp-servers")
    assert imported.status_code == 200
    assert persisted.status_code == 200
    [server] = persisted.json()["servers"]
    [reported] = imported.json()["imported"]
    assert reported["id"] == server["id"]
    assert reported["name"] == server["name"] == "docs"
    assert reported["source"] == server["source"] == "imported:codex"
    assert reported["command"] == server["command"] == "last"
    assert imported.json()["skipped"] == ["docs"]
