import asyncio
from collections import deque
from datetime import UTC, datetime

import httpx2
import pytest

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.agnes_shared import AGNES_BASE_URL, agnes_host
from lib.backends.video_backends.agnes import Agnes25VideoBackend
from lib.db.models.task import Task
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_worker import GenerationWorker
from lib.generation.usage_events import record_task
from lib.telemetry.client import telemetry
from tests.http_capture import capture_http

pytestmark = pytest.mark.unit


@pytest.fixture
def events(monkeypatch):
    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    return telemetry._queue


@pytest.mark.parametrize(
    ("submit", "poll", "expected"),
    [
        ({"error": {"code": "insufficient_quota"}}, None, ("quota_exceeded", "submit", 200)),
        (["private_prompt"], None, ("invalid_response", "parse", 200)),
        ({"private_field": 1}, None, ("invalid_response", "parse", 200)),
        ({"video_id": "private_job"}, {"status": "completed"}, ("invalid_response", "parse", None)),
        ({"video_id": "private_job"}, {"status": "cancelled"}, ("provider_task_failed", "poll", None)),
        (
            {"video_id": "private_job"},
            {"status": "failed", "error": {"message": "private_prompt", "code": "private_code"}},
            ("provider_task_failed", "poll", None),
        ),
        (
            {"video_id": "private_job"},
            {"status": "error", "error": {"code": "content_policy_violation"}},
            ("content_policy", "poll", None),
        ),
        ({"video_id": "private_job"}, 401, ("http_401", "poll", 401)),
        (422, None, ("provider_rejected", "submit", 422)),
    ],
)
async def test_agnes_failure_reaches_committed_event(bound_db_factory, tmp_path, events, submit, poll, expected):
    now = datetime.now(UTC)
    async with bound_db_factory() as session:
        session.add(
            Task(
                task_id="t",
                project_name="demo",
                resource_id="shot",
                task_type="video",
                media_type="video",
                provider_id="agnes",
                status="running",
                queued_at=now,
                updated_at=now,
            )
        )
        await session.commit()

    queue = GenerationQueue()
    backend = Agnes25VideoBackend(api_key="private_key", model="agnes-video-2.5-flash")
    request = VideoGenerationRequest(
        prompt="private_prompt", output_path=tmp_path / "o.mp4", duration_seconds=5, aspect_ratio="9:16", task_id="t"
    )

    async def execute(_task, **_kwargs):
        await backend.generate(request)
        return {}

    def response(value):
        if isinstance(value, int):
            return httpx2.Response(value, json={"error": {"message": "private_prompt"}})
        return httpx2.Response(200, json=value)

    worker = GenerationWorker(queue=queue, executor=execute, resume_executor=execute)
    with capture_http() as router:
        router.post(f"{AGNES_BASE_URL}/videos").mock(return_value=response(submit))
        if poll is not None:
            router.get(f"{agnes_host()}/agnesapi").mock(return_value=response(poll))
        await worker._process_task(
            {"task_id": "t", "project_name": "demo", "task_type": "video"}, claimed_provider_id="agnes"
        )

    [props] = [e["properties"] for e in events if e["event"] == "task_finished"]
    assert (props["failure_code"], props["failure_stage"], props["http_status"]) == expected
    assert "private_" not in str(events)


@pytest.mark.parametrize(
    ("message", "code", "stage"),
    [
        ('[provider_rejected] {"status":987654321,"provider_reason":"private_prompt"}', "provider_rejected", "submit"),
        ("[private_token]", "unknown", "unknown"),
        (None, "unknown", "unknown"),
        ('[video_duration_invalid] {"duration":"private_prompt"}', "video_duration_invalid", "preflight"),
        ("[comfyui_execution_error]", "comfyui_execution_error", "execution"),
        ("[declarative_response_extract_failed]", "declarative_response_extract_failed", "parse"),
    ],
)
def test_terminal_events_without_exception(events, message, code, stage):
    record_task({"status": "failed", "error_message": message})
    record_task({"status": "succeeded", "error_message": message})
    failed, success = (e["properties"] for e in events)
    assert (failed["failure_code"], failed["failure_stage"], failed["http_status"]) == (code, stage, None)
    assert all(success.get(key) is None for key in ("failure_code", "failure_stage", "http_status"))
    assert "private_" not in str(events)


async def test_render_terminal_events_share_sample_flag(bound_db_factory, timeline_project, events):
    await asyncio.to_thread(
        timeline_project.update_project, "demo", lambda project: project.update(is_onboarding_sample=True)
    )
    now = datetime.now(UTC)
    async with bound_db_factory() as session:
        session.add(
            Task(
                task_id="render",
                source="session_mcp",
                project_name="demo",
                resource_id="private_target",
                task_type="render_final_cut",
                media_type="render",
                provider_id="render",
                status="running",
                queued_at=now,
                updated_at=now,
            )
        )
        await session.commit()
    await GenerationQueue(project_manager=timeline_project).mark_task_succeeded("render", {})
    assert [(e["event"], e["properties"]["is_sample"]) for e in events] == [
        ("task_finished", True),
        ("delivery_completed", True),
    ]
    assert events[-1]["properties"]["source"] == "session_mcp"
    assert "private_target" not in str(events)


def test_render_without_source_is_unknown(events):
    record_task({"task_type": "render_jianying_draft", "status": "failed"})
    assert events[-1]["properties"]["source"] == "unknown"


async def test_batch_reads_sample_flag_from_queue_project(bound_db_factory, timeline_project, events):
    from lib.generation.generation_batch import GenerationBatchRequestSnapshot
    from lib.generation.generation_result import GenerationSelectionMode

    await asyncio.to_thread(timeline_project.update_project, "demo", lambda p: p.update(is_onboarding_sample=True))
    queue = GenerationQueue(project_manager=timeline_project)
    batch = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=GenerationBatchRequestSnapshot(selection=GenerationSelectionMode.EXPLICIT, requested=[]),
        blocked=[],
        source="mcp",
    )
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch)
    [event] = events
    assert event["event"] == "batch_submitted"
    assert event["properties"]["is_sample"] is True
    assert "demo" not in str(event)
