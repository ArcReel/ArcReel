import sys

import pytest

from lib.agent.cli_lifecycle import resolve_cli_executable
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime import cli_installer


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.delenv("ARCREEL_PI_CLI_PATH", raising=False)


@pytest.mark.parametrize(("machine", "arch"), [("AMD64", "x64"), ("ARM64", "arm64"), ("x86", None)])
def test_only_native_pi_is_installable(windows, monkeypatch, machine, arch):
    monkeypatch.setattr("platform.machine", lambda: machine)
    assert cli_installer.supports_install("pi") is bool(arch)
    assert cli_installer._pi_asset_name() == (f"pi-windows-{arch}.zip" if arch else None)
    for engine in ("claude_code", "codex", "acp"):
        assert not cli_installer.supports_install(engine)


def test_windows_pi_pointer_cannot_leave_managed_directory(windows, tmp_path):
    layout = DataRootLayout(tmp_path)
    parent = layout.managed_cli_dir / "pi"
    parent.mkdir(parents=True)
    outside = tmp_path / "outside" / "pkg" / "pi.exe"
    outside.parent.mkdir(parents=True)
    outside.touch()
    (parent / "current").write_text(str(outside.parent.parent))
    bundle = tmp_path / "pi.exe"
    bundle.touch()
    assert (
        resolve_cli_executable("pi", data_root=tmp_path, env={"ARCREEL_PI_BUNDLED_PATH": str(bundle)}).source
        == "bundled"
    )
