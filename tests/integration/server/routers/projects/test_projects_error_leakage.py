"""projects 路由的领域错误映射与非 500 响应脱敏契约。"""

import pytest

from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.i18n.zh import errors as zh_errors
from server.routers.projects import projects
from tests.integration.server.routers.projects_router_support import (
    _FakePM,
    build_projects_client,
    override,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _raising_service(sentinel):
    class _Raising:
        def __getattr__(self, _name):
            def _call(*_a, **_k):
                raise RuntimeError(sentinel)

            return _call

    return _Raising()


class TestProjectDomainErrorMapping:
    """保留路由特有领域错误映射（200 局部错误脱敏 / 400 / 422 / 导入 500 自定义载体 / JSONDecodeError 区分）。"""

    def _body(self, resp):
        return resp.text

    def test_set_project_source_overview_error_does_not_leak_path(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            resp = client.post(
                "/api/v1/projects/leaky/source",
                data={"content": "正文", "generate_overview": "true"},
            )
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["success"] is True
            assert payload["overview"] is None
            assert "/Users" not in resp.text
            assert "/var" not in resp.text
            assert "/secret/" not in resp.text
            assert payload["overview_error"] == zh_errors.MESSAGES["overview_generation_failed"]

    def test_set_project_source_overview_model_not_in_catalog_guides_reselect(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            resp = client.post(
                "/api/v1/projects/retired-upload/source",
                data={"content": "正文", "generate_overview": "true"},
            )
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["overview"] is None
            assert "重新选择模型" in payload["overview_error"]

    def test_generate_overview_corrupted_project_maps_to_500_not_provider_error(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            resp = client.post("/api/v1/projects/corrupted/generate-overview")
            assert resp.status_code == 500
            assert "配置文本供应商" not in self._body(resp)

    def test_generate_overview_model_not_in_catalog_asks_to_reselect(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            resp = client.post("/api/v1/projects/retired-model/generate-overview", headers={"Accept-Language": "en"})
            assert resp.status_code == 400
            detail = resp.json()["detail"]
            assert "doubao-seed-1-8-251228" in detail
            assert "re-select a model" in detail

    def test_unsupported_reasoning_guidance_on_overview_and_source_upload(self, tmp_path, monkeypatch):
        pm = _FakePM(tmp_path)

        async def reject_model(name):
            raise UnsupportedReasoningEffortError(effort="high", endpoint="openai-chat", supported=("low", "medium"))

        monkeypatch.setattr(pm, "generate_overview", reject_model)
        with build_projects_client(monkeypatch, pm) as client:
            response = client.post("/api/v1/projects/ready/generate-overview", headers={"Accept-Language": "en"})
            uploaded = client.post(
                "/api/v1/projects/ready/source",
                data={"content": "正文", "generate_overview": "true"},
                headers={"Accept-Language": "en"},
            )
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert "Choose an available level: low, medium" in detail
        assert uploaded.status_code == 200
        assert uploaded.json()["overview"] is None
        assert uploaded.json()["overview_error"] == detail

    def test_generate_overview_schema_failure_maps_to_ai_response_invalid(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            resp = client.post("/api/v1/projects/bad-schema/generate-overview")
            assert resp.status_code == 400
            assert resp.json()["detail"] == zh_errors.MESSAGES["overview_ai_response_invalid"]

    async def test_generate_overview_truncated_maps_to_truncation_problem(
        self, tmp_path, monkeypatch, db_factory, set_error_handler_sessions
    ):
        async with db_factory() as session:
            for provider_id, name in ((3, "My Text Model"), (4, "Other Text Model")):
                session.add(
                    CustomProvider(
                        id=provider_id,
                        display_name=f"Provider {provider_id}",
                        discovery_format="openai",
                        base_url="https://example.test",
                        api_key="test",
                    )
                )
                await session.flush()
                session.add(
                    CustomProviderModel(
                        provider_id=provider_id, model_id="my-llm", display_name=name, endpoint="openai-chat"
                    )
                )
            await session.commit()
        set_error_handler_sessions(db_factory)
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            resp = client.post("/api/v1/projects/truncated/generate-overview")
            assert resp.status_code == 422
            body = resp.json()
            assert body["detail"] == zh_errors.MESSAGES["text_output_truncated"].format(model="My Text Model")
            assert body["diagnostic"]["code"] == "text_output_truncated"
            assert body["diagnostic"]["params"] == {"provider_id": "custom-3", "model": "my-llm", "custom_model": True}

    def test_generate_overview_invalid_project_name_maps_to_400_not_provider_error(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            resp = client.post("/api/v1/projects/illegal-name/generate-overview")
            assert resp.status_code == 400
            assert "配置文本供应商" not in self._body(resp)
            assert "illegal-name" in self._body(resp)

    def test_import_project_archive_unexpected_error_maps_to_500(self, tmp_path, monkeypatch):
        sentinel = "LEAKED_SECRET_import_archive"
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        override(client, projects.get_archive_service, lambda: _raising_service(sentinel))
        with client:
            resp = client.post(
                "/api/v1/projects/import",
                files={"file": ("demo.zip", b"PK\x03\x04not-a-real-zip", "application/zip")},
            )
            assert resp.status_code == 500
            assert sentinel not in self._body(resp)
