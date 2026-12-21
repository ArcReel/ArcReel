"""Pinned desktop runtimes and platform-independent packaging rules."""

import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path, PurePath, PureWindowsPath
from urllib.parse import quote, unquote

PBS_RELEASE_TAG = "20261215"
PBS_PYTHON_VERSION = "3.14.11"
PI_VERSION = "1.10.0"
MAX_RUNTIME_FILES = 16_000
BOTOCORE_KEEP_SERVICES = frozenset({"s3"})


@dataclass(frozen=True)
class RuntimeTargetSpec:
    name: str
    triple: str
    pi_archive: str
    python: str
    stdlib: str
    pi: str

    @property
    def pbs_archive(self) -> str:
        return f"cpython-{PBS_PYTHON_VERSION}+{PBS_RELEASE_TAG}-{self.triple}-install_only.tar.gz"

    @property
    def pbs_url(self) -> str:
        return f"https://github.com/astral-sh/python-build-standalone/releases/download/{PBS_RELEASE_TAG}/{quote(self.pbs_archive)}"

    @property
    def pi_url(self) -> str:
        return f"https://github.com/earendil-works/pi/releases/download/v{PI_VERSION}/{self.pi_archive}"


TARGETS = {
    "darwin-arm64": RuntimeTargetSpec(
        "darwin-arm64",
        "aarch64-apple-darwin",
        "pi-darwin-arm64.tar.gz",
        "python/bin/python3",
        "python/lib/python3.14",
        "pi/pi",
    ),
    "win32-x64": RuntimeTargetSpec(
        "win32-x64",
        "x86_64-pc-windows-msvc",
        "pi-windows-x64.zip",
        "python/python.exe",
        "python/Lib",
        "pi/pi.exe",
    ),
}


def host_target() -> RuntimeTargetSpec:
    arch = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(arch, arch)
    name = f"{sys.platform}-{arch}"
    if name not in TARGETS:
        raise RuntimeError(f"Unsupported desktop target: {name}")
    return TARGETS[name]


@dataclass
class PruneSummary:
    removed_paths: int = 0
    removed_services: int = 0
    removed_stubs: int = 0


@dataclass(frozen=True)
class RuntimeManifest:
    target: str
    file_count: int
    prune: PruneSummary
    compiled_app: bool
    frontend: bool
    compiled_hot_modules: int = 0
    python_version: str = PBS_PYTHON_VERSION
    pbs_release_tag: str = PBS_RELEASE_TAG
    pi_version: str = PI_VERSION


def should_prune(path: PurePath, *, is_dir: bool) -> bool:
    """Path relative to the embedded standard library (Lib on Windows)."""
    if path.name == "__pycache__":
        return True
    if not is_dir and path.parts[0] == "site-packages" and (path.suffix == ".pyi" or path.name == "py.typed"):
        return True
    match path.parts:
        case ("test" | "idlelib" | "tkinter" | "turtledemo" | "ensurepip",):
            return True
        case ("lib-dynload", name):
            return name.startswith("_tkinter")
        case ("site-packages", name):
            return name == "pip" or (name.startswith("pip-") and name.endswith(".dist-info"))
        case ("site-packages", "botocore", "data", service):
            return is_dir and service not in BOTOCORE_KEEP_SERVICES
        case ("site-packages", workspace, "direct_url.json" | "uv_build.json" | "uv_cache.json"):
            return workspace.startswith(("arcreel_catalog_core-", "arcreel_market_core-")) and workspace.endswith(
                ".dist-info"
            )
    return False


def has_editable_path(content: str, checkout: Path) -> bool:
    root = checkout.as_posix().casefold()
    for raw in content.splitlines():
        line = unquote(raw.strip()).replace("\\", "/").casefold()
        if not line or line.startswith("#"):
            continue
        if (
            root in line
            or re.search(r"(?:^|/)packages/", line)
            or "__editable__" in line
            or line.startswith(("/", "file:"))
            or PureWindowsPath(line).is_absolute()
        ):
            return True
    return False


def check_runtime(root: Path, target: RuntimeTargetSpec, max_files: int = MAX_RUNTIME_FILES) -> tuple[int, int]:
    site = root / target.stdlib / "site-packages"
    if not site.is_dir():
        raise FileNotFoundError(site)
    count = size = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        count += 1
        size += path.stat().st_size
        if (
            path.is_relative_to(site)
            and path.suffix in {".pth", ".egg-link"}
            and has_editable_path(path.read_text(encoding="utf-8"), Path(__file__).resolve().parents[2])
        ):
            raise RuntimeError(f"Build-host path in {path}")
    if count > max_files:
        raise RuntimeError(f"Runtime contains {count} files (maximum {max_files})")
    return count, size
