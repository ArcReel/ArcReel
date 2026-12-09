"""角色衍生子资源路由集成测试：基于真实 ProjectManager 验证 CRUD、校验、本地化错误与剧本级联改名。"""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.project.data_validator import DataValidator
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.assets import characters, scenes
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _make_pm(tmp_path) -> ProjectManager:
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.add_character("demo", "阿岚", "少女")
    pm.add_project_scene("demo", "茶楼", "旧楼")
    return pm


def _client(monkeypatch, pm: ProjectManager, *, module=characters) -> TestClient:
    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(module.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app)


def _derivatives(pm: ProjectManager) -> dict:
    return pm.load_project("demo")["characters"]["阿岚"]["derivatives"]


class TestCharacterDerivativesRouter:
    def test_add_update_rename_delete_round_trip_and_validation(self, monkeypatch, tmp_path):
        pm = _make_pm(tmp_path)
        with _client(monkeypatch, pm) as client:
            added = client.post(
                "/api/v1/projects/demo/characters/阿岚/derivatives",
                json={"name": "战斗装", "description": "换上黑色重甲，其余保持不变"},
            )
            assert added.status_code == 200, added.text
            assert added.json()["character"]["derivatives"]["战斗装"] == {
                "description": "换上黑色重甲，其余保持不变",
                "character_sheet": "",
            }
            persisted = json.loads((pm.get_project_path("demo") / "project.json").read_text(encoding="utf-8"))
            assert (
                persisted["characters"]["阿岚"]["derivatives"]["战斗装"]["description"] == "换上黑色重甲，其余保持不变"
            )
            assert DataValidator(str(pm.projects_dir)).validate_project("demo").errors == []

            updated = client.patch(
                "/api/v1/projects/demo/characters/阿岚/derivatives/战斗装",
                json={"description": "换上银色轻甲"},
            )
            assert updated.status_code == 200, updated.text
            assert _derivatives(pm)["战斗装"]["description"] == "换上银色轻甲"

            renamed = client.post(
                "/api/v1/projects/demo/characters/阿岚/derivatives/战斗装/rename",
                json={"new_name": "轻甲"},
            )
            assert renamed.status_code == 200, renamed.text
            assert list(_derivatives(pm)) == ["轻甲"]
            assert _derivatives(pm)["轻甲"]["description"] == "换上银色轻甲"

            deleted = client.delete("/api/v1/projects/demo/characters/阿岚/derivatives/轻甲")
            assert deleted.status_code == 200, deleted.text
            assert "轻甲" in deleted.json()["message"]
            assert _derivatives(pm) == {}

    def test_rename_keeps_siblings_and_cascades_into_script(self, monkeypatch, tmp_path):
        pm = _make_pm(tmp_path)
        pm.save_script(
            "demo",
            {
                "episode": 1,
                "title": "第一集",
                "content_mode": "narration",
                "video_units": [{"unit_id": "E1U1", "text": "@[阿岚/战斗装] 推门", "duration_seconds": 8}],
            },
            "episode_1.json",
        )
        with _client(monkeypatch, pm) as client:
            assert (
                client.post(
                    "/api/v1/projects/demo/characters/阿岚/derivatives",
                    json={"name": "战斗装", "description": "重甲"},
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/v1/projects/demo/characters/阿岚/derivatives",
                    json={"name": "便装", "description": "布衣"},
                ).status_code
                == 200
            )
            sibling_conflict = client.post(
                "/api/v1/projects/demo/characters/阿岚/derivatives/战斗装/rename",
                json={"new_name": "便装"},
            )
            assert sibling_conflict.status_code == 422, sibling_conflict.text
            assert _derivatives(pm)["便装"]["description"] == "布衣"

            renamed = client.post(
                "/api/v1/projects/demo/characters/阿岚/derivatives/战斗装/rename",
                json={"new_name": "夜行衣"},
            )
            assert renamed.status_code == 200, renamed.text

        assert set(_derivatives(pm)) == {"夜行衣", "便装"}
        assert pm.load_script("demo", "episode_1.json")["video_units"][0]["text"] == "@[阿岚/夜行衣] 推门"

    def test_duplicate_illegal_and_missing_errors(self, monkeypatch, tmp_path):
        pm = _make_pm(tmp_path)
        with _client(monkeypatch, pm) as client:
            assert (
                client.post(
                    "/api/v1/projects/demo/characters/阿岚/derivatives",
                    json={"name": "战斗装", "description": "重甲"},
                ).status_code
                == 200
            )
            dup = client.post(
                "/api/v1/projects/demo/characters/阿岚/derivatives",
                json={"name": "战斗装", "description": "另一套"},
                headers={"Accept-Language": "vi"},
            )
            assert dup.status_code == 422, dup.text
            assert "战斗装" in dup.json()["detail"]
            assert "phái sinh" in dup.json()["detail"]
            assert _derivatives(pm)["战斗装"]["description"] == "重甲"

            self_rename = client.post(
                "/api/v1/projects/demo/characters/阿岚/derivatives/战斗装/rename",
                json={"new_name": "战斗装 "},
            )
            assert self_rename.status_code == 200, self_rename.text
            assert list(_derivatives(pm)) == ["战斗装"]

            responses = {
                locale: client.post(
                    "/api/v1/projects/demo/characters/阿岚/derivatives",
                    json={"name": "战斗/装", "description": "x"},
                    headers={"Accept-Language": locale},
                )
                for locale in ("zh", "en", "vi")
            }
            assert [r.status_code for r in responses.values()] == [422, 422, 422]
            details = {locale: r.json()["detail"] for locale, r in responses.items()}
            assert "衍生名" in details["zh"]
            assert "Derivative name" in details["en"]
            assert "Tên phái sinh" in details["vi"]

            assert (
                client.post(
                    "/api/v1/projects/demo/characters/无名/derivatives",
                    json={"name": "新装", "description": "x"},
                ).status_code
                == 404
            )
            assert (
                client.patch(
                    "/api/v1/projects/demo/characters/阿岚/derivatives/无此衍生",
                    json={"description": "x"},
                ).status_code
                == 404
            )
            assert client.delete("/api/v1/projects/missing/characters/阿岚/derivatives/战斗装").status_code == 404

    def test_character_lifecycle_and_scene_isolation(self, monkeypatch, tmp_path):
        pm = _make_pm(tmp_path)
        with _client(monkeypatch, pm) as client:
            created = client.post(
                "/api/v1/projects/demo/characters",
                json={"name": "老陈", "description": "老人", "derivatives": {"伪装": {"description": "x"}}},
            )
            assert created.status_code == 200, created.text
            assert created.json()["character"]["derivatives"] == {}
            assert pm.load_project("demo")["characters"]["老陈"]["derivatives"] == {}

            assert (
                client.post(
                    "/api/v1/projects/demo/characters/阿岚/derivatives",
                    json={"name": "战斗装", "description": "重甲"},
                ).status_code
                == 200
            )
            assert client.delete("/api/v1/projects/demo/characters/阿岚").status_code == 200
            assert "阿岚" not in pm.load_project("demo")["characters"]

        with _client(monkeypatch, pm, module=scenes) as scene_client:
            no_sub = scene_client.post(
                "/api/v1/projects/demo/scenes/茶楼/derivatives",
                json={"name": "夜景", "description": "x"},
            )
            assert no_sub.status_code == 404
            assert "derivatives" not in pm.load_project("demo")["scenes"]["茶楼"]

            created_scene = scene_client.post(
                "/api/v1/projects/demo/scenes",
                json={"name": "码头", "description": "夜色", "derivatives": {"雨夜": {"description": "x"}}},
            )
            patched_scene = scene_client.patch(
                "/api/v1/projects/demo/scenes/茶楼",
                json={"description": "新描述", "derivatives": {"雨夜": {"description": "x"}}},
            )
            assert created_scene.status_code == 200
            assert patched_scene.status_code == 200
            assert "derivatives" not in pm.load_project("demo")["scenes"]["码头"]
            assert "derivatives" not in pm.load_project("demo")["scenes"]["茶楼"]
