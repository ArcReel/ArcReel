"""Agent CLI resolution: explicit override, managed installation, Desktop bundle, or host PATH."""

import logging
import os
import platform
import re
import shutil
import subprocess
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lib.infra.data_root_layout import DataRootLayout

logger = logging.getLogger(__name__)

CliResolutionSource = Literal["explicit", "managed", "bundled", "path", "none"]

MANAGED_ENGINE_KINDS: tuple[str, ...] = ("claude_code", "codex", "acp", "pi")

_LOGIN_SHELL_PATH_LOCK = threading.Lock()
_LOGIN_SHELL_PATH_CACHE: str | None = None
_LOGIN_SHELL_PATH_PROBED = False


class CliLifecycleError(RuntimeError):
    """Base error for Agent CLI resolution and path validation."""

    message_key = "cli_operation_failed"
    status_code = 400


class CliPathInvalidError(CliLifecycleError):
    """Explicit CLI or local ACP executable path is malformed or missing."""

    message_key = "cli_path_absolute"
    status_code = 422

    def __init__(self, message: str, *, message_key: str = "cli_path_absolute", path: str | None = None) -> None:
        self.message_key = message_key
        self.path = path
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class CliEngineSpec:
    engine_kind: str
    display_name: str
    binary_names: tuple[str, ...]
    env_path_var: str
    setting_path_key: str
    version_args: tuple[str, ...] = ("--version",)
    install_command: str = ""
    windows_install_command: str | None = None

    @property
    def manual_install_hint(self) -> str:
        if platform.system() == "Windows" and self.windows_install_command:
            return self.windows_install_command
        return self.install_command


CLI_ENGINE_SPECS: dict[str, CliEngineSpec] = {
    "claude_code": CliEngineSpec(
        engine_kind="claude_code",
        display_name="Claude Code",
        binary_names=("claude",),
        env_path_var="ARCREEL_CLAUDE_CLI_PATH",
        setting_path_key="agent_cli_path_claude_code",
        install_command="curl -fsSL https://claude.ai/install.sh | bash",
        windows_install_command="irm https://claude.ai/install.ps1 | iex",
    ),
    "codex": CliEngineSpec(
        engine_kind="codex",
        display_name="Codex",
        binary_names=("codex",),
        env_path_var="ARCREEL_CODEX_CLI_PATH",
        setting_path_key="agent_cli_path_codex",
        install_command="npm install -g @openai/codex",
        windows_install_command="irm https://chatgpt.com/codex/install.ps1 | iex",
    ),
    "acp": CliEngineSpec(
        engine_kind="acp",
        display_name="Antigravity",
        binary_names=("agy", "antigravity"),
        env_path_var="ARCREEL_ACP_CLI_PATH",
        setting_path_key="agent_cli_path_acp",
        install_command="Install Antigravity CLI (`agy`) or configure an explicit local ACP executable path.",
        windows_install_command="irm https://antigravity.google/cli/install.ps1 | iex",
    ),
    "pi": CliEngineSpec(
        engine_kind="pi",
        display_name="Pi",
        binary_names=("pi",),
        env_path_var="ARCREEL_PI_CLI_PATH",
        setting_path_key="agent_cli_path_pi",
        install_command="npm install -g @earendil-works/pi-coding-agent",
    ),
}


@dataclass(frozen=True, slots=True)
class ResolvedCli:
    engine_kind: str
    executable_path: str | None
    real_path: str | None
    source: CliResolutionSource


def get_engine_cli_spec(engine_kind: str) -> CliEngineSpec:
    spec = CLI_ENGINE_SPECS.get(engine_kind)
    if spec is None:
        raise ValueError(f"unsupported CLI engine_kind: {engine_kind!r}")
    return spec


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


def _standard_fallback_bin_dirs(home_dir: Path | None, env: Mapping[str, str], engine_kind: str | None) -> list[Path]:
    home = (home_dir or Path.home()).expanduser()
    if platform.system() == "Windows":
        local = Path(env.get("LOCALAPPDATA") or home / "AppData/Local")
        # Literal ACP commands keep their existing fallback even when APPDATA is redirected.
        roaming = home / "AppData/Roaming"
        if engine_kind is not None and env.get("APPDATA"):
            roaming = Path(env["APPDATA"])
        directories = [home / ".local" / "bin"]
        if engine_kind == "codex":
            directories.append(local / "Programs/OpenAI/Codex/bin")
        elif engine_kind == "acp":
            directories.append(local / "agy/bin")
        return [*directories, roaming / "npm", home / ".bun" / "bin"]
    return [
        home / ".local" / "bin",
        Path("/opt/pi"),
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        home / ".npm-global" / "bin",
        home / ".bun" / "bin",
        home / ".claude" / "local",
        home / ".codex" / "packages" / "standalone" / "current" / "bin",
    ]


def managed_windows_pi(layout: DataRootLayout) -> Path | None:
    root = layout.managed_cli_dir / "pi"
    try:
        release = (root / "current").read_text(encoding="ascii")
        if not re.fullmatch(r"release-[0-9a-f]{32}", release):
            return None
        target = layout.managed_cli_dir.resolve() / "pi" / release / "pkg" / "pi.exe"
        if target.resolve(strict=True) == target and target.is_file():
            return target
    except OSError, UnicodeError:
        pass
    return None


def cli_search_path(
    search_path: str | None = None, *, include_login_shell: bool = True, data_root: Path | None = None
) -> str:
    base_path = search_path if search_path is not None else os.environ.get("PATH", "")
    paths = [base_path]
    if data_root is not None or search_path is None:
        layout = DataRootLayout(data_root) if data_root is not None else DataRootLayout.current()
        if layout.cli_bin_dir.is_dir():
            paths.insert(0, str(layout.cli_bin_dir))
    if include_login_shell and search_path is None:
        paths.append(get_login_shell_path() or "")
    return os.pathsep.join(dict.fromkeys(part for path in paths for part in path.split(os.pathsep) if part))


# npm's cmd-shim uses %dp0% or %~dp0 for the directory containing the wrapper.
_NPM_ENTRY = re.compile(r'"(?:%dp0%|%~dp0)[\\/]*((?:node_modules|\.\.)[\\/][^"%\r\n]+?\.[cm]?js)"\s+%\*', re.I)


def windows_npm_command(shim: Path, search_path: str | None) -> tuple[str, str] | None:
    """Resolve the Node entry point without evaluating batch code or interpolating arguments."""
    try:
        with shim.open("rb") as stream:
            match = _NPM_ENTRY.search(stream.read(16384).decode("utf-8", errors="replace"))
    except OSError:
        return None
    if not match:
        return None
    script = Path(os.path.normpath(shim.parent / match[1].replace("\\", "/")))
    if not script.is_file():
        return None
    local_node = shim.parent / "node.exe"
    node = str(local_node) if local_node.is_file() else shutil.which("node.exe", path=search_path)
    return (str(Path(node).absolute()), str(script)) if node and node.lower().endswith(".exe") else None


def _is_runnable(candidate: Path, search_path: str | None) -> bool:
    if not candidate.is_file():
        return False
    if platform.system() != "Windows":
        return os.access(candidate, os.X_OK)
    suffix = candidate.suffix.lower()
    return suffix == ".exe" or (suffix in {".cmd", ".bat"} and windows_npm_command(candidate, search_path) is not None)


def _find_in_search_path(
    binary_names: Iterable[str],
    *,
    engine_kind: str | None = None,
    search_path: str | None = None,
    home_dir: Path | None = None,
    include_login_shell: bool = True,
    data_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    is_windows = platform.system() == "Windows"
    combined_path = cli_search_path(search_path, include_login_shell=include_login_shell, data_root=data_root)

    directories = _standard_fallback_bin_dirs(home_dir, env if env is not None else os.environ, engine_kind)
    if is_windows:
        directories = [Path(part.strip('"')) for part in combined_path.split(os.pathsep) if part] + directories
    for name in binary_names:
        if is_windows:
            names = (
                (name,)
                if name.lower().endswith((".exe", ".cmd", ".bat"))
                else (f"{name}.exe", f"{name}.cmd", f"{name}.bat")
            )
        else:
            found = shutil.which(name, path=combined_path) if combined_path else None
            if found:
                return Path(found).absolute()
            names = (name,)
        for directory in directories:
            for target in names:
                candidate = directory / target
                if _is_runnable(candidate, combined_path):
                    return candidate.absolute()
    return None


def validate_explicit_cli_path(
    raw_path: str,
    *,
    data_root: Path | None = None,
    project_cwd: Path | None = None,
    require_exists: bool = True,
) -> tuple[Path, Path]:
    """Validate an explicit CLI path for absoluteness and optional existence."""
    del data_root, project_cwd
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned:
        raise CliPathInvalidError("CLI path must be a non-empty absolute path", message_key="cli_path_absolute")
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        raise CliPathInvalidError(
            f"CLI path must be absolute: {cleaned!r}", message_key="cli_path_absolute", path=cleaned
        )
    if require_exists and not candidate.is_file():
        raise CliPathInvalidError(
            f"CLI executable not found at {cleaned!r}", message_key="cli_path_missing", path=cleaned
        )
    real = Path(os.path.realpath(candidate))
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
    """Validate a literal ``argv`` array (executable + literal args, never shell-expanded)."""
    del project_cwd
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
        resolved_abs, _ = validate_explicit_cli_path(executable, require_exists=require_exists)
        return str(resolved_abs), literal_args

    found = _find_in_search_path(
        (executable,),
        search_path=search_path,
        home_dir=home_dir,
        include_login_shell=include_login_shell,
        data_root=data_root,
    )
    if found is not None:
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
    """Resolve an agent CLI: explicit path / env override > managed CLI > Desktop bundle > host PATH + login shell."""
    del project_cwd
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
        if (
            resolved
            and platform.system() == "Windows"
            and resolved.suffix.lower() in {".cmd", ".bat"}
            and not windows_npm_command(resolved, search_path)
        ):
            resolved = None
        if resolved is None and (explicit_path or "").strip():
            return ResolvedCli(engine_kind, None, None, "explicit")
        if resolved is not None:
            return ResolvedCli(engine_kind, str(resolved), os.path.realpath(resolved), "explicit")

    layout = DataRootLayout(data_root) if data_root is not None else DataRootLayout.current()
    if engine_kind == "pi" and platform.system() == "Windows" and (pi := managed_windows_pi(layout)):
        return ResolvedCli(engine_kind, str(pi), str(pi), "managed")
    if engine_kind == "pi" and (bundle := env_map.get("ARCREEL_PI_BUNDLED_PATH", "").strip()):
        managed = layout.cli_bin_dir / ("pi.exe" if platform.system() == "Windows" else "pi")
        if _is_runnable(managed, search_path):
            return ResolvedCli(engine_kind, str(managed), os.path.realpath(managed), "managed")
        bundled = Path(bundle).expanduser()
        if bundled.is_absolute() and _is_runnable(bundled, search_path):
            return ResolvedCli(engine_kind, str(bundled), os.path.realpath(bundled), "bundled")

    from_path = _find_in_search_path(
        spec.binary_names,
        engine_kind=engine_kind,
        env=env_map,
        search_path=search_path,
        home_dir=home_dir,
        include_login_shell=include_login_shell,
        data_root=data_root,
    )
    if from_path is not None:
        return ResolvedCli(
            engine_kind=engine_kind,
            executable_path=str(from_path),
            real_path=os.path.realpath(from_path),
            source="managed" if from_path.parent == layout.cli_bin_dir else "path",
        )

    return ResolvedCli(
        engine_kind=engine_kind,
        executable_path=None,
        real_path=None,
        source="none",
    )


__all__ = [
    "CLI_ENGINE_SPECS",
    "MANAGED_ENGINE_KINDS",
    "CliEngineSpec",
    "CliLifecycleError",
    "CliPathInvalidError",
    "CliResolutionSource",
    "ResolvedCli",
    "cli_search_path",
    "get_engine_cli_spec",
    "get_login_shell_path",
    "managed_windows_pi",
    "resolve_cli_executable",
    "validate_explicit_cli_path",
    "validate_literal_argv",
    "windows_npm_command",
]
