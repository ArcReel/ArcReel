"""Unit tests for CliLifecycleManager status probing and explicit path helpers."""

import os
from pathlib import Path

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

    async def fetch(kind):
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
