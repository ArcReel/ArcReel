"""渲染提交与修订引用分属数据库和项目目录。"""

import asyncio
import errno
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from lib.edit_timeline import EditTimelineError, EditTimelineService, RevisionAuthor
from lib.generation.generation_queue import GenerationQueue
from lib.project import revision_store
from lib.project.project_manager import ProjectManager
from tests.invariant_profiles import io_property_settings


@pytest.mark.parametrize("committed", [False, True], ids=["rollback", "lost-receipt"])
async def test_render_commit_outage_preserves_only_real_tasks_after_recovery(pm, concurrent_session_factory, committed):
    cut = await EditTimelineService(pm).create_from_script(
        "demo", episode=1, name="初剪", author=RevisionAuthor(kind="creator")
    )
    timeline_id = cut.timeline.id
    committing, resume = asyncio.Event(), asyncio.Event()

    def full_volume(path, data):
        raise OSError(errno.ENOSPC, "project volume full")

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
        task_id = await asyncio.wait_for(blocked_task(observer), timeout=5)
        assert await observer.get_task(task_id) is None
    finally:
        resume.set()
    # 卷先于提交响应失效。数据库先恢复时，即使释放写盘失败，也必须能继续重试。
    with pytest.MonkeyPatch.context() as fault:
        fault.setattr(revision_store, "atomic_write_bytes", full_volume)
        with pytest.raises(ConnectionError, match="commit response lost"):
            await submit
        assert await blocked_task(queue) == task_id
        assert await blocked_task(observer) == task_id

    recovered = GenerationQueue(session_factory=concurrent_session_factory, project_manager=pm)
    if committed:
        assert await blocked_task(recovered) == task_id
        await recovered.cancel_task(task_id)
    else:
        assert await recovered.get_task(task_id) is None
    await EditTimelineService(pm, queue=recovered).delete("demo", timeline_id)


@pytest.mark.invariant
@io_property_settings()
@example(guarded=[False, True])
@given(guarded=st.lists(st.booleans(), min_size=1, max_size=8))
async def test_recovery_preserves_unknown_pins_on_the_same_revision(example_database, guarded):
    """同一修订可能同时有普通引用和带入队保护的引用，恢复不能把同版其他任务一起释放。"""
    with TemporaryDirectory() as directory:
        root = Path(directory)
        pm = ProjectManager(root / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        timeline = "tl-12345678"
        history = revision_store.RevisionStore(pm.get_project_path("demo"), "timeline", timeline)
        history.append({}, author=RevisionAuthor(kind="creator"), summary="初剪", changed_ids=[])
        unknown = set()
        for index, protected in enumerate(guarded):
            task_id = f"{index:032x}"
            history.pin(1, task_id, guarded_enqueue=protected)
            if not protected:
                unknown.add(task_id)

        async with example_database(root / "tasks.db") as factory:
            queue = GenerationQueue(session_factory=factory, project_manager=pm)
            await EditTimelineService(pm, queue=queue).reconcile_render_pins("demo", timeline)
        assert history.read(1).task_ids == unknown
