"""Unit tests for three-layer Agent CLI lifecycle: priority, checksums, realpath ownership, and active leases."""

import hashlib
import os
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lib.agent.acp_registry import (
    ANTIGRAVITY_PRESET_ID,
    assert_acp_registry_install_allowed,
    get_acp_registry_entry,
)
from lib.agent.cli_lifecycle import (
    CliChecksumVerificationError,
    CliLeaseManager,
    CliLifecycleError,
    CliManualUpdateRequiredError,
    CliPathInvalidError,
    CliPathUnsafeError,
    ManagedReleaseArtifact,
    classify_install_channel,
    install_managed_artifact,
    list_managed_versions,
    read_managed_current,
    resolve_cli_executable,
    validate_executable_path_safety,
    validate_explicit_cli_path,
    validate_literal_argv,
)


def _make_executable(path: Path, payload: bytes = b"#!/bin/sh\necho ok\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    if os.name != "nt":
        os.chmod(path, 0o755)
    return path


def _install_fake_managed(
    data_root: Path, version: str, payload: bytes, *, leases: CliLeaseManager | None = None, **install_options
) -> Path:
    sha = hashlib.sha256(payload).hexdigest()
    artifact = ManagedReleaseArtifact(
        engine_kind="claude_code",
        version=version,
        url=f"https://example.invalid/claude/{version}",
        sha256=sha,
        archive_type="binary",
        binary_name="claude",
    )
    exec_path, receipt = install_managed_artifact(
        artifact,
        download_to=lambda _url, dest: dest.write_bytes(payload),
        data_root=data_root,
        leases=leases,
        **install_options,
    )
    assert receipt.version == version
    assert receipt.sha256 == sha
    return exec_path


def test_resolution_priority_explicit_over_managed_over_path(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    path_bin_dir = tmp_path / "path_bin"
    explicit_bin = _make_executable(tmp_path / "explicit" / "claude")
    path_bin = _make_executable(path_bin_dir / "claude")
    managed_bin = _install_fake_managed(data_root, "2.1.100", b"#!/bin/sh\necho managed\n")

    resolved_explicit = resolve_cli_executable(
        "claude_code",
        explicit_path=str(explicit_bin),
        data_root=data_root,
        search_path=str(path_bin_dir),
        home_dir=tmp_path / "empty-home",
        include_login_shell=False,
        env={},
    )
    assert resolved_explicit.source == "explicit"
    assert resolved_explicit.executable_path == str(explicit_bin.absolute())

    resolved_managed = resolve_cli_executable(
        "claude_code",
        explicit_path=None,
        data_root=data_root,
        search_path=str(path_bin_dir),
        home_dir=tmp_path / "empty-home",
        include_login_shell=False,
        env={},
    )
    assert resolved_managed.source == "managed"
    assert resolved_managed.managed_version == "2.1.100"
    assert resolved_managed.executable_path == str(managed_bin.resolve())

    resolved_path = resolve_cli_executable(
        "claude_code",
        explicit_path=None,
        data_root=tmp_path / "other-data",
        search_path=str(path_bin_dir),
        home_dir=tmp_path / "empty-home",
        include_login_shell=False,
        env={},
    )
    assert resolved_path.source == "path"
    assert resolved_path.executable_path == str(path_bin.absolute())


def test_checksum_failure_rejects_activation_and_preserves_existing_managed_version(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    v1_exec = _install_fake_managed(data_root, "2.1.100", b"valid-v1-binary")

    bad_artifact = ManagedReleaseArtifact(
        engine_kind="claude_code",
        version="2.1.200",
        url="https://example.invalid/claude/2.1.200",
        sha256="0" * 64,
        archive_type="binary",
        binary_name="claude",
    )
    with pytest.raises(CliChecksumVerificationError):
        install_managed_artifact(
            bad_artifact,
            download_to=lambda _url, dest: dest.write_bytes(b"corrupted-v2-binary"),
            data_root=data_root,
        )

    current = read_managed_current("claude_code", data_root=data_root)
    assert current is not None
    assert current[0] == "2.1.100"
    assert current[1] == v1_exec.resolve()
    assert list_managed_versions("claude_code", data_root=data_root) == ["2.1.100"]

    missing_sha = ManagedReleaseArtifact(
        engine_kind="claude_code",
        version="2.1.201",
        url="https://example.invalid/claude/2.1.201",
        sha256="",
        archive_type="binary",
        binary_name="claude",
    )
    with pytest.raises(CliChecksumVerificationError):
        install_managed_artifact(
            missing_sha,
            download_to=lambda _url, dest: dest.write_bytes(b"unverified"),
            data_root=data_root,
        )


def test_active_session_lease_protects_running_version_during_upgrade(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    leases = CliLeaseManager(data_root=data_root)

    v1_exec = _install_fake_managed(data_root, "2.1.100", b"binary-v1", leases=leases)
    lease = leases.acquire(
        engine_kind="claude_code",
        executable_path=str(v1_exec),
        session_id="sess-active-1",
        version="2.1.100",
    )
    assert leases.active_count("claude_code") == 1

    v2_exec = _install_fake_managed(data_root, "2.1.200", b"binary-v2", leases=leases)
    current = read_managed_current("claude_code", data_root=data_root)
    assert current is not None
    assert current[0] == "2.1.200"
    assert current[1] == v2_exec.resolve()

    assert v1_exec.is_file()
    assert set(list_managed_versions("claude_code", data_root=data_root)) == {"2.1.100", "2.1.200"}

    leases.release(lease.lease_id)
    assert leases.active_count("claude_code") == 0
    assert not v1_exec.exists()
    assert list_managed_versions("claude_code", data_root=data_root) == ["2.1.200"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX shebang")
def test_pi_validates_the_staged_bundle_before_replacing_the_running_version(tmp_path: Path) -> None:
    payload = tmp_path / "bundle.zip"

    def install(version: str, reported: str) -> Path:
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("pi", '#!/bin/sh\ncat "$(dirname "$0")/native/version"\n')
            archive.writestr("native/version", reported)
            archive.writestr("package.json", '{"version":"' + version + '"}')
        artifact = ManagedReleaseArtifact(
            "pi", version, "https://example.invalid/pi", hashlib.sha256(payload.read_bytes()).hexdigest(), "zip", "pi"
        )
        return install_managed_artifact(
            artifact, download_to=lambda _, dest: dest.write_bytes(payload.read_bytes()), data_root=tmp_path
        )[0]

    binary = install("1.0.0", "1.0.0")
    with pytest.raises(CliLifecycleError):
        install("1.1.0", "0.0.0")
    assert resolve_cli_executable("pi", data_root=tmp_path, env={}).executable_path == str(binary)
    assert (binary.parent / "native/version").read_text() == "1.0.0"


def test_acp_managed_distribution_verifies_checksum_and_honors_active_leases(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    leases = CliLeaseManager(data_root=data_root)
    payload_v1 = b"#!/bin/sh\necho agy-1.5.16\n"
    payload_v2 = b"#!/bin/sh\necho agy-1.6.0\n"

    bad_artifact = ManagedReleaseArtifact(
        engine_kind="acp",
        version="1.5.16",
        url="https://example.invalid/agy/1.5.16",
        sha256="0" * 64,
        archive_type="binary",
        binary_name="agy",
    )
    with pytest.raises(CliChecksumVerificationError):
        install_managed_artifact(
            bad_artifact,
            download_to=lambda _url, dest: dest.write_bytes(payload_v1),
            data_root=data_root,
            leases=leases,
        )

    v1_path, receipt_v1 = install_managed_artifact(
        ManagedReleaseArtifact(
            engine_kind="acp",
            version="1.5.16",
            url="https://example.invalid/agy/1.5.16",
            sha256=hashlib.sha256(payload_v1).hexdigest(),
            archive_type="binary",
            binary_name="agy",
        ),
        download_to=lambda _url, dest: dest.write_bytes(payload_v1),
        data_root=data_root,
        leases=leases,
    )
    assert receipt_v1.engine_kind == "acp"
    lease = leases.acquire(engine_kind="acp", executable_path=str(v1_path), session_id="acp-sess-1", version="1.5.16")

    v2_path, _ = install_managed_artifact(
        ManagedReleaseArtifact(
            engine_kind="acp",
            version="1.6.0",
            url="https://example.invalid/agy/1.6.0",
            sha256=hashlib.sha256(payload_v2).hexdigest(),
            archive_type="binary",
            binary_name="agy",
        ),
        download_to=lambda _url, dest: dest.write_bytes(payload_v2),
        data_root=data_root,
        leases=leases,
    )
    assert v1_path.is_file()
    assert v2_path.is_file()
    leases.release(lease.lease_id)
    assert not v1_path.exists()
    assert list_managed_versions("acp", data_root=data_root) == ["1.6.0"]


def test_acp_registry_unverified_entries_require_confirmation_and_forbid_silent_auto_update() -> None:
    ag = get_acp_registry_entry(ANTIGRAVITY_PRESET_ID)
    assert ag is not None
    assert_acp_registry_install_allowed(ag, confirmed=False, auto_update=True)

    unverified = get_acp_registry_entry("gemini-cli-acp")
    assert unverified is not None
    assert unverified.requires_explicit_confirmation is True
    with pytest.raises(CliManualUpdateRequiredError):
        assert_acp_registry_install_allowed(unverified, confirmed=False, auto_update=False)
    with pytest.raises(CliManualUpdateRequiredError):
        assert_acp_registry_install_allowed(unverified, confirmed=True, auto_update=True)
    assert_acp_registry_install_allowed(unverified, confirmed=True, auto_update=False)


def test_executable_path_safety_rejects_project_unmanaged_data_and_symlinks(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    project_dir = data_root / "projects" / "demo"
    external_project = tmp_path / "external-project"
    evil_in_project = _make_executable(project_dir / "evil.sh")
    evil_in_memory = _make_executable(data_root / "users" / "default" / "memory" / "evil.sh")
    evil_in_runtime = _make_executable(data_root / "runtime" / "evil.sh")
    evil_in_ext_project = _make_executable(external_project / "evil.sh")
    safe_external = _make_executable(tmp_path / "bin" / "safe-acp")
    safe_managed = _install_fake_managed(data_root, "1.0.0", b"#!/bin/sh\necho ok\n")

    symlink_to_project = tmp_path / "bin" / "innocent-link"
    symlink_to_project.symlink_to(evil_in_project)

    escape_from_managed = data_root / "runtime" / "managed-cli" / "escape-link"
    escape_from_managed.parent.mkdir(parents=True, exist_ok=True)
    escape_from_managed.symlink_to(evil_in_project)

    for forbidden in (evil_in_project, evil_in_memory, evil_in_runtime, symlink_to_project, escape_from_managed):
        with pytest.raises(CliPathUnsafeError):
            validate_executable_path_safety(forbidden, data_root=data_root, project_cwd=project_dir)
        with pytest.raises(CliPathUnsafeError):
            validate_explicit_cli_path(str(forbidden), data_root=data_root, project_cwd=project_dir)
        with pytest.raises(CliPathUnsafeError):
            validate_literal_argv([str(forbidden), "--acp"], data_root=data_root, project_cwd=project_dir)
        with pytest.raises(CliPathUnsafeError):
            resolve_cli_executable("acp", explicit_path=str(forbidden), data_root=data_root, project_cwd=project_dir)

    with pytest.raises(CliPathUnsafeError):
        validate_executable_path_safety(evil_in_ext_project, data_root=data_root, project_cwd=external_project)

    with pytest.raises(CliPathInvalidError):
        validate_literal_argv(["./relative-acp", "--acp"], data_root=data_root)

    assert (
        validate_executable_path_safety(safe_external, data_root=data_root, project_cwd=project_dir)
        == safe_external.resolve()
    )
    assert (
        validate_executable_path_safety(safe_managed, data_root=data_root, project_cwd=project_dir)
        == safe_managed.resolve()
    )
    exe, literal_args = validate_literal_argv(
        [str(safe_external), "$(whoami)", "a; rm -rf /", "$HOME"],
        data_root=data_root,
        project_cwd=project_dir,
        require_exists=True,
    )
    assert exe == str(safe_external.absolute())
    assert literal_args == ["$(whoami)", "a; rm -rf /", "$HOME"]


def test_realpath_ownership_classification_across_channels(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    native_real = _make_executable(home / ".local" / "share" / "claude" / "versions" / "2.1.337")
    native_link = home / ".local" / "bin" / "claude"
    native_link.parent.mkdir(parents=True, exist_ok=True)
    native_link.symlink_to(native_real)

    _, channel, policy, update_cmd = classify_install_channel(
        executable_path=native_link,
        engine_kind="claude_code",
        data_root=tmp_path / "data",
        home_dir=home,
    )
    assert channel == "native_updater"
    assert policy == "controlled_channel"
    assert update_cmd == (str(native_link), "update")

    monkeypatch.setenv("NPM_CONFIG_PREFIX", str(tmp_path))
    package_root = (tmp_path if os.name == "nt" else tmp_path / "lib") / "node_modules"
    npm_bin = _make_executable(package_root / "@anthropic-ai" / "claude-code" / "cli.js")
    _, npm_channel, npm_policy, npm_cmd = classify_install_channel(
        executable_path=npm_bin,
        engine_kind="claude_code",
        data_root=tmp_path / "data",
        home_dir=home,
    )
    assert npm_channel == "npm"
    assert npm_policy == "controlled_channel"
    assert npm_cmd == ("npm", "install", "-g", "--prefix", str(tmp_path), "@anthropic-ai/claude-code@latest")

    pi_npm_bin = _make_executable(tmp_path / "lib" / "node_modules" / "@mariozechner" / "pi-coding-agent" / "cli.js")
    _, pi_channel, pi_policy, pi_cmd = classify_install_channel(
        executable_path=pi_npm_bin,
        engine_kind="pi",
        data_root=tmp_path / "data",
        home_dir=home,
    )
    assert pi_channel == "npm"
    assert pi_policy == "manual_only"
    assert pi_cmd is None

    agy_bin = _make_executable(home / ".local" / "bin" / "agy")
    _, agy_channel, agy_policy, agy_cmd = classify_install_channel(
        executable_path=agy_bin,
        engine_kind="acp",
        data_root=tmp_path / "data",
        home_dir=home,
    )
    assert agy_channel == "unknown"
    assert agy_policy == "manual_only"
    assert agy_cmd is None


def test_stale_env_path_falls_through_but_saved_path_is_strict(tmp_path):
    data_root = tmp_path / "data"
    stale = str(tmp_path / "missing")
    binary = _make_executable(tmp_path / "bin" / ("claude.exe" if os.name == "nt" else "claude"))

    def resolve(saved=None):
        return resolve_cli_executable(
            "claude_code",
            explicit_path=saved,
            data_root=data_root,
            search_path=str(binary.parent),
            env={"ARCREEL_CLAUDE_CLI_PATH": stale},
        )

    assert resolve().executable_path == str(binary)
    managed = _install_fake_managed(data_root, "A", b"first")
    assert resolve().executable_path == str(managed)
    assert resolve(stale).executable_path is None


@pytest.mark.parametrize("parent", ["project", "pnpm/project", "bun/project", "project/lib"])
def test_project_npm_install_requires_manual_update(tmp_path, parent):
    data_root = tmp_path / "data"
    project = tmp_path / parent
    project.mkdir(parents=True)
    (project / "package.json").write_text("{}")
    binary = _make_executable(project / "node_modules/@openai/codex/bin/codex.js")
    resolved = resolve_cli_executable("codex", explicit_path=str(binary), data_root=data_root)
    assert (resolved.install_channel, resolved.update_policy, resolved.update_command) == ("npm", "manual_only", None)


def test_pinned_managed_path_does_not_offer_an_in_place_update(tmp_path):
    binary = _install_fake_managed(tmp_path, "A", b"first")
    resolved = resolve_cli_executable("claude_code", explicit_path=str(binary), data_root=tmp_path)
    assert (resolved.source, resolved.install_channel, resolved.update_policy) == ("explicit", "managed", "manual_only")


def test_verified_reinstall_reuses_active_binary(tmp_path):
    leases = CliLeaseManager(data_root=tmp_path)
    binary = _install_fake_managed(tmp_path, "A", b"first", leases=leases)
    original = binary.stat()
    _install_fake_managed(tmp_path, "A", b"first", leases=leases)
    assert os.path.samestat(original, binary.stat())


def test_explicit_old_binary_stays_until_its_last_session_exits(tmp_path):
    leases = CliLeaseManager(data_root=tmp_path)
    binary = _install_fake_managed(tmp_path, "A", b"first", leases=leases)
    first = leases.acquire(engine_kind="claude_code", executable_path=str(binary), version="A", session_id="first")
    _install_fake_managed(tmp_path, "B", b"second", leases=leases)
    pinned = resolve_cli_executable("claude_code", explicit_path=str(binary), data_root=tmp_path)
    second = leases.acquire(
        engine_kind="claude_code", executable_path=str(binary), version=pinned.managed_version, session_id="second"
    )
    leases.release(first.lease_id)
    assert binary.is_file()
    leases.release(second.lease_id)
    assert not binary.exists()


def test_release_cannot_prune_version_being_published(tmp_path):
    leases = CliLeaseManager(data_root=tmp_path)
    old = _install_fake_managed(tmp_path, "A", b"first", leases=leases)
    lease = leases.acquire(engine_kind="claude_code", executable_path=str(old), session_id="first", version="A")
    release_observed = threading.Event()
    published = threading.Event()

    def publish_directory(staged, dest):
        os.replace(staged, dest)
        published.set()
        assert release_observed.wait(5)

    def release():
        assert published.wait(5)
        if leases._lock.acquire(blocking=False):
            try:
                leases.release(lease.lease_id)
            finally:
                leases._lock.release()
                release_observed.set()
        else:
            release_observed.set()
            leases.release(lease.lease_id)

    with ThreadPoolExecutor(max_workers=1) as executor:
        releasing = executor.submit(release)
        new = _install_fake_managed(tmp_path, "B", b"second", leases=leases, publish_directory=publish_directory)
        releasing.result()
    assert new.is_file()
    assert not old.exists()


def test_republished_version_switches_paths_and_preserves_leased_content(tmp_path):
    leases = CliLeaseManager(data_root=tmp_path)
    old = _install_fake_managed(tmp_path, "A", b"first", leases=leases)
    lease = leases.acquire(engine_kind="claude_code", executable_path=str(old), session_id="old")
    new = _install_fake_managed(tmp_path, "A", b"new content", leases=leases)
    assert old.read_bytes() == b"first"
    assert new.read_bytes() == b"new content"
    current = read_managed_current("claude_code", data_root=tmp_path)
    assert current is not None
    assert current[:2] == ("A", new)
    assert _install_fake_managed(tmp_path, "A", b"new content", leases=leases) == new
    other = leases.acquire(engine_kind="claude_code", executable_path=str(new), session_id="other")
    _install_fake_managed(tmp_path, "B", b"next", leases=leases)
    leases.release(lease.lease_id)
    assert new.is_file()
    leases.release(other.lease_id)
    assert not new.exists()


def test_windows_global_npm_prefix_requires_matching_install_directory(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    monkeypatch.setattr("lib.agent.cli_lifecycle.platform.system", lambda: "Windows")
    prefix = tmp_path / "global"
    monkeypatch.setenv("NPM_CONFIG_PREFIX", str(prefix))
    relative = "node_modules/@openai/codex/bin/codex.js"
    binary = _make_executable(prefix / relative)
    local = _make_executable(tmp_path / "project" / relative)
    for path, policy in ((binary, "controlled_channel"), (local, "manual_only")):
        resolved = resolve_cli_executable("codex", explicit_path=str(path), data_root=data_root)
        assert resolved.update_policy == policy
        assert resolved.update_command == (
            ("npm", "install", "-g", "--prefix", str(prefix), "@openai/codex@latest") if path == binary else None
        )


def test_login_shell_path_decodes_non_utf8_stderr_without_raising(tmp_path: Path, monkeypatch):
    import subprocess

    from lib.agent import cli_lifecycle

    fake_shell = tmp_path / "fake-shell"
    fake_shell.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(cli_lifecycle.platform, "system", lambda: "Darwin")
    monkeypatch.setenv("SHELL", str(fake_shell))

    def fake_run(*_args, **kwargs):
        assert not kwargs.get("text")
        assert kwargs.get("encoding") is None
        return subprocess.CompletedProcess(
            args=[str(fake_shell), "-lc", 'printf "%s" "$PATH"'],
            returncode=0,
            stdout=b"/opt/homebrew/bin:/usr/bin\n",
            stderr=b"\xff\xfe non-utf8 rc noise\n",
        )

    monkeypatch.setattr(cli_lifecycle.subprocess, "run", fake_run)
    assert cli_lifecycle.get_login_shell_path(force_refresh=True) == "/opt/homebrew/bin:/usr/bin"
