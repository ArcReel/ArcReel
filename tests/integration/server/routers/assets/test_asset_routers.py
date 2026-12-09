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
from server.routers.assets import characters, products, props, scenes
from server.routers.assets._asset_router_factory import build_asset_router
from server.routers.projects import projects as projects_router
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


@pytest.mark.parametrize(
    ("router_mod", "segment", "response_key", "seed_name", "new_name", "sheet_field", "create_extra"),
    [
        (characters, "characters", "character", "Alice", "Bob", "character_sheet", {"voice_style": "calm"}),
        (scenes, "scenes", "scene", "祠堂", "雪山", "scene_sheet", {}),
        (props, "props", "prop", "玉佩", "长剑", "prop_sheet", {}),
        (products, "products", "product", "保温杯", "蓝牙耳机", "product_sheet", {"brand": "声学社"}),
    ],
)
def test_asset_router_crud_and_error_mapping(
    tmp_path,
    monkeypatch,
    router_mod,
    segment,
    response_key,
    seed_name,
    new_name,
    sheet_field,
    create_extra,
):
    pm = _make_pm(tmp_path)
    with _client(monkeypatch, pm, router_mod.router) as client:
        seed = client.post(
            f"/api/v1/projects/demo/{segment}",
            json={"name": seed_name, "description": "old", **create_extra},
        )
        assert seed.status_code == 200, seed.text

        created = client.post(
            f"/api/v1/projects/demo/{segment}",
            json={"name": new_name, "description": "fresh", **create_extra},
        )
        assert created.status_code == 200, created.text
        created_entry = created.json()[response_key]
        assert created_entry["description"] == "fresh"
        for key, val in create_extra.items():
            assert created_entry[key] == val

        dup = client.post(f"/api/v1/projects/demo/{segment}", json={"name": seed_name, "description": "dup"})
        assert dup.status_code == 409

        missing_proj = client.post(f"/api/v1/projects/missing/{segment}", json={"name": "X", "description": "x"})
        assert missing_proj.status_code == 404

        patched = client.patch(
            f"/api/v1/projects/demo/{segment}/{seed_name}",
            json={"description": "updated", sheet_field: f"{segment}/{seed_name}.png"},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()[response_key]["description"] == "updated"
        assert patched.json()[response_key][sheet_field].endswith(f"{seed_name}.png")

        assert client.patch(f"/api/v1/projects/demo/{segment}/不存在", json={"description": "x"}).status_code == 404

        deleted = client.delete(f"/api/v1/projects/demo/{segment}/{new_name}")
        assert deleted.status_code == 200
        assert new_name not in pm.load_project("demo")[segment]
        assert client.delete(f"/api/v1/projects/demo/{segment}/不存在").status_code == 404


def test_character_extras_voice_stamps_aliases_and_validation(tmp_path, monkeypatch):
    pm = _make_pm(tmp_path)
    pm.add_project_scene("demo", "Shared", "scene")

    with _client(monkeypatch, pm, characters.router) as client:
        # Create without reference_audio does not stamp voice_updated_at
        plain = client.post(
            "/api/v1/projects/demo/characters",
            json={"name": "Plain", "description": "hero", "voice_style": "calm"},
        )
        assert plain.status_code == 200
        plain_entry = pm.load_project("demo")["characters"]["Plain"]
        assert plain_entry["voice_style"] == "calm"
        assert "voice_updated_at" not in plain_entry

        # Create with reference_audio stamps voice_updated_at
        voiced = client.post(
            "/api/v1/projects/demo/characters",
            json={"name": "Bob", "description": "hero", "reference_audio": "characters/refs_audio/Bob.wav"},
        )
        assert voiced.status_code == 200
        bob_entry = pm.load_project("demo")["characters"]["Bob"]
        assert bob_entry["reference_audio"] == "characters/refs_audio/Bob.wav"
        assert isinstance(bob_entry.get("voice_updated_at"), str)
        assert bob_entry["voice_updated_at"]

        # Create rejects voice_notice_dismissed_at and path-unsafe names
        dismissed = client.post(
            "/api/v1/projects/demo/characters",
            json={"name": "Bad", "description": "hero", "voice_notice_dismissed_at": "9999-12-31T00:00:00+00:00"},
        )
        assert dismissed.status_code == 422
        assert "Bad" not in pm.load_project("demo")["characters"]

        for bad_name in ("李白/诗人", "a\\b", ".."):
            resp = client.post("/api/v1/projects/demo/characters", json={"name": bad_name, "description": "x"})
            assert resp.status_code == 400, bad_name
            assert bad_name not in pm.load_project("demo")["characters"]

        # Cross-type duplicate name returns localized 409
        for locale in ("zh", "en", "vi"):
            conflict = client.post(
                "/api/v1/projects/demo/characters",
                json={"name": "Shared", "description": "character"},
                headers={"Accept-Language": locale},
            )
            assert conflict.status_code == 409
            assert "Shared" in conflict.json()["detail"]

        # Patch extras, aliases normalization, and non-string rejection
        patch_ok = client.patch(
            "/api/v1/projects/demo/characters/Plain",
            json={
                "voice_style": "strong",
                "reference_image": "characters/refs/Plain.png",
                "aliases": [" 阿离 ", "阿离", "Plain", ""],
            },
        )
        assert patch_ok.status_code == 200
        plain_after = pm.load_project("demo")["characters"]["Plain"]
        assert plain_after["voice_style"] == "strong"
        assert plain_after["reference_image"] == "characters/refs/Plain.png"
        assert plain_after["aliases"] == ["阿离"]

        assert (
            client.patch(
                "/api/v1/projects/demo/characters/Plain",
                json={"reference_image": {"foo": "bar"}},
            ).status_code
            == 422
        )

        # Patch reference_audio stamps voice_updated_at only when value actually changes
        stamped = client.patch(
            "/api/v1/projects/demo/characters/Plain",
            json={"reference_audio": "characters/refs_audio/Plain.wav"},
        )
        assert stamped.status_code == 200
        first_stamp = pm.load_project("demo")["characters"]["Plain"]["voice_updated_at"]
        assert isinstance(first_stamp, str)
        assert first_stamp

        unchanged = client.patch(
            "/api/v1/projects/demo/characters/Plain",
            json={"reference_audio": "characters/refs_audio/Plain.wav", "description": "new"},
        )
        assert unchanged.status_code == 200
        assert pm.load_project("demo")["characters"]["Plain"]["voice_updated_at"] == first_stamp

        # voice_notice_dismissed_at must match current voice_updated_at
        bad_dismiss = client.patch(
            "/api/v1/projects/demo/characters/Plain",
            json={"voice_notice_dismissed_at": "9999-12-31T00:00:00+00:00"},
        )
        assert bad_dismiss.status_code == 422
        assert not pm.load_project("demo")["characters"]["Plain"].get("voice_notice_dismissed_at")

        ok_dismiss = client.patch(
            "/api/v1/projects/demo/characters/Plain",
            json={"voice_notice_dismissed_at": first_stamp},
        )
        assert ok_dismiss.status_code == 200
        assert pm.load_project("demo")["characters"]["Plain"]["voice_notice_dismissed_at"] == first_stamp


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


def test_products_list_and_string_field_validation(tmp_path, monkeypatch):
    pm = _make_pm(tmp_path)
    with _client(monkeypatch, pm, products.router) as client:
        created = client.post(
            "/api/v1/projects/demo/products",
            json={"name": "保温杯", "description": "old", "brand": None},
        )
        assert created.status_code == 200
        assert created.json()["product"]["brand"] == ""
        assert created.json()["product"]["selling_points"] == []
        assert created.json()["product"]["reference_images"] == []

        for bad_brand in (123, ["not", "a", "string"], {"a": 1}):
            resp = client.post(
                "/api/v1/projects/demo/products",
                json={"name": "无线音箱", "description": "", "brand": bad_brand},
            )
            assert resp.status_code == 422, bad_brand
        assert "无线音箱" not in pm.load_project("demo")["products"]

        for bad_list in ("不是列表", [1, 2], [{"a": 1}]):
            resp = client.patch(
                "/api/v1/projects/demo/products/保温杯",
                json={"selling_points": bad_list},
            )
            assert resp.status_code == 422, bad_list
        assert pm.load_project("demo")["products"]["保温杯"]["selling_points"] == []

        ok = client.patch(
            "/api/v1/projects/demo/products/保温杯",
            json={
                "selling_points": ["12 小时保温", "一键开盖"],
                "reference_images": ["products/refs/保温杯_1.jpg"],
            },
        )
        assert ok.status_code == 200
        assert ok.json()["product"]["selling_points"] == ["12 小时保温", "一键开盖"]
        assert ok.json()["product"]["reference_images"] == ["products/refs/保温杯_1.jpg"]


def test_scenes_router_does_not_collide_with_projects_router(tmp_path, monkeypatch):
    pm = _make_pm(tmp_path)
    pm.add_project_scene("demo", "祠堂", "old")
    with _client(monkeypatch, pm, projects_router.router, scenes.router) as client:
        resp = client.patch("/api/v1/projects/demo/scenes/祠堂", json={"description": "傍晚至清晨室外海景"})
    assert resp.status_code == 200, resp.json()
    assert resp.json()["scene"]["description"] == "傍晚至清晨室外海景"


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


def test_unknown_asset_type_raises():
    with pytest.raises(ValueError, match="unknown asset_type"):
        build_asset_router(asset_type="unknown", pm_getter=lambda: None)
