"""Tests for GenerationQueue (async wrapper over TaskRepository)."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import time_machine
from hypothesis import example, given
from hypothesis import strategies as st

from lib.db.models.task import Task
from lib.db.repositories.task_repo import TaskNotCancellableError
from lib.generation.generation_admission import generation_admission_lock
from lib.generation.generation_queue import (
    ActiveTaskRequestConflict,
    GenerationQueue,
)
from lib.generation.task_failure import encode_failure
from lib.project.project_manager import ProjectManager
from tests.fakes import observe_file_lock_contention
from tests.invariant_profiles import io_property_settings

_VIDEO_RETRIES = st.lists(st.tuples(st.sampled_from([8, 12]), st.sampled_from(["video-provider", "other"])), max_size=4)


@pytest.fixture
async def queue(db_factory):
    """Create a GenerationQueue backed by in-memory SQLite."""
    return GenerationQueue(session_factory=db_factory)


class TestGenerationQueue:
    async def test_narration_task_admission_waits_for_the_shared_restore_guard(
        self,
        queue,
        tmp_path,
        monkeypatch,
    ):
        from lib.infra.app_data_dir import AppDataDirStore, set_app_data_dir_store

        monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path / "app-data"))
        set_app_data_dir_store(AppDataDirStore(tmp_path / "app-data"))
        lock_contended = observe_file_lock_contention(monkeypatch)
        async with (
            asyncio.TaskGroup() as tasks,
            generation_admission_lock(
                project_name="admission-demo",
                resource_id="E1S01",
            ),
        ):
            enqueue = tasks.create_task(
                queue.enqueue_task(
                    project_name="admission-demo",
                    task_type="tts",
                    media_type="audio",
                    resource_id="E1S01",
                    script_file="episode_01.json",
                    provider_id="audio-provider",
                )
            )
            await asyncio.wait_for(lock_contended.wait(), timeout=5)
            assert not enqueue.done()

        result = enqueue.result()
        assert result["deduped"] is False

    async def test_queued_reference_video_ignores_stale_advisory_provider_for_dedup(self, db_factory, tmp_path):
        projects = ProjectManager(tmp_path / "projects")
        projects.create_project("demo")
        projects.update_project("demo", lambda p: p.update(video_provider_r2v="ark/doubao-seedance-2-0-260128"))
        queue = GenerationQueue(session_factory=db_factory, project_manager=projects)
        request = {"project_name": "demo", "task_type": "reference_video", "media_type": "video", "resource_id": "E1U1"}

        first = await queue.enqueue_task(**request, provider_id="grok")
        repeated = await queue.enqueue_task(**request, provider_id="ark")

        assert repeated["deduped"]
        assert repeated["task_id"] == first["task_id"]
        assert await queue.claim_next_task("video", pool_full_providers=frozenset({"grok"})) is None

    @pytest.mark.invariant
    @io_property_settings()
    @given(queued=_VIDEO_RETRIES, running=_VIDEO_RETRIES)
    @example(queued=[(12, "video-provider")], running=[])
    @example(queued=[(8, "video-provider")], running=[(8, "other"), (8, "video-provider")])
    async def test_active_reference_video_reuses_only_matching_requests(self, example_database, queued, running):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            async with example_database(root / "tasks.db") as factory:
                queue = GenerationQueue(session_factory=factory, project_manager=ProjectManager(root / "projects"))

                async def submit(duration, provider):
                    return await queue.enqueue_task(
                        project_name="demo",
                        task_type="reference_video",
                        media_type="video",
                        resource_id="E1U1",
                        payload={"reference_request_options": {"confirmed_request_duration_seconds": duration}},
                        script_file="episode_01.json",
                        provider_id=provider,
                    )

                original = (8, "video-provider")
                first = await submit(*original)
                assert not first["deduped"]

                async def check_retries(retries):
                    for request in retries:
                        if request == original:
                            reused = await submit(*request)
                            assert reused["deduped"]
                            assert reused["task_id"] == first["task_id"]
                        else:
                            with pytest.raises(
                                ActiveTaskRequestConflict, match="different request options"
                            ) as conflict:
                                await submit(*request)
                            assert conflict.value.existing_task_id == first["task_id"]

                await check_retries(queued)
                assert (await queue.claim_next_task("video"))["task_id"] == first["task_id"]
                await check_retries(running)
                assert await queue.claim_next_task("video") is None
                await queue.mark_task_failed(first["task_id"], "failed")
                retry = await submit(*original)
                assert not retry["deduped"]
                assert retry["task_id"] != first["task_id"]

    @pytest.mark.parametrize(
        ("first_alias", "second_alias"),
        [
            ("scripts/episode_1.json", "episode_1.json"),
            ("episode_1.json", "scripts/episode_1.json"),
            ("./scripts/episode_1.json", "episode_1.json"),
        ],
    )
    async def test_script_file_aliases_dedupe_to_one_active_reference_video_task(
        self, queue, db_factory, first_alias, second_alias
    ):
        """账本原值与纯文件名指向同一剧本：无论哪种写法先入队，第二次都判为已在队列中。"""

        enqueue = {
            "project_name": "demo",
            "task_type": "reference_video",
            "media_type": "video",
            "resource_id": "E1U1",
            "payload": {},
            "provider_id": "video-provider",
        }
        first = await queue.enqueue_task(**enqueue, script_file=first_alias)
        duplicate = await queue.enqueue_task(**enqueue, script_file=second_alias)

        assert first["deduped"] is False
        assert duplicate["deduped"] is True
        assert duplicate["task_id"] == first["task_id"]
        async with db_factory() as session:
            task = await session.get(Task, first["task_id"])
            assert task is not None
            assert task.script_file == "episode_1.json"

    async def test_worker_lease_takeover(self, queue):
        with time_machine.travel("2026-01-01T00:00:00Z", tick=False) as clock:
            first_ok = await queue.acquire_or_renew_worker_lease(
                name="default",
                owner_id="worker-a",
                ttl_seconds=1,
            )
            assert first_ok

            second_ok = await queue.acquire_or_renew_worker_lease(
                name="default",
                owner_id="worker-b",
                ttl_seconds=1,
            )
            assert not second_ok

            clock.shift(1)
            takeover_ok = await queue.acquire_or_renew_worker_lease(
                name="default",
                owner_id="worker-b",
                ttl_seconds=1,
            )
            assert takeover_ok

    async def test_claim_next_task_respects_dependencies_without_blocking_other_heads(self, queue):
        head_one = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            payload={"prompt": "p1"},
            script_file="episode_01.json",
            source="skill",
            dependency_group="episode_01.json:group:1",
            dependency_index=0,
        )
        await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S02",
            payload={"prompt": "p2"},
            script_file="episode_01.json",
            source="skill",
            dependency_task_id=head_one["task_id"],
            dependency_group="episode_01.json:group:1",
            dependency_index=1,
        )
        head_two = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S03",
            payload={"prompt": "p3"},
            script_file="episode_01.json",
            source="skill",
            dependency_group="episode_01.json:group:2",
            dependency_index=0,
        )

        first_claim = await queue.claim_next_task(media_type="image")
        second_claim = await queue.claim_next_task(media_type="image")
        blocked_claim = await queue.claim_next_task(media_type="image")

        assert first_claim is not None
        assert second_claim is not None
        assert {first_claim["task_id"], second_claim["task_id"]} == {
            head_one["task_id"],
            head_two["task_id"],
        }
        assert blocked_claim is None

        await queue.mark_task_succeeded(
            head_one["task_id"],
            {"file_path": "storyboards/scene_E1S01.png"},
        )
        unblocked_claim = await queue.claim_next_task(media_type="image")
        assert unblocked_claim is not None
        assert unblocked_claim["resource_id"] == "E1S02"

    async def test_mark_task_failed_cascades_to_queued_dependents(self, queue):
        first = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            payload={"prompt": "p1"},
            script_file="episode_01.json",
            source="skill",
            dependency_group="episode_01.json:group:1",
            dependency_index=0,
        )
        second = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S02",
            payload={"prompt": "p2"},
            script_file="episode_01.json",
            source="skill",
            dependency_task_id=first["task_id"],
            dependency_group="episode_01.json:group:1",
            dependency_index=1,
        )
        third = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S03",
            payload={"prompt": "p3"},
            script_file="episode_01.json",
            source="skill",
            dependency_task_id=second["task_id"],
            dependency_group="episode_01.json:group:1",
            dependency_index=2,
        )

        running = await queue.claim_next_task(media_type="image")
        assert running is not None
        assert running["task_id"] == first["task_id"]

        await queue.mark_task_failed(first["task_id"], "boom")

        second_task = await queue.get_task(second["task_id"])
        third_task = await queue.get_task(third["task_id"])
        assert second_task is not None
        assert third_task is not None
        assert second_task["status"] == "failed"
        assert third_task["status"] == "failed"
        expected_second = encode_failure(
            "cascade_blocked_dependency", dependency_task_id=first["task_id"], reason="boom"
        )
        expected_third = encode_failure(
            "cascade_blocked_dependency", dependency_task_id=second["task_id"], reason="boom"
        )
        assert second_task["error_message"] == expected_second
        assert third_task["error_message"] == expected_third

    @pytest.mark.parametrize("outcome", ["failed", "cancelled"])
    async def test_late_dependent_inherits_upstream_outcome(self, queue, outcome):
        parent = await queue.enqueue_task(
            project_name="demo", task_type="storyboard", media_type="image", resource_id="E1S01"
        )
        parent_id = parent["task_id"]
        if outcome == "failed":
            await queue.claim_next_task("image")
            await queue.mark_task_failed(parent_id, "boom")
        else:
            await queue.cancel_task(parent_id)

        child = await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="E1S01",
            dependency_task_id=parent_id,
        )
        row = await queue.get_task(child["task_id"])
        assert row is not None
        assert row["status"] == child["status"] == outcome
        if outcome == "failed":
            assert row["error_message"] == encode_failure(
                "cascade_blocked_dependency", dependency_task_id=parent_id, reason="boom"
            )
        else:
            assert row["cancelled_by"] == "cascade"

    async def test_requeue_running_tasks(self, queue):
        task = await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="E1S01",
            payload={"prompt": "video"},
            script_file="episode_01.json",
            source="webui",
        )
        running = await queue.claim_next_task(media_type="video")
        assert running is not None
        assert running["status"] == "running"

        recovered = await queue.requeue_running_tasks()
        assert recovered == 1

        queued = await queue.get_task(task["task_id"])
        assert queued is not None
        assert queued["status"] == "queued"
        assert queued["started_at"] is None

        claimed_again = await queue.claim_next_task(media_type="video")
        assert claimed_again is not None
        assert claimed_again["task_id"] == task["task_id"]

    async def test_cancel_task(self, queue):
        result = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            payload={},
            script_file="ep1.json",
        )

        cancel_result = await queue.cancel_task(result["task_id"])
        assert len(cancel_result["cancelled"]) == 1
        assert cancel_result["cancelled"][0]["status"] == "cancelled"

    async def test_cancel_all_queued(self, queue):
        await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            payload={},
            script_file="ep1.json",
        )
        await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="E1S02",
            payload={},
            script_file="ep1.json",
        )

        render = await queue.enqueue_task(
            project_name="demo",
            task_type="render_final_cut",
            media_type="render",
            resource_id="episode_1/tl-00000001",
            payload={},
        )

        assert await queue.get_cancel_all_preview("demo") == 2
        result = await queue.cancel_all_queued("demo")
        assert result["cancelled_count"] == 2

        stats = await queue.get_task_stats(project_name="demo")
        assert stats["cancelled"] == 2
        assert stats["queued"] == 1
        remaining = await queue.get_task(render["task_id"])
        assert remaining is not None
        assert remaining["status"] == "queued"

    async def test_persist_provider_job_id_wrapper(self, queue):
        """persist_provider_job_id 是 wrapper,只验证不抛(行为细节在 repo 层测过)。"""
        enqueued = await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="r1",
            payload={},
            script_file="ep1.json",
        )
        await queue.persist_provider_job_id(enqueued["task_id"], "job-abc-123")
        task = await queue.get_task(enqueued["task_id"])
        assert task is not None
        assert task["provider_job_id"] == "job-abc-123"

    async def test_mark_task_interrupted_finalizes_running_task_and_cascades_queued_dependents(self, queue):
        """进程级打断兜底：running 任务落 cancelled，排队中下游级联取消；终态再调返回 0。"""
        parent = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            payload={},
            script_file="ep1.json",
        )
        child = await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="E1S01",
            payload={},
            script_file="ep1.json",
            dependency_task_id=parent["task_id"],
        )
        assert await queue.claim_next_task(media_type="image") is not None

        assert await queue.mark_task_interrupted(parent["task_id"]) == 1

        parent_row = await queue.get_task(parent["task_id"])
        child_row = await queue.get_task(child["task_id"])
        assert parent_row is not None
        assert parent_row["status"] == "cancelled"
        assert child_row is not None
        assert child_row["status"] == "cancelled"
        assert await queue.mark_task_interrupted(parent["task_id"]) == 0

    async def test_cancel_running_task_is_rejected_and_task_runs_to_success(self, queue):
        enqueued = await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="r1",
            payload={},
            script_file="ep1.json",
        )
        assert await queue.claim_next_task("video") is not None

        with pytest.raises(TaskNotCancellableError) as exc_info:
            await queue.cancel_task(enqueued["task_id"])
        assert exc_info.value.task_id == enqueued["task_id"]
        with pytest.raises(TaskNotCancellableError):
            await queue.get_cancel_preview(enqueued["task_id"])

        still_running = await queue.get_task(enqueued["task_id"])
        assert still_running is not None
        assert still_running["status"] == "running"
        assert await queue.mark_task_succeeded(enqueued["task_id"], {"file_path": "videos/r1.mp4"}) == 1
        done = await queue.get_task(enqueued["task_id"])
        assert done is not None
        assert done["status"] == "succeeded"
        assert done["result"] == {"file_path": "videos/r1.mp4"}

    async def test_cancel_queued_task_cascades_to_queued_dependents(self, queue):
        parent = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            payload={},
            script_file="ep1.json",
        )
        child = await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="E1S01",
            payload={},
            script_file="ep1.json",
            dependency_task_id=parent["task_id"],
        )

        preview = await queue.get_cancel_preview(parent["task_id"])
        assert [item["task_id"] for item in preview["cascaded"]] == [child["task_id"]]

        result = await queue.cancel_task(parent["task_id"])
        assert set(result) == {"cancelled", "skipped_terminal"}
        assert {item["task_id"] for item in result["cancelled"]} == {parent["task_id"], child["task_id"]}
        child_row = await queue.get_task(child["task_id"])
        assert child_row is not None
        assert child_row["status"] == "cancelled"
