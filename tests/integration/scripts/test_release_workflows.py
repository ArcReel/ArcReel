import json
import subprocess
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[3]
_GITHUB = _REPO_ROOT / ".github"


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


def test_release_please_catalog_check_uses_zero_dep_provider_set() -> None:
    from arcreel_catalog_core.endpoints import BUILTIN_PROVIDER_ENDPOINTS
    from lib.config.registry import PROVIDER_REGISTRY

    assert set(BUILTIN_PROVIDER_ENDPOINTS) == set(PROVIDER_REGISTRY)

    jobs = yaml.safe_load((_GITHUB / "workflows/release-please.yml").read_text())["jobs"]
    step = next(s for s in jobs["release-please"]["steps"] if s.get("name") == "Upgrade catalog data package")
    script = step["run"]
    assert "from arcreel_catalog_core.endpoints import BUILTIN_PROVIDER_ENDPOINTS" in script
    assert "from lib." not in script


def test_release_please_hides_refactor_and_docs_sections() -> None:
    config = json.loads((_REPO_ROOT / ".release-please-config.json").read_text(encoding="utf-8"))
    sections = {entry["type"]: entry for entry in config["packages"]["."]["changelog-sections"]}
    assert sections["refactor"]["hidden"] is True
    assert sections["docs"]["hidden"] is True
    for visible_type in ("feat", "fix", "perf", "revert"):
        assert sections[visible_type]["hidden"] is False


def test_release_workflows_format_release_notes_in_order() -> None:
    rp_steps = yaml.safe_load((_GITHUB / "workflows/release-please.yml").read_text(encoding="utf-8"))["jobs"][
        "release-please"
    ]["steps"]
    assert any(
        "scripts/format_release_notes.py" in step.get("run", "") and "--apply" in step.get("run", "")
        for step in rp_steps
    )

    publish_steps = yaml.safe_load((_GITHUB / "workflows/desktop-release.yml").read_text(encoding="utf-8"))["jobs"][
        "publish-github-release"
    ]["steps"]
    checkout_idx = next(i for i, s in enumerate(publish_steps) if s.get("uses", "").startswith("actions/checkout@"))
    download_idx = next(
        i for i, s in enumerate(publish_steps) if s.get("uses", "").startswith("actions/download-artifact@")
    )
    upload_idx = next(i for i, s in enumerate(publish_steps) if "gh release upload" in s.get("run", ""))
    format_idx = next(
        i
        for i, s in enumerate(publish_steps)
        if "scripts/format_release_notes.py" in s.get("run", "") and "--assets-dir release" in s.get("run", "")
    )
    assert checkout_idx < download_idx < upload_idx < format_idx


def test_desktop_automatic_updates_use_latest_stable_tag() -> None:
    steps = yaml.safe_load((_GITHUB / "workflows/desktop-release.yml").read_text())["jobs"]["publish-r2"]["steps"]
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    guard = next(s for s in steps if "is-latest-stable.sh" in s.get("run", ""))
    publish = next(s for s in steps if "aws s3 cp" in s.get("run", ""))
    assert steps.index(guard) < steps.index(publish)
    assert "steps.version_guard.outputs.is_latest == 'true'" in publish["if"]
    assert "inputs.publish_r2" in publish["if"]


def test_ci_covers_lint_and_image_inputs() -> None:
    action = yaml.safe_load((_GITHUB / "actions/domain-filter/action.yml").read_text())
    filters = yaml.safe_load(next(s for s in action["runs"]["steps"] if s.get("id") == "filter")["with"]["filters"])
    assert ".pre-commit-config.yaml" in filters["workflow"]
    edge = yaml.safe_load((_GITHUB / "workflows/docker-edge.yml").read_text())
    for paths in (filters["docker"], edge[True]["push"]["paths"]):
        assert {"LICENSE", "NOTICE", "LICENSES/**"} <= set(paths)
