"""projects 路由的领域错误映射与非 500 响应脱敏契约。"""

import json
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


class TestProjectDomainErrorMapping:
    """保留路由特有领域错误映射（200 局部错误脱敏 / 400 / 422 / 导入 500 自定义载体 / JSONDecodeError 区分）。"""

    def test_generate_empty_overview_on_demand(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "demo", overview={"synopsis": "", "genre": ""})
        pm.update_project(
            "demo", lambda p: p.update(story_initialized=True, whole_source_files=[{"source_file": "source/book.txt"}])
        )
        path = pm.get_project_path("demo") / "source/book.txt"
        url = "/api/v1/projects/demo/overview/generate"
        with build_projects_client(monkeypatch, pm) as client:
            before = pm.load_project("demo")
            assert client.post(url).json() == {
                "overview": None,
                "overview_error": zh_errors.MESSAGES["overview_source_required"],
            }
            path.write_text("正文", encoding="utf-8")
            _patch_text_generator(monkeypatch, create_error=NoAvailableProviderError("/secret", media_type="text"))
            failed = client.post(url, headers={"Accept-Language": "en"})
            assert "Settings → Default models" in failed.json()["overview_error"]
            assert "/secret" not in failed.text
            assert pm.load_project("demo") == before

            story = {"synopsis": "新故事", "genre": "奇幻", "theme": "", "world_setting": "", "language": "zh"}
            _patch_text_generator(monkeypatch, generate_result=SimpleNamespace(text=json.dumps(story)))
            generated = client.post(url)
            saved = pm.load_project("demo")
            assert generated.status_code == 200
            assert generated.json() == {"overview": saved["overview"], "updated_at": saved["metadata"]["updated_at"]}
            assert saved["overview"]["synopsis"] == story["synopsis"]
            _patch_text_generator(monkeypatch, create_error=RuntimeError("unexpected model call"))
            assert client.post(url).json() == generated.json()

    async def test_concurrent_overview_generation_calls_model_once(self, tmp_path, monkeypatch):
        import asyncio

        pm = ProjectManager(tmp_path)
        create_real_project(pm, "concurrent", overview={"synopsis": "", "genre": ""})
        pm.update_project(
            "concurrent",
            lambda p: p.update(story_initialized=True, whole_source_files=[{"source_file": "source/book.txt"}]),
        )
        (pm.get_project_path("concurrent") / "source/book.txt").write_text("雾港来信正文", encoding="utf-8")

        calls = 0
        story = {
            "synopsis": "灯塔守望者收到失踪十年的来信。",
            "genre": "悬疑",
            "theme": "重逢",
            "world_setting": "冷雾海港小镇",
            "language": "zh",
        }

        class _SlowGenerator:
            async def generate(self, request, project_name=None):
                nonlocal calls
                calls += 1
                await asyncio.sleep(0.05)
                return SimpleNamespace(text=json.dumps(story))

        async def _create(*args, **kwargs):
            return _SlowGenerator()

        monkeypatch.setattr(TextGenerator, "create", staticmethod(_create))
        first, second = await asyncio.gather(
            pm.generate_overview_receipt("concurrent"),
            pm.generate_overview_receipt("concurrent"),
        )
        assert calls == 1
        assert first == second
        assert first["overview"]["synopsis"] == story["synopsis"]

    def test_generate_overview_rejects_all_blank_story_fields(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "blank-story", overview={"synopsis": "", "genre": ""})
        pm.update_project(
            "blank-story",
            lambda p: p.update(story_initialized=True, whole_source_files=[{"source_file": "source/book.txt"}]),
        )
        (pm.get_project_path("blank-story") / "source/book.txt").write_text("雾港来信正文", encoding="utf-8")
        blank = {"synopsis": "  ", "genre": "", "theme": "", "world_setting": "", "language": "zh"}
        _patch_text_generator(monkeypatch, generate_result=SimpleNamespace(text=json.dumps(blank)))
        with build_projects_client(monkeypatch, pm) as client:
            resp = client.post("/api/v1/projects/blank-story/overview/generate")
            assert resp.status_code == 200
            assert resp.json()["overview"] is None
            assert resp.json()["overview_error"] == zh_errors.MESSAGES["overview_ai_response_invalid"]

    def test_generate_overview_error_does_not_leak_path(self, tmp_path, monkeypatch):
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
            assert "overview" not in payload
            resp = client.post("/api/v1/projects/leaky/overview/generate")
            payload = resp.json()
            assert payload["overview"] is None
            assert "/Users" not in resp.text
            assert "/var" not in resp.text
            assert "/secret/" not in resp.text
            assert payload["overview_error"] == zh_errors.MESSAGES["overview_generation_failed"]

    def test_generate_overview_model_not_in_catalog_guides_reselect(self, tmp_path, monkeypatch):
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
            payload = client.post("/api/v1/projects/retired-upload/overview/generate").json()
            assert payload["overview"] is None
            assert "重新选择模型" in payload["overview_error"]

    @pytest.mark.parametrize(
        ("error", "guidance"),
        [
            (
                UnsupportedReasoningEffortError(effort="high", endpoint="openai-chat", supported=("low", "medium")),
                "Choose an available level: low, medium",
            ),
            (NoAvailableProviderError("/secret/config", media_type="text"), "Settings → Default models"),
        ],
    )
    def test_model_guidance_on_overview_generation(self, tmp_path, monkeypatch, error, guidance):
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
            generated = client.post("/api/v1/projects/first/overview/generate", headers=headers)
        assert uploaded.is_success
        assert "/secret/" not in generated.text
        assert generated.status_code == 200
        assert generated.json()["overview"] is None
        assert guidance in generated.json()["overview_error"]

    def test_overview_generation_schema_failure_reports_ai_response_invalid(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "bad-schema", episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}])
        _patch_text_generator(monkeypatch, generate_result=SimpleNamespace(text="{}"))
        with build_projects_client(monkeypatch, pm) as client:
            url = "/api/v1/projects/bad-schema/episodes/1/source"
            uploaded = client.put(url, json={"text": "正文", "revision": client.get(url).json()["revision"]})
            assert uploaded.status_code == 200
            generated = client.post("/api/v1/projects/bad-schema/overview/generate")
            assert generated.json()["overview_error"] == zh_errors.MESSAGES["overview_ai_response_invalid"]

    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    async def test_overview_generation_truncation_names_the_model(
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
            assert uploaded.status_code == 200
            assert client.get(url).json()["text"] == "正文"
            generated = client.post("/api/v1/projects/truncated/overview/generate", headers=headers)
            assert generated.json()["overview_error"] == MESSAGES[locale]["text_output_truncated"].format(
                model="My Text Model"
            )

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
