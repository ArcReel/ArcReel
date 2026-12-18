"""Unit tests for CliLifecycleManager status probing and explicit path helpers."""

import os
from pathlib import Path

from server.agent_runtime.cli_manager import CliLifecycleManager, get_explicit_cli_paths_from_settings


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
