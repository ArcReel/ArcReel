"""FastAPI lifespan 用例共用的启动依赖替身。"""

import lib.db
import server.app as app_module
from server.routers.agent import assistant as assistant_router


async def _noop_async(*args, **kwargs):
    """No-op coroutine for mocking async startup steps."""


class _FakeWorker:
    async def start(self):
        pass

    def stop_admission(self):
        pass

    async def stop(self):
        pass


def stub_lifespan_dependencies(monkeypatch) -> _FakeWorker:
    """lifespan 里与被测步骤无关的依赖（建库、鉴权口令、生成 worker、助手服务）换成空实现，返回 worker 替身。"""
    worker = _FakeWorker()
    monkeypatch.setattr(app_module, "create_generation_worker", lambda: worker)
    monkeypatch.setattr(app_module, "ensure_auth_password", lambda: "test")
    monkeypatch.setattr(app_module, "init_db", _noop_async)
    monkeypatch.setattr(lib.db, "init_db", _noop_async)
    monkeypatch.setattr(assistant_router.assistant_service, "startup", _noop_async)
    monkeypatch.setattr(assistant_router.assistant_service, "shutdown", _noop_async)
    return worker
