"""Unit tests for Agent CLI resolution and literal argv validation."""

import os
from pathlib import Path

import pytest

from lib.agent.cli_lifecycle import (
    CliPathInvalidError,
    resolve_cli_executable,
    validate_explicit_cli_path,
    validate_literal_argv,
    windows_npm_command,
)


def _make_exec(path: Path, content: str = "#!/bin/sh\necho 1.0.0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o755)
    return path


def test_resolve_cli_executable_prefers_explicit_then_env_then_path(tmp_path: Path) -> None:
    path_dir = tmp_path / "bin"
    path_bin = _make_exec(path_dir / "claude")
    env_bin = _make_exec(tmp_path / "env" / "claude")
    explicit_bin = _make_exec(tmp_path / "explicit" / "claude")

    from_path = resolve_cli_executable(
        "claude_code",
        search_path=str(path_dir),
        home_dir=tmp_path / "empty-home",
        include_login_shell=False,
        env={},
    )
    assert from_path.source == "path"
    assert from_path.executable_path == str(path_bin)

    from_env = resolve_cli_executable(
        "claude_code",
        search_path=str(path_dir),
        home_dir=tmp_path / "empty-home",
        include_login_shell=False,
        env={"ARCREEL_CLAUDE_CLI_PATH": str(env_bin)},
    )
    assert from_env.source == "explicit"
    assert from_env.executable_path == str(env_bin)

    from_explicit = resolve_cli_executable(
        "claude_code",
        explicit_path=str(explicit_bin),
        search_path=str(path_dir),
        home_dir=tmp_path / "empty-home",
        include_login_shell=False,
        env={"ARCREEL_CLAUDE_CLI_PATH": str(env_bin)},
    )
    assert from_explicit.source == "explicit"
    assert from_explicit.executable_path == str(explicit_bin)


def test_resolve_cli_executable_returns_none_when_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lib.agent.cli_lifecycle._standard_fallback_bin_dirs", lambda _home, _env, _engine: ())
    missing = resolve_cli_executable(
        "codex",
        search_path=str(tmp_path / "empty-bin"),
        home_dir=tmp_path / "empty-home",
        include_login_shell=False,
        env={},
    )
    assert missing.source == "none"
    assert missing.executable_path is None


def test_validate_explicit_cli_path_and_literal_argv(tmp_path: Path) -> None:
    tool = _make_exec(tmp_path / "tools" / "custom-acp")

    resolved_abs, real = validate_explicit_cli_path(str(tool))
    assert resolved_abs == tool.absolute()
    assert real == tool.resolve()

    with pytest.raises(CliPathInvalidError) as rel_err:
        validate_explicit_cli_path("relative/bin/claude")
    assert rel_err.value.message_key == "cli_path_absolute"

    with pytest.raises(CliPathInvalidError) as missing_err:
        validate_explicit_cli_path(str(tmp_path / "missing-cli"))
    assert missing_err.value.message_key == "cli_path_missing"

    exe, args = validate_literal_argv([str(tool), "--stdio", "$(literal)"], require_exists=True)
    assert exe == str(tool.absolute())
    assert args == ["--stdio", "$(literal)"]

    with pytest.raises(CliPathInvalidError):
        validate_literal_argv([])
    with pytest.raises(CliPathInvalidError):
        validate_literal_argv([str(tool), "bad\x00arg"])


def test_windows_npm_fallback_skips_unusable_shims_and_prefers_native(tmp_path, monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Windows")
    npm = tmp_path / "AppData/Roaming/npm"
    shim = _make_exec(
        npm / "pi.cmd", r'"%_prog%" "%dp0%\node_modules\@earendil-works\pi-coding-agent\dist\bundle\cli.js" %*'
    )
    _make_exec(npm / "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js")
    _make_exec(tmp_path / "bin/pi.bat", "@echo arbitrary batch script")
    options = {"search_path": str(tmp_path / "bin"), "home_dir": tmp_path, "env": {}}
    assert resolve_cli_executable("pi", **options).source == "none"
    _make_exec(tmp_path / "bin/node.exe")
    assert resolve_cli_executable("pi", **options).executable_path == str(shim)
    native = _make_exec(npm / "pi.exe")
    assert resolve_cli_executable("pi", **options).executable_path == str(native)


@pytest.mark.parametrize(
    ("engine", "relative"),
    [("codex", "Programs/OpenAI/Codex/bin/codex.exe"), ("acp", "agy/bin/agy.exe")],
)
def test_windows_finds_new_native_install_before_path_refresh(tmp_path, monkeypatch, engine, relative):
    monkeypatch.setattr("platform.system", lambda: "Windows")
    local = tmp_path / "Local Data"
    native = _make_exec(local / relative)
    options = {"env": {"LOCALAPPDATA": str(local)}, "home_dir": tmp_path, "search_path": str(tmp_path / "bin")}
    assert resolve_cli_executable(engine, **options).executable_path == str(native)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    _make_exec(tmp_path / "roaming/npm" / native.name)
    adapter = _make_exec(tmp_path / "AppData/Roaming/npm" / native.name)
    command, args = validate_literal_argv(
        [native.stem, "--stdio"], search_path=str(tmp_path / "bin"), home_dir=tmp_path, require_exists=True
    )
    assert (command, args) == (str(adapter), ["--stdio"])
    preferred = _make_exec(tmp_path / "bin" / native.name)
    assert resolve_cli_executable(engine, **options).executable_path == str(preferred)


def test_windows_local_npm_bin_shim_resolves_parent_relative_entry(tmp_path, monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Windows")
    node = _make_exec(tmp_path / "bin/node.exe")
    local_bin = tmp_path / "project/node_modules/.bin"
    shim = _make_exec(local_bin / "codex.cmd", r'"%_prog%" "%dp0%\..\@openai\codex\bin\codex.js" %*')
    entry = _make_exec(tmp_path / "project/node_modules/@openai/codex/bin/codex.js")

    assert windows_npm_command(shim, str(tmp_path / "bin")) == (str(node.absolute()), str(entry))
    resolved = resolve_cli_executable(
        "codex",
        explicit_path=str(shim),
        search_path=str(tmp_path / "bin"),
        home_dir=tmp_path,
        include_login_shell=False,
        env={},
    )
    assert resolved.source == "explicit"
    assert resolved.executable_path == str(shim)


def test_unknown_home_directory_is_an_invalid_cli_path() -> None:
    with pytest.raises(CliPathInvalidError):
        validate_explicit_cli_path("~arcreel:unknown-user/bin/cli")
