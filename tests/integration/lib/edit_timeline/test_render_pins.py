"""渲染提交与修订引用分属数据库和项目目录。"""

import asyncio
from contextlib import asynccontextmanager

import pytest

from lib.edit_timeline import EditTimelineError, EditTimelineService, RevisionAuthor
from lib.generation.generation_queue import GenerationQueue


@pytest.mark.parametrize("committed", [False, True], ids=["rollback", "lost-receipt"])
async def test_render_commit_outage_preserves_only_real_tasks_after_recovery(pm, concurrent_session_factory, committed):
    cut = await EditTimelineService(pm).create_from_script(
        "demo", episode=1, name="初剪", author=RevisionAuthor(kind="creator")
    )
    timeline_id = cut.timeline.id
    committing, resume = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def failing_factory():
        if resume.is_set():
            raise ConnectionError("lookup unavailable")
        async with concurrent_session_factory() as session:
            commit = session.commit

            async def fail_commit():
                committing.set()
                await resume.wait()
                if committed:
                    await commit()
                raise ConnectionError("commit response lost")

            session.commit = fail_commit
            yield session

    async def blocked_task(queue):
        with pytest.raises(EditTimelineError) as blocked:
            await EditTimelineService(pm, queue=queue).delete("demo", timeline_id)
        assert blocked.value.code == "edit_timeline_render_in_progress"
        return blocked.value.params["task_id"]

    queue = GenerationQueue(session_factory=failing_factory, project_manager=pm)
    submit = asyncio.create_task(
        queue.enqueue_task(
            project_name="demo",
            task_type="render_final_cut",
            media_type="render",
            resource_id=f"episode_1/{timeline_id}",
            payload={"timeline_id": timeline_id, "revision": 1},
        )
    )
    try:
        await asyncio.wait_for(committing.wait(), timeout=5)
        submit.cancel()
        observer = GenerationQueue(session_factory=concurrent_session_factory, project_manager=pm)
        task_id = await blocked_task(observer)
        assert await observer.get_task(task_id) is None
    finally:
        resume.set()
    with pytest.raises(ConnectionError, match="commit response lost"):
        await submit
    assert await blocked_task(queue) == task_id

    recovered = GenerationQueue(session_factory=concurrent_session_factory, project_manager=pm)
    if committed:
        assert await blocked_task(recovered) == task_id
        await recovered.cancel_task(task_id)
    else:
        assert await recovered.get_task(task_id) is None
    await EditTimelineService(pm, queue=recovered).delete("demo", timeline_id)
