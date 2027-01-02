"""共享测试助手的隔离回归测试。"""

import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_use_project_manager_teardown_restores_unimported_consumers() -> None:
    """提前持有和后续导入的访问器应读取同一个绑定，退出后都恢复，独立作用域不受影响。"""
    code = """
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from lib.project.project_manager import ProjectManagerStore, bind_project_manager, get_project_manager
from tests.fakes import use_project_manager

original = get_project_manager()
sentinel = object()
with pytest.MonkeyPatch.context() as patch:
    use_project_manager(patch, sentinel)
    assert get_project_manager() is sentinel
    assert "server.app" not in sys.modules
    assert "server.routers.projects.projects" not in sys.modules
    assert "server.routers.assets.scenes" not in sys.modules

    import server.app
    import server.routers.projects.projects as projects_router
    import server.routers.assets.scenes as scenes_router

    getters = (get_project_manager, projects_router.get_project_manager, scenes_router.get_project_manager)
    assert all(get() is sentinel for get in getters)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(get_project_manager).result() is sentinel

    nested = object()
    with bind_project_manager(ProjectManagerStore(nested)):
        assert all(get() is nested for get in getters)
    assert all(get() is sentinel for get in getters)

assert all(get() is original for get in getters)
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, f"use_project_manager isolation failed:\n{result.stderr}"


def test_use_generation_queue_out_of_order_teardown_restores_original() -> None:
    """乱序释放两个并发 use_generation_queue 覆盖后，仍应完整恢复原始默认队列且不泄漏全局单例状态。"""
    import pytest

    from lib.generation import generation_queue as queue_module
    from lib.generation.generation_queue import GenerationQueue
    from tests.fakes import use_generation_queue

    previous = queue_module._QUEUE_INSTANCE
    original = GenerationQueue()
    q_a = GenerationQueue()
    q_b = GenerationQueue()
    mp_a = pytest.MonkeyPatch()
    mp_b = pytest.MonkeyPatch()
    try:
        queue_module._QUEUE_INSTANCE = original
        use_generation_queue(mp_a, q_a)
        assert queue_module.get_generation_queue() is q_a

        use_generation_queue(mp_b, q_b)
        assert queue_module.get_generation_queue() is q_b

        # Out-of-order teardown: release A while B is still active; B must stay active.
        mp_a.undo()
        assert queue_module.get_generation_queue() is q_b

        # Releasing B must restore original, NOT q_a.
        mp_b.undo()
        assert queue_module._QUEUE_INSTANCE is original

        # Starting from None must also restore None without initializing a stray singleton.
        queue_module._QUEUE_INSTANCE = None
        use_generation_queue(mp_a, q_a)
        use_generation_queue(mp_b, q_b)
        mp_a.undo()
        assert queue_module._QUEUE_INSTANCE is q_b
        mp_b.undo()
        assert queue_module._QUEUE_INSTANCE is None
    finally:
        mp_a.undo()
        mp_b.undo()
        queue_module._QUEUE_INSTANCE = previous


def test_use_generation_queue_teardown_does_not_clobber_external_reset() -> None:
    """外部 fixture 先行清空 _QUEUE_INSTANCE=None 后，use_generation_queue 退场不得复活已关闭的旧队列。"""
    import pytest

    from lib.generation import generation_queue as queue_module
    from lib.generation.generation_queue import GenerationQueue
    from tests.fakes import use_generation_queue

    previous = queue_module._QUEUE_INSTANCE
    fixture_queue = GenerationQueue()
    override_queue = GenerationQueue()
    mp = pytest.MonkeyPatch()
    try:
        queue_module._QUEUE_INSTANCE = fixture_queue
        use_generation_queue(mp, override_queue)
        assert queue_module.get_generation_queue() is override_queue

        # Simulate outer fixture tearing down before monkeypatch.undo().
        queue_module._QUEUE_INSTANCE = None
        mp.undo()
        assert queue_module._QUEUE_INSTANCE is None
    finally:
        mp.undo()
        queue_module._QUEUE_INSTANCE = previous


def test_use_generation_queue_external_reset_then_rebind_does_not_resurrect_stale_queues() -> None:
    """外部重置后启动新覆盖，两次退场都必须恢复为外部重置值，不得复活重置前的旧队列。"""
    import pytest

    from lib.generation import generation_queue as queue_module
    from lib.generation.generation_queue import GenerationQueue
    from tests.fakes import use_generation_queue

    previous = queue_module._QUEUE_INSTANCE
    base_queue = GenerationQueue()
    q_a = GenerationQueue()
    q_b = GenerationQueue()
    mp_a = pytest.MonkeyPatch()
    mp_b = pytest.MonkeyPatch()
    try:
        queue_module._QUEUE_INSTANCE = base_queue
        use_generation_queue(mp_a, q_a)
        assert queue_module.get_generation_queue() is q_a

        # External reset invalidates generation A; rebinding B must root at None.
        queue_module._QUEUE_INSTANCE = None
        use_generation_queue(mp_b, q_b)
        assert queue_module.get_generation_queue() is q_b

        mp_b.undo()
        assert queue_module._QUEUE_INSTANCE is None

        mp_a.undo()
        assert queue_module._QUEUE_INSTANCE is None
    finally:
        mp_a.undo()
        mp_b.undo()
        queue_module._QUEUE_INSTANCE = previous
