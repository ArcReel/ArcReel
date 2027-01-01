"""Summarize GitHub Actions PR checks and available JUnit results for a UTC month or 30-day window."""

import argparse
import html
import json
import math
import os
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

FAILURES = {"failure", "timed_out", "startup_failure", "action_required", "stale"}
TEST_STEPS = {
    "Run tests",
    "Run live business flows",
    "Run page-level suite",
    "Run single-worker viewport contracts",
    "Run dialect-sensitive tests against Postgres",
}
DESKTOP_WORKFLOW = ".github/workflows/desktop-smoke.yml"
TEST_WORKFLOW = ".github/workflows/test.yml"
ARTIFACT_NAME = re.compile(r"test-timings-(?P<suite>[\w-]+)-attempt-(?P<attempt>[1-9][0-9]*)")
ARTIFACT_LIMIT = 8 * 1024 * 1024
API_LIMIT = 700
DETAIL_LIMIT = 15
DATA_ERRORS = (OSError, ValueError)
JUNIT_ERRORS = (*DATA_ERRORS, BadZipFile, CompressionError, ET.ParseError, RuntimeError)
type Record = dict[str, Any]


def utc(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def month_window(month: str) -> tuple[datetime, datetime]:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", month):
        raise ValueError("expected YYYY-MM")
    start = datetime.strptime(month, "%Y-%m").replace(tzinfo=UTC)
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def elapsed(start: str, finish: str) -> float:
    return (utc(finish) - utc(start)).total_seconds()


def duration(run: Record, start: str = "created_at") -> float:
    return elapsed(run[start], run["completed_at"])


def label(value: str) -> str:
    # GitHub job/step labels and JUnit names can be authored by a PR.
    return "<code>" + html.escape(" ".join(value.split())[:240]).replace("|", "&#124;") + "</code>"


class Source:
    def __init__(self, repo: str, snapshot: Path | None, token: str | None) -> None:
        self.repo = repo
        self.snapshot = snapshot
        self.token = token
        self.requests = 0
        self._jobs: dict[int, list[Record] | None] = {}
        self.notes: Counter[str] = Counter()

    def read(self, endpoint: str, limit: int) -> bytes:
        if self.requests >= API_LIMIT:
            raise ValueError("API request budget exhausted")
        self.requests += 1
        request = Request(
            f"https://api.github.com/repos/{self.repo}/{endpoint}",
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
        )
        if self.token:
            # Artifact downloads redirect to signed storage URLs.
            request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        with urlopen(request, timeout=20) as response:
            data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("response exceeds size limit")
        return data

    def listing(self, endpoint: str, field: str, params: dict[str, str], max_pages: int) -> tuple[list[Record], bool]:
        items: list[Record] = []
        for page in range(1, max_pages + 1):
            query = urlencode({**params, "page": page, "per_page": 100})
            payload = json.loads(self.read(f"{endpoint}?{query}", 24 * 1024 * 1024))
            batch = payload[field]
            items.extend(batch)
            if len(batch) < 100 or len(items) >= payload["total_count"]:
                # A full 1,000-result workflow run search may have hit GitHub's cap.
                return items, len(items) >= payload["total_count"] and not (max_pages == 10 and len(items) == 1000)
        return items, False

    def runs(self, start: datetime, end: datetime) -> list[Record]:
        records: list[Record] = []
        if self.snapshot:
            pages = sorted(self.snapshot.glob("runs-*.json")) + sorted(self.snapshot.glob("pr-*.json"))
            if not pages:
                raise ValueError("snapshot has no runs-*.json or pr-*.json pages")
            for page in pages:
                records.extend(json.loads(page.read_bytes())["workflow_runs"])
        else:
            for offset in range((end - start).days):
                first = start + timedelta(days=offset)
                last = first + timedelta(days=1, seconds=-1)
                batch, complete = self.listing(
                    "actions/runs",
                    "workflow_runs",
                    {"event": "pull_request", "created": f"{first.isoformat()}..{last.isoformat()}"},
                    10,
                )
                if not complete:
                    self.notes["Potentially incomplete UTC days"] += 1
                records.extend(batch)
        by_id: dict[int, Record] = {}
        for run in records:
            if run["event"] != "pull_request" or not start <= utc(run["created_at"]) < end:
                continue
            previous = by_id.get(run["id"])
            if previous is None or (run["run_attempt"], run["updated_at"]) > (
                previous["run_attempt"],
                previous["updated_at"],
            ):
                by_id[run["id"]] = run
        return list(by_id.values())

    def jobs(self, run_id: int) -> list[Record] | None:
        if run_id not in self._jobs:
            self._jobs[run_id] = self._read_jobs(run_id)
        return self._jobs[run_id]

    def _read_jobs(self, run_id: int) -> list[Record] | None:
        try:
            if self.snapshot:
                payload = json.loads((self.snapshot / f"jobs-{run_id}.json").read_bytes())
                return payload["jobs"] if payload["total_count"] == len(payload["jobs"]) else None
            jobs, complete = self.listing(f"actions/runs/{run_id}/jobs", "jobs", {"filter": "all"}, 3)
            return jobs if complete else None
        except DATA_ERRORS:
            return None

    def artifacts(self, run_id: int) -> list[Record]:
        if self.snapshot:
            return []
        try:
            artifacts, complete = self.listing(f"actions/runs/{run_id}/artifacts", "artifacts", {}, 1)
            if not complete:
                self.notes["Truncated artifact lists"] += 1
            return artifacts
        except DATA_ERRORS:
            self.notes["Unavailable artifact lists"] += 1
            return []


def pr_events(runs: list[Record]) -> tuple[list[list[Record]], int]:
    """Associate runs using source identity and Actions' event-time creation stamps."""
    heads: dict[tuple[int, str, str], list[Record]] = defaultdict(list)
    unpaired = 0
    for run in runs:
        repo = run.get("head_repository")
        if repo and run["head_branch"] and run["head_sha"]:
            heads[repo["id"], run["head_branch"], run["head_sha"]].append(run)
        else:
            unpaired += 1
    events: list[list[Record]] = []
    for head_runs in heads.values():
        by_time: dict[datetime, list[Record]] = defaultdict(list)
        for run in head_runs:
            if run["path"] == TEST_WORKFLOW:
                by_time[utc(run["created_at"])].append(run)
        anchors = set(by_time)
        ambiguous: set[datetime] = set()
        for run in head_runs:
            if run["path"] == TEST_WORKFLOW:
                continue
            created = utc(run["created_at"])
            matches = (
                [created]
                if created in anchors
                else [anchor for anchor in anchors if abs((anchor - created).total_seconds()) <= 15]
            )
            if len(matches) > 1:
                ambiguous.update(matches)
                unpaired += 1
            else:
                by_time[matches[0] if matches else created].append(run)
        for created, group in by_time.items():
            if created in ambiguous or len({run["workflow_id"] for run in group}) != len(group):
                unpaired += len(group)
            else:
                events.append(group)
    return events, unpaired


def percentiles(samples: list[float]) -> str:
    if not samples:
        return "n/a | n/a"
    values = sorted(samples)
    return " | ".join(f"{values[math.ceil(len(values) * p) - 1]:.0f} s" for p in (0.5, 0.9))


def event_outcome(event: list[Record]) -> str:
    if any(run["status"] != "completed" or run["conclusion"] is None for run in event):
        return "Pending"
    if any(run["conclusion"] == "cancelled" for run in event):
        return "Cancelled"
    if any(run["run_attempt"] > 1 for run in event):
        return "Retried"
    if any(run["conclusion"] not in {"success", "neutral", "skipped"} for run in event):
        return "First-attempt failure"
    return "First-attempt pass"


def desktop_scope(event: list[Record]) -> str:
    return "With desktop smoke" if any(run["path"] == DESKTOP_WORKFLOW for run in event) else "Without desktop smoke"


def wall_time(event: list[Record]) -> float:
    return elapsed(min(run["created_at"] for run in event), max(run["completed_at"] for run in event))


def critical_runs(event: list[Record]) -> list[Record]:
    finished = max(run["completed_at"] for run in event)
    return [run for run in event if run["completed_at"] == finished]


def link(repo: str, run: Record, job: Record | None = None) -> str:
    target = f"https://github.com/{repo}/actions/runs/{int(run['id'])}"
    if job is not None:
        target += f"/job/{int(job['id'])}"
    return f"[{run['id'] if job is None else 'job'}]({target})"


def completed_run(source: Source, run: Record) -> Record | None:
    # updated_at may change days later. Only a terminal job in the final attempt can date the finish.
    jobs = [
        job
        for job in source.jobs(run["id"]) or []
        if job["run_attempt"] == run["run_attempt"] and job["conclusion"] != "skipped"
    ]
    if not jobs or not all(job.get("completed_at") for job in jobs):
        return None
    return {**run, "completed_at": max(job["completed_at"] for job in jobs)}


def report_events(
    source: Source, runs: list[Record], events: list[list[Record]], unpaired: int
) -> tuple[list[str], list[list[Record]]]:
    repo = source.repo
    groups: dict[str, list[list[Record]]] = defaultdict(list)
    counts = Counter(event_outcome(event) for event in events)
    # Sample by time before reading job durations, so unusually slow checks are no more likely to be selected.
    eligible = sorted(
        (event for event in events if event_outcome(event) not in {"Cancelled", "Pending"}),
        key=lambda event: min(run["created_at"] for run in event),
    )
    selected = eligible
    if not source.snapshot and len(eligible) > 120:
        selected = [eligible[i * len(eligible) // 120] for i in range(120)]
    for event in selected:
        timed = [row for run in event if (row := completed_run(source, run)) is not None]
        if len(timed) == len(event):
            groups[event_outcome(event)].append(timed)
    first = groups["First-attempt pass"] + groups["First-attempt failure"]
    counts.update(desktop_scope(event) for event in eligible if event_outcome(event) != "Retried")
    for event in first:
        groups[desktop_scope(event)].append(event)
    measured = len(first) + len(groups["Retried"])
    lines = [
        "## PR check wall time",
        "",
        f"{len(events)} event groups from {len(runs)} Actions runs. {unpaired} runs had missing or ambiguous event identity.",
        "Groups use the run's source repository, branch and event commit SHA. Workflows with the same creation second",
        "are grouped, or matched to a unique Tests run within 15 s. Duplicate or ambiguous matches are excluded.",
        "Runs are selected by creation time in the UTC window. Elapsed time includes queueing, from earliest",
        "run creation to the last job completion across all workflows. Metadata updates cannot extend this interval.",
        f"Of {len(eligible)} completed events, {len(selected)} were selected and {measured} had complete job timestamps.",
        "Live reports sample up to 120 events uniformly over the ordered list. Saved job histories can be incomplete or biased.",
        "P50 and P90 use nearest rank. All PR Actions workflows are included, including optional checks when they run.",
        "",
        "| Event outcome | Total | Timed | P50 | P90 |",
        "| --- | ---: | ---: | ---: | ---: |",
        f"| First attempt, all completed | {len(eligible) - counts['Retried']} | {len(first)} | {percentiles([wall_time(event) for event in first])} |",
    ]

    for outcome in (
        "With desktop smoke",
        "Without desktop smoke",
        "First-attempt pass",
        "First-attempt failure",
        "Retried",
        "Cancelled",
        "Pending",
    ):
        batch = groups[outcome]
        values = [] if outcome in {"Cancelled", "Pending"} else [wall_time(event) for event in batch]
        lines.append(f"| {outcome} | {counts[outcome]} | {len(batch)} | {percentiles(values)} |")
    lines.extend(
        [
            "",
            "Retried event wall time includes time waiting for reruns. Latest completed rerun execution, using the run's",
            "start timestamp, is summarized separately below. Pending and cancelled events are excluded from latency percentiles.",
            "",
            "## Critical workflows on first-attempt events",
            "",
            "| Workflow | Completed runs | P50 | P90 | Last to finish |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
    )
    durations: dict[str, list[float]] = defaultdict(list)
    for event in first:
        for run in event:
            durations[run["name"]].append(duration(run))
    critical = Counter(run["name"] for event in first for run in critical_runs(event))
    for name in sorted(durations, key=lambda name: (-critical[name], name)):
        samples = durations[name]
        lines.append(f"| {label(name)} | {len(samples)} | {percentiles(samples)} | {critical[name]}/{len(first)} |")
    extra = []
    for event in groups["With desktop smoke"]:
        others = [run["completed_at"] for run in event if run["path"] != DESKTOP_WORKFLOW]
        if others:
            extra.append(elapsed(max(others), max(run["completed_at"] for run in event)))
    slow = sorted(first, key=wall_time, reverse=True)[:30]
    lines.extend(
        [
            "",
            "Workflow durations include queueing. A tie counts for every last workflow.",
            "",
            "Desktop delay is zero when another workflow finishes last. Desktop-only events are excluded.",
            "",
            "| Desktop delay on first attempts | Timed | P50 | P90 |",
            "| --- | ---: | ---: | ---: |",
            f"| After other workflows finish | {len(extra)} | {percentiles(extra)} |",
            "",
            "| Slowest PR events (UTC) | Commit | Wall time | Last workflow |",
            "| --- | --- | ---: | --- |",
        ]
    )
    for event in slow[:8]:
        last = critical_runs(event)
        finished = ", ".join(f"{label(run['name'])} {link(repo, run)}" for run in last)
        start = min(run["created_at"] for run in event)
        end = max(run["completed_at"] for run in event)
        lines.append(
            f"| {start} → {end} | {label(event[0]['head_sha'][:12])} | {wall_time(event):.0f} s | {finished} |"
        )
    lines.append("")
    return lines, slow


def sample(runs: list[Record], limit: int) -> list[Record]:
    ordered = sorted(runs, key=lambda run: (run["created_at"], run["id"]))
    return [ordered[i * len(ordered) // limit] for i in range(limit)] if len(ordered) > limit else ordered


def report_jobs(source: Source, runs: list[Record], slow: list[list[Record]]) -> tuple[list[str], list[Record]]:
    terminal = [run for run in runs if run["status"] == "completed" and run["conclusion"] not in {None, "cancelled"}]
    failed = [run for run in terminal if run["conclusion"] in FAILURES]
    failed_ids = {run["id"] for run in failed}
    cancelled = sum(run["conclusion"] == "cancelled" for run in runs)
    pending = len(runs) - len(terminal) - cancelled
    reruns = [run for run in runs if run["run_attempt"] > 1]
    successful_reruns = [run for run in terminal if run["run_attempt"] > 1 and run["conclusion"] == "success"]
    slow_runs = [run for event in slow for run in critical_runs(event)]
    selected = {run["id"]: run for run in [*sample(reruns, 100), *sample(failed, 120), *slow_runs]}
    jobs = {run_id: source.jobs(run_id) for run_id in selected}
    retried = [
        timed
        for run in terminal
        if run["run_attempt"] > 1
        and run["run_started_at"]
        and run["id"] in jobs
        and (timed := completed_run(source, run)) is not None
    ]
    inspected = [
        run
        for run in successful_reruns
        if {job["run_attempt"] for job in jobs.get(run["id"]) or []} >= set(range(1, run["run_attempt"] + 1))
    ]
    recovered = [
        run
        for run in inspected
        if any(
            job["run_attempt"] < run["run_attempt"] and job["conclusion"] in FAILURES for job in jobs[run["id"]] or []
        )
    ]
    tests_terminal = sum(run["path"] == TEST_WORKFLOW for run in terminal)
    tests_recovered = [run for run in recovered if run["path"] == TEST_WORKFLOW]
    unknown = sum(run["path"] == TEST_WORKFLOW for run in successful_reruns) - len(tests_recovered)
    test_step_failures = 0
    test_step_recoveries = 0
    for run in tests_recovered:
        attempts = jobs[run["id"]] or []
        failures: list[tuple[str, str, int]] = []
        passes: set[tuple[str, str, int]] = set()
        for job in attempts:
            for step in job.get("steps") or []:
                if step["name"] not in TEST_STEPS:
                    continue
                occurrence = (job["name"], step["name"], job["run_attempt"])
                if job["conclusion"] in FAILURES and step["conclusion"] in FAILURES:
                    failures.append(occurrence)
                elif job["conclusion"] == step["conclusion"] == "success":
                    passes.add(occurrence)
        test_step_failures += bool(failures)
        test_step_recoveries += any(
            (job, step, attempt) in passes
            for job, step, failed_attempt in failures
            for attempt in range(failed_attempt + 1, run["run_attempt"] + 1)
        )
    lines = [
        "## Latest run outcomes and reruns",
        "",
        f"- {len(failed)}/{len(terminal)} completed, non-cancelled runs ended in failure.",
        f"- Of {len(runs)} runs, {cancelled} were cancelled and {pending} had no final outcome.",
        f"- {len(reruns)}/{len(runs)} runs had reruns. {len(successful_reruns)}/{len(reruns)} rerun runs ended in success.",
        f"- {len(recovered)}/{len(inspected)} successful rerun runs whose full job attempt history was available had an earlier failed job.",
        f"  Job attempt history was available for {len(inspected)}/{len(successful_reruns)} successful rerun runs.",
        f"- Tests workflow only: {test_step_failures}/{tests_terminal} completed, non-cancelled runs had an observed recovery after a test-step failure.",
        f"  {unknown} successful Tests reruns lacked full failure evidence. The possible count is {test_step_failures}–{test_step_failures + unknown} out of {tests_terminal}.",
        f"  Among {len(tests_recovered)} observed Tests recoveries, {len(tests_recovered) - test_step_failures} had only other or unknown failures.",
        f"- {test_step_recoveries}/{test_step_failures} recovered Tests runs with a test-step failure had the same job and step pass on a later attempt.",
        "",
        "| Rerun timing | n | P50 | P90 |",
        "| --- | ---: | ---: | ---: |",
        f"| Latest completed non-cancelled attempt | {len(retried)} | {percentiles([duration(run, 'run_started_at') for run in retried])} |",
        "",
        "## Slow jobs on the last-finishing workflows",
        "",
        f"Job details cover {sum(jobs[run['id']] is not None for run in slow_runs)}/{len(slow_runs)} last-finishing workflows across",
        f"the {len(slow)} slowest first-attempt event groups. Job durations exclude Actions queueing before the job starts.",
        "",
        "| Job | n | P50 | P90 | Slowest run |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    timings: dict[tuple[str, str], list[tuple[float, Record]]] = defaultdict(list)
    for run in slow_runs:
        for job in jobs[run["id"]] or []:
            if job["conclusion"] not in {None, "skipped", "cancelled"} and job["started_at"] and job["completed_at"]:
                timings[run["name"], job["name"]].append((elapsed(job["started_at"], job["completed_at"]), run))
    slow_jobs = sorted(timings, key=lambda key: -max(seconds for seconds, _ in timings[key]))[:DETAIL_LIMIT]
    for key in slow_jobs:
        points = timings[key]
        _, worst = max(points, key=lambda point: point[0])
        lines.append(
            f"| {label(' / '.join(key))} | {len(points)} | {percentiles([point[0] for point in points])} | {link(source.repo, worst)} |"
        )

    lines.extend(
        [
            "",
            "## Failed steps",
            "",
            f"Job details available for {sum(jobs.get(run['id']) is not None for run in failed)}/{len(failed)} latest failed runs",
            f"and {sum(jobs.get(run['id']) is not None for run in reruns)}/{len(reruns)} rerun runs.",
            "Each count is a failed step occurrence in the latest failed attempts or earlier attempts of reruns.",
            "A failing test step can reflect infrastructure, setup, or a test assertion.",
            "Desktop (mixed) covers the entire desktop smoke workflow, including setup and packaging.",
            "",
            "| Workflow / job / step | Kind | Occurrences | Example |",
            "| --- | --- | ---: | --- |",
        ]
    )
    failed_steps: dict[tuple[str, str, str, str], list[tuple[Record, Record]]] = defaultdict(list)
    for run in selected.values():
        for job in jobs[run["id"]] or []:
            if job["conclusion"] not in FAILURES or (
                job["run_attempt"] == run["run_attempt"] and run["id"] not in failed_ids
            ):
                continue
            steps = [step["name"] for step in job.get("steps") or [] if step["conclusion"] in FAILURES]
            for step in steps or ["(step unavailable)"]:
                failed_steps[run["path"], run["name"], job["name"], step].append((run, job))
    for key, occurrences in sorted(failed_steps.items(), key=lambda item: (-len(item[1]), item[0]))[:DETAIL_LIMIT]:
        run, job = occurrences[0]
        kind = "Other / unknown"
        if run["path"] == DESKTOP_WORKFLOW:
            kind = "Desktop (mixed)"
        elif run["path"] == TEST_WORKFLOW and key[-1] in TEST_STEPS:
            kind = "Test step"
        lines.append(f"| {label(' / '.join(key[1:]))} | {kind} | {len(occurrences)} | {link(source.repo, run, job)} |")
    lines.extend(
        ["", "A same-run recovery is a workflow signal. See the JUnit evidence below for individual cases.", ""]
    )
    candidates = [
        *sample([run for run in reruns if run["path"] == TEST_WORKFLOW], 6),
        *sample([run for run in failed if run["path"] == TEST_WORKFLOW], 5),
        *sample([run for event in slow for run in event if run["path"] == TEST_WORKFLOW], 4),
    ]
    return lines, list({run["id"]: run for run in candidates}.values())


def junit(xml: bytes) -> list[tuple[str, str, float]]:
    # Parse UTF-8 only, with no document type or entity declarations.
    document = xml.decode("utf-8-sig")
    if "<!DOCTYPE" in document or "<!ENTITY" in document:
        raise ValueError("JUnit document declarations are not supported")
    results: list[tuple[str, str, float]] = []
    for case in ET.fromstring(document).iter("testcase"):
        case_name = " / ".join(case.get(key, "") for key in ("file", "classname", "name")).strip(" /")
        if not case_name:
            continue
        children = {child.tag for child in case}
        outcome = "fail" if children & {"failure", "error"} else "skip" if "skipped" in children else "pass"
        seconds = float(case.get("time", "0"))
        if math.isfinite(seconds) and seconds >= 0:
            results.append((case_name, outcome, seconds))
    return results


def junit_archive(data: bytes) -> list[tuple[str, str, float]]:
    with ZipFile(BytesIO(data)) as archive:
        files = [info for info in archive.infolist() if info.filename.endswith(".xml")]
        if sum(info.file_size for info in files) > ARTIFACT_LIMIT:
            raise ValueError("uncompressed JUnit exceeds size limit")
        return [case for info in files for case in junit(archive.read(info))]


def report_junit(source: Source, candidates: list[Record], local: list[Path]) -> list[str]:
    records: dict[tuple[int, str, str], list[tuple[int, str, float]]] = defaultdict(list)
    files_read = 0
    for path in local:
        with path.open("rb") as report:
            data = report.read(ARTIFACT_LIMIT + 1)
        if len(data) > ARTIFACT_LIMIT:
            raise ValueError(f"JUnit file exceeds size limit: {path}")
        for name, outcome, seconds in junit(data):
            records[0, path.stem, name].append((0, outcome, seconds))
        files_read += 1
    downloads = 0
    runs_read: set[int] = set()
    for run in candidates:
        by_suite: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for artifact in source.artifacts(run["id"]):
            match = ARTIFACT_NAME.fullmatch(artifact["name"])
            if match and not artifact["expired"] and int(match["attempt"]) <= run["run_attempt"]:
                by_suite[match["suite"]].append((int(match["attempt"]), int(artifact["id"])))
        # Prefer suites that can be compared across attempts, with a per-run budget.
        ordered = [
            (suite, attempt, artifact_id)
            for suite in sorted(by_suite, key=lambda suite: (-len(by_suite[suite]), suite))
            for attempt, artifact_id in sorted(by_suite[suite], reverse=True)
        ]
        for suite, attempt, artifact_id in ordered[:30]:
            downloads += 1
            try:
                cases = junit_archive(source.read(f"actions/artifacts/{artifact_id}/zip", ARTIFACT_LIMIT))
            except JUNIT_ERRORS:
                source.notes["Unavailable or invalid JUnit artifacts"] += 1
                continue
            for name, outcome, seconds in cases:
                records[run["id"], suite, name].append((attempt, outcome, seconds))
            files_read += 1
            if cases:
                runs_read.add(run["id"])
    lines = [
        "## JUnit sample",
        "",
        f"Read {files_read} local files or artifacts from {len(local)} local inputs and {downloads} attempted downloads.",
        f"Observed {sum(map(len, records.values()))} case results. {len(runs_read)}/{len(candidates)} selected PR runs supplied case data.",
        "Archived runs are sampled from reruns, latest failures and the slowest events. Expired or missing JUnit limits coverage.",
        "",
        "| Suite / case | Slowest observed |",
        "| --- | ---: |",
    ]
    case_times: dict[tuple[str, str], float] = defaultdict(float)
    failure_runs: dict[tuple[str, str], set[int]] = defaultdict(set)
    flakes: list[tuple[tuple[int, str, str], int, int]] = []
    for key, observations in records.items():
        run_id, suite, case = key
        case_times[suite, case] = max(case_times[suite, case], *(seconds for _, _, seconds in observations))
        outcomes: dict[int, list[str]] = defaultdict(list)
        for attempt, outcome, _ in observations:
            outcomes[attempt].append(outcome)
            if outcome == "fail" and run_id:
                failure_runs[suite, case].add(run_id)
        fails = [attempt for attempt, results in outcomes.items() if results == ["fail"]]
        passes = [attempt for attempt, results in outcomes.items() if results == ["pass"]]
        if run_id and fails and passes and min(fails) < max(passes):
            flakes.append((key, min(fails), max(passes)))
    for key, seconds in sorted(case_times.items(), key=lambda item: (-item[1], item[0]))[:DETAIL_LIMIT]:
        lines.append(f"| {label(' / '.join(key))} | {seconds:.3f} s |")
    lines.extend(
        [
            "",
            f"Confirmed fail → pass observations for matching suite and case in the same PR workflow run: {len(flakes)}.",
            "The sample includes tests reported with errors and leaves root-cause classification open.",
        ]
    )
    for (run_id, suite, case), first, last in sorted(flakes)[:DETAIL_LIMIT]:
        lines.append(
            f"- {label(f'{suite} / {case}')} in {link(source.repo, {'id': run_id})}, attempt {first} → {last}."
        )
    repeated = [(key, run_ids) for key, run_ids in failure_runs.items() if len(run_ids) > 1]
    lines.extend(["", f"Cases failing in more than one distinct sampled run: {len(repeated)}."])
    for key, run_ids in sorted(repeated, key=lambda item: (-len(item[1]), item[0]))[:DETAIL_LIMIT]:
        lines.append(f"- {label(' / '.join(key))} in {len(run_ids)} runs.")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    previous_month = (datetime.now(UTC).replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    window = parser.add_mutually_exclusive_group()
    window.add_argument("--month", default=previous_month, help="UTC month YYYY-MM (default is previous month)")
    window.add_argument("--through", help="last UTC day of a 30-day window, inclusive (YYYY-MM-DD)")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "ArcReel/ArcReel"))
    parser.add_argument("--snapshot-dir", type=Path, help="read saved runs-*.json and jobs-<run_id>.json")
    parser.add_argument(
        "--junit", type=Path, action="append", default=[], help="local JUnit XML to include, repeatable"
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo must be owner/repo")
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token and not args.snapshot_dir:
        parser.error("set GH_TOKEN or GITHUB_TOKEN for live reporting")
    source = Source(args.repo, args.snapshot_dir, token)
    try:
        if args.through:
            last = datetime.strptime(args.through, "%Y-%m-%d").replace(tzinfo=UTC)
            end = last + timedelta(days=1)
            start = end - timedelta(days=30)
            period = f"{start.date()} to {last.date()}"
        else:
            start, end = month_window(args.month)
            period = args.month
        runs = source.runs(start, end)
        events, unpaired = pr_events(runs)
        wall, slow = report_events(source, runs, events, unpaired)
        jobs, candidates = report_jobs(source, runs, slow)
        tests = report_junit(source, candidates, args.junit)
    except URLError as error:
        print(f"Cannot retrieve workflow runs: {error.reason}", file=sys.stderr)
        return 1
    except (OSError, ValueError, ET.ParseError) as error:
        print(f"Cannot generate test health report: {error}", file=sys.stderr)
        return 1

    mode = (
        "This report uses saved snapshots. Historical collection can be partial."
        if args.snapshot_dir
        else f"GitHub API requests: {source.requests}."
    )
    lines = [f"# Test health · {period} UTC", "", mode, ""]
    lines.extend(f"- {note}: {count}." for note, count in sorted(source.notes.items()))
    print("\n".join([*lines, *wall, *jobs, *tests]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
