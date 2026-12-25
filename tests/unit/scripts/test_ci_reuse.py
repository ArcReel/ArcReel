from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_required, ci_reuse

_GITHUB = Path(__file__).resolve().parents[3] / ".github"
_CHECKOUT = "a" * 40
_RUNS = "actions/workflows/test.yml/runs?event=pull_request&head_sha=head&per_page=10"
_JOBS = "actions/runs/42/attempts/2/jobs?per_page=100"


def _domains(*enabled: str) -> dict[str, str]:
    return {name: "true" if name in enabled else "false" for name in ci_reuse.DOMAINS}


@pytest.fixture(scope="module")
def jobs() -> dict[str, Any]:
    return yaml.safe_load((_GITHUB / "workflows/test.yml").read_text(encoding="utf-8"))["jobs"]


def test_workflow_contract(jobs: dict[str, Any]) -> None:
    action = yaml.safe_load((_GITHUB / "actions/domain-filter/action.yml").read_text(encoding="utf-8"))
    assert set(action["outputs"]) == ci_reuse.DOMAINS
    matrix = jobs["backend-tests"]["strategy"]["matrix"]
    assert tuple(row["suite"] for row in matrix["include"]) == ci_reuse.SUITES
    assert {row["suite"]: row["shard"] for row in matrix["include"] if row["path"] == "tests/integration"} == {
        "integration-1": "1/2",
        "integration-2": "2/2",
    }
    assert set(jobs["ci-required"]["needs"]) == ci_reuse.required_job_ids(_domains(*ci_reuse.DOMAINS), full=True)
    assert "PR checkout ${{ github.event.number }} ${{ github.sha }}" in {
        step.get("name") for step in jobs["changes"]["steps"]
    }


def test_optional_steps_match_successful_pr(jobs: dict[str, Any]) -> None:
    for job_id, job in jobs.items():
        suites = ci_reuse.SUITES if job_id == "backend-tests" else ("",)
        for suite in suites:
            name = job.get("name", job_id).replace("${{ matrix.suite }}", suite)
            optional = ci_reuse.optional_steps_for_job(name)
            for step in job["steps"]:
                condition = step.get("if", "")
                if condition.startswith("github.event_name == 'push'"):
                    skipped = True
                else:
                    skipped = {
                        "": False,
                        "github.event_name == 'pull_request'": False,
                        "failure()": True,
                        "failure() || cancelled()": True,
                        "startsWith(matrix.suite, 'integration')": not suite.startswith("integration"),
                    }[condition]
                assert (step.get("name") in optional) == skipped, (name, step)


def test_frontend_static_only_checks_frontend_changes(jobs: dict[str, Any]) -> None:
    static = jobs["frontend-static"]
    assert static["if"] == "needs.changes.outputs.frontend == 'true'"
    checks = {"pnpm typecheck", "pnpm lint", "pnpm knip", "pnpm lint:deps"}
    assert checks <= {step.get("run") for step in static["steps"]}
    assert checks.isdisjoint(step.get("run") for step in jobs["browser-build"]["steps"])
    assert not any("vite build" in step.get("run", "") for step in static["steps"])


def test_live_e2e_waits_for_browser_build(jobs: dict[str, Any]) -> None:
    build = jobs["browser-build"]
    live = jobs["e2e-live"]
    assert build["needs"] == "changes"
    assert set(live["needs"]) == {"changes", "browser-build"}
    assert build["if"] == "needs.changes.outputs.backend == 'true' || needs.changes.outputs.frontend == 'true'"
    assert live["if"] == build["if"]
    steps = {step["name"]: step for step in build["steps"] if "name" in step}
    assert steps["Build"]["run"].splitlines() == [
        "pnpm exec vite build",
        'node e2e/build-artifact.ts pack "$RUNNER_TEMP/browser-build"',
    ]
    restore = yaml.safe_load((_GITHUB / "actions/restore-browser-build/action.yml").read_text(encoding="utf-8"))
    assert steps["Upload shared browser build"]["with"]["name"] == restore["runs"]["steps"][0]["with"]["name"]


def test_desktop_smoke_package_inputs() -> None:
    workflow = yaml.load((_GITHUB / "workflows/desktop-smoke.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    paths = workflow["on"]["pull_request"]["paths"]
    assert {path for path in paths if path.startswith("packages/")} == {
        "packages/*/src/**",
        "packages/*/pyproject.toml",
    }


@pytest.fixture
def evidence() -> dict[str, Any]:
    pull = {
        "number": 7,
        "merged_at": "today",
        "merge_commit_sha": "main",
        "base": {"ref": "main", "repo": {"full_name": "a/b"}},
        "head": {"sha": "head"},
    }
    run = {"id": 42, "run_attempt": 2, "head_sha": "head", "event": "pull_request", "conclusion": "success"}
    jobs = []
    for name in (
        "changes",
        "backend-static",
        *(f"Backend tests ({suite})" for suite in ci_reuse.SUITES),
        "postgres-compat (16)",
        "browser-build",
        "e2e-live",
        "website-checks",
        "ci-required",
    ):
        step = f"PR checkout 7 {_CHECKOUT}" if name == "changes" else "Run checks"
        steps = [{"name": label, "conclusion": "success"} for label in ("Set up job", step, "Complete job")]
        jobs.append({"name": name, "conclusion": "success", "steps": steps})
    jobs.append({"name": "frontend-static", "conclusion": "skipped", "steps": []})
    return {
        "commits/main/pulls": [pull],
        _RUNS: {"workflow_runs": [run]},
        _JOBS: {"jobs": jobs, "total_count": len(jobs)},
        f"git/commits/{_CHECKOUT}": {"parents": [{"sha": "base"}, {"sha": "head"}], "tree": {"sha": "tree"}},
    }


def _verify(evidence: dict[str, Any], *paths: str, workflow: bool = False) -> int | None:
    def git(*args: str) -> str:
        if args[0] == "diff":
            return "".join(f"{path}\0" for path in paths)
        return {"main^1": "base", "main^{tree}": "tree"}[args[-1]]

    domains = _domains("backend", "website")
    if workflow:
        domains["workflow"] = "true"
    return ci_reuse.verified_run("base", "main", domains, run_git=git, fetch_api=evidence.__getitem__, repo="a/b")


def test_reuse_equivalent_merge_with_tests_packages_migrations_and_translations(evidence: dict[str, Any]) -> None:
    assert (
        _verify(
            evidence,
            "lib/foo.py",
            "tests/unit/test_foo.py",
            "tests/conftest.py",
            "packages/arcreel-market-core/src/x.py",
            "alembic/versions/x.py",
            "website/i18n/en/x.md",
        )
        == 42
    )


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/test.yml",
        ".github/actions/domain-filter/action.yml",
        "scripts/ci_reuse.py",
        "scripts/ci_required.py",
        ".gitignore",
    ],
)
def test_reject_gate_changes(evidence: dict[str, Any], path: str) -> None:
    assert _verify(evidence, "lib/foo.py", path) is None


def test_reject_empty_paths_or_workflow_domain() -> None:
    assert not ci_reuse.reusable_paths([], _domains())
    assert not ci_reuse.reusable_paths(["lib/foo.py", ""], _domains("backend"))
    assert _verify({}, "lib/foo.py", workflow=True) is None


@pytest.mark.parametrize(("conclusion", "expected"), [("cancelled", 42), ("failure", None)])
def test_latest_non_cancelled_attempt(evidence: dict[str, Any], conclusion: str, expected: int | None) -> None:
    runs = evidence[_RUNS]["workflow_runs"]
    runs.insert(0, runs[0] | {"id": 43, "conclusion": conclusion})
    assert _verify(evidence, "lib/foo.py") == expected


@pytest.mark.parametrize(
    "case", ["direct", "stacked", "advanced", "tree", "marker", "skipped-job", "skipped-step", "missing-page"]
)
def test_reject_incomplete_or_mismatched_evidence(evidence: dict[str, Any], case: str) -> None:
    tested = evidence[f"git/commits/{_CHECKOUT}"]
    page = evidence[_JOBS]
    jobs = {job["name"]: job for job in page["jobs"]}
    match case:
        case "direct":
            evidence["commits/main/pulls"] = []
        case "stacked":
            evidence["commits/main/pulls"][0]["base"]["ref"] = "feat/parent"
        case "advanced":
            tested["parents"][0]["sha"] = "older"
        case "tree":
            tested["tree"]["sha"] = "different"
        case "marker":
            jobs["changes"]["steps"][1]["name"] = "Checkout"
        case "skipped-job":
            jobs["browser-build"]["conclusion"] = "skipped"
        case "skipped-step":
            jobs["backend-static"]["steps"][1]["conclusion"] = "skipped"
        case "missing-page":
            page["total_count"] += 1
    assert _verify(evidence, "lib/foo.py") is None


def test_ci_required_accepts_reuse(jobs: dict[str, Any]) -> None:
    needs: dict[str, Any] = {name: {"result": "skipped"} for name in jobs["ci-required"]["needs"]}
    needs["changes"] = {"result": "success", "outputs": _domains() | {"full": "false", "reused": "true"}}
    assert ci_required.failures(needs) == []


def test_ci_required_reports_missing_failed_and_skipped_jobs() -> None:
    needs = {
        "changes": {"result": "success", "outputs": _domains("frontend") | {"full": "false"}},
        "frontend-tests": {"result": "failure"},
        "e2e-live": {"result": "skipped"},
    }
    assert ci_required.failures(needs) == [
        "browser-build: missing",
        "e2e-live: skipped",
        "frontend-static: missing",
        "frontend-tests: failure",
    ]
