"""Unit tests for CliLifecycleManager status probing and explicit path helpers."""

import os
from pathlib import Path
from time import monotonic
from unittest.mock import AsyncMock

from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime.cli_manager import CliLifecycleManager, get_explicit_cli_paths_from_settings
from server.agent_runtime.cli_updates import CliUpdateChecker


def _make_exec(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho 2.0.0\n", encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o755)
    return path


async def test_cli_manager_probes_explicit_path_and_version(tmp_path: Path) -> None:
    bin_path = _make_exec(tmp_path / "bin" / "codex")

    async def fake_probe(executable_path: str, version_args: tuple[str, ...], *, engine_kind: str) -> str | None:
        assert executable_path == str(bin_path)
        assert version_args == ("--version",)
        assert engine_kind == "codex"
        return "codex-cli 0.99.0"

    manager = CliLifecycleManager(data_root=tmp_path / "data", version_probe=fake_probe)
    status = await manager.get_engine_status("codex", explicit_path=str(bin_path))

    assert status.installed is True
    assert status.resolved_source == "explicit"
    assert status.resolved_path == str(bin_path)
    assert status.version == "codex-cli 0.99.0"


async def test_checks_only_installed_engines_and_reuses_latest_for_local_status(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCREEL_PI_CLI_PATH", raising=False)
    pi = _make_exec(DataRootLayout(tmp_path).cli_bin_dir / ("pi.exe" if os.name == "nt" else "pi"))
    missing = str(tmp_path / "missing")
    paths = {"claude_code": missing, "codex": missing, "acp": missing}
    calls = []

    async def fetch(kind, proxy_prefix):
        calls.append(kind)
        return "1.10.0"

    async def probe(*args, **kwargs):
        return "1.9.0"

    manager = CliLifecycleManager(
        data_root=tmp_path, version_probe=probe, update_checker=CliUpdateChecker(fetcher=fetch)
    )
    before = await manager.get_engine_status("pi")
    assert before.resolved_source == "managed"
    assert before.node_available is None
    assert before.update_status == "unknown"
    assert calls == []
    statuses = await manager.check_updates(explicit_paths=paths, in_use_engines={"pi", "codex"})
    result = {s.engine_kind: s for s in statuses}
    assert result["pi"].in_use
    assert result["codex"].in_use
    assert not result["acp"].in_use
    assert result["codex"].update_status == "unknown"
    assert result["pi"].update_status == "update_available"
    assert result["pi"].latest_version == "1.10.0"
    assert result["pi"].checked_at
    assert await manager.get_engine_status("pi", in_use=True) == result["pi"]
    explicit = await manager.get_engine_status("pi", explicit_path=str(pi))
    assert explicit.node_available is not None
    assert not explicit.can_install
    assert calls == ["pi"]


def test_get_explicit_cli_paths_from_settings_extracts_non_empty_entries() -> None:
    extracted = get_explicit_cli_paths_from_settings(
        {
            "agent_cli_path_claude_code": " /usr/local/bin/claude ",
            "agent_cli_path_codex": "   ",
            "agent_cli_path_pi": "/opt/pi/pi",
        }
    )
    assert extracted == {
        "claude_code": "/usr/local/bin/claude",
        "pi": "/opt/pi/pi",
    }


async def test_pi_bundle_is_updatable_and_superseded_only_by_managed_or_explicit(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCREEL_PI_CLI_PATH", raising=False)
    monkeypatch.setattr("server.agent_runtime.cli_manager.supports_install", lambda kind: True)
    name = "pi.exe" if os.name == "nt" else "pi"
    bundle = _make_exec(tmp_path / "bundle" / name)
    user = _make_exec(tmp_path / "bin" / name)
    monkeypatch.setenv("PATH", str(user.parent))
    monkeypatch.setenv("ARCREEL_PI_BUNDLED_PATH", str(bundle))

    async def probe(*args, **kwargs):
        return "1.0"

    manager = CliLifecycleManager(data_root=tmp_path, version_probe=probe)
    status = await manager.get_engine_status("pi")
    assert (status.resolved_source, status.resolved_path, status.can_install) == ("bundled", str(bundle), True)
    assert status.node_available is None
    managed = _make_exec(DataRootLayout(tmp_path).cli_bin_dir / name)
    status = await manager.get_engine_status("pi")
    assert (status.resolved_source, status.resolved_path, status.can_install) == ("managed", str(managed), True)
    monkeypatch.setenv("ARCREEL_PI_CLI_PATH", str(user))
    status = await manager.get_engine_status("pi")
    assert (status.resolved_source, status.resolved_path, status.can_install) == ("explicit", str(user), False)


async def test_windows_npm_shim_version_and_literal_session_arguments(tmp_path, monkeypatch):
    import asyncio

    from server.agent_runtime.drivers.base import spawn_cli
    from tests.unit.server.agent_runtime.cli_process_support import CliProcess

    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.delenv("ARCREEL_CODEX_CLI_PATH", raising=False)
    npm = tmp_path / "npm tools"
    shim = _make_exec(npm / "codex.bat")
    shim.write_text(r'@node "%~dp0\node_modules\@openai\codex\bin\codex.js" %*')
    script = _make_exec(npm / "node_modules/@openai/codex/bin/codex.js")
    node = _make_exec(npm / "node.exe")
    monkeypatch.setenv("PATH", str(npm))
    calls = []

    async def spawn(*argv, **options):
        calls.append(argv)
        proc = CliProcess(argv)
        proc.stdout.feed_data(b"codex-cli 1.0\n")
        proc.exit(0)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    manager = CliLifecycleManager(data_root=tmp_path)
    status = await manager.get_engine_status("codex")
    assert status.resolved_path == str(shim)
    assert status.manual_install_hint == "npm install -g @openai/codex"
    assert status.version == "codex-cli 1.0"
    literal = 'a" & echo %PATH% | literal'
    await spawn_cli(status.resolved_path, "app-server", literal, engine="codex")
    assert calls == [(str(node), str(script), "--version"), (str(node), str(script), "app-server", literal)]
    shim.unlink()
    for kind in ("claude_code", "codex", "acp"):
        assert "install.ps1" in (await manager.get_engine_status(kind)).manual_install_hint


async def test_cli_version_cache_hits_invalidates_on_stat_change_and_skips_failures(tmp_path: Path) -> None:
    bin_path = _make_exec(tmp_path / "bin" / "claude")
    probe_results: list[str | Exception | None] = [
        None,
        RuntimeError("probe timeout"),
        "2.0.0",
        "2.1.0-upgraded",
        "2.1.1-mtime-bump",
    ]
    probe_calls = 0

    async def probe(executable_path: str, version_args: tuple[str, ...], *, engine_kind: str) -> str | None:
        nonlocal probe_calls
        result = probe_results[probe_calls]
        probe_calls += 1
        if isinstance(result, Exception):
            raise result
        return result

    manager = CliLifecycleManager(data_root=tmp_path / "data", version_probe=probe)

    # Failed probe returning None must NOT be cached.
    first = await manager.get_engine_status("claude_code", explicit_path=str(bin_path))
    assert first.version is None
    assert probe_calls == 1

    # Raised error must NOT be cached.
    import pytest

    with pytest.raises(RuntimeError, match="probe timeout"):
        await manager.get_engine_status("claude_code", explicit_path=str(bin_path))
    assert probe_calls == 2

    # First successful probe caches version; repeated call hits cache without re-probing.
    ok1 = await manager.get_engine_status("claude_code", explicit_path=str(bin_path))
    ok2 = await manager.get_engine_status("claude_code", explicit_path=str(bin_path))
    assert ok1.version == "2.0.0"
    assert ok2.version == "2.0.0"
    assert probe_calls == 3

    # Binary replacement changing file size automatically invalidates cache.
    st = bin_path.stat()
    bin_path.write_text("#!/bin/sh\necho 2.1.0-upgraded-binary-content\n", encoding="utf-8")
    os.utime(bin_path, ns=(st.st_atime_ns, st.st_mtime_ns))
    upgraded = await manager.get_engine_status("claude_code", explicit_path=str(bin_path))
    upgraded_cached = await manager.get_engine_status("claude_code", explicit_path=str(bin_path))
    assert upgraded.version == "2.1.0-upgraded"
    assert upgraded_cached.version == "2.1.0-upgraded"
    assert probe_calls == 4

    # Same file size with bumped mtime_ns also invalidates cache.
    st = bin_path.stat()
    os.utime(bin_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    bumped = await manager.get_engine_status("claude_code", explicit_path=str(bin_path))
    assert bumped.version == "2.1.1-mtime-bump"
    assert probe_calls == 5


async def test_unchanged_wrapper_version_refreshes_on_force_and_expiry(tmp_path, monkeypatch):
    monkeypatch.setattr("server.agent_runtime.cli_manager.MANAGED_ENGINE_KINDS", ("codex",))
    paths = {"codex": str(_make_exec(tmp_path / "codex"))}
    checker = CliUpdateChecker(fetcher=AsyncMock(return_value="3.0"))
    probe = AsyncMock(side_effect=["1.0", "2.0", "3.0"])
    manager = CliLifecycleManager(data_root=tmp_path, version_probe=probe, update_checker=checker)

    async def version(force=False):
        (status,) = await manager.check_updates(explicit_paths=paths, force=force)
        return status.version

    assert await version() == "1.0"
    assert await version(force=True) == "2.0"
    assert await version() == "2.0"
    monkeypatch.setattr("server.agent_runtime.cli_manager.monotonic", lambda: monotonic() + 61)
    assert await version() == "3.0"


async def test_probe_invalidated_in_flight_cannot_repopulate_cache(tmp_path):
    path = str(_make_exec(tmp_path / "codex"))
    versions = iter(["1.0", "2.0"])

    async def probe(*args, engine_kind: str, **kwargs) -> str:
        version = next(versions)
        if version == "1.0":
            manager._invalidate_version_cache(engine_kind)
            await manager.get_engine_status(engine_kind, explicit_path=path)
        return version

    manager = CliLifecycleManager(data_root=tmp_path, version_probe=probe)
    await manager.get_engine_status("codex", explicit_path=path)
    assert (await manager.get_engine_status("codex", explicit_path=path)).version == "2.0"


async def test_cli_version_cache_bounded_and_cleared_after_install_job(tmp_path: Path, monkeypatch) -> None:
    from server.agent_runtime import cli_manager as cli_manager_mod

    probe_calls = 0

    async def probe(executable_path: str, version_args: tuple[str, ...], *, engine_kind: str) -> str | None:
        nonlocal probe_calls
        probe_calls += 1
        return f"v{probe_calls}"

    manager = CliLifecycleManager(data_root=tmp_path / "data", version_probe=probe)
    limit = cli_manager_mod._VERSION_CACHE_MAX

    # Exceed cache bound: oldest entry gets evicted, total stays <= limit.
    paths = [_make_exec(tmp_path / "bins" / f"codex-{i}") for i in range(limit + 3)]
    for path in paths:
        await manager.get_engine_status("codex", explicit_path=str(path))
    assert len(manager._version_cache) == limit
    await manager.get_engine_status("codex", explicit_path=str(paths[-1]))
    assert probe_calls == len(paths)
    await manager.get_engine_status("codex", explicit_path=str(paths[0]))
    assert probe_calls == len(paths) + 1

    # Job completion invalidates cached entries for that engine.
    async def fake_install(layout, engine, job, *, proxy_prefix=""):
        assert proxy_prefix == "https://ghproxy.example"
        job.phase = "completed"

    monkeypatch.setattr(cli_manager_mod, "supports_install", lambda engine: True)
    monkeypatch.setattr(cli_manager_mod, "install_cli", fake_install)
    pi_bin = _make_exec(tmp_path / "pi-bin")
    before = await manager.get_engine_status("pi", explicit_path=str(pi_bin))
    assert before.version == f"v{probe_calls}"
    before_calls = probe_calls

    job = manager.start_job("pi", "update", proxy_prefix="https://ghproxy.example")
    assert job is not None
    await manager._tasks["pi"]

    after = await manager.get_engine_status("pi", explicit_path=str(pi_bin))
    assert probe_calls == before_calls + 1
    assert after.version == f"v{probe_calls}"
