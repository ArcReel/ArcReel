import asyncio
import hashlib
import os
import shlex

import pytest

from lib.agent import cli_lifecycle
from lib.agent.cli_lifecycle import ManagedReleaseArtifact
from lib.config.repository import SystemSettingRepository
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.driver import EngineSessionSpec
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.agent_runtime.process_env import build_claude_cli_env, build_third_party_mcp_env
from tests.fakes import bind_session_factory
from tests.unit.server.agent_runtime.cli_process_support import CliProcess, stub_cli_spawn


@pytest.mark.skipif(os.name == "nt", reason="POSIX env shebang")
async def test_login_shell_node_available_to_claude_version_probe(tmp_path, monkeypatch):
    service = tmp_path / "service"
    login = tmp_path / "login"
    service.mkdir()
    login.mkdir()
    cli = login / "claude"
    cli.write_text("#!/usr/bin/env node\n")
    node = login / "node"
    node.write_text("#!/bin/sh\necho 'fixture version'\n")
    cli.chmod(0o755)
    node.chmod(0o755)
    shell = tmp_path / "login-shell"
    login_path = os.pathsep.join(map(str, [login, service, login]))
    shell.write_text(f"#!/bin/sh\nprintf '%s' {shlex.quote(login_path)}\n")
    shell.chmod(0o755)
    try:
        with monkeypatch.context() as host:
            host.setenv("SHELL", str(shell))
            host.setenv("PATH", str(service))
            host.delenv("ARCREEL_CLAUDE_CLI_PATH", raising=False)
            await asyncio.to_thread(cli_lifecycle.get_login_shell_path, force_refresh=True)

            status = await CliLifecycleManager(data_root=tmp_path / "data").get_engine_status("claude_code")
            assert status.resolved_path == str(cli)
            assert status.version == "fixture version"
            assert build_claude_cli_env()["PATH"].split(os.pathsep) == [str(service), str(login)]
            assert build_third_party_mcp_env()["PATH"] == str(service)
    finally:
        await asyncio.to_thread(cli_lifecycle.get_login_shell_path, force_refresh=True)


@pytest.mark.parametrize("pin", ["instance", "connection"])
@pytest.mark.parametrize("prune_on", ["install", "release"])
async def test_saved_managed_path_survives_pruning(tmp_path, monkeypatch, session_factory, pin, prune_on):
    bind_session_factory(monkeypatch, session_factory)
    monkeypatch.delenv("ARCREEL_CLAUDE_CLI_PATH", raising=False)
    payload = b"fixture binary"
    engine = "claude_code"
    setting = "agent_cli_path_claude_code"

    installed = asyncio.Event()

    async def manifest(engine_kind, version):
        asyncio.current_task().add_done_callback(lambda _: installed.set())
        return ManagedReleaseArtifact(
            engine_kind=engine_kind,
            version=version,
            url="https://example.invalid/cli",
            sha256=hashlib.sha256(payload).hexdigest(),
            binary_name="claude",
        )

    data_root = tmp_path / "data"
    project_cwd = data_root / "projects" / "p"
    project_cwd.mkdir(parents=True)
    manager = CliLifecycleManager(
        data_root=data_root, manifest_fetcher=manifest, artifact_downloader=lambda url, path: path.write_bytes(payload)
    )

    async def install(version):
        installed.clear()
        job = await manager.start_managed_install(engine, version=version)
        async with asyncio.timeout(5):
            await installed.wait()
        assert job.status == "completed", job.diagnostic
        return manager.resolve(engine).executable_path

    old = await install("A")
    connection_id: int | None = None
    async with session_factory() as db:
        if pin == "instance":
            await SystemSettingRepository(db).set(setting, old)
        else:
            connection = await AgentConnectionRepository(db).create(display_name="pinned", cli_path=old)
            connection_id = connection.id
        await db.commit()

    async def spawn(*args, **kwargs):
        return CliProcess(args)

    stub_cli_spawn(monkeypatch, spawn)
    driver = ClaudeCodeDriver(cli_manager=manager)
    spec = EngineSessionSpec(
        session_id="s",
        project_name="p",
        data_root=data_root,
        project_cwd=project_cwd,
        user_id="u",
        explicit_cli_path=old,
    )
    leased = await driver.open_session(spec) if prune_on == "release" else None
    if leased is not None:
        await leased.start()

    current = await install("B")
    if leased is not None:
        await leased.close()
    assert manager.resolve(engine, explicit_path=old).executable_path == old
    assert current != old
    assert manager.resolve(engine).managed_version == "B"

    handle = await driver.open_session(spec)
    await handle.start()
    try:
        async with session_factory() as db:
            if pin == "instance":
                await SystemSettingRepository(db).delete(setting)
            else:
                assert connection_id is not None
                await AgentConnectionRepository(db).update(connection_id, cli_path=None)
            await db.commit()
        assert manager.resolve(engine, explicit_path=old).executable_path == old
    finally:
        await handle.close()
    assert manager.resolve(engine, explicit_path=old).executable_path is None
    assert manager.resolve(engine).executable_path == current
