import json
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest

from scripts import ci_test_health


def run(
    run_id: int,
    created: str,
    finished: str,
    *,
    workflow: str = "test",
    head: str = "abc",
    conclusion: str | None = "success",
    attempt: int = 1,
    started: str | None = None,
) -> dict[str, Any]:
    return {
        "id": run_id,
        "event": "pull_request",
        "path": f".github/workflows/{workflow}.yml",
        "workflow_id": {"test": 100, "codeql": 200, "desktop-smoke": 300}[workflow],
        "name": {"test": "Tests", "codeql": "CodeQL", "desktop-smoke": "Desktop packaged smoke"}[workflow],
        "head_branch": "feature",
        "head_repository": {"id": 1},
        "head_sha": head,
        "created_at": f"2026-12-06T12:{created}Z",
        "updated_at": f"2026-12-06T12:{finished}Z",
        "run_started_at": f"2026-12-06T12:{started or created}Z",
        "run_attempt": attempt,
        "status": "in_progress" if conclusion is None else "completed",
        "conclusion": conclusion,
    }


def test_saved_report_counts_events_and_keeps_retry_latency_separate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = [
        run(1, "00:00", "00:30"),
        run(2, "00:02", "01:20", workflow="codeql"),
        run(3, "00:01", "02:00", workflow="desktop-smoke", conclusion="failure"),
        run(4, "00:50", "01:30"),
        run(5, "00:50", "01:20", workflow="codeql"),
        run(6, "03:00", "03:40", head="to-cancel", conclusion="cancelled"),
        run(7, "03:00", "03:50", head="to-cancel", workflow="codeql"),
        run(8, "04:00", "04:20", head="queued", conclusion=None),
        run(9, "05:00", "09:40", head="retry", attempt=2, started="09:10"),
        run(10, "10:00", "11:00", head="failed", conclusion="failure"),
    ]
    for row in runs:
        if row["id"] in {6, 7, 8, 9}:
            continue
        job = {
            "id": row["id"],
            "name": "checks",
            "run_attempt": 1,
            "started_at": row["created_at"],
            "completed_at": row["updated_at"],
            "conclusion": row["conclusion"],
        }
        if row["id"] == 3:
            # A renamed desktop step stays separate even if its label matches the Tests workflow.
            job["steps"] = [{"name": "Run tests", "conclusion": "failure"}]
        (tmp_path / f"jobs-{row['id']}.json").write_text(
            json.dumps({"jobs": [job], "total_count": 1}), encoding="utf-8"
        )
    # Later metadata changes cannot turn an 80s run into a multi-day check.
    runs[1]["updated_at"] = "2026-12-19T15:05:43Z"
    first_attempt = run(9, "05:00", "06:10", head="retry", conclusion="failure")
    (tmp_path / "runs-1.json").write_text(
        json.dumps({"workflow_runs": [*runs, first_attempt, runs[1]]}), encoding="utf-8"
    )
    jobs = [
        {
            "id": 42 + attempt,
            "name": "Backend tests (unit)",
            "run_attempt": attempt,
            "started_at": runs[8]["run_started_at"] if attempt == 2 else first_attempt["created_at"],
            "completed_at": runs[8]["updated_at"] if attempt == 2 else first_attempt["updated_at"],
            "conclusion": outcome,
            "steps": [{"name": "Run tests", "conclusion": outcome}],
        }
        for attempt, outcome in [(1, "failure"), (2, "success")]
    ]
    (tmp_path / "jobs-9.json").write_text(json.dumps({"jobs": jobs, "total_count": 2}), encoding="utf-8")
    assert ci_test_health.main(["--month", "2026-12", "--snapshot-dir", str(tmp_path)]) == 0

    output = capsys.readouterr().out
    assert "6 event groups from 10 Actions runs" in output
    assert "| First attempt, all completed | 3 | 3 | 60 s | 120 s |" in output
    # Desktop takes 119 s, but only the last 40 s extend this PR's wait.
    assert "| With desktop smoke | 1 | 1 | 120 s | 120 s |" in output
    assert "| Without desktop smoke | 2 | 2 | 40 s | 60 s |" in output
    assert "| After other workflows finish | 1 | 40 s | 40 s |" in output
    assert "| Retried | 1 | 1 | 280 s | 280 s |" in output
    assert "| Latest completed non-cancelled attempt | 1 | 30 s | 30 s |" in output
    assert "| Cancelled | 1 | 0 | n/a | n/a |" in output
    assert "| Pending | 1 | 0 | n/a | n/a |" in output
    assert "| <code>Desktop packaged smoke</code> | 1 | 119 s | 119 s | 1/3 |" in output
    assert "1/1 successful rerun runs whose full job attempt history was available had an earlier failed job" in output
    assert "Tests workflow only: 1/4 completed, non-cancelled runs had an observed recovery" in output
    assert "1/1 recovered Tests runs with a test-step failure had the same job and step pass" in output
    assert "Run tests</code> | Test step | 1 |" in output
    assert "Desktop packaged smoke / checks / Run tests</code> | Desktop (mixed) | 1 |" in output
    assert "same PR workflow run: 0." in output


def test_rolling_report_excludes_events_outside_30_utc_days_and_counts_zero_desktop_delay(tmp_path, capsys):
    runs = [
        run(1, "00:00", "00:30"),
        run(2, "00:00", "00:20", workflow="desktop-smoke"),
        run(3, "00:00", "00:10", head="previous"),
        run(4, "00:00", "00:10", head="next"),
    ]
    for row, day in zip(runs, ["2025-12-06", "2025-12-06", "2025-12-05", "2026-01-05"], strict=True):
        for key in ("created_at", "run_started_at", "updated_at"):
            row[key] = day + row[key][10:]
        job = {
            "run_attempt": 1,
            "started_at": row["created_at"],
            "completed_at": row["updated_at"],
            "conclusion": "success",
            "name": "checks",
            "id": row["id"],
        }
        (tmp_path / f"jobs-{row['id']}.json").write_text(json.dumps({"jobs": [job], "total_count": 1}))
    (tmp_path / "runs-1.json").write_text(json.dumps({"workflow_runs": runs}))
    assert ci_test_health.main(["--through", "2026-01-04", "--snapshot-dir", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "2025-12-06 to 2026-01-04 UTC" in output
    assert "1 event groups from 2 Actions runs" in output
    assert "| After other workflows finish | 1 | 0 s | 0 s |" in output


def test_ambiguous_same_head_events_are_excluded() -> None:
    events, unpaired = ci_test_health.pr_events(
        [
            run(1, "00:00", "00:20"),
            run(2, "00:02", "00:22"),
            run(3, "00:01", "00:25", workflow="codeql"),
            run(4, "01:00", "01:20", head="unique"),
        ]
    )
    assert [[run["id"] for run in event] for event in events] == [[4]]
    assert unpaired == 3


def test_junit_requires_matching_case_pass_in_later_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    junit = {
        1: """<testsuite>
            <testcase classname="Suite" name="case&lt;script&gt;|" time="2.3"><failure /></testcase>
            <testcase classname="Suite" name="skipped-on-retry" time="1"><error /></testcase>
        </testsuite>""",
        2: """<testsuite>
            <testcase classname="Suite" name="case&lt;script&gt;|" time="1.0" />
            <testcase classname="Suite" name="skipped-on-retry" time="0"><skipped /></testcase>
        </testsuite>""",
    }

    def read(endpoint: str, _limit: int) -> bytes:
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            artifact_id = int(endpoint.split("/")[-2])
            archive.writestr("junit.xml", junit[artifact_id])
        return data.getvalue()

    source = ci_test_health.Source("ArcReel/ArcReel", None, None)

    def artifacts(run_id: int) -> list[dict[str, Any]]:
        reports = [
            {"id": attempt, "name": f"test-timings-frontend-attempt-{attempt}", "expired": False}
            for attempt in ([1, 2] if run_id == 9 else [1])
        ]
        if run_id == 9:
            reports.extend(
                {"id": 2, "name": f"test-timings-{suite}-attempt-2", "expired": False}
                for suite in (
                    "backend-unit",
                    "backend-integration-1",
                    "backend-integration-2",
                    "backend-integration-3",
                    "backend-market-core",
                    "backend-catalog-core",
                    "postgres-18",
                    "e2e-live",
                )
            )
        return reports

    monkeypatch.setattr(
        source,
        "artifacts",
        artifacts,
    )
    monkeypatch.setattr(source, "read", read)
    output = "\n".join(
        ci_test_health.report_junit(
            source, [run(9, "05:00", "09:40", attempt=2), run(10, "10:00", "11:00", conclusion="failure")], []
        )
    )
    assert "same PR workflow run: 1." in output
    assert "Read 11 local files or artifacts" in output
    assert "case&lt;script&gt;&#124;</code> in [9]" in output
    assert "skipped-on-retry</code> in [9]" not in output
    assert "case&lt;script&gt;&#124;</code> | 2.300 s" in output
    assert "Cases failing in more than one distinct sampled run: 2." in output
