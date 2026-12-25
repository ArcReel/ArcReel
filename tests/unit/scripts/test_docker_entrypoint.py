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
def test_root_setup_uses_configured_data_directory(variable, owner, operation):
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
    root_attempt = subprocess.run(
        ["sh", "-c", stubs + entrypoint],
        env={"PATH": os.defpath, variable: "/", "OWNER": str(owner), "AUTH_ENABLED": "false"},
        text=True,
        capture_output=True,
    )
    assert root_attempt.returncode != 0
    assert "chown" not in root_attempt.stdout
    assert "find" not in root_attempt.stdout

    output = subprocess.check_output(
        ["sh", "-c", stubs + entrypoint],
        env={"PATH": os.defpath, variable: "/data/my projects", "OWNER": str(owner), "AUTH_ENABLED": "false"},
        text=True,
    )
    assert "mkdir /data/my projects" in output.splitlines()
    assert output.splitlines().count("stat /data/my projects") == 2
    assert f"{operation} /data/my projects" in output.splitlines()
