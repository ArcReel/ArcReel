import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.skipif(os.name == "nt", reason="bash template script")
def test_bootstrap_excludes_nested_private_files_without_rsync(tmp_path):
    source = tmp_path / "template"
    script = source / "scripts/bootstrap_new_project.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / script.name, script)
    for name in [
        "frontend/.env",
        "frontend/.env.example",
        "nested/.git/config",
        "lib/__pycache__/a.pyc",
        "projects/x",
        "test/projects/sample",
    ]:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("bash", "dirname", "cp", "rm", "mkdir", "python3"):
        (tools / name).symlink_to(sys.executable if name == "python3" else shutil.which(name))

    def bootstrap(target):
        return subprocess.run([str(script), str(target)], cwd=source, env={"PATH": str(tools)}, check=False)

    dest = tmp_path / "dest"
    assert bootstrap(dest).returncode == 0
    assert sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file()) == [
        "frontend/.env.example",
        "scripts/bootstrap_new_project.sh",
        "test/projects/sample",
    ]
    assert bootstrap("./nested/new").returncode != 0
    assert not (source / "nested/new").exists()


def test_missing_projects_root_fails_migration(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/migrate_clean_redundant_fields.py"), "--data-root", str(tmp_path)],
        check=False,
        capture_output=True,
    )
    assert result.returncode == 1
    assert os.fsencode(tmp_path / "projects") in result.stderr
