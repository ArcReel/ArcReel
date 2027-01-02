import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("sh") is None, reason="Docker entrypoint requires sh")
@pytest.mark.parametrize(
    ("variable", "owner", "operation"),
    [
        ("ARCREEL_DATA_DIR", 1000, "find"),
        ("AI_ANIME_PROJECTS", 0, "chown"),
    ],
)
@pytest.mark.parametrize("use_link", [False, True])
def test_root_setup_uses_configured_data_directory(tmp_path, variable, owner, operation, use_link):
    # Simulate the root phase without touching host accounts or changing any permissions.
    entrypoint = Path("scripts/docker-entrypoint.sh").read_text(encoding="utf-8")
    stubs = """
ls() { :; }
grep() { return 1; }
id() { if [ "$#" = 1 ]; then echo 0; else echo 1000; fi; }
mkdir() { echo "mkdir $2"; }
stat() { echo "stat $3" >&3; echo "$OWNER"; }
chown() { echo "chown $3"; }
find() { echo "find $1"; }
command() { echo /usr/bin/true; }
exec 3>&1
"""
    root_link = tmp_path / "root-link"
    root_link.symlink_to("/", target_is_directory=True)
    env = {"PATH": os.defpath, "OWNER": str(owner), "AUTH_ENABLED": "false"}
    root_attempt = subprocess.run(
        ["sh", "-c", stubs + entrypoint],
        env={**env, variable: str(root_link)},
        text=True,
        capture_output=True,
    )
    assert root_attempt.returncode != 0
    assert "chown" not in root_attempt.stdout
    assert "find" not in root_attempt.stdout

    data = tmp_path / "actual data"
    data.mkdir()
    link = tmp_path / "my projects"
    link.symlink_to(data, target_is_directory=True)
    configured = link if use_link else data
    overrides = {"ARCREEL_DATA_DIR": "  \t", "AI_ANIME_PROJECTS": "ignored"}
    overrides[variable] = str(configured) if use_link else f"  {configured} \t"
    output = subprocess.check_output(
        ["sh", "-c", stubs + entrypoint],
        env={**env, **overrides},
        text=True,
    )
    assert f"mkdir {configured}" in output.splitlines()
    assert output.splitlines().count(f"stat {data.resolve()}") == 2
    assert f"{operation} {data.resolve()}" in output.splitlines()


@pytest.mark.skipif(shutil.which("sh") is None, reason="Docker entrypoint requires sh")
def test_nonroot_falls_back_to_default_for_blank_data_paths():
    entrypoint = Path("scripts/docker-entrypoint.sh").read_text(encoding="utf-8")
    output = subprocess.check_output(
        ["sh", "-c", "id() { echo 1000; }\n" + entrypoint, "entrypoint", "printenv", "PATH"],
        env={"PATH": os.defpath, "ARCREEL_DATA_DIR": "  \t", "AI_ANIME_PROJECTS": "\n "},
        text=True,
    )
    assert output.strip().endswith(":/app/projects/runtime/cli-bin")
