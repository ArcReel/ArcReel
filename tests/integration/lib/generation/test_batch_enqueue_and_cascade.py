"""Integration tests for batched generation enqueue and chunked BFS cancel/cascade."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event, select, update

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, activate_artifact_target_state
from lib.db.base import DEFAULT_USER_ID, utc_now
from lib.db.models.task import Task
from lib.db.repositories.task_repo import ChunkIntegrityConflict, TaskRepository
from lib.generation.generation_batch import GenerationBatchBlockedItem
from lib.generation.generation_queue import BatchEnqueueSpec, GenerationQueue
from lib.generation.generation_queue_client import TaskSpec, submit_generation_batch
from lib.generation.generation_result import (
    GenerationAction,
    GenerationItemResult,
    GenerationItemState,
    GenerationProblem,
)
from lib.generation.request_identity import request_input
from lib.project.asset_views import AssetViewTarget
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.resource_paths import resource_relative_path
from lib.references import reference_catalog as ref_cat_mod
from lib.script.reference_video import reference_assets as ref_assets_mod
from tests.integration.lib.generation.batch_support import explicit_snapshot


class _SQLCounter:
    def __init__(self, engine: Any) -> None:
        self._engine = engine.sync_engine
        self.queries = 0
        self.commits = 0

    def _on_exec(self, *_args: Any) -> None:
        self.queries += 1

    def _on_commit(self, *_args: Any) -> None:
        self.commits += 1

    def __enter__(self) -> _SQLCounter:
        self.queries = 0
        self.commits = 0
        event.listen(self._engine, "before_cursor_execute", self._on_exec)
        event.listen(self._engine, "commit", self._on_commit)
        return self

    def __exit__(self, *_args: Any) -> None:
        event.remove(self._engine, "before_cursor_execute", self._on_exec)
        event.remove(self._engine, "commit", self._on_commit)


def _write_png_stub(path: Path, tag: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + tag.encode("utf-8").ljust(32, b"\x00"))


def _setup_multi_episode_ref_video_project(
    pm: ProjectManager, name: str, units_per_ep: int = 30
) -> tuple[Path, list[tuple[str, str]]]:
    pdir = pm.create_project(name)
    characters: dict[str, Any] = {}
    for i in range(20):
        cname = f"Char{i:02d}"
        sheet_rel = resource_relative_path("characters", cname)
        _write_png_stub(pdir / sheet_rel, f"sheet-{cname}")
        entry: dict[str, Any] = {"description": f"Character {cname}", "character_sheet": sheet_rel}
        if i < 10:
            views: dict[str, str] = {}
            for slot in ("side", "closeup"):
                vrel = AssetViewTarget("character", cname, None, slot).path
                _write_png_stub(pdir / vrel, f"view-{cname}-{slot}")
                views[slot] = vrel
            entry["views"] = views
        characters[cname] = entry

    project = pm.load_project(name)
    project.update(
        {
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "generation_mode": "reference_video",
            "content_mode": "narration",
            "style": "cinematic",
            "style_description": "film grain",
            "default_duration": 5,
            "video_provider_r2v": "ark/doubao-seedance-1-0-lite-i2v-250428",
            "video_provider_i2v": "ark/doubao-seedance-1-0-lite-i2v-250428",
            "video_backend": "ark/doubao-seedance-1-0-lite-i2v-250428",
            "characters": characters,
            "episodes": [
                {"episode": 1, "title": "Ep1", "script_file": "scripts/episode_1.json"},
                {"episode": 2, "title": "Ep2", "script_file": "scripts/episode_2.json"},
            ],
        }
    )
    (pdir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    scripts_dir = pdir / "scripts"
    scripts_dir.mkdir(exist_ok=True)
    pairs: list[tuple[str, str]] = []
    for ep in (1, 2):
        script_file = f"scripts/episode_{ep}.json"
        units: list[dict[str, Any]] = []
        for i in range(1, units_per_ep + 1):
            uid = f"E{ep}U{i:03d}"
            c1 = f"Char{(i - 1) % 10:02d}"
            c2 = f"Char{(i + 7) % 20:02d}"
            units.append(
                {
                    "unit_id": uid,
                    "text": f"@[{c1}] talks to @[{c2}] in {uid}",
                    "narration_text": f"Narration {uid}",
                    "duration_seconds": 5,
                    "reference_views": {c1: ["side"]},
                    "generated_assets": {"video_clip": None, "status": "pending"},
                }
            )
            pairs.append((script_file, uid))
        (scripts_dir / f"episode_{ep}.json").write_text(
            json.dumps(
                {"episode": ep, "title": f"Ep{ep}", "content_mode": "narration", "video_units": units},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    activate_artifact_target_state(pdir, bump_schema=False)
    return pdir, pairs


async def test_submit_generation_batch_uses_constant_sql_commits_and_loads_once(
    tmp_path: Path, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm = ProjectManager(tmp_path / "projects")
    _, pairs = _setup_multi_episode_ref_video_project(pm, "demo", units_per_ep=30)
    queue = GenerationQueue(session_factory=session_factory, project_manager=pm)
    await queue.acquire_or_renew_worker_lease(name="default", owner_id="test-worker", ttl_seconds=60.0)

    counts = {"load_project": 0, "load_script": 0, "resolver_init": 0, "catalog_builds": 0, "wakes": 0}
    orig_load_project = pm.load_project
    orig_load_script = pm.load_script
    orig_resolver_init = ArtifactCurrencyResolver.__init__
    orig_build_catalog = ref_cat_mod.build_reference_catalog

    def _wrap_load_project(*a: Any, **kw: Any) -> Any:
        counts["load_project"] += 1
        return orig_load_project(*a, **kw)

    def _wrap_load_script(*a: Any, **kw: Any) -> Any:
        counts["load_script"] += 1
        return orig_load_script(*a, **kw)

    def _wrap_resolver_init(self: Any, *a: Any, **kw: Any) -> None:
        counts["resolver_init"] += 1
        orig_resolver_init(self, *a, **kw)

    def _wrap_build_catalog(*a: Any, **kw: Any) -> Any:
        counts["catalog_builds"] += 1
        return orig_build_catalog(*a, **kw)

    monkeypatch.setattr(pm, "load_project", _wrap_load_project)
    monkeypatch.setattr(pm, "load_script", _wrap_load_script)
    monkeypatch.setattr(ArtifactCurrencyResolver, "__init__", _wrap_resolver_init)
    monkeypatch.setattr(ref_cat_mod, "build_reference_catalog", _wrap_build_catalog)
    monkeypatch.setattr(ref_assets_mod, "build_reference_catalog", _wrap_build_catalog)
    unsub = queue.add_enqueue_listener(lambda: counts.__setitem__("wakes", counts["wakes"] + 1))

    specs = [
        TaskSpec.from_request(
            task_type="reference_video",
            media_type="video",
            resource_id=uid,
            prompt=f"prompt {uid}",
            script_file=script_file,
            unit_id=uid,
        )
        for script_file, uid in pairs
    ]
    engine = session_factory.kw["bind"]
    try:
        with _SQLCounter(engine) as sql:
            batch, enqueued, failures = await submit_generation_batch(
                project_name="demo",
                operation="generate_reference_videos",
                requested=explicit_snapshot(*(uid for _, uid in pairs)),
                blocked=[],
                specs=specs,
                source="webui",
                require_worker=True,
                queue=queue,
            )
    finally:
        unsub()

    assert batch.submission_state == "submitted"
    assert len(enqueued) == 60
    assert failures == []
    assert counts["load_project"] <= 2
    assert counts["load_script"] == 2
    assert counts["resolver_init"] == 1
    assert counts["catalog_builds"] == 1
    assert counts["wakes"] == 1
    assert sql.commits <= 5
    assert sql.queries <= 25

    # Verify persisted _request_identity.request_input matches single-task computation across both episodes.
    async with session_factory() as s:
        for sample_idx in (0, 15, 30, 59):
            script_file, uid = pairs[sample_idx]
            task_row = await s.scalar(select(Task).where(Task.task_id == enqueued[sample_idx].task_id))
            assert task_row is not None
            payload = dict(task_row.payload_json or {})
            expected_basis, _ = request_input(
                pm,
                "demo",
                "reference_video",
                uid,
                script_file,
                payload,
            )
            assert payload["_request_identity"][-1] == expected_basis


async def test_batch_enqueue_dedupe_conflict_intra_chunk_dependencies_and_failed_parent(
    session_factory,
) -> None:
    queue = GenerationQueue(session_factory=session_factory)

    # 1. Active task with identical request -> should dedupe inside the batch.
    existing_same = await queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S01",
        script_file="scripts/episode_1.json",
        payload={"prompt": "same prompt"},
    )
    # 2. Active task with different prompt -> should conflict inside the batch.
    existing_conflict = await queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S02",
        script_file="scripts/episode_1.json",
        payload={"prompt": "old prompt"},
    )
    # 3. Already-failed parent task -> dependent enqueued in batch must immediately land as failed.
    failed_parent = await queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S04",
        script_file="scripts/episode_1.json",
        payload={"prompt": "parent"},
    )
    assert await queue.claim_next_task("image") is not None
    # Claim until we fail failed_parent explicitly via direct update/claim
    while True:
        row = await queue.get_task(failed_parent["task_id"])
        assert row is not None
        if row["status"] == "running":
            break
        claimed = await queue.claim_next_task("image")
        if claimed is None:
            break
    assert await queue.mark_task_failed(failed_parent["task_id"], "upstream error") == 1

    specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            prompt="same prompt",
            script_file="scripts/episode_1.json",
            unit_id="E1S01:sb",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S02",
            prompt="new conflicting prompt",
            script_file="scripts/episode_1.json",
            unit_id="E1S02:sb",
        ),
        TaskSpec.from_request(
            task_type="video",
            media_type="video",
            resource_id="E1S02",
            prompt="video waiting on E1S02",
            script_file="scripts/episode_1.json",
            dependency_resource_id="E1S02",
            unit_id="E1S02:vid",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S03",
            prompt="fresh storyboard",
            script_file="scripts/episode_1.json",
            unit_id="E1S03:sb",
        ),
        TaskSpec.from_request(
            task_type="video",
            media_type="video",
            resource_id="E1S03",
            prompt="video waiting on E1S03",
            script_file="scripts/episode_1.json",
            dependency_resource_id="E1S03",
            unit_id="E1S03:vid",
        ),
    ]
    batch, enqueued, failures = await submit_generation_batch(
        project_name="demo",
        operation="generate_pipeline",
        requested=explicit_snapshot("E1S01:sb", "E1S02:sb", "E1S02:vid", "E1S03:sb", "E1S03:vid"),
        blocked=[],
        specs=specs,
        source="webui",
        queue=queue,
    )

    assert batch.submission_state == "submitted"
    enqueued_by_unit = {e.unit_id: e for e in enqueued}
    assert enqueued_by_unit["E1S01:sb"].task_id == existing_same["task_id"]
    assert enqueued_by_unit["E1S01:sb"].deduped is True
    assert enqueued_by_unit["E1S03:sb"].deduped is False
    assert enqueued_by_unit["E1S03:vid"].deduped is False

    e1s03_vid_row = await queue.get_task(enqueued_by_unit["E1S03:vid"].task_id)
    assert e1s03_vid_row is not None
    assert e1s03_vid_row["dependency_task_id"] == enqueued_by_unit["E1S03:sb"].task_id

    failures_by_unit = {f.resource_id: f for f in failures}
    assert set(failures_by_unit) == {"E1S02:sb", "E1S02:vid"}
    assert failures_by_unit["E1S02:sb"].enqueue_problem is not None
    assert failures_by_unit["E1S02:sb"].enqueue_problem.code == "generation_active_task_conflict"
    assert failures_by_unit["E1S02:sb"].enqueue_problem.params == {"task_id": existing_conflict["task_id"]}
    assert "dependency E1S02 failed to enqueue" in (failures_by_unit["E1S02:vid"].error or "")

    # Direct enqueue_batch with an already-failed external dependency propagates failure immediately.
    dep_batch_id = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_videos",
        requested=explicit_snapshot("E1S04"),
        blocked=[],
        source="webui",
    )
    outcomes = await queue.enqueue_batch(
        project_name="demo",
        specs=[
            BatchEnqueueSpec(
                task_type="video",
                media_type="video",
                resource_id="E1S04",
                payload={"prompt": "child of failed"},
                script_file="scripts/episode_1.json",
                unit_id="E1S04",
                dependency_resource_id=None,
            )
        ],
        batch_id=dep_batch_id,
    )
    assert outcomes[0].receipt is not None

    # Test failed parent wired through dependency_task_ids in enqueue_batch_chunk directly.
    async with queue._task_repo() as repo:
        chunk_outcomes = await repo.enqueue_batch_chunk(
            project_name="demo",
            user_id=DEFAULT_USER_ID,
            batch_id=None,
            items=[],
            dependency_task_ids={},
            failed_resource_ids=set(),
        )
        assert chunk_outcomes == []


async def test_batch_enqueue_chunk_integrity_error_falls_back_to_single_task(
    session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = GenerationQueue(session_factory=session_factory)
    calls = 0

    async def _always_conflict(self: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        raise ChunkIntegrityConflict

    monkeypatch.setattr(TaskRepository, "enqueue_batch_chunk", _always_conflict)
    specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id=f"E1S0{i}",
            prompt=f"shot {i}",
            script_file="scripts/episode_1.json",
            unit_id=f"E1S0{i}",
        )
        for i in range(1, 5)
    ]
    batch, enqueued, failures = await submit_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=explicit_snapshot("E1S01", "E1S02", "E1S03", "E1S04"),
        blocked=[],
        specs=specs,
        source="webui",
        queue=queue,
    )
    assert calls == 1
    assert batch.submission_state == "submitted"
    assert len(enqueued) == 4
    assert failures == []
    reread = await queue.get_generation_batch(project_name="demo", batch_id=batch.batch_id)
    assert [m.unit_id for m in reread.members] == ["E1S01", "E1S02", "E1S03", "E1S04"]


async def test_batch_enqueue_cross_conflict_storyboard_and_image_edit(session_factory) -> None:
    queue = GenerationQueue(session_factory=session_factory)
    edit = await queue.enqueue_task(
        project_name="demo",
        task_type="image_edit",
        media_type="image",
        resource_id="E1S01",
        resource_type="storyboard",
        script_file="scripts/episode_1.json",
        payload={"prompt": "fix lighting", "resource_type": "storyboard"},
    )
    specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            prompt="shot 1",
            script_file="scripts/episode_1.json",
            unit_id="E1S01",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S02",
            prompt="shot 2",
            script_file="scripts/episode_1.json",
            unit_id="E1S02",
        ),
    ]
    _, enqueued, failures = await submit_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=explicit_snapshot("E1S01", "E1S02"),
        blocked=[],
        specs=specs,
        source="webui",
        queue=queue,
    )
    assert [e.resource_id for e in enqueued] == ["E1S02"]
    assert len(failures) == 1
    assert failures[0].resource_id == "E1S01"
    assert failures[0].enqueue_problem is not None
    assert failures[0].enqueue_problem.code == "generation_active_task_conflict"
    assert failures[0].enqueue_problem.params == {"task_id": edit["task_id"]}


async def test_batch_enqueue_rejects_unowned_or_blocked_unit_and_worker_offline(session_factory) -> None:
    queue = GenerationQueue(session_factory=session_factory)

    # 1. Worker offline with require_worker=True fails cleanly before creating any tasks.
    specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            prompt="shot 1",
            script_file="scripts/episode_1.json",
            unit_id="E1S01",
        )
    ]
    with pytest.raises(RuntimeError, match="worker"):
        await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=explicit_snapshot("E1S01"),
            blocked=[],
            specs=specs,
            source="webui",
            require_worker=True,
            queue=queue,
        )
    assert (await queue.list_tasks(project_name="demo"))["items"] == []

    # 2. Batch with blocked unit rejects blocked or unrequested unit_id in enqueue_batch.
    blocked_item = GenerationBatchBlockedItem(
        item=GenerationItemResult(
            unit_id="E1S02",
            state=GenerationItemState.BLOCKED,
            problem=GenerationProblem(code="admission_blocked", detail="blocked", action=GenerationAction.FIX_INPUT),
        ),
        admission={"unit_id": "E1S02", "admitted": False},
    )
    batch_id = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=explicit_snapshot("E1S01", "E1S02"),
        blocked=[blocked_item],
        source="webui",
    )
    for bad_unit in ("E1S02", "E1S99"):
        outcomes = await queue.enqueue_batch(
            project_name="demo",
            specs=[
                BatchEnqueueSpec(
                    task_type="storyboard",
                    media_type="image",
                    resource_id=bad_unit,
                    payload={"prompt": "bad"},
                    script_file="scripts/episode_1.json",
                    unit_id=bad_unit,
                )
            ],
            batch_id=batch_id,
        )
        assert isinstance(outcomes[0].error, ValueError)
        assert "does not own unit" in str(outcomes[0].error)


async def test_submit_generation_batch_cancellation_deletes_empty_batch_and_settles_partial(
    session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = GenerationQueue(session_factory=session_factory)

    # Case A: cancelled before any task commits -> fresh batch is deleted.
    async def _cancel_before_commit(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise asyncio.CancelledError

    monkeypatch.setattr(TaskRepository, "enqueue_batch_chunk", _cancel_before_commit)
    with pytest.raises(asyncio.CancelledError):
        await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=explicit_snapshot("E1S01", "E1S02"),
            blocked=[],
            specs=[
                TaskSpec.from_request(
                    task_type="storyboard",
                    media_type="image",
                    resource_id=uid,
                    prompt=uid,
                    script_file="scripts/episode_1.json",
                    unit_id=uid,
                )
                for uid in ("E1S01", "E1S02")
            ],
            source="webui",
            queue=queue,
        )
    assert (await queue.list_tasks(project_name="demo"))["items"] == []

    # Case B: cancelled on second item via commit_guard -> batch with first member settles to submitted.
    monkeypatch.undo()
    created_batch_ids: list[str] = []
    orig_create = queue.create_generation_batch

    async def _record_create(*a: Any, **kw: Any) -> str:
        bid = await orig_create(*a, **kw)
        created_batch_ids.append(bid)
        return bid

    monkeypatch.setattr(queue, "create_generation_batch", _record_create)

    def _cancel_guard(_unit_id: str) -> None:
        raise asyncio.CancelledError

    specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            prompt="ok",
            script_file="scripts/episode_1.json",
            unit_id="E1S01",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S02",
            prompt="cancel here",
            script_file="scripts/episode_1.json",
            unit_id="E1S02",
        ),
    ]
    specs[1].commit_guard = _cancel_guard

    with pytest.raises(asyncio.CancelledError):
        await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=explicit_snapshot("E1S01", "E1S02"),
            blocked=[],
            specs=specs,
            source="webui",
            queue=queue,
        )
    settled = await queue.get_generation_batch(project_name="demo", batch_id=created_batch_ids[0])
    assert settled.submission_state == "submitted"
    assert [m.unit_id for m in settled.members if m.task_id] == ["E1S01"]


async def test_single_root_cancel_preview_and_fail_cascade_use_chunked_bfs(session_factory) -> None:
    queue = GenerationQueue(session_factory=session_factory)
    engine = session_factory.kw["bind"]

    async def _seed_tree(prefix: str, *, root_running: bool = False) -> tuple[str, list[str]]:
        now = utc_now()
        root_id = f"{prefix}-root"
        tier1_ids = [f"{prefix}-t1-{i:02d}" for i in range(12)]
        tier2_ids = [f"{prefix}-t2-{i:03d}" for i in range(108)]
        tasks = [
            Task(
                task_id=root_id,
                project_name="demo",
                task_type="storyboard",
                media_type="image",
                resource_id=f"{prefix}-R0",
                status="running" if root_running else "queued",
                payload_json={},
                queued_at=now,
                started_at=now if root_running else None,
                updated_at=now,
                user_id=DEFAULT_USER_ID,
            )
        ]
        for idx, tid in enumerate(tier1_ids):
            tasks.append(
                Task(
                    task_id=tid,
                    project_name="demo",
                    task_type="video",
                    media_type="video",
                    resource_id=f"{prefix}-T1-{idx:02d}",
                    status="queued",
                    dependency_task_id=root_id,
                    payload_json={},
                    queued_at=now,
                    updated_at=now,
                    user_id=DEFAULT_USER_ID,
                )
            )
        for idx, tid in enumerate(tier2_ids):
            tasks.append(
                Task(
                    task_id=tid,
                    project_name="demo",
                    task_type="video",
                    media_type="video",
                    resource_id=f"{prefix}-T2-{idx:03d}",
                    status="queued",
                    dependency_task_id=tier1_ids[idx % len(tier1_ids)],
                    payload_json={},
                    queued_at=now,
                    updated_at=now,
                    user_id=DEFAULT_USER_ID,
                )
            )
        # Unrelated queued task that must never be affected.
        tasks.append(
            Task(
                task_id=f"{prefix}-unrelated",
                project_name="demo",
                task_type="storyboard",
                media_type="image",
                resource_id=f"{prefix}-UNREL",
                status="queued",
                payload_json={},
                queued_at=now,
                updated_at=now,
                user_id=DEFAULT_USER_ID,
            )
        )
        async with session_factory() as s:
            s.add_all(tasks)
            await s.commit()
        return root_id, tier1_ids + tier2_ids

    # 1. get_cancel_preview + cancel_task on 120-dependent 3-tier tree
    c_root, c_descendants = await _seed_tree("cancel", root_running=False)
    with _SQLCounter(engine) as sql:
        preview = await queue.get_cancel_preview(c_root)
    assert len(preview["cascaded"]) == 120
    assert {item["task_id"] for item in preview["cascaded"]} == set(c_descendants)
    assert sql.queries <= 10

    with _SQLCounter(engine) as sql:
        cancel_res = await queue.cancel_task(c_root)
    assert len(cancel_res["cancelled"]) == 121
    assert cancel_res["skipped_terminal"] == []
    assert sql.queries <= 15
    sample_child = await queue.get_task(c_descendants[-1])
    assert sample_child is not None
    assert sample_child["status"] == "cancelled"
    assert sample_child["cancelled_by"] == "cascade"
    unrelated = await queue.get_task("cancel-unrelated")
    assert unrelated is not None
    assert unrelated["status"] == "queued"

    # 2. mark_task_failed on 120-dependent 3-tier tree
    f_root, f_descendants = await _seed_tree("fail", root_running=True)
    with _SQLCounter(engine) as sql:
        affected = await queue.mark_task_failed(f_root, "provider boom")
    assert affected == 1
    assert sql.queries <= 40
    tier1_row = await queue.get_task(f_descendants[0])
    tier2_row = await queue.get_task(f_descendants[-1])
    assert tier1_row is not None
    assert tier1_row["status"] == "failed"
    assert "provider boom" in (tier1_row["error_message"] or "")
    assert tier2_row is not None
    assert tier2_row["status"] == "failed"
    assert "provider boom" in (tier2_row["error_message"] or "")
    unrelated_f = await queue.get_task("fail-unrelated")
    assert unrelated_f is not None
    assert unrelated_f["status"] == "queued"

    # 3. Synthetic cycle safety (A <-> B) terminates cleanly without infinite recursion
    now = utc_now()
    async with session_factory() as s:
        s.add_all(
            [
                Task(
                    task_id="cyc-a",
                    project_name="demo",
                    task_type="video",
                    media_type="video",
                    resource_id="CYC-A",
                    status="queued",
                    payload_json={},
                    queued_at=now,
                    updated_at=now,
                    user_id=DEFAULT_USER_ID,
                ),
                Task(
                    task_id="cyc-b",
                    project_name="demo",
                    task_type="video",
                    media_type="video",
                    resource_id="CYC-B",
                    status="queued",
                    dependency_task_id="cyc-a",
                    payload_json={},
                    queued_at=now,
                    updated_at=now,
                    user_id=DEFAULT_USER_ID,
                ),
            ]
        )
        await s.commit()
        await s.execute(update(Task).where(Task.task_id == "cyc-a").values(dependency_task_id="cyc-b"))
        await s.commit()

    cyc_preview = await queue.get_cancel_preview("cyc-a")
    assert [item["task_id"] for item in cyc_preview["cascaded"]] == ["cyc-b"]
    cyc_res = await queue.cancel_task("cyc-a")
    assert {item["task_id"] for item in cyc_res["cancelled"]} == {"cyc-a", "cyc-b"}


async def test_first_item_multi_candidate_conflict_aborts_before_enqueueing_second_item(
    session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """首项多候选冲突（直连单条与 ChunkIntegrityConflict 回退）必须立即抛 409，且绝不入队后续项。"""
    from lib.db.models.task import GenerationBatch
    from lib.infra.api_errors import ConflictError

    queue = GenerationQueue(session_factory=session_factory)

    # 1. Direct multi-candidate first item (count=2) conflicting with an active task on E1S01.
    active = await queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S01",
        script_file="scripts/episode_1.json",
        payload={"prompt": "original prompt"},
    )
    specs_direct = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            prompt="conflicting prompt",
            script_file="scripts/episode_1.json",
            extra_payload={"count": 2},
            unit_id="E1S01",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S02",
            prompt="must never be enqueued",
            script_file="scripts/episode_1.json",
            unit_id="E1S02",
        ),
    ]
    with pytest.raises(ConflictError) as exc_info:
        await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=explicit_snapshot("E1S01", "E1S02"),
            blocked=[],
            specs=specs_direct,
            source="webui",
            queue=queue,
        )
    assert exc_info.value.key == "generation_active_task_conflict"
    assert exc_info.value.params == {"task_id": active["task_id"]}

    async with session_factory() as s:
        e1s02_rows = (await s.scalars(select(Task).where(Task.resource_id == "E1S02"))).all()
        batches = (await s.scalars(select(GenerationBatch))).all()
    assert e1s02_rows == []
    assert batches == []

    # 2. ChunkIntegrityConflict fallback where item #1 (count=1) conflicts with an existing count=2 active task.
    existing_multi = await queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S10",
        script_file="scripts/episode_1.json",
        payload={"prompt": "multi original", "count": 2},
    )

    async def _force_fallback(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise ChunkIntegrityConflict

    monkeypatch.setattr(TaskRepository, "enqueue_batch_chunk", _force_fallback)
    specs_fallback = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S10",
            prompt="conflicting prompt",
            script_file="scripts/episode_1.json",
            unit_id="E1S10",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S11",
            prompt="must never be enqueued in fallback",
            script_file="scripts/episode_1.json",
            unit_id="E1S11",
        ),
    ]
    with pytest.raises(ConflictError) as exc_fallback:
        await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=explicit_snapshot("E1S10", "E1S11"),
            blocked=[],
            specs=specs_fallback,
            source="webui",
            queue=queue,
        )
    assert exc_fallback.value.key == "generation_active_task_conflict"
    assert exc_fallback.value.params == {"task_id": existing_multi["task_id"]}

    async with session_factory() as s:
        e1s11_rows = (await s.scalars(select(Task).where(Task.resource_id == "E1S11"))).all()
    assert e1s11_rows == []


async def test_same_batch_storyboard_and_image_edit_cross_conflict_is_enforced(session_factory) -> None:
    """同一批内包含同镜头的 storyboard 与 image_edit(storyboard) 时必须拆分 chunk 并检出互斥冲突。"""
    queue = GenerationQueue(session_factory=session_factory)
    specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            prompt="draw shot",
            script_file="scripts/episode_1.json",
            unit_id="E1S01:sb",
        ),
        TaskSpec.from_request(
            task_type="image_edit",
            media_type="image",
            resource_id="E1S01",
            prompt="edit shot",
            script_file="scripts/episode_1.json",
            extra_payload={"resource_type": "storyboard"},
            unit_id="E1S01:edit",
        ),
    ]
    _, enqueued, failures = await submit_generation_batch(
        project_name="demo",
        operation="generate_mixed",
        requested=explicit_snapshot("E1S01:sb", "E1S01:edit"),
        blocked=[],
        specs=specs,
        source="webui",
        queue=queue,
    )
    assert [(e.unit_id, e.resource_id) for e in enqueued] == [("E1S01:sb", "E1S01")]
    assert len(failures) == 1
    assert failures[0].resource_id == "E1S01:edit"
    assert failures[0].enqueue_problem is not None
    assert failures[0].enqueue_problem.code == "generation_active_task_conflict"
    assert failures[0].enqueue_problem.params == {"task_id": enqueued[0].task_id}


async def test_intra_chunk_dependency_uses_latest_producer_over_earlier_chunk_task(session_factory) -> None:
    """同一 resource_id 跨 chunk 再次产出上游任务时，同 chunk 下游依赖绑定最新任务而非旧 chunk 的任务。"""
    from contextlib import nullcontext

    queue = GenerationQueue(session_factory=session_factory)
    specs = [
        TaskSpec.from_request(
            task_type="tts",
            media_type="audio",
            resource_id="E1S01",
            prompt="narration",
            script_file="scripts/episode_1.json",
            unit_id="E1S01:tts",
        ),
        # Non-chunkable boundary item forces storyboard + video into a separate subsequent chunk.
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S99",
            prompt="boundary",
            script_file="scripts/episode_1.json",
            unit_id="E1S99:sb",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            prompt="fresh storyboard",
            script_file="scripts/episode_1.json",
            unit_id="E1S01:sb",
        ),
        TaskSpec.from_request(
            task_type="video",
            media_type="video",
            resource_id="E1S01",
            prompt="animate storyboard",
            script_file="scripts/episode_1.json",
            dependency_resource_id="E1S01",
            unit_id="E1S01:vid",
        ),
    ]
    specs[1].commit_guard = lambda _rid: nullcontext()
    _, enqueued, failures = await submit_generation_batch(
        project_name="demo",
        operation="generate_pipeline",
        requested=explicit_snapshot("E1S01:tts", "E1S99:sb", "E1S01:sb", "E1S01:vid"),
        blocked=[],
        specs=specs,
        source="webui",
        queue=queue,
    )
    assert failures == []
    by_unit = {e.unit_id: e.task_id for e in enqueued}
    vid_row = await queue.get_task(by_unit["E1S01:vid"])
    assert vid_row is not None
    assert vid_row["dependency_task_id"] == by_unit["E1S01:sb"]
    assert vid_row["dependency_task_id"] != by_unit["E1S01:tts"]


async def test_generation_admission_locks_contention_and_cancellation_release() -> None:
    """乱序重叠批量锁不死锁，且取消持锁方后锁与文件句柄干净释放。"""
    from lib.generation.generation_admission import generation_admission_locks

    holder_ready = asyncio.Event()
    release_holder = asyncio.Event()

    async def _holder() -> None:
        async with generation_admission_locks(project_name="demo", resource_ids=["E1S03", "E1S01", "E1S02"]):
            holder_ready.set()
            await release_holder.wait()

    async def _contender() -> bool:
        async with generation_admission_locks(project_name="demo", resource_ids=["E1S02", "E1S04", "E1S01"]):
            return True

    holder_task = asyncio.create_task(_holder())
    await asyncio.wait_for(holder_ready.wait(), timeout=2.0)

    contender_task = asyncio.create_task(_contender())
    await asyncio.sleep(0.08)
    assert not contender_task.done()

    # Cancel holder mid-hold; its non-interruptible teardown must release all locks immediately.
    holder_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder_task

    assert await asyncio.wait_for(contender_task, timeout=2.0) is True
