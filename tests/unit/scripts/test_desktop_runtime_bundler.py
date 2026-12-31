import subprocess
import sys
import tarfile
import zipfile
from importlib.util import cache_from_source
from pathlib import Path

import pytest

from desktop.scripts import bundle_runtime as bundle
from desktop.scripts.runtime_manifest import TARGETS, check_runtime, has_editable_path

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("name", "triple", "pi"),
    [
        ("win32-x64", "x86_64-pc-windows-msvc", "pi-windows-x64.zip"),
        ("darwin-arm64", "aarch64-apple-darwin", "pi-darwin-arm64.tar.gz"),
    ],
)
def test_pinned_archives(name, triple, pi):
    spec = TARGETS[name]
    assert spec.pbs_url.endswith(f"/20261215/cpython-3.14.11%2B20261215-{triple}-install_only.tar.gz")
    assert spec.pi_url.endswith(f"/v1.10.0/{pi}")


@pytest.mark.parametrize("name", ["win32-x64", "darwin-arm64"])
def test_prune_preserves_s3_metadata_and_ordinary_packages(tmp_path, name):
    target = TARGETS[name]
    lib = tmp_path / target.stdlib
    removed = [
        "ensurepip/__init__.py",
        "test/test_x.py",
        "idlelib/main.py",
        "tkinter/__init__.py",
        "turtledemo/x.py",
        "lib-dynload/_tkinter.so",
        "site-packages/pip/main.py",
        "site-packages/pip-26.dist-info/METADATA",
        "site-packages/foo/__pycache__/bar.pyc",
        "site-packages/foo/bar.pyi",
        "site-packages/standalone.pyi",
        "site-packages/foo/py.typed",
        "site-packages/botocore/data/ec2/model.json",
        "site-packages/arcreel_market_core-1.dist-info/direct_url.json",
    ]
    retained = [
        "site-packages/botocore/data/s3/model.json",
        "site-packages/botocore/data/endpoints.json",
        "site-packages/botocore/data/_retry.json",
        "site-packages/pipeline/__init__.py",
        "site-packages/arcreel_market_core-1.dist-info/METADATA",
        "site-packages/foo/bar.py",
        "site-packages/foo/bar.pyi.txt",
        "stdlib.pyi",
    ]
    for name_ in removed + retained:
        path = lib / name_
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (tmp_path / "python/include/Python.h").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "python/include/Python.h").touch()
    (tmp_path / "python/tcl/init.tcl").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "python/tcl/init.tcl").touch()
    (tmp_path / "python/libs/python314.lib").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "python/libs/python314.lib").touch()
    summary = bundle.prune(tmp_path, target)
    assert summary.removed_services == 1
    assert summary.removed_stubs == 2
    assert sorted(p.relative_to(lib).as_posix() for p in lib.rglob("*") if p.is_file()) == sorted(retained)
    assert not (tmp_path / "python/include").exists()
    assert not (tmp_path / "python/tcl").exists()
    assert not (tmp_path / "python/libs").exists()


def test_extract_pi_handles_flat_zip_and_nested_tarball(tmp_path):
    flat_zip = tmp_path / "pi-windows-x64.zip"
    with zipfile.ZipFile(flat_zip, "w") as zf:
        zf.writestr("pi.exe", "bin")
        zf.writestr("package.json", '{"version": "1.10.0"}')
    win_root = tmp_path / "win"
    win_root.mkdir()
    bundle.extract_pi(flat_zip, win_root, TARGETS["win32-x64"])
    assert (win_root / "pi/pi.exe").is_file()
    assert (win_root / "pi/package.json").is_file()

    nested_tar = tmp_path / "pi-darwin-arm64.tar.gz"
    src_pi = tmp_path / "src_pi" / "pi"
    src_pi.mkdir(parents=True)
    (src_pi / "pi").write_text("#!/bin/sh\n", encoding="utf-8")
    (src_pi / "package.json").write_text('{"version": "1.10.0"}', encoding="utf-8")
    with tarfile.open(nested_tar, "w:gz") as tf:
        tf.add(src_pi, arcname="pi")
    mac_root = tmp_path / "mac"
    mac_root.mkdir()
    bundle.extract_pi(nested_tar, mac_root, TARGETS["darwin-arm64"])
    assert (mac_root / "pi/pi").is_file()
    assert (mac_root / "pi/package.json").is_file()


@pytest.mark.parametrize(
    "content",
    [r"C:\src\repo\packages\core", "../packages/catalog", "file:///src%20tree/core", "import __editable___core"],
)
def test_portable_path_detection(content):
    assert has_editable_path(content, Path("/checkout"))


def test_portable_path_detection_ignores_comments():
    assert not has_editable_path("# /checkout/packages/ignored\nlocal_module", Path("/checkout"))


@pytest.mark.parametrize("suffix", [".pth", ".egg-link"])
def test_invariants_check_paths_and_count_all_runtime_files(tmp_path, suffix):
    target = TARGETS["darwin-arm64"]
    site = tmp_path / target.stdlib / "site-packages"
    site.mkdir(parents=True)
    link = site / f"core{suffix}"
    link.write_text("/other/build/repo/core", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Build-host path"):
        check_runtime(tmp_path, target)
    link.write_text("local", encoding="utf-8")
    (tmp_path / "runtime-manifest.json").touch()
    assert check_runtime(tmp_path, target, 2) == (2, 5)
    with pytest.raises(RuntimeError, match="maximum 1"):
        check_runtime(tmp_path, target, 1)


def test_copy_skips_caches_and_only_includes_built_frontend(tmp_path, monkeypatch):
    monkeypatch.setattr(bundle, "ROOT", tmp_path)
    for name in bundle.BACKEND_FILES:
        (tmp_path / name).mkdir()
    for rel in [
        "lib/module.py",
        "lib/__pycache__/file",
        "server/old.pyc",
        "public/.DS_Store",
        "frontend/dist/index.html",
        ".env",
    ]:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    dest = tmp_path / "backend"
    assert bundle.copy_backend(dest, True)
    assert {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()} == {
        "frontend/dist/index.html",
        "lib/module.py",
    }
    (tmp_path / "frontend/dist/index.html").unlink()
    assert not bundle.copy_backend(tmp_path / "missing", True)


def test_compile_startup_only_caches_imported_dependencies_and_app(tmp_path):
    backend = tmp_path / "backend"
    site = tmp_path / "site-packages"
    for name, source in {
        "backend/server/__init__.py": "",
        "backend/server/app.py": "import hot\n",
        "backend/lib/unused.py": "",
        "site-packages/uvicorn.py": "import os\nassert os.environ['PYTHON_DOTENV_DISABLED'] == '1'\n",
        "site-packages/hot.py": "import sys\nsys.modules['alias'] = sys.modules[__name__]\n",
        "site-packages/cold.py": "invalid syntax",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    assert bundle.compile_startup(Path(sys.executable), backend, site) == 2
    expected = [site / "hot.py", site / "uvicorn.py", *backend.rglob("*.py")]
    assert set(tmp_path.rglob("*.pyc")) == {Path(cache_from_source(str(p))) for p in expected}


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_packed_sdk_is_relocatable_and_keeps_notices(tmp_path, name):
    site = tmp_path / "site-packages"
    package = site / name
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("from .messages import create\n", encoding="utf-8")
    (package / "messages.py").write_text("create = 42\n", encoding="utf-8")
    (package / "LICENSE").write_bytes(b"license")
    bundle.pack_sdk(site, name)
    moved = site.rename(tmp_path / "移动 site")
    assert not (moved / name).exists()
    code = """
import site, sys
site.addsitedir(sys.argv[1])
from importlib import import_module
from importlib.resources import files
sdk = import_module(sys.argv[2])
assert sdk.create == 42
assert files(sdk).joinpath("LICENSE").read_bytes() == b"license"
"""
    subprocess.run([sys.executable, "-I", "-S", "-c", code, moved, name], check=True)


@pytest.mark.parametrize("restore_blocked", [False, True])
def test_install_failure_preserves_previous_runtime(tmp_path, monkeypatch, restore_blocked):
    out = tmp_path / "runtime"
    out.mkdir()
    (out / "runtime-manifest.json").write_text("original")
    monkeypatch.setattr(sys, "argv", ["bundle_runtime.py", "--out-dir", str(out)])
    monkeypatch.setattr(bundle, "host_target", lambda: TARGETS["win32-x64"])

    def build(stage, target, args):
        stage.mkdir()
        (stage / "runtime-manifest.json").write_text("replacement")

    rename = Path.rename

    def rename_with_lock(source, destination):
        if destination == out and (restore_blocked or (source / "runtime-manifest.json").read_text() == "replacement"):
            raise PermissionError("locked")
        return rename(source, destination)

    monkeypatch.setattr(bundle, "build", build)
    monkeypatch.setattr(Path, "rename", rename_with_lock)
    with pytest.raises((PermissionError, RuntimeError)) as failure:
        bundle.main()
    (manifest,) = tmp_path.rglob("runtime-manifest.json")
    assert manifest.read_text() == "original"
    if restore_blocked:
        assert str(manifest.parent) in str(failure.value)
    else:
        assert manifest.parent == out


@pytest.mark.parametrize("mutation", ["overwrite", "rename"])
def test_smoke_rejects_runtime_changes_even_at_constant_file_count(tmp_path, monkeypatch, mutation):
    from desktop.scripts import verify_runtime as smoke

    target = TARGETS["darwin-arm64"]
    site = tmp_path / target.stdlib / "site-packages"
    site.mkdir(parents=True)
    module = site / "example.py"
    module.write_bytes(b"x = 1")

    def change_runtime(*args):
        if mutation == "overwrite":
            module.write_bytes(b"x = 2")
        else:
            module.rename(site / "renamed.py")

    monkeypatch.setattr(smoke, "host_target", lambda: target)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: smoke.PI_VERSION)
    monkeypatch.setattr(smoke, "verify_sidecar", change_runtime)
    with pytest.raises(RuntimeError, match="Runtime mutated"):
        smoke.verify(tmp_path)
