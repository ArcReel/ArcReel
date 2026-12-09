"""app 级异常处理器测试：状态码映射、Accept-Language 翻译、脱敏。"""

import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from lib.catalog.errors import ModelNotInCatalogError
from lib.generation.generation_queue import ActiveTaskRequestConflict
from lib.generation.generation_queue_client import TaskSpecValidationError
from lib.i18n import _
from lib.infra.api_errors import ApiError, BadRequestError, NotFoundError, UnprocessableError
from lib.script.script_editor import ScriptEditError
from server.http.error_handlers import register_error_handlers

pytestmark = pytest.mark.usefixtures("bound_db_factory")

_SERVER_PATH = str(Path(tempfile.gettempdir()) / "projects" / "demo" / "episode_1.json")


def _make_client() -> TestClient:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/api-error-404")
    async def _api_error_404():
        raise NotFoundError("segment_not_found", id="E1S01")

    @app.get("/api-error-400")
    async def _api_error_400():
        raise BadRequestError("audio_provider_not_configured")

    @app.get("/api-error-422-with-diagnostic")
    async def _api_error_422_with_diagnostic():
        raise UnprocessableError("script_validation_failed").with_diagnostic("scenes[0].shots must be a list")

    @app.get("/api-error-custom-status")
    async def _api_error_custom():
        raise ApiError("internal_server_error", status_code=503)

    @app.get("/task-spec-error")
    async def _task_spec_error():
        raise TaskSpecValidationError("prompt_text_empty")

    @app.get("/active-video-request-conflict")
    async def _active_video_request_conflict():
        raise ActiveTaskRequestConflict(resource_id="E1S01", existing_task_id="task-existing")

    @app.get("/model-not-in-catalog")
    async def _model_not_in_catalog():
        raise ModelNotInCatalogError(provider_id="ark", model_id="doubao-seed-1-8-251228", media_type="text")

    @app.get("/provider-without-catalog-model")
    async def _provider_without_catalog_model():
        raise ModelNotInCatalogError(provider_id="openai", model_id="", media_type="video")

    @app.get("/script-edit-error")
    async def _script_edit_error():
        raise ScriptEditError("segments 必须是列表，当前为 NoneType")

    @app.get("/script-edit-error-keyed")
    async def _script_edit_error_keyed():
        raise ScriptEditError(
            "segments 必须是列表，当前为 NoneType",
            key="script_edit_items_not_list",
            kind="segments",
            type_name="NoneType",
        )

    @app.get("/file-not-found")
    async def _file_not_found():
        raise FileNotFoundError(f"剧本文件不存在: {_SERVER_PATH}")

    @app.get("/unexpected")
    async def _unexpected():
        raise RuntimeError(f"boom at {_SERVER_PATH}")

    @app.get("/unexpected-with-secrets")
    async def _unexpected_with_secrets():
        raise RuntimeError(
            "upstream failed with Bearer sk-live-secret-99999 at /Users/admin/private/key.json "
            "and C:\\Users\\admin\\secrets\\token.txt?api_key=supersecret123"
        )

    return TestClient(app, raise_server_exceptions=False)


class TestApiErrorHandler:
    @pytest.mark.parametrize(
        ("path", "status", "key"),
        [
            ("/api-error-422-with-diagnostic", 422, "script_validation_failed"),
            ("/task-spec-error", 400, "prompt_text_empty"),
        ],
    )
    async def test_catalog_database_unavailable_preserves_original_error(
        self, tmp_path, set_error_handler_sessions, path, status, key
    ):
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/missing/db.sqlite")
        set_error_handler_sessions(async_sessionmaker(engine))
        try:
            response = _make_client().get(path)
            assert response.status_code == status
            assert response.json()["detail"] == _(key)
            if status == 422:
                assert response.json()["diagnostic"] == "scenes[0].shots must be a list"
        finally:
            await engine.dispose()

    def test_not_found_translated_zh_default(self):
        client = _make_client()
        resp = client.get("/api-error-404")
        assert resp.status_code == 404
        assert resp.json()["detail"] == "分镜 'E1S01' 不存在"

    def test_bad_request_400(self):
        client = _make_client()
        resp = client.get("/api-error-400")
        assert resp.status_code == 400
        assert "音频" in resp.json()["detail"]

    def test_accept_language_en(self):
        client = _make_client()
        resp = client.get("/api-error-404", headers={"Accept-Language": "en-US,en;q=0.9"})
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Segment 'E1S01' does not exist"

    def test_accept_language_vi(self):
        client = _make_client()
        resp = client.get("/api-error-404", headers={"Accept-Language": "vi"})
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Đoạn 'E1S01' không tồn tại"

    def test_diagnostic_absent_when_not_supplied(self):
        """未带诊断信息时响应体只有摘要，既有消费方读到的形状不变。"""
        client = _make_client()
        resp = client.get("/api-error-404")
        assert "diagnostic" not in resp.json()

    def test_diagnostic_carries_technical_detail_beside_summary(self):
        """字段名 / schema 这类技术信息只进 diagnostic，detail 保持产品语言摘要。"""
        client = _make_client()
        resp = client.get("/api-error-422-with-diagnostic")
        assert resp.status_code == 422
        body = resp.json()
        assert body["detail"] == "脚本结构校验失败，请检查后重试"
        assert body["diagnostic"] == "scenes[0].shots must be a list"

    def test_custom_status_code(self):
        client = _make_client()
        resp = client.get("/api-error-custom-status")
        assert resp.status_code == 503


class TestLibExceptionHandlers:
    def test_active_video_request_conflict_409(self):
        client = _make_client()
        resp = client.get("/active-video-request-conflict", headers={"Accept-Language": "en"})
        assert resp.status_code == 409
        assert resp.json()["detail"] == (
            "Unit 'E1S01' already has a video task with a different confirmed request duration; "
            "wait for it to finish before retrying (a task that is still queued can be cancelled first)."
        )

    def test_task_spec_validation_error_400(self):
        client = _make_client()
        resp = client.get("/task-spec-error")
        assert resp.status_code == 400
        assert resp.json()["detail"] != "prompt_text_empty"

    def test_model_not_in_catalog_400_asks_to_reselect(self):
        client = _make_client()
        resp = client.get("/model-not-in-catalog", headers={"Accept-Language": "en"})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert "doubao-seed-1-8-251228" in detail
        assert "re-select a model" in detail

    def test_provider_without_catalog_model_names_the_media_type(self):
        client = _make_client()
        resp = client.get("/provider-without-catalog-model", headers={"Accept-Language": "en"})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert "does not support video generation" in detail
        assert "/:" not in detail

    def test_script_edit_error_400(self):
        client = _make_client()
        resp = client.get("/script-edit-error")
        assert resp.status_code == 400
        assert "损坏" in resp.json()["detail"]

    def test_script_edit_error_keyed_reason_translated_en(self):
        """带 key/params 的 ScriptEditError（如 resolve_items 抛出的那种）en 请求下，
        reason 须按英文翻译，不得混入中文原文。"""
        client = _make_client()
        resp = client.get("/script-edit-error-keyed", headers={"Accept-Language": "en"})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail == "Script data is corrupted: segments must be a list, but got NoneType"
        assert not any("一" <= ch <= "鿿" for ch in detail)

    def test_script_edit_error_keyed_reason_translated_vi(self):
        client = _make_client()
        resp = client.get("/script-edit-error-keyed", headers={"Accept-Language": "vi"})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail == "Dữ liệu kịch bản bị hỏng: segments phải là một danh sách, nhưng nhận được NoneType"
        assert not any("一" <= ch <= "鿿" for ch in detail)

    def test_file_not_found_404_hides_server_path(self):
        client = _make_client()
        resp = client.get("/file-not-found")
        assert resp.status_code == 404
        assert resp.json()["detail"] == "请求的资源不存在"
        assert _SERVER_PATH not in resp.text

    def test_unexpected_exception_500_hides_details(self):
        client = _make_client()
        resp = client.get("/unexpected")
        assert resp.status_code == 500
        assert resp.json()["detail"] == "服务器内部错误，请稍后重试"
        assert "boom" not in resp.text
        assert _SERVER_PATH not in resp.text

    @pytest.mark.parametrize(
        ("accept_language", "expected_detail"),
        [
            ("zh", "服务器内部错误，请稍后重试"),
            ("en", "Internal server error, please try again later"),
        ],
    )
    def test_unexpected_exception_500_sanitizes_secrets_and_host_paths_across_locales(
        self, accept_language: str, expected_detail: str
    ):
        client = _make_client()
        resp = client.get("/unexpected-with-secrets", headers={"Accept-Language": accept_language})
        assert resp.status_code == 500
        assert resp.json() == {"detail": expected_detail}
        for forbidden in ("sk-live-secret-99999", "supersecret123", "/Users/admin", "C:\\Users\\admin", "Bearer"):
            assert forbidden not in resp.text


class TestRealAppRegistration:
    def test_server_app_registers_all_handlers(self):
        from server.app import app as real_app

        for exc_type in (
            ApiError,
            TaskSpecValidationError,
            ModelNotInCatalogError,
            ScriptEditError,
            FileNotFoundError,
            Exception,
        ):
            assert exc_type in real_app.exception_handlers, f"{exc_type} 未注册 app 级 handler"


def _make_cors_client(allow_origins, allow_credentials) -> TestClient:
    app = FastAPI()
    register_error_handlers(app, cors_allow_origins=allow_origins, cors_allow_credentials=allow_credentials)

    @app.get("/unexpected")
    async def _unexpected():
        raise RuntimeError("boom")

    return TestClient(app, raise_server_exceptions=False)


class TestUnexpectedErrorCorsHeaders:
    """ServerErrorMiddleware 兜底发 500 时绕过 CORSMiddleware（走最外层原始 send），
    handler 需手工补齐 CORS 头，否则跨域前端把 500 当成 network error。"""

    def test_wildcard_origin_gets_wildcard_header(self):
        client = _make_cors_client(["*"], False)
        resp = client.get("/unexpected", headers={"Origin": "https://example.com"})
        assert resp.status_code == 500
        assert resp.headers.get("access-control-allow-origin") == "*"
        assert "access-control-allow-credentials" not in resp.headers

    def test_allowlisted_origin_with_credentials_gets_explicit_origin(self):
        client = _make_cors_client(["https://example.com"], True)
        resp = client.get("/unexpected", headers={"Origin": "https://example.com"})
        assert resp.status_code == 500
        assert resp.headers.get("access-control-allow-origin") == "https://example.com"
        assert resp.headers.get("access-control-allow-credentials") == "true"
        assert resp.headers.get("vary") == "Origin"

    def test_disallowed_origin_gets_no_allow_origin_header(self):
        client = _make_cors_client(["https://allowed.example.com"], True)
        resp = client.get("/unexpected", headers={"Origin": "https://evil.example.com"})
        assert resp.status_code == 500
        assert "access-control-allow-origin" not in resp.headers

    def test_no_origin_header_means_no_cors_headers(self):
        client = _make_cors_client(["*"], False)
        resp = client.get("/unexpected")
        assert resp.status_code == 500
        assert "access-control-allow-origin" not in resp.headers

    def test_default_kwargs_fall_back_to_wildcard(self):
        app = FastAPI()
        register_error_handlers(app)

        @app.get("/unexpected")
        async def _unexpected():
            raise RuntimeError("boom")

        client = TestClient(app, raise_server_exceptions=False)
        resp = client.get("/unexpected", headers={"Origin": "https://example.com"})
        assert resp.status_code == 500
        assert resp.headers.get("access-control-allow-origin") == "*"
