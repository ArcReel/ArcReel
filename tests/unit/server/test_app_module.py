import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

import server.app as app_module
from tests.unit.server.app_lifespan_support import stub_lifespan_dependencies


class _EmptyResult:
    def all(self):
        return []

    def scalars(self):
        return self


class _EmptySession:
    async def execute(self, *_args, **_kwargs):
        return _EmptyResult()

    async def commit(self):
        return None


@asynccontextmanager
async def _noop_session():
    yield _EmptySession()


async def _noop_async(*_args, **_kwargs):
    return None


def _stub_unit_lifespan(monkeypatch):
    """Unit-level lifespan stub: skips SQLite startup hooks so unit tests stay DB-free."""
    from lib.catalog import official_sync, user_entries
    from lib.config import pre_upgrade_recommendations, recommended_models
    from lib.market import sources
    from server.routers.providers import provider_models

    worker = stub_lifespan_dependencies(monkeypatch)
    monkeypatch.setattr(app_module, "async_session_factory", _noop_session)
    monkeypatch.setattr(official_sync, "load_synced_data", _noop_async)
    monkeypatch.setattr(user_entries, "reload_user_entries", _noop_async)
    monkeypatch.setattr(provider_models, "reload_user_added_models", _noop_async)
    monkeypatch.setattr(pre_upgrade_recommendations, "capture", _noop_async)
    monkeypatch.setattr(recommended_models, "freeze_effective_defaults", _noop_async)
    monkeypatch.setattr(sources, "seed_official_source", _noop_async)
    return worker


class TestAppModule:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing_service", ["assistant", "worker"])
    @pytest.mark.usefixtures("app_lifespan_stubs")
    async def test_lifespan_drains_both_services_before_closing_shared_resources(self, monkeypatch, failing_service):
        worker = _stub_unit_lifespan(monkeypatch)
        assistant_started = asyncio.Event()
        worker_started = asyncio.Event()
        failure_raised = asyncio.Event()
        drained = set()
        closed = set()
        failure = RuntimeError(f"{failing_service} shutdown failed")

        async def finish(name):
            if name == failing_service:
                task = asyncio.current_task()
                assert task is not None
                task.add_done_callback(lambda _: failure_raised.set())
                raise failure
            await failure_raised.wait()
            drained.add(name)

        async def shutdown_assistant():
            assistant_started.set()
            await worker_started.wait()
            await finish("assistant")

        async def stop_worker():
            worker_started.set()
            await assistant_started.wait()
            await finish("worker")

        async def close_db():
            assert drained == {"worker", "assistant"} - {failing_service}
            closed.add("db")

        async def close_http():
            assert drained == {"worker", "assistant"} - {failing_service}
            closed.add("http")

        monkeypatch.setattr(app_module.assistant.assistant_service, "shutdown", shutdown_assistant)
        monkeypatch.setattr(worker, "stop", stop_worker)
        monkeypatch.setattr(app_module, "close_db", close_db)
        monkeypatch.setattr(app_module, "shutdown_http_client", close_http)

        async with asyncio.timeout(5):
            with pytest.raises(RuntimeError) as exc:
                async with app_module.lifespan(app_module.app):
                    pass

        assert exc.value is failure
        assert closed == {"db", "http"}

    @pytest.fixture
    def startup_state_reset(self):
        """用例改动的进程级启动状态（.env 读取记录、签名密钥缓存）由独立生命周期容器隔离。"""
        import server.http.auth as auth_module
        from lib.infra import env_init

        with auth_module.bind_auth_runtime(), env_init.bind_env_file_state():
            yield

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("startup_state_reset", "app_lifespan_stubs")
    async def test_lifespan_persists_token_secret_and_reports_env_divergence(self, monkeypatch, caplog, tmp_path):
        """启动时签名密钥落到数据目录；挂载的 .env 与进程环境不一致时只告警键名。"""
        import server.http.auth as auth_module
        from lib.infra import env_init
        from lib.infra.data_root_layout import DataRootLayout

        monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
        env_file = tmp_path / ".env"
        env_file.write_text("ARCREEL_TEST_EDITED=value-from-file\n", encoding="utf-8")
        monkeypatch.setenv("ARCREEL_TEST_EDITED", "value-from-container")
        monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
        env_init.load_env_file(env_file)
        _stub_unit_lifespan(monkeypatch)

        app = app_module.app
        monkeypatch.setattr(app, "state", SimpleNamespace())

        with caplog.at_level("WARNING", logger=env_init.__name__):
            async with app_module.lifespan(app):
                secret_path = DataRootLayout.current().auth_token_secret_path
                assert secret_path.read_text(encoding="utf-8").strip() == auth_module.get_token_secret()

        divergence = [r.getMessage() for r in caplog.records if r.name == env_init.__name__]
        assert len(divergence) == 1
        assert "ARCREEL_TEST_EDITED" in divergence[0]
        assert "value-from" not in divergence[0]


@pytest.mark.usefixtures("app_lifespan_stubs")
async def test_desktop_starts_before_first_media_probe(monkeypatch, tmp_path):
    import subprocess

    from lib.infra.ffmpeg import FfmpegRuntime, bind_ffmpeg_runtime, ffmpeg_executable

    _stub_unit_lifespan(monkeypatch)
    stages = []
    monkeypatch.setattr(app_module.app, "state", SimpleNamespace(desktop_boot_reporter=stages.append))
    binary = tmp_path / "ffmpeg-test"
    binary.touch()
    probes = []

    def version(path):
        probes.append(path)
        return subprocess.CompletedProcess([], 0, b"ffmpeg version test\n")

    with bind_ffmpeg_runtime(FfmpegRuntime(binaries_dir=tmp_path, run_version=version)):
        async with app_module.lifespan(app_module.app):
            assert "starting_workers" in stages
            assert probes == []
            assert await asyncio.to_thread(ffmpeg_executable) == str(binary)
            assert probes == [binary]


@pytest.mark.asyncio
async def test_run_cancellable_thread_propagates_contextvars_and_bound_project_manager(tmp_path):
    """Regression test: _run_cancellable_thread preserves caller ContextVars (e.g. bind_project_manager)."""
    import contextvars
    import threading

    from lib.project.project_manager import ProjectManager, bind_project_manager, get_project_manager

    var: contextvars.ContextVar[str] = contextvars.ContextVar("test_ctx", default="unset")
    scoped_pm = ProjectManager(tmp_path / "scoped-data")
    stop_event = threading.Event()

    def _read_in_worker(*, stop_event: threading.Event) -> tuple[str, ProjectManager]:
        assert not stop_event.is_set()
        return var.get(), get_project_manager()

    token = var.set("caller-scope")
    try:
        with bind_project_manager(scoped_pm):
            observed_var, observed_pm = await app_module._run_cancellable_thread(
                _read_in_worker,
                stop_event=stop_event,
            )
    finally:
        var.reset(token)

    assert observed_var == "caller-scope"
    assert observed_pm is scoped_pm
