"""Unit tests for text-task batch service registration & orphan cleanup races."""

from pathlib import Path
from typing import ClassVar

import pytest

from lib.generation.generation_queue import ActiveTaskRequestConflict
from server.services.episodes.text_task_queue import TEXT_BATCH_SERVICES, submit_text_task
from server.services.runtime import CallerContext, ProjectScope, Services


async def test_text_task_service_registration_is_cleaned_when_batch_read_fails() -> None:
    async def waiter(**_kwargs):
        pytest.fail("batch read should fail before waiting")

    class _Queue:
        async def get_active_tasks_for_resources(self, **_kwargs):
            return []

        async def create_generation_batch(self, **_kwargs):
            return "batch-1"

        async def is_worker_online(self, **_kwargs):
            return True

        async def enqueue_task(self, **_kwargs):
            return {"task_id": "task-1", "deduped": False}

        async def mark_generation_batch_submitted(self, **_kwargs):
            return None

        async def get_generation_batch(self, **_kwargs):
            assert TEXT_BATCH_SERVICES["batch-1"][1] is services
            raise RuntimeError("database unavailable")

        async def delete_fresh_generation_batch(self, **_kwargs):
            raise OSError("cleanup database unavailable")

    services = Services(
        projects=object(),
        workflow_planner=object(),
        capabilities=object(),
        queue=_Queue(),
    )

    with pytest.raises(RuntimeError, match="database unavailable") as exc_info:
        await submit_text_task(
            task_type="text_episode_script",
            operation="generate_episode_script",
            unit_id="episode-1",
            payload={},
            scope=ProjectScope("demo", Path("/projects")),
            caller=CallerContext(user_id="u1", source="session_mcp", batch_waiter=waiter),
            services=services,
        )

    assert "batch-1" not in TEXT_BATCH_SERVICES
    assert exc_info.value.__notes__ == ["fresh batch cleanup also failed: cleanup database unavailable"]


async def test_mcp_dedupe_does_not_remove_embedded_text_task_registration() -> None:
    class _Queue:
        async def get_active_tasks_for_resources(self, **_kwargs):
            return []

        async def create_generation_batch(self, **_kwargs):
            return "batch-2"

        async def is_worker_online(self, **_kwargs):
            return True

        async def enqueue_task(self, **_kwargs):
            return {"task_id": "task-shared", "deduped": True}

        async def mark_generation_batch_submitted(self, **_kwargs):
            return None

        async def get_generation_batch(self, **_kwargs):
            return {"batch_id": "batch-2", "done": False}

    owner = (
        ProjectScope("demo", Path("/projects")),
        Services(projects=object(), workflow_planner=object(), capabilities=object()),
    )
    services = Services(
        projects=object(),
        workflow_planner=object(),
        capabilities=object(),
        queue=_Queue(),
    )
    TEXT_BATCH_SERVICES["batch-owner"] = owner
    try:
        outcome = await submit_text_task(
            task_type="text_episode_script",
            operation="generate_episode_script",
            unit_id="episode-1",
            payload={},
            scope=ProjectScope("demo", Path("/projects")),
            caller=CallerContext(user_id="u1", source="mcp"),
            services=services,
        )

        assert outcome.value == {"batch_id": "batch-2", "done": False}
        assert TEXT_BATCH_SERVICES["batch-owner"] is owner
    finally:
        TEXT_BATCH_SERVICES.pop("batch-owner", None)


async def test_text_task_batch_services_are_available_before_enqueue_returns() -> None:
    claimed_during_enqueue: list[tuple[ProjectScope, Services] | None] = []

    async def waiter(**_kwargs):
        return None

    class _Queue:
        async def get_active_tasks_for_resources(self, **_kwargs):
            return []

        async def create_generation_batch(self, **_kwargs):
            return "batch-race"

        async def is_worker_online(self, **_kwargs):
            return True

        async def enqueue_task(self, **kwargs):
            claimed_during_enqueue.append(TEXT_BATCH_SERVICES.pop(kwargs["batch_id"], None))
            return {"task_id": "task-race", "deduped": False}

        async def mark_generation_batch_submitted(self, **_kwargs):
            return None

        async def get_generation_batch(self, **_kwargs):
            return {"batch_id": "batch-race", "done": True}

        async def get_task(self, _task_id: str):
            return {
                "task_id": "task-race",
                "status": "succeeded",
                "result": {"message": "ok"},
            }

    scope = ProjectScope("demo", Path("/projects"))
    services = Services(
        projects=object(),
        workflow_planner=object(),
        capabilities=object(),
        queue=_Queue(),
    )

    outcome = await submit_text_task(
        task_type="text_episode_script",
        operation="generate_episode_script",
        unit_id="episode-1",
        payload={},
        scope=scope,
        caller=CallerContext(user_id="u1", source="session_mcp", batch_waiter=waiter),
        services=services,
    )

    assert outcome.problem is None
    assert claimed_during_enqueue == [(scope, services)]
    assert "batch-race" not in TEXT_BATCH_SERVICES


async def test_text_task_conflict_deletes_the_unassociated_batch() -> None:
    class _Queue:
        deleted: ClassVar[list[tuple[str, str, str]]] = []

        async def get_active_tasks_for_resources(self, **_kwargs):
            return []

        async def create_generation_batch(self, **_kwargs):
            return "orphan-batch"

        async def is_worker_online(self, **_kwargs):
            return True

        async def enqueue_task(self, **_kwargs):
            raise ActiveTaskRequestConflict(resource_id="episode-1", existing_task_id="task-existing")

        async def delete_fresh_generation_batch(self, *, project_name, batch_id, user_id):
            self.deleted.append((project_name, batch_id, user_id))
            return 1

    queue = _Queue()
    outcome = await submit_text_task(
        task_type="text_episode_script",
        operation="generate_episode_script",
        unit_id="episode-1",
        payload={},
        scope=ProjectScope("demo", Path("/projects")),
        caller=CallerContext(user_id="u1", source="mcp"),
        services=Services(
            projects=object(),
            workflow_planner=object(),
            capabilities=object(),
            queue=queue,
        ),
    )

    assert outcome.problem is not None
    assert outcome.problem.code == "generation_active_task_conflict"
    assert queue.deleted == [("demo", "orphan-batch", "u1")]
