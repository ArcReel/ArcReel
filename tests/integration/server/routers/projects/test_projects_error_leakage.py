"""projects 路由的领域错误映射与非 500 响应脱敏契约。"""

from types import SimpleNamespace

import pytest

from lib.backends.text_backends.base import TextOutputTruncatedError
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.backends.text_generator import TextGenerator
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import NoAvailableProviderError
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.i18n import MESSAGES, SUPPORTED_LOCALES
from lib.i18n.zh import errors as zh_errors
from lib.project.project_manager import ProjectManager
from server.routers.projects import projects
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
    override,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _raising_service(sentinel: str):
    class _Raising:
        def __getattr__(self, _name):
            def _call(*_a, **_k):
                raise RuntimeError(sentinel)

            return _call

    return _Raising()


def _patch_text_generator(monkeypatch, *, create_error: Exception | None = None, generate_result=None, gen_error=None):
    class _StubGenerator:
        async def generate(self, _req, **_kw):
            if gen_error is not None:
                raise gen_error
            return generate_result

    async def _create(*_a, **_kw):
        if create_error is not None:
            raise create_error
        return _StubGenerator()

    monkeypatch.setattr(TextGenerator, "create", staticmethod(_create))


def _seed_project_with_source(pm: ProjectManager, name: str = "ready") -> None:
    project_dir = create_real_project(
        pm, name, episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "title": "1"}]
    )
    pm.update_project(name, lambda p: p.update(whole_source_files=[{"source_file": "source/novel.txt"}]))
    (project_dir / "source" / "novel.txt").write_text("一段小说正文。", encoding="utf-8")


class TestProjectDomainErrorMapping:
    """保留路由特有领域错误映射（200 局部错误脱敏 / 400 / 422 / 导入 500 自定义载体 / JSONDecodeError 区分）。"""

    def test_set_project_source_overview_error_does_not_leak_path(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm, "leaky", episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "title": "1"}]
        )
        _patch_text_generator(
            monkeypatch,
            gen_error=RuntimeError("open failed: /Users/secret/projects/leaky/source/novel.txt"),
        )
        with build_projects_client(monkeypatch, pm) as client:
            resp = client.put(
                "/api/v1/projects/leaky/episodes/1/source",
                json={
                    "text": "正文",
                    "revision": client.get("/api/v1/projects/leaky/episodes/1/source").json()["revision"],
                },
            )
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["text"] == "正文"
            assert payload["overview"] is None
            assert "/Users" not in resp.text
            assert "/var" not in resp.text
            assert "/secret/" not in resp.text
            assert payload["overview_error"] == zh_errors.MESSAGES["overview_generation_failed"]

    def test_set_project_source_overview_model_not_in_catalog_guides_reselect(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm, "retired-upload", episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "title": "1"}]
        )
        _patch_text_generator(
            monkeypatch,
            create_error=ModelNotInCatalogError(provider_id="ark", model_id="old-text", media_type="text"),
        )
        with build_projects_client(monkeypatch, pm) as client:
            resp = client.put(
                "/api/v1/projects/retired-upload/episodes/1/source",
                json={
                    "text": "正文",
                    "revision": client.get("/api/v1/projects/retired-upload/episodes/1/source").json()["revision"],
                },
            )
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["overview"] is None
            assert "重新选择模型" in payload["overview_error"]

    def test_generate_overview_corrupted_project_maps_to_500_not_provider_error(self, tmp_path, monkeypatch):
        import json

        pm = ProjectManager(tmp_path)
        _seed_project_with_source(pm, "corrupted")
        _patch_text_generator(
            monkeypatch,
            gen_error=json.JSONDecodeError("Expecting value", "{not valid json", 1),
        )
        with build_projects_client(monkeypatch, pm) as client:
            resp = client.post("/api/v1/projects/corrupted/generate-overview")
            assert resp.status_code == 500
            assert "配置文本供应商" not in resp.text

    def test_generate_overview_model_not_in_catalog_asks_to_reselect(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        _seed_project_with_source(pm, "retired-model")
        _patch_text_generator(
            monkeypatch,
            create_error=ModelNotInCatalogError(
                provider_id="ark", model_id="doubao-seed-1-8-251228", media_type="text"
            ),
        )
        with build_projects_client(monkeypatch, pm) as client:
            resp = client.post("/api/v1/projects/retired-model/generate-overview", headers={"Accept-Language": "en"})
            assert resp.status_code == 400
            detail = resp.json()["detail"]
            assert "doubao-seed-1-8-251228" in detail
            assert "re-select a model" in detail

    @pytest.mark.parametrize(
        ("error", "status", "guidance"),
        [
            (
                UnsupportedReasoningEffortError(effort="high", endpoint="openai-chat", supported=("low", "medium")),
                422,
                "Choose an available level: low, medium",
            ),
            (NoAvailableProviderError("/secret/config", media_type="text"), 400, "Settings → Default models"),
        ],
    )
    def test_model_guidance_on_overview_and_source_upload(self, tmp_path, monkeypatch, error, status, guidance):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "first", episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}])
        _patch_text_generator(monkeypatch, gen_error=error)
        with build_projects_client(monkeypatch, pm) as client:
            url = "/api/v1/projects/first/episodes/1/source"
            headers = {"Accept-Language": "en"}
            uploaded = client.put(
                url, json={"text": "正文", "revision": client.get(url).json()["revision"]}, headers=headers
            )
            assert client.get(url).json()["text"] == "正文"
            response = client.post("/api/v1/projects/first/generate-overview", headers=headers)
        assert response.status_code == status
        detail = response.json()["detail"]
        assert guidance in detail
        assert "/secret/" not in uploaded.text
        assert uploaded.status_code == 200
        assert uploaded.json()["overview"] is None
        assert uploaded.json()["overview_error"] == detail

    def test_generate_overview_schema_failure_maps_to_ai_response_invalid(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        _seed_project_with_source(pm, "bad-schema")
        _patch_text_generator(monkeypatch, generate_result=SimpleNamespace(text="{}"))
        with build_projects_client(monkeypatch, pm) as client:
            resp = client.post("/api/v1/projects/bad-schema/generate-overview")
            assert resp.status_code == 400
            assert resp.json()["detail"] == zh_errors.MESSAGES["overview_ai_response_invalid"]

    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    async def test_generate_overview_truncated_maps_to_truncation_problem(
        self, tmp_path, monkeypatch, db_factory, set_error_handler_sessions, locale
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
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "truncated", episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}])
        _patch_text_generator(
            monkeypatch,
            gen_error=TextOutputTruncatedError(
                provider="openai", model="my-llm", output_tokens=64, provider_id="custom-3", custom_model=True
            ),
        )
        with build_projects_client(monkeypatch, pm) as client:
            url = "/api/v1/projects/truncated/episodes/1/source"
            headers = {"Accept-Language": locale}
            uploaded = client.put(
                url, json={"text": "正文", "revision": client.get(url).json()["revision"]}, headers=headers
            )
            resp = client.post("/api/v1/projects/truncated/generate-overview", headers=headers)
            assert uploaded.status_code == 200
            assert client.get(url).json()["text"] == "正文"
            assert resp.status_code == 422
            body = resp.json()
            assert body["detail"] == MESSAGES[locale]["text_output_truncated"].format(model="My Text Model")
            assert uploaded.json()["overview_error"] == body["detail"]
            assert body["diagnostic"]["code"] == "text_output_truncated"
            assert body["diagnostic"]["params"] == {"provider_id": "custom-3", "model": "my-llm", "custom_model": True}

    def test_generate_overview_invalid_project_name_maps_to_400_not_provider_error(self, tmp_path, monkeypatch):
        with build_projects_client(monkeypatch, ProjectManager(tmp_path)) as client:
            resp = client.post("/api/v1/projects/bad_name/generate-overview")
            assert resp.status_code == 400
            assert "配置文本供应商" not in resp.text
            assert "bad_name" in resp.text

    def test_import_project_archive_unexpected_error_maps_to_500(self, tmp_path, monkeypatch):
        sentinel = "LEAKED_SECRET_import_archive"
        client = build_projects_client(monkeypatch, ProjectManager(tmp_path))
        override(client, projects.get_archive_service, lambda: _raising_service(sentinel))
        with client:
            resp = client.post(
                "/api/v1/projects/import",
                files={"file": ("demo.zip", b"PK\x03\x04not-a-real-zip", "application/zip")},
            )
            assert resp.status_code == 500
            assert sentinel not in resp.text
