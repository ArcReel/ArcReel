"""Unit tests for three-layer Agent CLI lifecycle: priority, checksums, realpath ownership, and active leases."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from lib.agent.cli_lifecycle import (
    CliChecksumVerificationError,
    CliLeaseManager,
    CliManualUpdateRequiredError,
    ManagedReleaseArtifact,
    classify_install_channel,
    install_managed_artifact,
    list_managed_versions,
    read_managed_current,
    resolve_cli_executable,
)


def _make_executable(path: Path, payload: bytes = b"#!/bin/sh\necho ok\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    if os.name != "nt":
        os.chmod(path, 0o755)
    return path


def _install_fake_managed(
    data_root: Path, version: str, payload: bytes, *, leases: CliLeaseManager | None = None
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


def test_unverified_engines_never_allow_managed_auto_install(tmp_path: Path) -> None:
    artifact = ManagedReleaseArtifact(
        engine_kind="acp",
        version="1.0.0",
        url="https://example.invalid/agy",
        sha256="a" * 64,
    )
    with pytest.raises(CliManualUpdateRequiredError):
        install_managed_artifact(
            artifact,
            download_to=lambda _url, dest: dest.write_bytes(b"x"),
            data_root=tmp_path,
        )


def test_realpath_ownership_classification_across_channels(tmp_path: Path) -> None:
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

    npm_bin = _make_executable(tmp_path / "lib" / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js")
    _, npm_channel, npm_policy, npm_cmd = classify_install_channel(
        executable_path=npm_bin,
        engine_kind="claude_code",
        data_root=tmp_path / "data",
        home_dir=home,
    )
    assert npm_channel == "npm"
    assert npm_policy == "controlled_channel"
    assert npm_cmd == ("npm", "install", "-g", "@anthropic-ai/claude-code@latest")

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
