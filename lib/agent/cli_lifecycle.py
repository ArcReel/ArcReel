"""Three-layer Agent CLI lifecycle management: resolution, ownership detection, verified installs, and leases."""

import contextlib
import hashlib
import hmac
import json
import logging
import os
import platform
import re
import secrets
import shutil
import subprocess
import tarfile
import threading
import time
import zipfile
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from lib.infra.data_root_layout import DataRootLayout

logger = logging.getLogger(__name__)

CliResolutionSource = Literal["explicit", "managed", "path", "none"]
CliInstallChannel = Literal["managed", "native_updater", "homebrew", "npm", "pnpm", "bun", "unknown", "none"]
CliUpdatePolicy = Literal["managed_verified", "controlled_channel", "manual_only"]

MANAGED_ENGINE_KINDS: tuple[str, ...] = ("claude_code", "codex", "acp", "pi")

_VERSION_SAFE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

_LOGIN_SHELL_PATH_LOCK = threading.Lock()
_LOGIN_SHELL_PATH_CACHE: str | None = None
_LOGIN_SHELL_PATH_PROBED = False


class CliLifecycleError(RuntimeError):
    """Base error for Agent CLI lifecycle management."""

    message_key = "cli_operation_failed"
    status_code = 400


class CliChecksumVerificationError(CliLifecycleError):
    """Raised when a managed CLI release lacks a valid checksum or fails SHA-256 verification."""

    message_key = "cli_checksum_failed"
    status_code = 502


class CliManualUpdateRequiredError(CliLifecycleError):
    """Raised when attempting to auto-update a CLI whose provenance requires explicit manual update."""

    message_key = "cli_manual_required"
    status_code = 422


class CliActiveSessionConflictError(CliLifecycleError):
    """Raised when an in-place self-installed CLI update would interrupt an active session."""

    message_key = "cli_in_use"
    status_code = 409


class CliJobConflictError(CliLifecycleError):
    """Another job for the same engine is already in progress."""

    message_key = "cli_job_conflict"
    status_code = 409


class CliPathInvalidError(CliLifecycleError):
    """Explicit CLI or local ACP executable path is malformed or missing."""

    message_key = "cli_path_absolute"
    status_code = 422

    def __init__(self, message: str, *, message_key: str = "cli_path_absolute", path: str | None = None) -> None:
        self.message_key = message_key
        self.path = path
        super().__init__(message)


class CliPathUnsafeError(CliLifecycleError):
    """Executable resolves into a project directory or unmanaged data directory (writable by agents)."""

    message_key = "cli_path_unsafe"
    status_code = 422


@dataclass(frozen=True, slots=True)
class CliEngineSpec:
    engine_kind: str
    display_name: str
    binary_names: tuple[str, ...]
    env_path_var: str
    setting_path_key: str
    supports_managed_distribution: bool
    version_args: tuple[str, ...] = ("--version",)
    npm_package: str | None = None
    brew_formula: str | None = None
    native_update_args: tuple[str, ...] | None = None
    manual_install_hint: str = ""
    allow_package_manager_auto_update: bool = True


CLI_ENGINE_SPECS: dict[str, CliEngineSpec] = {
    "claude_code": CliEngineSpec(
        engine_kind="claude_code",
        display_name="Claude Code",
        binary_names=("claude",),
        env_path_var="ARCREEL_CLAUDE_CLI_PATH",
        setting_path_key="agent_cli_path_claude_code",
        supports_managed_distribution=True,
        npm_package="@anthropic-ai/claude-code",
        brew_formula="claude-code",
        native_update_args=("update",),
        manual_install_hint="curl -fsSL https://claude.ai/install.sh | bash",
        allow_package_manager_auto_update=True,
    ),
    "codex": CliEngineSpec(
        engine_kind="codex",
        display_name="Codex",
        binary_names=("codex",),
        env_path_var="ARCREEL_CODEX_CLI_PATH",
        setting_path_key="agent_cli_path_codex",
        supports_managed_distribution=True,
        npm_package="@openai/codex",
        brew_formula="codex",
        native_update_args=None,
        manual_install_hint="npm install -g @openai/codex",
        allow_package_manager_auto_update=True,
    ),
    "acp": CliEngineSpec(
        engine_kind="acp",
        display_name="Antigravity / ACP",
        binary_names=("agy", "antigravity"),
        env_path_var="ARCREEL_ACP_CLI_PATH",
        setting_path_key="agent_cli_path_acp",
        supports_managed_distribution=True,
        native_update_args=("update",),
        manual_install_hint="Install Antigravity CLI (`agy`) or configure an explicit local ACP executable path.",
        allow_package_manager_auto_update=False,
    ),
    "pi": CliEngineSpec(
        engine_kind="pi",
        display_name="Pi",
        binary_names=("pi",),
        env_path_var="ARCREEL_PI_CLI_PATH",
        setting_path_key="agent_cli_path_pi",
        supports_managed_distribution=True,
        npm_package="@earendil-works/pi-coding-agent",
        manual_install_hint="npm install -g --ignore-scripts @earendil-works/pi-coding-agent",
        allow_package_manager_auto_update=False,
    ),
}


@dataclass(frozen=True, slots=True)
class ManagedInstallReceipt:
    engine_kind: str
    version: str
    executable_relpath: str
    source_url: str
    sha256: str
    binary_sha256: str
    installed_at: str
    platform_name: str
    arch: str

    def to_dict(self) -> dict[str, str]:
        return {
            "engine_kind": self.engine_kind,
            "version": self.version,
            "executable_relpath": self.executable_relpath,
            "source_url": self.source_url,
            "sha256": self.sha256,
            "binary_sha256": self.binary_sha256,
            "installed_at": self.installed_at,
            "platform": self.platform_name,
            "arch": self.arch,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ManagedInstallReceipt:
        return cls(
            engine_kind=str(raw["engine_kind"]),
            version=str(raw["version"]),
            executable_relpath=str(raw["executable_relpath"]),
            source_url=str(raw.get("source_url") or ""),
            sha256=str(raw["sha256"]),
            binary_sha256=str(raw.get("binary_sha256") or raw["sha256"]),
            installed_at=str(raw.get("installed_at") or ""),
            platform_name=str(raw.get("platform") or ""),
            arch=str(raw.get("arch") or ""),
        )


@dataclass(frozen=True, slots=True)
class ManagedReleaseArtifact:
    engine_kind: str
    version: str
    url: str
    sha256: str
    archive_type: Literal["binary", "tar.gz", "zip"] = "binary"
    binary_name: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedCli:
    engine_kind: str
    executable_path: str | None
    real_path: str | None
    source: CliResolutionSource
    install_channel: CliInstallChannel
    update_policy: CliUpdatePolicy
    managed_version: str | None = None
    update_command: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class CliLease:
    lease_id: str
    engine_kind: str
    version: str | None
    executable_path: str
    session_id: str
    acquired_at: float


def get_engine_cli_spec(engine_kind: str) -> CliEngineSpec:
    spec = CLI_ENGINE_SPECS.get(engine_kind)
    if spec is None:
        raise ValueError(f"unsupported CLI engine_kind: {engine_kind!r}")
    return spec


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _managed_engine_root(engine_kind: str, data_root: Path | None = None) -> Path:
    layout = DataRootLayout(data_root) if data_root is not None else DataRootLayout.current()
    return layout.managed_cli_dir / engine_kind


def read_managed_current(
    engine_kind: str, *, data_root: Path | None = None
) -> tuple[str, Path, ManagedInstallReceipt] | None:
    """Read and validate the active managed CLI pointer & receipt for ``engine_kind``."""
    root = _managed_engine_root(engine_kind, data_root=data_root)
    pointer_path = root / "current.json"
    if not pointer_path.is_file():
        return None
    try:
        pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
        version = str(pointer["version"])
        exec_rel = str(pointer["executable"])
        receipt_rel = str(pointer["receipt"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.debug("ignoring invalid managed CLI pointer %s: %s", pointer_path, exc)
        return None

    if not _VERSION_SAFE_RE.fullmatch(version):
        return None
    resolved_root = root.resolve()
    exec_path = (root / exec_rel).resolve()
    receipt_path = (root / receipt_rel).resolve()
    if not exec_path.is_relative_to(resolved_root) or not receipt_path.is_relative_to(resolved_root):
        return None
    if not exec_path.is_file() or not receipt_path.is_file():
        return None
    try:
        receipt = ManagedInstallReceipt.from_dict(json.loads(receipt_path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.debug("ignoring invalid managed CLI receipt %s: %s", receipt_path, exc)
        return None
    if receipt.engine_kind != engine_kind or receipt.version != version or not _SHA256_RE.fullmatch(receipt.sha256):
        return None
    return version, exec_path, receipt


def list_managed_versions(engine_kind: str, *, data_root: Path | None = None) -> list[str]:
    versions_dir = _managed_engine_root(engine_kind, data_root=data_root) / "versions"
    if not versions_dir.is_dir():
        return []
    return [
        child.name for child in sorted(versions_dir.iterdir()) if child.is_dir() and (child / "receipt.json").is_file()
    ]


def get_login_shell_path(*, force_refresh: bool = False) -> str | None:
    """Probe the user's login shell PATH on POSIX so GUI/daemon launches still locate user CLIs."""
    global _LOGIN_SHELL_PATH_CACHE, _LOGIN_SHELL_PATH_PROBED
    if platform.system() == "Windows":
        return None
    with _LOGIN_SHELL_PATH_LOCK:
        if _LOGIN_SHELL_PATH_PROBED and not force_refresh:
            return _LOGIN_SHELL_PATH_CACHE
        _LOGIN_SHELL_PATH_PROBED = True
        _LOGIN_SHELL_PATH_CACHE = None
        shell = os.environ.get("SHELL", "").strip()
        if not shell or not Path(shell).is_file():
            return None
        try:
            proc = subprocess.run(
                [shell, "-lc", 'printf "%s" "$PATH"'],
                capture_output=True,
                timeout=2.5,
                check=False,
                env={
                    "HOME": os.environ.get("HOME", ""),
                    "USER": os.environ.get("USER", ""),
                    "PATH": os.environ.get("PATH", ""),
                },
            )
            stdout_text = proc.stdout.decode("utf-8", errors="replace").strip() if proc.stdout else ""
            if proc.returncode == 0 and stdout_text:
                _LOGIN_SHELL_PATH_CACHE = stdout_text
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            logger.debug("login shell PATH probe failed for %s: %s", shell, exc)
            _LOGIN_SHELL_PATH_CACHE = None
        return _LOGIN_SHELL_PATH_CACHE


def _standard_fallback_bin_dirs(home_dir: Path | None = None) -> list[Path]:
    home = (home_dir or Path.home()).expanduser()
    if platform.system() == "Windows":
        return [
            home / ".local" / "bin",
            home / "AppData" / "Roaming" / "npm",
            home / ".bun" / "bin",
        ]
    return [
        home / ".local" / "bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        home / ".npm-global" / "bin",
        home / ".bun" / "bin",
        home / ".claude" / "local",
        home / ".codex" / "packages" / "standalone" / "current" / "bin",
    ]


def cli_search_path(search_path: str | None = None, *, include_login_shell: bool = True) -> str:
    base_path = search_path if search_path is not None else os.environ.get("PATH", "")
    paths = [base_path]
    if include_login_shell and search_path is None:
        paths.append(get_login_shell_path() or "")
    return os.pathsep.join(dict.fromkeys(part for path in paths for part in path.split(os.pathsep) if part))


def _find_in_search_path(
    binary_names: Iterable[str],
    *,
    search_path: str | None = None,
    home_dir: Path | None = None,
    include_login_shell: bool = True,
) -> Path | None:
    is_windows = platform.system() == "Windows"
    combined_path = cli_search_path(search_path, include_login_shell=include_login_shell)

    for name in binary_names:
        target = f"{name}.exe" if is_windows and not name.lower().endswith(".exe") else name
        found = shutil.which(target, path=combined_path) if combined_path else None
        if found and not (is_windows and found.lower().endswith((".bat", ".cmd"))):
            return Path(found).absolute()
        if not is_windows:
            for directory in _standard_fallback_bin_dirs(home_dir):
                candidate = directory / target
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return candidate.absolute()
        else:
            for directory in _standard_fallback_bin_dirs(home_dir):
                candidate = directory / target
                if candidate.is_file():
                    return candidate.absolute()
    return None


def _global_npm_prefix(modules: Path) -> Path | None:
    parent = modules.parent
    if "node_modules" in parent.parts or (parent / "package.json").is_file():
        return None
    if platform.system() != "Windows":
        return parent.parent if parent.name == "lib" else None
    custom = os.environ.get("NPM_CONFIG_PREFIX")
    appdata = os.environ.get("APPDATA")
    if custom and parent == Path(custom).expanduser().resolve():
        return parent
    if appdata and parent == (Path(appdata) / "npm").resolve():
        return parent
    return None


def classify_install_channel(
    *,
    executable_path: Path,
    engine_kind: str,
    data_root: Path | None = None,
    home_dir: Path | None = None,
) -> tuple[str, CliInstallChannel, CliUpdatePolicy, tuple[str, ...] | None]:
    """Identify the realpath ownership and safe update policy of a resolved CLI executable."""
    spec = get_engine_cli_spec(engine_kind)
    real = Path(os.path.realpath(executable_path))
    real_str = str(real)
    lower = real_str.lower().replace("\\", "/")
    managed_root = _managed_engine_root(engine_kind, data_root=data_root).resolve()

    if real.is_relative_to(managed_root):
        return real_str, "managed", "managed_verified", None

    home = (home_dir or Path.home()).expanduser().resolve()
    home_lower = str(home).lower().replace("\\", "/")

    if engine_kind == "claude_code" and (
        "/.local/share/claude/" in lower
        or "/.claude/local/" in lower
        or f"{home_lower}/.local/share/claude/" in lower
        or f"{home_lower}/.claude/local/" in lower
    ):
        cmd = (str(executable_path), *spec.native_update_args) if spec.native_update_args else None
        return real_str, "native_updater", "controlled_channel" if cmd else "manual_only", cmd

    if engine_kind == "codex" and (
        "/.codex/packages/standalone/" in lower or f"{home_lower}/.codex/packages/standalone/" in lower
    ):
        return real_str, "native_updater", "manual_only", None

    modules = next((directory for directory in real.parents if directory.name == "node_modules"), None)
    pnpm_home = os.environ.get("PNPM_HOME", "").strip().lower().replace("\\", "/").rstrip("/")
    pnpm_global = "/pnpm/global/" in lower or bool(pnpm_home and lower.startswith(f"{pnpm_home}/global/"))
    bun_global = "/.bun/install/global/" in lower
    if modules is not None and not (pnpm_global or bun_global):
        prefix = _global_npm_prefix(modules)
        if (
            prefix is not None
            and spec.npm_package
            and spec.allow_package_manager_auto_update
            and real.is_relative_to(modules / spec.npm_package)
        ):
            return (
                real_str,
                "npm",
                "controlled_channel",
                ("npm", "install", "-g", "--prefix", str(prefix), f"{spec.npm_package}@latest"),
            )
        return real_str, "npm", "manual_only", None

    if modules is None and any(
        token in lower for token in ("/opt/homebrew/", "/usr/local/cellar/", "/home/linuxbrew/", "/linuxbrew/")
    ):
        if spec.brew_formula and spec.allow_package_manager_auto_update:
            return real_str, "homebrew", "controlled_channel", ("brew", "upgrade", spec.brew_formula)
        return real_str, "homebrew", "manual_only", None

    if pnpm_global or "/pnpm/" in lower or (pnpm_home and lower.startswith(f"{pnpm_home}/")):
        if spec.npm_package and spec.allow_package_manager_auto_update:
            return real_str, "pnpm", "controlled_channel", ("pnpm", "add", "-g", f"{spec.npm_package}@latest")
        return real_str, "pnpm", "manual_only", None

    if bun_global or "/.bun/" in lower or "/bun/" in lower:
        if spec.npm_package and spec.allow_package_manager_auto_update:
            return real_str, "bun", "controlled_channel", ("bun", "add", "-g", f"{spec.npm_package}@latest")
        return real_str, "bun", "manual_only", None

    if "/.npm-global/" in lower or "/.nvm/" in lower or "/.volta/" in lower:
        return real_str, "npm", "manual_only", None

    return real_str, "unknown", "manual_only", None


def validate_executable_path_safety(
    executable_path: Path | str,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
) -> Path:
    """Resolve ``realpath`` and reject executables inside project dirs or unmanaged data dirs.

    Executables inside ArcReel's own verified managed directory (``data_root/runtime/managed-cli``)
    and external system/user paths outside the data root and project directory are permitted.
    """
    raw = str(executable_path)
    if "\x00" in raw:
        raise CliPathInvalidError("CLI executable path must not contain NUL bytes", message_key="cli_path_absolute")
    real = Path(os.path.realpath(Path(raw).expanduser()))
    layout = DataRootLayout(data_root) if data_root is not None else DataRootLayout.current()
    real_data_root = Path(os.path.realpath(layout.root))
    real_managed_cli = Path(os.path.realpath(layout.managed_cli_dir))

    if project_cwd is not None:
        real_project = Path(os.path.realpath(project_cwd))
        if real == real_project or real.is_relative_to(real_project):
            raise CliPathUnsafeError(f"Refusing executable inside project directory: {real}")

    if real == real_data_root or real.is_relative_to(real_data_root):
        if real.is_relative_to(real_managed_cli) and real != real_managed_cli:
            return real
        raise CliPathUnsafeError(f"Refusing executable inside unmanaged ArcReel data directory: {real}")

    return real


def validate_explicit_cli_path(
    raw_path: str,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
    require_exists: bool = True,
) -> tuple[Path, Path]:
    """Validate an explicit CLI path for absoluteness, optional existence, and realpath safety."""
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned:
        raise CliPathInvalidError("CLI path must be a non-empty absolute path", message_key="cli_path_absolute")
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        raise CliPathInvalidError(
            f"CLI path must be absolute: {cleaned!r}", message_key="cli_path_absolute", path=cleaned
        )
    real = validate_executable_path_safety(candidate, data_root=data_root, project_cwd=project_cwd)
    if require_exists and not candidate.is_file():
        raise CliPathInvalidError(
            f"CLI executable not found at {cleaned!r}", message_key="cli_path_missing", path=cleaned
        )
    return candidate.absolute(), real


def _looks_like_path(command: str) -> bool:
    if command.startswith("~"):
        return True
    if os.path.sep in command or "/" in command or "\\" in command:
        return True
    return Path(command).is_absolute()


def validate_literal_argv(
    argv: Sequence[str],
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
    require_exists: bool = False,
    search_path: str | None = None,
    home_dir: Path | None = None,
    include_login_shell: bool = True,
) -> tuple[str, list[str]]:
    """Validate a literal ``argv`` array (executable + literal args, never shell-expanded).

    Rejects relative path executables, NUL bytes, and any executable whose ``realpath`` falls
    inside a project directory or unmanaged ArcReel data directory.
    """
    if not argv:
        raise CliPathInvalidError("ACP command argv must not be empty", message_key="acp_command_required")
    cleaned_args: list[str] = []
    for idx, item in enumerate(argv):
        if "\x00" in item:
            raise CliPathInvalidError(
                "ACP argv elements must be strings without NUL bytes", message_key="acp_args_invalid"
            )
        if idx == 0:
            exe = item.strip()
            if not exe:
                raise CliPathInvalidError("ACP executable must be non-empty", message_key="acp_command_required")
            cleaned_args.append(exe)
        else:
            cleaned_args.append(item)

    executable = cleaned_args[0]
    literal_args = cleaned_args[1:]

    if _looks_like_path(executable):
        resolved_abs, _ = validate_explicit_cli_path(
            executable,
            data_root=data_root,
            project_cwd=project_cwd,
            require_exists=require_exists,
        )
        return str(resolved_abs), literal_args

    found = _find_in_search_path(
        (executable,),
        search_path=search_path,
        home_dir=home_dir,
        include_login_shell=include_login_shell,
    )
    if found is not None:
        validate_executable_path_safety(found, data_root=data_root, project_cwd=project_cwd)
        return str(found), literal_args
    if require_exists:
        raise CliPathInvalidError(
            f"CLI executable not found on PATH: {executable!r}", message_key="cli_path_missing", path=executable
        )
    return executable, literal_args


def resolve_cli_executable(
    engine_kind: str,
    *,
    explicit_path: str | None = None,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
    search_path: str | None = None,
    home_dir: Path | None = None,
    include_login_shell: bool = True,
    env: Mapping[str, str] | None = None,
) -> ResolvedCli:
    """Resolve an agent CLI following strict priority: explicit path > managed dir > login shell PATH."""
    spec = get_engine_cli_spec(engine_kind)
    env_map = env if env is not None else os.environ

    chosen_explicit = (explicit_path or "").strip() or str(env_map.get(spec.env_path_var, "")).strip()
    if chosen_explicit:
        candidate = Path(chosen_explicit).expanduser()
        if candidate.is_file():
            resolved = candidate.absolute()
        else:
            found = (
                shutil.which(chosen_explicit, path=search_path)
                if search_path is not None
                else shutil.which(chosen_explicit)
            )
            resolved = Path(found).absolute() if found else None
        if resolved is None and (explicit_path or "").strip():
            if _looks_like_path(chosen_explicit):
                validate_executable_path_safety(candidate, data_root=data_root, project_cwd=project_cwd)
            return ResolvedCli(
                engine_kind=engine_kind,
                executable_path=None,
                real_path=None,
                source="explicit",
                install_channel="none",
                update_policy="manual_only",
            )
        if resolved is not None:
            validate_executable_path_safety(resolved, data_root=data_root, project_cwd=project_cwd)
            real_str, channel, policy, update_cmd = classify_install_channel(
                executable_path=resolved,
                engine_kind=engine_kind,
                data_root=data_root,
                home_dir=home_dir,
            )
            managed_ver: str | None = None
            if channel == "managed":
                current = read_managed_current(engine_kind, data_root=data_root)
                if current is not None and current[1].resolve() == Path(real_str):
                    managed_ver = current[0]
            return ResolvedCli(
                engine_kind=engine_kind,
                executable_path=str(resolved),
                real_path=real_str,
                source="explicit",
                install_channel=channel,
                update_policy="manual_only" if channel == "managed" else policy,
                managed_version=managed_ver,
                update_command=update_cmd,
            )

    managed = read_managed_current(engine_kind, data_root=data_root)
    if managed is not None:
        version, exec_path, _receipt = managed
        validate_executable_path_safety(exec_path, data_root=data_root, project_cwd=project_cwd)
        return ResolvedCli(
            engine_kind=engine_kind,
            executable_path=str(exec_path),
            real_path=os.path.realpath(exec_path),
            source="managed",
            install_channel="managed",
            update_policy="managed_verified",
            managed_version=version,
            update_command=None,
        )

    from_path = _find_in_search_path(
        spec.binary_names,
        search_path=search_path,
        home_dir=home_dir,
        include_login_shell=include_login_shell,
    )
    if from_path is not None:
        validate_executable_path_safety(from_path, data_root=data_root, project_cwd=project_cwd)
        real_str, channel, policy, update_cmd = classify_install_channel(
            executable_path=from_path,
            engine_kind=engine_kind,
            data_root=data_root,
            home_dir=home_dir,
        )
        return ResolvedCli(
            engine_kind=engine_kind,
            executable_path=str(from_path),
            real_path=real_str,
            source="path",
            install_channel=channel,
            update_policy="manual_only" if channel == "managed" else policy,
            managed_version=None,
            update_command=update_cmd,
        )

    return ResolvedCli(
        engine_kind=engine_kind,
        executable_path=None,
        real_path=None,
        source="none",
        install_channel="none",
        update_policy="managed_verified" if spec.supports_managed_distribution else "manual_only",
    )


def managed_version_for_path(engine_kind: str, real_path: Path, *, data_root: Path | None = None) -> str | None:
    versions = _managed_engine_root(engine_kind, data_root).resolve() / "versions"
    if real_path.is_relative_to(versions) and len(parts := real_path.relative_to(versions).parts) >= 2:
        return parts[0]
    return None


class CliLeaseManager:
    """Tracks active session leases on CLI versions/binaries so upgrades never disrupt running sessions."""

    def __init__(self, *, data_root: Path | None = None) -> None:
        self._data_root = data_root
        self._lock = threading.RLock()
        self._leases: dict[str, CliLease] = {}
        self._updating: set[str] = set()

    @contextlib.contextmanager
    def transaction(self) -> Generator[None]:
        """Serialize managed publication, resolution/lease registration, and pruning."""
        with self._lock:
            yield

    def begin_update(self, executable_path: str) -> frozenset[str]:
        with self._lock:
            paths = frozenset((executable_path, os.path.realpath(executable_path)))
            if self._updating.intersection(paths) or any(
                lease.executable_path in paths for lease in self._leases.values()
            ):
                raise CliActiveSessionConflictError("CLI is in use")
            self._updating.update(paths)
            return paths

    def finish_update(self, paths: frozenset[str]) -> None:
        with self._lock:
            self._updating.difference_update(paths)

    def acquire(
        self,
        *,
        engine_kind: str,
        executable_path: str,
        session_id: str,
        version: str | None = None,
    ) -> CliLease:
        with self._lock:
            real = Path(executable_path).resolve()
            if executable_path in self._updating or str(real) in self._updating:
                raise CliActiveSessionConflictError("CLI update in progress")
            version = managed_version_for_path(engine_kind, real, data_root=self._data_root) or version
            lease = CliLease(
                lease_id=f"lease-{secrets.token_hex(8)}",
                engine_kind=engine_kind,
                version=version,
                executable_path=str(real),
                session_id=session_id,
                acquired_at=time.monotonic(),
            )
            self._leases[lease.lease_id] = lease
            return lease

    def release(self, lease_id: str, *, keep_versions: Iterable[str] = ()) -> CliLease | None:
        with self._lock:
            lease = self._leases.pop(lease_id, None)
            if lease is not None and lease.version is not None:
                prune_unleased_managed_versions(
                    lease.engine_kind,
                    data_root=self._data_root,
                    leased_versions=self.active_versions(lease.engine_kind),
                    keep_versions=keep_versions,
                )
            return lease

    def active_versions(self, engine_kind: str) -> set[str]:
        with self._lock:
            return {
                lease.version
                for lease in self._leases.values()
                if lease.engine_kind == engine_kind and lease.version is not None
            }

    def active_count(self, engine_kind: str) -> int:
        with self._lock:
            return sum(1 for lease in self._leases.values() if lease.engine_kind == engine_kind)

    def has_active_lease_for_path(self, executable_path: str) -> bool:
        target = os.path.realpath(executable_path) if os.path.exists(executable_path) else executable_path
        with self._lock:
            return any(lease.executable_path == target for lease in self._leases.values())


def prune_unleased_managed_versions(
    engine_kind: str,
    *,
    data_root: Path | None = None,
    leased_versions: Iterable[str] = (),
    keep_versions: Iterable[str] = (),
) -> list[str]:
    """Delete obsolete managed CLI version directories that are neither active nor leased."""
    root = _managed_engine_root(engine_kind, data_root=data_root)
    versions_dir = root / "versions"
    obsolete = set(list_managed_versions(engine_kind, data_root=data_root)).difference(leased_versions)
    current = read_managed_current(engine_kind, data_root=data_root)
    if current is not None:
        obsolete.discard(current[0])
    if not obsolete:
        return []

    removed: list[str] = []
    for version in sorted(obsolete.difference(keep_versions)):
        child = versions_dir / version
        with contextlib.suppress(OSError):
            shutil.rmtree(child)  # hard-delete: infra -- 回收已无活跃会话租约的旧版托管 CLI 目录
            removed.append(child.name)
    return removed


def _stage_pi_bundle(payload: Path, artifact: ManagedReleaseArtifact, target: Path, binary_name: str) -> Path:
    # Pi reads its version, native modules and other assets relative to the executable.
    if artifact.archive_type == "tar.gz":
        with tarfile.open(payload, "r:gz") as archive:
            if any(not (item.isfile() or item.isdir()) for item in archive):
                raise CliLifecycleError("Unexpected link or special file in Pi release")
            archive.extractall(target, filter="data")
        target = target / "pi"
    elif artifact.archive_type == "zip":
        with zipfile.ZipFile(payload) as bundle:
            bundle.extractall(target)
    else:
        raise CliLifecycleError("Expected a Pi release archive")

    binary = target / binary_name
    if not binary.is_file() or not (target / "package.json").is_file():
        raise CliLifecycleError("Incomplete Pi release")
    if os.name != "nt":
        binary.chmod(0o755)
    # Probe before publication, without the service's credentials or the user's Pi state.
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR") if key in os.environ}
    env["PI_CODING_AGENT_DIR"] = str(payload.parent / "probe")
    result = subprocess.run([str(binary), "--version"], env=env, capture_output=True, timeout=15, check=False)
    if result.returncode or result.stdout.strip() != artifact.version.encode():
        raise CliLifecycleError("Pi release did not report the requested version")
    return binary


def _extract_archive_binary(archive_path: Path, archive_type: str, target_dir: Path, binary_name: str) -> Path:
    if archive_type == "tar.gz":
        with tarfile.open(archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                if Path(member.name).name == binary_name:
                    dest = target_dir / binary_name
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    with extracted, dest.open("wb") as out:
                        shutil.copyfileobj(extracted, out)
                    return dest
        raise CliLifecycleError(f"binary {binary_name!r} not found in tar.gz archive")

    if archive_type == "zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            for name in zf.namelist():
                if Path(name).name == binary_name:
                    dest = target_dir / binary_name
                    with zf.open(name, "r") as src, dest.open("wb") as out:
                        shutil.copyfileobj(src, out)
                    return dest
        raise CliLifecycleError(f"binary {binary_name!r} not found in zip archive")

    dest = target_dir / binary_name
    shutil.move(str(archive_path), str(dest))
    return dest


def install_managed_artifact(
    artifact: ManagedReleaseArtifact,
    *,
    download_to: Callable[[str, Path], None],
    data_root: Path | None = None,
    leases: CliLeaseManager | None = None,
    keep_versions: Iterable[str] = (),
    publish_directory: Callable[[Path, Path], None] = os.replace,
) -> tuple[Path, ManagedInstallReceipt]:
    """Download, verify SHA-256 checksum, record receipt, and atomically activate a managed CLI version.

    Refuses activation and leaves any existing active version untouched if checksum verification fails.
    Preserves any previous version directory currently held by an active session lease.
    """
    spec = get_engine_cli_spec(artifact.engine_kind)
    if not spec.supports_managed_distribution:
        raise CliManualUpdateRequiredError(
            f"engine {artifact.engine_kind!r} does not support verified managed distribution installation"
        )
    if not _VERSION_SAFE_RE.fullmatch(artifact.version):
        raise CliLifecycleError(f"invalid managed CLI version: {artifact.version!r}")
    expected_sha = (artifact.sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(expected_sha):
        raise CliChecksumVerificationError(
            f"managed CLI release {artifact.engine_kind}@{artifact.version} is missing a valid SHA-256 checksum"
        )

    is_windows = platform.system() == "Windows"
    default_bin = spec.binary_names[0]
    binary_name = artifact.binary_name or (f"{default_bin}.exe" if is_windows else default_bin)
    if Path(binary_name).name != binary_name:
        raise CliLifecycleError(f"invalid managed CLI binary name: {binary_name!r}")

    engine_root = _managed_engine_root(artifact.engine_kind, data_root=data_root)
    versions_dir = engine_root / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = engine_root / f".staging-{artifact.version}-{secrets.token_hex(6)}"
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        download_file = staging_dir / "payload"
        download_to(artifact.url, download_file)
        if not download_file.is_file():
            raise CliLifecycleError("downloaded artifact payload is missing")
        actual_sha = _sha256_file(download_file).lower()
        if not hmac.compare_digest(actual_sha, expected_sha):
            raise CliChecksumVerificationError(
                f"SHA-256 mismatch for {artifact.engine_kind}@{artifact.version}: "
                f"expected {expected_sha}, got {actual_sha}"
            )

        version_stage = staging_dir / "version"
        version_stage.mkdir(parents=True, exist_ok=True)
        if artifact.engine_kind == "pi":
            staged_binary = _stage_pi_bundle(download_file, artifact, version_stage, binary_name)
            version_stage = staged_binary.parent
        else:
            staged_binary = _extract_archive_binary(download_file, artifact.archive_type, version_stage, binary_name)
            if not is_windows:
                os.chmod(staged_binary, 0o755)
        binary_sha = _sha256_file(staged_binary).lower()

        with leases.transaction() if leases is not None else contextlib.nullcontext():
            final_version_dir = versions_dir / artifact.version
            current = read_managed_current(artifact.engine_kind, data_root=data_root)
            if current is not None and current[0] == artifact.version:
                final_version_dir = current[1].parent
            binary = final_version_dir / binary_name
            rebuilt_same_release = final_version_dir.exists() and (
                not binary.is_file()
                or _sha256_file(binary) != binary_sha
                or (
                    artifact.engine_kind == "pi"
                    and (
                        not current or current[2].sha256 != actual_sha or not (binary.parent / "package.json").is_file()
                    )
                )
            )
            if rebuilt_same_release:
                final_version_dir = versions_dir / artifact.version / f"build-{secrets.token_hex(8)}"

            exec_rel = (final_version_dir / binary_name).relative_to(engine_root).as_posix()
            receipt_rel = (final_version_dir / "receipt.json").relative_to(engine_root).as_posix()
            receipt = ManagedInstallReceipt(
                engine_kind=artifact.engine_kind,
                version=artifact.version,
                executable_relpath=exec_rel,
                source_url=artifact.url,
                sha256=actual_sha,
                binary_sha256=binary_sha,
                installed_at=datetime.now(UTC).isoformat(),
                platform_name=platform.system().lower(),
                arch=platform.machine().lower(),
            )
            if final_version_dir.exists():
                _write_json_atomic(engine_root / receipt_rel, receipt.to_dict())
            else:
                _write_json_atomic(version_stage / "receipt.json", receipt.to_dict())
                publish_directory(version_stage, final_version_dir)

            _write_json_atomic(
                engine_root / "current.json",
                {
                    "engine_kind": artifact.engine_kind,
                    "version": artifact.version,
                    "executable": exec_rel,
                    "receipt": receipt_rel,
                    "activated_at": datetime.now(UTC).isoformat(),
                },
            )
            leased = leases.active_versions(artifact.engine_kind) if leases is not None else set()
            prune_unleased_managed_versions(
                artifact.engine_kind,
                data_root=data_root,
                leased_versions=leased,
                keep_versions=keep_versions,
            )
    finally:
        with contextlib.suppress(OSError):
            if staging_dir.exists():
                shutil.rmtree(staging_dir)  # hard-delete: temp -- 清理托管 CLI 下载校验临时暂存目录

    return engine_root / exec_rel, receipt


__all__ = [
    "CLI_ENGINE_SPECS",
    "MANAGED_ENGINE_KINDS",
    "CliActiveSessionConflictError",
    "CliChecksumVerificationError",
    "CliEngineSpec",
    "CliInstallChannel",
    "CliJobConflictError",
    "CliLease",
    "CliLeaseManager",
    "CliLifecycleError",
    "CliManualUpdateRequiredError",
    "CliPathInvalidError",
    "CliPathUnsafeError",
    "CliResolutionSource",
    "CliUpdatePolicy",
    "ManagedInstallReceipt",
    "ManagedReleaseArtifact",
    "ResolvedCli",
    "classify_install_channel",
    "cli_search_path",
    "get_engine_cli_spec",
    "get_login_shell_path",
    "install_managed_artifact",
    "list_managed_versions",
    "managed_version_for_path",
    "prune_unleased_managed_versions",
    "read_managed_current",
    "resolve_cli_executable",
    "validate_executable_path_safety",
    "validate_explicit_cli_path",
    "validate_literal_argv",
]
