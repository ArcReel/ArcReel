import subprocess
from pathlib import Path

import yaml

_GITHUB = Path(__file__).resolve().parents[3] / ".github"


def test_only_highest_stable_tag_can_publish_latest(tmp_path: Path) -> None:
    guard = _GITHUB / "scripts/is-latest-stable.sh"

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args], cwd=tmp_path, check=True
        )

    def result(tag: str) -> str:
        return subprocess.check_output(["bash", guard, tag], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("commit", "--allow-empty", "--no-gpg-sign", "-qm", "base")
    git("tag", "v2.0.0-rc.1")
    assert result("v2.0.0-rc.1") == "is_latest=false"
    git("tag", "v1.0.0")
    git("tag", "v0.40.1")
    assert result("v0.40.1") == "is_latest=false"
    assert result("v1.0.0") == "is_latest=true"
    git("tag", "v1.9.0")
    git("tag", "v1.10.0")
    assert result("v1.10.0") == "is_latest=true"


def test_docker_image_scans_only_check_vulnerabilities() -> None:
    for workflow in ("docker-edge.yml", "docker-release.yml"):
        jobs = yaml.safe_load((_GITHUB / "workflows" / workflow).read_text())["jobs"]
        scans = [
            step
            for job in jobs.values()
            for step in job["steps"]
            if step.get("uses", "").startswith("aquasecurity/trivy-action@")
        ]
        assert scans, workflow
        assert all(step["with"].get("scanners") == "vuln" for step in scans), workflow


def test_desktop_uploads_depend_only_on_the_builds() -> None:
    jobs = yaml.safe_load((_GITHUB / "workflows/desktop-release.yml").read_text())["jobs"]
    uploads = {
        name
        for name, job in jobs.items()
        for step in job["steps"]
        if "gh release upload" in step.get("run", "") or "aws s3 cp" in step.get("run", "")
    }
    assert len(uploads) == 2
    for name in uploads:
        assert set(jobs[name]["needs"]) == {"build-macos", "build-windows"}
