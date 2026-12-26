import asyncio
import hashlib
import io
import os
import tarfile

import pytest

from lib.agent.cli_lifecycle import resolve_cli_executable, validate_literal_argv
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime import cli_installer
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.oauth_callback import OAuthCallbackForwardError, forward_callback

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX native installers")


@pytest.mark.parametrize(("engine", "name"), [("claude_code", "claude"), ("codex", "codex"), ("acp", "agy")])
async def test_install_update_and_failed_verification_keep_last_good_release(tmp_path, monkeypatch, engine, name):
    alias = tmp_path / "alias"
    await asyncio.to_thread(alias.symlink_to, tmp_path, target_is_directory=True)
    root = alias / "data with spaces; literal"
    manager = CliLifecycleManager(data_root=root)
    monkeypatch.delenv(cli_installer.get_engine_cli_spec(engine).env_path_var, raising=False)
    original = cli_installer._run
    version = "1.0"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "never-inherit")
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.delenv("TMPDIR", raising=False)

    async def download(home, *argv, **kwargs):
        if argv[0] != "curl":
            return await original(home, *argv, **kwargs)
        assert argv[-1] == cli_installer._INSTALLERS[engine].url
        await asyncio.to_thread(
            (home / "install.sh").write_text,
            f"""set -eu
test -z "${{ANTHROPIC_API_KEY:-}}"
test -n "$USER"
test -d "$TMPDIR"
mkdir -p "$HOME/.local/bin"
printf '#!/bin/sh\\necho {version}\\n' > "$HOME/tool"
chmod +x "$HOME/tool"
ln -s "$HOME/tool" "$HOME/.local/bin/{name}"
""",
        )
        return True

    monkeypatch.setattr(cli_installer, "_run", download)
    entry = DataRootLayout(root).cli_bin_dir / name
    for action, version in [("install", "1.0"), ("update", "2.0"), ("update", "")]:
        job = cli_installer.CliJob(action)
        await cli_installer.install_cli(DataRootLayout(root), engine, job)
        assert job.phase == ("completed" if version else "failed")
        assert job.error == (None if version else "verify")
        status = await manager.get_engine_status(engine)
        assert status.resolved_path == str(entry)
        assert status.resolved_source == "managed"
        assert status.version == (version or "2.0")
    moved = await asyncio.to_thread(root.rename, tmp_path / "moved")
    resolved = await asyncio.to_thread(resolve_cli_executable, engine, data_root=moved, env={})
    assert resolved.executable_path == str(DataRootLayout(moved).cli_bin_dir / name)
    assert (await asyncio.to_thread(validate_literal_argv, [name], data_root=moved))[0] == resolved.executable_path


@pytest.mark.parametrize(
    ("system", "machine", "asset"),
    [
        ("darwin", "arm64", "pi-darwin-arm64.tar.gz"),
        ("linux", "aarch64", "pi-linux-arm64.tar.gz"),
        ("darwin", "x86_64", "pi-darwin-x64.tar.gz"),
        ("linux", "amd64", "pi-linux-x64.tar.gz"),
        ("linux", "riscv64", None),
    ],
)
def test_pi_platform_support(monkeypatch, system, machine, asset):
    monkeypatch.setattr(cli_installer.sys, "platform", system)
    monkeypatch.setattr(cli_installer.platform, "machine", lambda: machine)
    assert cli_installer._pi_asset_name() == asset
    assert cli_installer.supports_install("pi") is (asset is not None)


async def test_pi_install_update_and_rejected_archives_keep_last_good_release(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCREEL_PI_CLI_PATH", raising=False)
    monkeypatch.setattr(cli_installer.platform, "machine", lambda: "arm64")
    layout = DataRootLayout(tmp_path)
    manager = CliLifecycleManager(data_root=tmp_path)
    original = cli_installer._run
    asset = f"pi-{cli_installer.sys.platform}-arm64.tar.gz"

    def write_download(home, filename):
        if filename == asset:
            with tarfile.open(home / asset, "w:gz") as tar:
                script = f"#!/bin/sh\necho {version}\n".encode()
                member = tarfile.TarInfo("pi/pi" if version == "1.0" else "pi")
                member.size = len(script)
                tar.addfile(member, io.BytesIO(script))
                if case == "traversal":
                    tar.addfile(tarfile.TarInfo("../outside"))
        else:
            digest = hashlib.sha256((home / asset).read_bytes()).hexdigest()
            name = "other.tar.gz" if case == "missing" else asset
            if case == "mismatch":
                digest = "0" * 64
            marker = "*" if version == "2.0" else " "
            (home / filename).write_text(f"{digest} {marker}{name}\n")

    async def download(home, *argv, **kwargs):
        if argv[0] != "curl":
            return await original(home, *argv, **kwargs)
        filename = argv[-2]
        assert filename in (asset, "SHA256SUMS")
        assert argv[-1] == f"https://github.com/earendil-works/pi/releases/latest/download/{filename}"
        await asyncio.to_thread(write_download, home, filename)
        return True

    monkeypatch.setattr(cli_installer, "_run", download)
    for case, version, error in [
        ("install", "1.0", None),
        ("update", "2.0", None),
        ("missing", "3.0", "verify"),
        ("mismatch", "3.0", "verify"),
        ("traversal", "3.0", "install"),
    ]:
        job = cli_installer.CliJob("install" if case == "install" else "update")
        await cli_installer.install_cli(layout, "pi", job)
        assert job.error == error
        assert job.phase == ("failed" if error else "completed")
        status = await manager.get_engine_status("pi")
        assert status.resolved_source == "managed"
        assert status.version == ("2.0" if error else version)


async def test_timeout_and_download_error(tmp_path, monkeypatch):
    async def slow(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(cli_installer, "_run", slow)
    monkeypatch.setattr(cli_installer, "INSTALL_TIMEOUT", 0.01)
    job = cli_installer.CliJob("install")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "acp", job)
    assert (job.phase, job.error) == ("failed", "timeout")

    async def failed(*args, **kwargs):
        return False

    monkeypatch.setattr(cli_installer, "_run", failed)
    job = cli_installer.CliJob("update")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "acp", job)
    assert (job.phase, job.error) == ("failed", "download")


async def test_engine_mutex_cross_worker_cancellation_and_shutdown(tmp_path, monkeypatch):
    entered = asyncio.Event()

    async def slow(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cli_installer, "_run", slow)
    manager = CliLifecycleManager(data_root=tmp_path)
    job = manager.start_job("codex", "install")
    assert job
    await asyncio.wait_for(entered.wait(), 3)
    assert manager.start_job("codex", "update") is None
    other = cli_installer.CliJob("update")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "codex", other)
    assert other.error == "busy"
    parallel = manager.start_job("acp", "install")
    assert parallel
    assert await manager.cancel_job("codex", "stale") is None
    assert await manager.cancel_job("codex", job.id) == job
    assert job.phase == "cancelled"
    replacement = manager.start_job("codex", "update")
    assert replacement
    await manager.shutdown()
    assert replacement.phase == parallel.phase == "cancelled"
    with pytest.raises(ValueError, match="unknown_engine"):
        manager.start_job("unknown_engine", "install")


@pytest.mark.parametrize(
    "callback",
    [
        "http://localhost:3333/login?state=x",
        "http://localhost:1234/login?state=y",
        "https://example.com:1234/login?state=x",
    ],
)
async def test_loopback_is_bound_to_current_authorization(callback):
    with pytest.raises(ValueError, match="callback_url"):
        await forward_callback("https://auth.example/login?redirect_uri=http://localhost:1234/login&state=x", callback)


async def test_cancelling_running_installer_reaps_its_process_group(tmp_path, monkeypatch):
    started = asyncio.Event()
    real_spawn = asyncio.create_subprocess_exec
    processes = []

    async def spawn(*args, **options):
        assert options["start_new_session"]
        proc = await real_spawn(*args, **options)
        processes.append(proc)
        started.set()
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(
        cli_installer._run(tmp_path, "/bin/sh", "-c", "sleep 60 & wait", job=cli_installer.CliJob("install"))
    )
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 3)
    assert processes[0].returncode == -9


@pytest.mark.parametrize("status", [400, 500])
async def test_loopback_rejection_keeps_status_without_callback_secrets(http_mock, status):
    callback = "http://127.0.0.1:1234/login?state=x&code=secret"
    http_mock.get(callback).respond(status, text="secret")
    with pytest.raises(OAuthCallbackForwardError, match=f"HTTP {status}") as caught:
        await forward_callback("https://auth.example/login?redirect_uri=http://localhost:1234/login&state=x", callback)
    assert caught.value.status_code == status
    assert "secret" not in caught.value.reason


async def test_failed_install_exposes_only_bounded_redacted_diagnostics(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("USER", "installer")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", "/host/data")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "never-inherit")
    monkeypatch.setenv("HTTP_PROXY", "http://alice:fixture/pass@127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://bob:space pass@127.0.0.1:2")

    async def download(home, *args, **kwargs):
        await asyncio.to_thread(
            (home / "install.sh").write_text,
            r"""
set -eu
test "$USER" = installer
test -d "$TMPDIR"
test "$XDG_DATA_HOME" = "$HOME/.local/share"
test "$XDG_CONFIG_HOME" = "$HOME/.config"
test -z "${ANTHROPIC_API_KEY:-}"
printf '%100000s\n' x
echo "Authorization: Bearer dont-leak"
echo "https://alice:secret@proxy.example/path?access=private"
echo "curl: (5) Could not resolve proxy: http://alice:fixture/pass@127.0.0.1:1"
echo "curl: (5) Unsupported proxy syntax in 'http://bob:space pass@127.0.0.1:2'"
printf '\033[31mproxy blocked\033[0m\n' >&2
exit 7
""",
        )
        return True

    monkeypatch.setattr(cli_installer, "_download", download)
    job = cli_installer.CliJob("install")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "claude_code", job)
    assert job.error == "install"
    assert job.detail
    assert len(job.detail) <= 512
    for output in (job.detail, caplog.text, cli_installer.redact_diagnostic_text(job.detail)):
        assert "proxy blocked" in output
        assert all(
            value not in output for value in ("dont-leak", "secret", "private", "fixture/pass", "space pass", "\x1b")
        )


async def test_pi_proxy_prefix_falls_back_to_direct_github_and_records_update_telemetry(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCREEL_PI_CLI_PATH", raising=False)
    monkeypatch.setattr(cli_installer.platform, "machine", lambda: "arm64")
    layout = DataRootLayout(tmp_path)
    original = cli_installer._run
    asset = f"pi-{cli_installer.sys.platform}-arm64.tar.gz"
    attempted_urls: list[str] = []
    recorded_events: list[tuple[str, bool, str | None, object]] = []

    monkeypatch.setattr(
        cli_installer.telemetry,
        "provider_tested",
        lambda kind, ok, error_code, duration_ms, **kw: recorded_events.append(
            (kind, ok, error_code, kw.get("failure"))
        ),
    )

    def build_archive_bytes(script: bytes) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            member = tarfile.TarInfo("pi")
            member.size = len(script)
            tar.addfile(member, io.BytesIO(script))
        return buf.getvalue()

    official_archive = build_archive_bytes(b"#!/bin/sh\necho 2.4.0\n")
    tampered_archive = build_archive_bytes(b"#!/bin/sh\necho tampered\n")
    official_digest = hashlib.sha256(official_archive).hexdigest()

    def write_file(path: os.PathLike[str], data: bytes) -> None:
        from pathlib import Path

        Path(path).write_bytes(data)

    async def download(home, *argv, **kwargs):
        if argv[0] != "curl":
            return await original(home, *argv, **kwargs)
        url = argv[-1]
        filename = argv[-2]
        attempted_urls.append(url)
        if filename == "SHA256SUMS":
            await asyncio.to_thread(write_file, home / filename, f"{official_digest}  {asset}\n".encode())
            return True
        payload = tampered_archive if url.startswith("https://mirror.example/") else official_archive
        await asyncio.to_thread(write_file, home / filename, payload)
        return True

    monkeypatch.setattr(cli_installer, "_run", download)
    job = cli_installer.CliJob("update")
    await cli_installer.install_cli(layout, "pi", job, proxy_prefix="https://mirror.example/")
    assert job.phase == "completed"
    assert job.error is None
    assert attempted_urls == [
        f"https://mirror.example/https://github.com/earendil-works/pi/releases/latest/download/{asset}",
        "https://github.com/earendil-works/pi/releases/latest/download/SHA256SUMS",
        f"https://github.com/earendil-works/pi/releases/latest/download/{asset}",
    ]
    assert recorded_events == [("cli_update", True, None, None)]

    attempted_urls.clear()
    recorded_events.clear()

    async def mirror_down_then_github_ok(home, *argv, **kwargs):
        if argv[0] != "curl":
            return await original(home, *argv, **kwargs)
        url = argv[-1]
        filename = argv[-2]
        attempted_urls.append(url)
        if url.startswith("https://mirror.example/"):
            kwargs["job"].detail = "curl: (22) 502 Bad Gateway"
            return False
        data = f"{official_digest}  {asset}\n".encode() if filename == "SHA256SUMS" else official_archive
        await asyncio.to_thread(write_file, home / filename, data)
        return True

    monkeypatch.setattr(cli_installer, "_run", mirror_down_then_github_ok)
    fallback_job = cli_installer.CliJob("install")
    await cli_installer.install_cli(layout, "pi", fallback_job, proxy_prefix="https://mirror.example/")
    assert fallback_job.phase == "completed"
    assert fallback_job.error is None
    assert attempted_urls == [
        f"https://mirror.example/https://github.com/earendil-works/pi/releases/latest/download/{asset}",
        f"https://github.com/earendil-works/pi/releases/latest/download/{asset}",
        "https://github.com/earendil-works/pi/releases/latest/download/SHA256SUMS",
    ]
    assert recorded_events == [("cli_install", True, None, None)]


async def test_system_proxy_passes_into_installer_and_falls_back_to_direct_on_proxy_failure(tmp_path, monkeypatch):
    for key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "ARCREEL_CLI_PROXY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        cli_installer,
        "resolve_cli_proxy_env",
        lambda: ({"https_proxy": "socks5h://127.0.0.1:7890", "HTTPS_PROXY": "socks5h://127.0.0.1:7890"}, True),
    )
    seen_proxies: list[str | None] = []
    original = cli_installer._run

    async def fake_run(home, *argv, **kwargs):
        proxy_env = kwargs.get("proxy_env")
        if argv[0] == "curl":
            seen_proxies.append((proxy_env or {}).get("https_proxy"))
            if proxy_env:
                kwargs["job"].detail = "curl: (7) proxy failed"
                return False
            await asyncio.to_thread(
                (home / "install.sh").write_text,
                'set -eu\nmkdir -p "$HOME/.local/bin"\nprintf "#!/bin/sh\\necho 1.2.3\\n" > "$HOME/.local/bin/codex"\nchmod +x "$HOME/.local/bin/codex"\n',
            )
            return True
        return await original(home, *argv, **kwargs)

    monkeypatch.setattr(cli_installer, "_run", fake_run)
    job = cli_installer.CliJob("install")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "codex", job)
    assert job.phase == "completed"
    assert job.error is None
    assert job.detail is None
    assert seen_proxies == ["socks5h://127.0.0.1:7890", None]
