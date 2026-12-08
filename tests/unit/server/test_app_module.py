import asyncio
from types import SimpleNamespace

import httpx2
import pytest
import uvicorn

import server.app as app_module
from server.services.tasks.generation_tasks import execute_generation_task
from server.services.tasks.resume_executor import execute_resume_video_task
from tests.fakes import bind_session_factory
from tests.unit.server.app_lifespan_support import stub_lifespan_dependencies


class _FakeWorker:
    def __init__(self):
        self.started = False
        self.stopped = False

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True


class TestAppModule:
    def test_create_generation_worker_injects_server_executors(self, monkeypatch):
        worker = _FakeWorker()
        received: dict[str, object] = {}

        def _build(**kwargs):
            received.update(kwargs)
            return worker

        monkeypatch.setattr(app_module, "GenerationWorker", _build)
        created = app_module.create_generation_worker()
        assert created is worker
        assert received == {"executor": execute_generation_task, "resume_executor": execute_resume_video_task}

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("app_lifespan_stubs", "bound_db_factory")
    async def test_lifespan_starts_and_stops_worker(self, monkeypatch):
        worker = stub_lifespan_dependencies(monkeypatch)

        app = app_module.app
        app.state = SimpleNamespace()

        async with app_module.lifespan(app):
            assert worker.started
            assert hasattr(app.state, "generation_worker")

        assert worker.stopped

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing_service", ["assistant", "worker"])
    @pytest.mark.usefixtures("app_lifespan_stubs", "bound_db_factory")
    async def test_lifespan_drains_both_services_before_closing_shared_resources(self, monkeypatch, failing_service):
        worker = stub_lifespan_dependencies(monkeypatch)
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

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("auth_enabled", "expect_warning"), [("false", True), ("true", False)])
    @pytest.mark.usefixtures("app_lifespan_stubs", "bound_db_factory")
    async def test_lifespan_warns_when_auth_disabled(self, monkeypatch, caplog, auth_enabled, expect_warning):
        monkeypatch.setenv("AUTH_ENABLED", auth_enabled)
        stub_lifespan_dependencies(monkeypatch)

        app = app_module.app
        app.state = SimpleNamespace()

        with caplog.at_level("WARNING", logger="server.http.auth"):
            async with app_module.lifespan(app):
                pass

        warnings = [
            r
            for r in caplog.records
            if r.name == "server.http.auth" and r.levelname == "WARNING" and "AUTH_ENABLED" in r.getMessage()
        ]
        assert bool(warnings) is expect_warning

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("app_lifespan_stubs")
    async def test_lifespan_keeps_model_references_to_retired_models(self, monkeypatch, file_db_factory):
        """设置里引用的旧型号启动后原样保留：下线只经目录条目的生命周期提示，启动时不按写死的映射改写。"""
        from lib.config.repository import SystemSettingRepository

        references = {
            "text_backend_simple": "grok/grok-4-1-fast-reasoning",
            "default_text_backend": "ark/doubao-seed-2-0-lite-260215",
            "default_image_backend": "gemini-aistudio/gemini-3-pro-image-preview",
        }
        async with file_db_factory() as session:
            repo = SystemSettingRepository(session)
            for key, value in references.items():
                await repo.set(key, value)
            await session.commit()
        stub_lifespan_dependencies(monkeypatch)
        bind_session_factory(monkeypatch, file_db_factory)

        app = app_module.app
        app.state = SimpleNamespace()
        async with app_module.lifespan(app):
            pass

        async with file_db_factory() as session:
            repo = SystemSettingRepository(session)
            assert {key: await repo.get(key) for key in references} == references

    @pytest.fixture
    def startup_state_reset(self):
        """用例改动的进程级启动状态（.env 读取记录、签名密钥缓存）在结束后清掉。"""
        import server.http.auth as auth_module
        from lib.infra import env_init

        auth_module.reset_token_secret_for_tests()
        yield
        env_init.reset_env_file_load_for_tests()
        auth_module.reset_token_secret_for_tests()

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("startup_state_reset", "app_lifespan_stubs", "bound_db_factory")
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
        stub_lifespan_dependencies(monkeypatch)

        app = app_module.app
        app.state = SimpleNamespace()

        with caplog.at_level("WARNING", logger=env_init.__name__):
            async with app_module.lifespan(app):
                secret_path = DataRootLayout.current().auth_token_secret_path
                assert secret_path.read_text(encoding="utf-8").strip() == auth_module.get_token_secret()

        divergence = [r.getMessage() for r in caplog.records if r.name == env_init.__name__]
        assert len(divergence) == 1
        assert "ARCREEL_TEST_EDITED" in divergence[0]
        assert "value-from" not in divergence[0]


class TestListenEnvVars:
    """``LISTEN_HOST`` / ``LISTEN_PORT`` 的解析仅在 ``__main__`` 块被 uvicorn 消费，
    导入 ``server.app`` 不会触发；通过共用的模块级 ``_resolve_listen_addr()`` 函数
    测试同一份生产解析逻辑，避免测试 / 生产代码漂移。"""

    def test_defaults_match_existing_behavior(self, monkeypatch):
        monkeypatch.delenv("LISTEN_HOST", raising=False)
        monkeypatch.delenv("LISTEN_PORT", raising=False)
        assert app_module._resolve_listen_addr() == ("0.0.0.0", 1241)

    def test_env_overrides_take_effect(self, monkeypatch):
        monkeypatch.setenv("LISTEN_HOST", "127.0.0.1")
        monkeypatch.setenv("LISTEN_PORT", "18080")
        assert app_module._resolve_listen_addr() == ("127.0.0.1", 18080)

    def test_empty_listen_port_falls_back_to_default(self, monkeypatch):
        """`.env` 误写 `LISTEN_PORT=`（空值）不应让 `int("")` 抛 ValueError。"""
        monkeypatch.setenv("LISTEN_HOST", "")
        monkeypatch.setenv("LISTEN_PORT", "")
        assert app_module._resolve_listen_addr() == ("0.0.0.0", 1241)


class TestMainEntry:
    """``python -m server.app`` 的 uvicorn 参数：reload 要求导入字符串，Windows 上不开 reload。"""

    def test_reload_uses_import_string_and_limits_watched_dirs(self, monkeypatch):
        monkeypatch.setenv("LISTEN_HOST", "127.0.0.1")
        monkeypatch.setenv("LISTEN_PORT", "18080")

        target, options = app_module._main_uvicorn_args("darwin")

        assert target == "server.app:app"
        assert options == {
            "host": "127.0.0.1",
            "port": 18080,
            "timeout_graceful_shutdown": 10,
            "reload": True,
            "reload_dirs": ["server", "lib"],
        }
        config = uvicorn.Config(target, **options)
        assert config.should_reload

    def test_windows_runs_without_reload_so_agent_can_spawn_cli(self):
        target, options = app_module._main_uvicorn_args("win32")

        assert target is app_module.app
        assert options["reload"] is False
        assert "reload_dirs" not in options
        assert not uvicorn.Config(target, **options).use_subprocess


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
async def test_remote_mcp_paths_reach_host_without_redirect(path: str) -> None:
    """规范端点与兼容入口都直接落到远程 MCP 宿主；未进入 lifespan 时宿主固定回 503。"""
    transport = httpx2.ASGITransport(app=app_module.app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://internal") as client:
        response = await client.post(path, follow_redirects=False)

    assert response.status_code == 503
    assert response.text == "MCP server is not running"


def _recording_app(content_type: str, body: bytes, events: list[str]):
    """先发响应头再发 body 的最小 ASGI 应用；发 body 前记录响应头是否已到达客户端。"""

    async def app(scope, receive, send):
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", content_type.encode())]}
        )
        events.append("start-delivered" if "client-got-start" in events else "start-held")
        await send({"type": "http.response.body", "body": body, "more_body": False})

    return app


def _recording_send(events: list[str], messages: list[dict]):
    async def send(message):
        if message["type"] == "http.response.start":
            events.append("client-got-start")
        messages.append(message)

    return send


async def _call(app, accept: str, events: list[str], *, accept_encoding: str = "gzip") -> list[dict]:
    messages: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"accept", accept.encode()), (b"accept-encoding", accept_encoding.encode())],
    }
    await app_module.ResponseCompressionMiddleware(app)(scope, receive, _recording_send(events, messages))
    return messages


async def test_compression_gzips_large_json():
    events: list[str] = []
    messages = await _call(_recording_app("application/json", b'{"k": "v"}' * 200, events), "*/*", events)

    headers = dict(messages[0]["headers"])
    assert headers[b"content-encoding"] == b"gzip"


async def test_compression_skips_media():
    events: list[str] = []
    messages = await _call(_recording_app("image/png", b"\x89PNG" * 500, events), "*/*", events)

    assert b"content-encoding" not in dict(messages[0]["headers"])


@pytest.mark.parametrize("accept", ["text/event-stream", "*/*"])
@pytest.mark.parametrize("accept_encoding", ["gzip", ""])
async def test_event_stream_headers_reach_the_client_before_the_first_event(accept: str, accept_encoding: str):
    """事件流按响应类型识别，与请求是否声明 Accept 无关：响应头在首个事件前送达，body 原样透传。"""
    events: list[str] = []
    body = b"data: hello\n\n" * 100
    messages = await _call(
        _recording_app("text/event-stream", body, events), accept, events, accept_encoding=accept_encoding
    )

    assert events[:2] == ["client-got-start", "start-delivered"]
    assert b"content-encoding" not in dict(messages[0]["headers"])
    assert messages[1]["body"] == body


async def test_excluded_media_sent_by_pathsend_gets_a_single_response_start():
    """媒体响应头已即时放行时，pathsend 不再重复发送响应头。"""
    events: list[str] = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"video/mp4")]})
        await send({"type": "http.response.pathsend", "path": "/tmp/clip.mp4"})

    messages = await _call(app, "*/*", events)

    assert [message["type"] for message in messages] == ["http.response.start", "http.response.pathsend"]
