import subprocess
import sys
from importlib.util import cache_from_source
from pathlib import Path

import pytest

from desktop.scripts import bundle_runtime as bundle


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
