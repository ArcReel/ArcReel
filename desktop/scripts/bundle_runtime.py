"""Build on the target OS, using the repository lockfile and an embedded interpreter."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))

from desktop.scripts.runtime_manifest import (
    MAX_RUNTIME_FILES,
    PBS_PYTHON_VERSION,
    PI_VERSION,
    TARGETS,
    PruneSummary,
    RuntimeManifest,
    RuntimeTargetSpec,
    check_runtime,
    host_target,
    should_prune,
)

BACKEND_FILES = (
    "lib",
    "server",
    "alembic",
    "alembic.ini",
    "pyproject.toml",
    "agent_runtime_profile",
    "public",
    "LICENSE",
    "NOTICE",
    "LICENSES",
)


def download(cache: Path, name: str, url: str) -> Path:
    path = cache / name
    if not path.is_file():
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            archive = Path(tmp) / name
            with urllib.request.urlopen(url, timeout=120) as response, archive.open("wb") as out:
                shutil.copyfileobj(response, out)
            archive.replace(path)
    return path


def install(python: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv is required to build the desktop runtime")
    env = {**os.environ, "UV_COMPILE_BYTECODE": "0", "UV_LINK_MODE": "copy"}
    pip = [uv, "pip", "install", "--python", str(python), "--no-deps"]
    with tempfile.TemporaryDirectory() as tmp:
        reqs = Path(tmp) / "requirements.txt"
        subprocess.run(
            [
                uv,
                "export",
                "--frozen",
                "--no-dev",
                "--no-hashes",
                "--no-emit-project",
                "--no-emit-workspace",
                "--output-file",
                reqs,
            ],
            cwd=ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run([*pip, "-r", reqs], cwd=ROOT, env=env, check=True)
    subprocess.run(
        [*pip, "packages/arcreel-catalog-core", "packages/arcreel-market-core"], cwd=ROOT, env=env, check=True
    )


def copy_backend(dest: Path, include_frontend: bool) -> bool:
    frontend = include_frontend and (ROOT / "frontend/dist/index.html").is_file()
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", ".gitkeep")
    names = (*BACKEND_FILES, "frontend/dist") if frontend else BACKEND_FILES
    for name in names:
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, dest / name, ignore=ignore)
        else:
            shutil.copy2(src, dest / name)
    return frontend


def prune(root: Path, target: RuntimeTargetSpec) -> PruneSummary:
    summary = PruneSummary()
    stdlib = root / target.stdlib
    for directory, dirs, files in stdlib.walk():
        for name in [*dirs, *files]:
            path = directory / name
            folder = name in dirs
            if not should_prune(path.relative_to(stdlib), is_dir=folder):
                continue
            if folder:
                dirs.remove(name)
                shutil.rmtree(path)
                if directory == stdlib / "site-packages/botocore/data":
                    summary.removed_services += 1
            else:
                if path.suffix == ".pyi":
                    summary.removed_stubs += 1
                path.unlink()
            summary.removed_paths += 1
    # Remove build-only headers, Tcl/Tk assets, static import libs, and generated console wrappers.
    for rel in ("include", "tcl", "libs", "share"):
        extra = root / "python" / rel
        if extra.is_dir():
            shutil.rmtree(extra)
            summary.removed_paths += 1
    for pattern in ("bin/*", "Scripts/*", "DLLs/_tkinter*", "lib/tcl*", "lib/tk*"):
        for path in (root / "python").glob(pattern):
            if path.name.startswith("python"):
                continue
            if path.is_dir():
                if pattern.startswith("lib/"):
                    shutil.rmtree(path)
                    summary.removed_paths += 1
                continue
            path.unlink()
            summary.removed_paths += 1
    return summary


def pack_sdk(site: Path, name: str) -> None:
    """Keep the pure-Python SDK and its notices in one importable archive to offset startup caches."""
    package = site / name
    if not (package / "__init__.py").is_file():
        raise FileNotFoundError(package)
    archive = site / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        for path in sorted(package.rglob("*")):
            if path.is_file():
                if path.suffix.lower() in {".so", ".pyd", ".dll", ".dylib"}:
                    raise RuntimeError(f"Cannot zip native SDK dependency: {path}")
                output.write(path, path.relative_to(site))
    (site / f"{name}.pth").write_text(archive.name + "\n", encoding="utf-8")
    shutil.rmtree(package)


def compile_startup(python: Path, backend: Path, site: Path) -> int:
    script = Path(__file__).with_name("compile_runtime.py")
    with tempfile.TemporaryDirectory() as tmp:
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR") if key in os.environ}
        env.update(PYTHON_DOTENV_DISABLED="1", ARCREEL_DATA_DIR=tmp, HOME=tmp, USERPROFILE=tmp)
        output = subprocess.check_output(
            [python, "-s", "-E", "-B", "-P", "-X", "utf8", script, backend, site],
            cwd=tmp,
            env=env,
            encoding="utf-8",
            timeout=180,
        )
    return int(output.splitlines()[-1])


def extract_pi(archive_path: Path, root: Path, target: RuntimeTargetSpec) -> None:
    pi_dest = root / "pi"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / "stage"
        stage.mkdir()
        if target.pi_archive.endswith(".zip"):
            with zipfile.ZipFile(archive_path) as zipped:
                zipped.extractall(stage)
        else:
            with tarfile.open(archive_path) as archive:
                archive.extractall(stage, filter="data")
        nested = stage / "pi"
        source = nested if nested.is_dir() and (nested / Path(target.pi).name).is_file() else stage
        source.rename(pi_dest)
    if os.name != "nt":
        (root / target.pi).chmod(0o755)


def build(root: Path, target: RuntimeTargetSpec, args: argparse.Namespace) -> None:
    pbs = args.pbs_archive or download(args.cache_dir, target.pbs_archive, target.pbs_url)
    pi = args.pi_archive or download(args.cache_dir, target.pi_archive, target.pi_url)
    with tarfile.open(pbs) as archive:
        archive.extractall(root, filter="data")
    python = root / target.python
    version = subprocess.check_output([python, "-I", "--version"], text=True, encoding="utf-8").strip()
    if version != f"Python {PBS_PYTHON_VERSION}":
        raise RuntimeError(f"Unexpected PBS version: {version}")
    install(python)
    backend = root / "backend"
    frontend = copy_backend(backend, args.include_frontend)
    summary = prune(root, target)
    site = root / target.stdlib / "site-packages"
    pack_sdk(site, "anthropic")
    if target.name == "win32-x64":
        pack_sdk(site, "openai")
    hot_count = compile_startup(python, backend, site) if args.compile_app else 0
    extract_pi(pi, root, target)
    if (
        not (root / target.pi).is_file()
        or json.loads((root / "pi/package.json").read_text(encoding="utf-8"))["version"] != PI_VERSION
    ):
        raise RuntimeError(f"Expected standalone pi {PI_VERSION}")
    manifest_path = root / "runtime-manifest.json"
    manifest_path.touch()
    count, size = check_runtime(root, target, args.max_files)
    manifest = RuntimeManifest(target.name, count, summary, args.compile_app, frontend, compiled_hot_modules=hot_count)
    manifest_path.write_text(json.dumps(asdict(manifest), indent=2) + "\n", encoding="utf-8")
    print(
        f"Built {target.name}: {count} files, {size + manifest_path.stat().st_size} bytes, {summary.removed_services} botocore services pruned"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=TARGETS)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "desktop/build/runtime")
    parser.add_argument("--cache-dir", type=Path, default=ROOT / "desktop/.cache/downloads")
    parser.add_argument("--pbs-archive", type=Path)
    parser.add_argument("--pi-archive", type=Path)
    parser.add_argument("--include-frontend", action="store_true")
    parser.add_argument("--compile-app", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--max-files", type=int, default=MAX_RUNTIME_FILES)
    args = parser.parse_args()
    target = host_target()
    if args.target and args.target != target.name:
        parser.error("Build on the target platform to install native wheels")
    out = args.out_dir.absolute()
    if out.is_symlink() or (out.exists() and any(out.iterdir()) and not (out / "runtime-manifest.json").is_file()):
        parser.error(f"Refusing to replace unrelated directory: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp) / "runtime"
        build(stage, target, args)
        if not out.exists():
            stage.rename(out)
            return

        # Keep the backup outside the auto-cleaned stage in case rollback also fails.
        previous = out.rename(out.with_name(f".{out.name}.previous-{uuid4().hex}"))
        try:
            stage.rename(out)
        except OSError:
            try:
                previous.rename(out)
            except OSError as exc:
                raise RuntimeError(f"Could not restore runtime. Previous runtime retained at {previous}") from exc
            raise
        shutil.rmtree(previous)


if __name__ == "__main__":
    main()
