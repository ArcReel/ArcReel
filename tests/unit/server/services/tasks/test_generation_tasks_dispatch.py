import pytest

from arcreel_market_core.video_backend_contract import VideoCapabilityError
from lib.backends.image_backends.base import ImageCapabilityError
from lib.references.reference_compression import ReferencePayloadFloorError
from server.services.tasks import generation_tasks
from server.services.tasks.generation_tasks import execute_generation_task


@pytest.mark.asyncio
async def test_execute_generation_task_rejects_unknown_type():
    with pytest.raises(ValueError, match="unsupported task_type"):
        await execute_generation_task(
            {
                "task_type": "unknown_xyz",
                "project_name": "demo",
                "resource_id": "x",
                "payload": {},
            }
        )


@pytest.mark.asyncio
async def test_execute_generation_task_dispatches_reference_video_through_production_map():
    with pytest.raises(ValueError, match="script_file is required for reference_video task"):
        await execute_generation_task(
            {
                "task_type": "reference_video",
                "project_name": "demo",
                "resource_id": "E1U1",
                "payload": {},
            }
        )


@pytest.mark.asyncio
async def test_execute_generation_task_passes_claimed_provider_to_reference_executor(monkeypatch):
    captured: dict[str, object] = {}

    async def _fake_reference_executor(
        project_name,
        resource_id,
        payload,
        *,
        script_file=None,
        user_id,
        task_id=None,
        claimed_provider_id=None,
        poll_timeout_seconds=3600,
    ):
        captured.update(
            project_name=project_name,
            resource_id=resource_id,
            payload=payload,
            script_file=script_file,
            user_id=user_id,
            task_id=task_id,
            claimed_provider_id=claimed_provider_id,
            poll_timeout_seconds=poll_timeout_seconds,
        )
        return {"ok": True}

    assert "reference_video" in generation_tasks._TASK_EXECUTORS
    monkeypatch.setitem(generation_tasks._TASK_EXECUTORS, "reference_video", _fake_reference_executor)

    result = await generation_tasks.execute_generation_task(
        {
            "task_id": "ref-1",
            "task_type": "reference_video",
            "project_name": "demo",
            "resource_id": "E1U1",
            "payload": {"script_file": "episode_1.json"},
            "script_file": "scripts/frozen.json",
            "user_id": "u1",
            "video_poll_timeout_seconds": 7200,
        },
        claimed_provider_id="ark",
    )

    assert result == {"ok": True}
    assert captured["claimed_provider_id"] == "ark"
    assert captured["script_file"] == "scripts/frozen.json"
    assert captured["poll_timeout_seconds"] == 7200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        ImageCapabilityError("image_endpoint_mismatch_no_t2i", model="gpt-image-1"),
        ImageCapabilityError("image_capability_missing_i2i", provider="openai", model="gpt-image-1"),
        VideoCapabilityError("video_duration_not_supported", duration=7, supported="5, 10"),
        ReferencePayloadFloorError(),
    ],
)
async def test_execute_generation_task_propagates_capability_errors_unrendered(monkeypatch, error):
    """能力类异常原样上抛，dispatch 层不做本地化——渲染留到读侧 Translator。

    此前这里按 DEFAULT_LOCALE 烘焙成中文再包 RuntimeError，导致 en/vi 用户在任务
    列表看到中文失败原因。
    """

    async def fake_executor(*_args, **_kwargs):
        raise error

    assert "storyboard" in generation_tasks._TASK_EXECUTORS
    monkeypatch.setitem(generation_tasks._TASK_EXECUTORS, "storyboard", fake_executor)

    with pytest.raises(type(error)) as exc_info:
        await execute_generation_task(
            {
                "task_type": "storyboard",
                "project_name": "demo",
                "resource_id": "scene-1",
                "payload": {},
            }
        )

    assert exc_info.value is error
    assert exc_info.value.code == error.code


@pytest.mark.asyncio
async def test_execute_generation_task_propagates_other_exceptions(monkeypatch):
    """非能力类异常同样原样冒泡"""

    async def fake_executor(*_args, **_kwargs):
        raise ValueError("unrelated business error")

    assert "storyboard" in generation_tasks._TASK_EXECUTORS
    monkeypatch.setitem(generation_tasks._TASK_EXECUTORS, "storyboard", fake_executor)

    with pytest.raises(ValueError, match="unrelated business error"):
        await execute_generation_task(
            {
                "task_type": "storyboard",
                "project_name": "demo",
                "resource_id": "scene-1",
                "payload": {},
            }
        )
