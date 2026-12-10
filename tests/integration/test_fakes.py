"""共享测试助手的隔离回归测试。"""

import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_use_project_manager_teardown_restores_unimported_consumers() -> None:
    """在下游模块尚未导入的干净进程中调用 use_project_manager，生效期全量生效、清理后全部恢复原始对象。"""
    code = """
import importlib
import sys
from pathlib import Path
import pytest
import lib.project.project_manager as pm_source
from tests.fakes import use_project_manager

real_get_pm = pm_source.get_project_manager

assert "server.routers.projects.projects" not in sys.modules
assert "server.routers.assets.scenes" not in sys.modules
assert "server.app" not in sys.modules

sentinel = object()
mp = pytest.MonkeyPatch()
use_project_manager(mp, sentinel)

fake_factory = pm_source.get_project_manager
assert fake_factory is not real_get_pm

import server.app
import server.routers.projects.projects as projects_router
import server.routers.assets.scenes as scenes_router

assert server.app is not None
assert pm_source.get_project_manager() is sentinel
assert projects_router.get_project_manager() is sentinel
assert scenes_router.get_project_manager() is sentinel

for root in ("lib", "server"):
    for path in sorted(Path(root).rglob("*.py")):
        if "get_project_manager" not in path.read_text(encoding="utf-8"):
            continue
        parts = path.with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        importlib.import_module(".".join(parts))

unpatched = []
for name, module in list(sys.modules.items()):
    if module is None or not name.startswith(("lib.", "server.")):
        continue
    for attr_name, value in list(vars(module).items()):
        if value is real_get_pm:
            unpatched.append(f"{name}.{attr_name}")

assert not unpatched, f"use_project_manager left real get_project_manager on: {sorted(set(unpatched))}"

mp.undo()

assert pm_source.get_project_manager is real_get_pm
assert projects_router.get_project_manager is real_get_pm
assert scenes_router.get_project_manager is real_get_pm

leaked = []
for name, module in list(sys.modules.items()):
    if module is None or not name.startswith(("lib.", "server.")):
        continue
    for attr_name, value in list(vars(module).items()):
        if value is fake_factory:
            leaked.append(f"{name}.{attr_name}")
    bound = getattr(module, "get_project_manager", None)
    if bound is not None and bound is not real_get_pm:
        leaked.append(f"{name}.get_project_manager")

assert not leaked, f"teardown left fake get_project_manager on: {sorted(set(leaked))}"
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, f"use_project_manager teardown leaked fake binding:\n{result.stderr}"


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
