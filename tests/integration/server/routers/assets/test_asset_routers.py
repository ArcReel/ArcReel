"""Real-ProjectManager integration tests for asset CRUD, rename, dry-run delete, and router isolation."""

import unicodedata
from io import BytesIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from lib.artifacts.artifact_activation import register_current_resource_artifact
from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.assets import characters
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import make_translator
from tests.fakes import use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")

_INTERNAL_ERROR_DETAIL = make_translator()("internal_server_error")
_NAME_NFC = unicodedata.normalize("NFC", "Hiếu")
_NAME_NFD = unicodedata.normalize("NFD", "Hiếu")


def _make_pm(tmp_path) -> ProjectManager:
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    return pm


def _client(monkeypatch, pm: ProjectManager, *routers, raise_server_exceptions: bool = True) -> TestClient:
    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    for router in routers:
        app.include_router(router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


def test_clearing_character_sheet_forgets_its_formal_claim(tmp_path, monkeypatch):
    pm = _make_pm(tmp_path)
    pm.add_character("demo", "Alice", "lead")
    project_dir = pm.get_project_path("demo")
    buffer = BytesIO()
    Image.new("RGB", (8, 8), color=(10, 20, 30)).save(buffer, format="PNG")

    def _register_sheet(_target) -> None:
        register_current_resource_artifact(project_dir, resource_type="characters", resource_id="Alice")

    pm.install_asset_sheet_bytes(
        "character",
        "demo",
        "Alice",
        "characters/Alice.png",
        buffer.getvalue(),
        on_commit=_register_sheet,
    )
    key = ArtifactKey.asset_sheet("character", "Alice")
    adapter = ProjectArtifactManifestAdapter(project_dir)
    assert adapter.get_entry(key) is not None

    pm.update_project(
        "demo", lambda project: project["characters"].update({" Alice ": project["characters"].pop("Alice")})
    )

    with _client(monkeypatch, pm, characters.router) as client:
        response = client.patch("/api/v1/projects/demo/characters/%20Alice%20", json={"character_sheet": ""})

    assert response.status_code == 200, response.text
    assert pm.load_project("demo")["characters"][" Alice "]["character_sheet"] == ""
    assert adapter.get_entry(key) is None


def test_nfc_nfd_normalization_convergence_on_patch_and_delete(tmp_path, monkeypatch):
    pm = _make_pm(tmp_path)
    pm.update_project(
        "demo",
        lambda project: project["characters"].update(
            {_NAME_NFD: {"description": "legacy", "character_sheet": "", "voice_style": "", "reference_image": ""}}
        ),
    )
    with _client(monkeypatch, pm, characters.router) as client:
        patched = client.patch(f"/api/v1/projects/demo/characters/{_NAME_NFC}", json={"description": "new"})
        assert patched.status_code == 200
        chars = pm.load_project("demo")["characters"]
        assert list(chars) == [_NAME_NFD]
        assert chars[_NAME_NFD]["description"] == "new"

        deleted = client.delete(f"/api/v1/projects/demo/characters/{_NAME_NFC}")
        assert deleted.status_code == 200
        assert pm.load_project("demo")["characters"] == {}


def test_rename_and_delete_dry_run_against_real_scripts(tmp_path, monkeypatch):
    pm = _make_pm(tmp_path)
    pm.add_character("demo", "Bob", "hero")
    pm.update_project(
        "demo",
        lambda project: project["characters"].update(
            {_NAME_NFD: {"description": "existing", "character_sheet": "", "voice_style": "", "reference_image": ""}}
        ),
    )
    pm.save_script(
        "demo",
        {
            "episode": 1,
            "title": "第1集",
            "content_mode": "narration",
            "video_units": [
                {"unit_id": "E1U1", "text": "@[Bob] 推门，@[Bob] 回头", "duration_seconds": 8},
            ],
        },
        "episode_1.json",
    )
    pm.save_script(
        "demo",
        {
            "episode": 4,
            "title": "第4集",
            "content_mode": "narration",
            "video_units": [
                {"unit_id": "E4U1", "text": "@[Bob] 离开", "duration_seconds": 8},
            ],
        },
        "episode_4.json",
    )

    with _client(monkeypatch, pm, characters.router) as client:
        # Delete dry_run returns per-episode references and preserves asset
        del_dry = client.delete("/api/v1/projects/demo/characters/Bob", params={"dry_run": "true"})
        assert del_dry.status_code == 200, del_dry.text
        assert del_dry.json() == {
            "success": True,
            "dry_run": True,
            "name": "Bob",
            "references": 3,
            "episodes": [{"episode": 1, "references": 2}, {"episode": 4, "references": 1}],
        }
        assert "Bob" in pm.load_project("demo")["characters"]

        # Rename dry_run previews without writing
        ren_dry = client.post(
            "/api/v1/projects/demo/characters/Bob/rename",
            json={"new_name": "Alice", "dry_run": True},
        )
        assert ren_dry.status_code == 200, ren_dry.text
        assert ren_dry.json()["dry_run"] is True
        assert ren_dry.json()["episodes"] == 2
        assert ren_dry.json()["references"] == 3
        assert "Bob" in pm.load_project("demo")["characters"]

        # Error mappings: missing (404), NFC/NFD conflict (409), illegal name (400)
        assert (
            client.post("/api/v1/projects/demo/characters/Ghost/rename", json={"new_name": "Alice"}).status_code == 404
        )
        assert (
            client.post("/api/v1/projects/demo/characters/Bob/rename", json={"new_name": _NAME_NFC}).status_code == 409
        )
        assert (
            client.post("/api/v1/projects/demo/characters/Bob/rename", json={"new_name": "bad/name"}).status_code == 400
        )

        # Execute rename cascades to project.json and both episode scripts
        ren_exec = client.post(
            "/api/v1/projects/demo/characters/Bob/rename",
            json={"new_name": "Alice"},
        )
        assert ren_exec.status_code == 200, ren_exec.text
        body = ren_exec.json()
        assert body["success"] is True
        assert body["dry_run"] is False
        assert body["new_name"] == "Alice"
        assert body["episodes"] == 2
        assert body["references"] == 3
        assert "Alice" in pm.load_project("demo")["characters"]
        assert "Bob" not in pm.load_project("demo")["characters"]
        assert pm.load_script("demo", "episode_1.json")["video_units"][0]["text"] == "@[Alice] 推门，@[Alice] 回头"
        assert pm.load_script("demo", "episode_4.json")["video_units"][0]["text"] == "@[Alice] 离开"


def test_unexpected_io_error_returns_500_without_leaking_details(tmp_path, monkeypatch):
    pm = _make_pm(tmp_path)
    project_json = pm.get_project_path("demo") / "project.json"
    project_json.unlink()
    project_json.mkdir()  # Real OS IsADirectoryError on read/write -> hits app-level 500 handler

    with _client(monkeypatch, pm, characters.router, raise_server_exceptions=False) as client:
        for resp in (
            client.post("/api/v1/projects/demo/characters", json={"name": "Bob", "description": "x"}),
            client.patch("/api/v1/projects/demo/characters/Alice", json={"description": "new"}),
            client.delete("/api/v1/projects/demo/characters/Alice"),
        ):
            assert resp.status_code == 500
            assert resp.json()["detail"] == _INTERNAL_ERROR_DETAIL
            assert str(project_json) not in resp.text
            assert "IsADirectoryError" not in resp.text


def test_clear_asset_overrides_restores_defaults(tmp_path, monkeypatch):
    from lib.config.resolver import project_resolution
    from lib.generation.spec import asset_settings

    pm = _make_pm(tmp_path)
    pm.add_character("demo", "Alice", "lead")
    pm.update_project(
        "demo",
        lambda p: p.update(image_provider_t2i="default/model", model_settings={"default/model": {"resolution": "1K"}}),
    )

    def pair():
        settings = asset_settings(pm.load_project("demo"), "character", "Alice")
        model = settings["image_provider_t2i"]
        return model, project_resolution(settings, *model.split("/"))

    with _client(monkeypatch, pm, characters.router) as client:
        url = "/api/v1/projects/demo/characters/Alice"
        assert client.patch(url, json={"image_model": "other/model", "image_resolution": "2K"}).status_code == 200
        assert pair() == ("other/model", "2K")
        assert client.patch(url, json={"image_model": None, "image_resolution": None}).status_code == 200
        assert pair() == ("default/model", "1K")
