"""assets 路由基础 CRUD 测试。"""

import json

import pytest

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.i18n import _ as translate_message
from lib.project.asset_derivatives import derivative_artifact_key, derivative_sheet_relative_path
from lib.project.asset_types import DERIVATIVES_FIELD
from lib.project.project_change_hints import register_project_change_listener
from server.routers.assets import assets
from tests.fakes import fail_project_json_write


class TestAssetsCRUD:
    def test_create_and_list(self, assets_env):
        client = assets_env["client"]
        r = client.post(
            "/api/v1/assets",
            data={"type": "character", "name": "王小明", "description": "白衣少年"},
        )
        assert r.status_code == 200, r.text
        asset_id = r.json()["asset"]["id"]
        assert asset_id

        r2 = client.get("/api/v1/assets?type=character")
        assert r2.status_code == 200
        assert len(r2.json()["items"]) == 1
        assert r2.json()["items"][0]["id"] == asset_id

    def test_duplicate_type_name_returns_409(self, assets_env):
        client = assets_env["client"]
        r1 = client.post("/api/v1/assets", data={"type": "prop", "name": "玉佩"})
        assert r1.status_code == 200, r1.text
        r = client.post("/api/v1/assets", data={"type": "prop", "name": "玉佩"})
        assert r.status_code == 409

    def test_patch_and_delete(self, assets_env):
        client = assets_env["client"]
        r = client.post("/api/v1/assets", data={"type": "scene", "name": "A"})
        assert r.status_code == 200, r.text
        aid = r.json()["asset"]["id"]

        r2 = client.patch(f"/api/v1/assets/{aid}", json={"description": "new"})
        assert r2.status_code == 200
        assert r2.json()["asset"]["description"] == "new"

        r3 = client.delete(f"/api/v1/assets/{aid}")
        assert r3.status_code == 204

        r4 = client.get(f"/api/v1/assets/{aid}")
        assert r4.status_code == 404

    def test_invalid_type_returns_400(self, assets_env):
        client = assets_env["client"]
        r = client.post("/api/v1/assets", data={"type": "invalid", "name": "X"})
        assert r.status_code == 400

    def test_product_type_excluded_from_global_library(self, assets_env):
        """product 是多图列表型资产，单图列模型的全局库不收：create 与 from-project 均 400。"""
        client = assets_env["client"]
        r = client.post("/api/v1/assets", data={"type": "product", "name": "保温杯"})
        assert r.status_code == 400

        r2 = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "product",
                "resource_id": "保温杯",
            },
        )
        assert r2.status_code == 400

    def test_list_filters_by_q(self, assets_env):
        client = assets_env["client"]
        client.post("/api/v1/assets", data={"type": "character", "name": "王小明"})
        client.post("/api/v1/assets", data={"type": "character", "name": "李小红"})
        r = client.get("/api/v1/assets?type=character&q=小明")
        assert r.status_code == 200
        assert len(r.json()["items"]) == 1

    def test_list_counts_follow_search_but_not_type_filter(self, assets_env):
        client = assets_env["client"]
        for asset_type, name in [
            ("character", "王小明"),
            ("character", "李小红"),
            ("character", "张三"),
            ("scene", "小院"),
            ("scene", "庙宇"),
            ("prop", "玉佩"),
        ]:
            client.post("/api/v1/assets", data={"type": asset_type, "name": name})

        unfiltered = client.get("/api/v1/assets?type=character").json()
        assert unfiltered["counts"] == {"character": 3, "scene": 2, "prop": 1}

        by_character = client.get("/api/v1/assets?type=character&q=小").json()
        by_scene = client.get("/api/v1/assets?type=scene&q=小").json()
        assert by_character["counts"] == {"character": 2, "scene": 1, "prop": 0}
        assert by_scene["counts"] == by_character["counts"]
        assert by_character["total"] == 2
        assert by_scene["total"] == 1
        assert {item["name"] for item in by_scene["items"]} == {"小院"}

    def test_list_total_is_stable_across_offset_pages(self, assets_env):
        client = assets_env["client"]
        for i in range(5):
            client.post("/api/v1/assets", data={"type": "prop", "name": f"道具{i}"})
        client.post("/api/v1/assets", data={"type": "scene", "name": "场景"})

        pages = [client.get(f"/api/v1/assets?type=prop&limit=2&offset={offset}").json() for offset in (0, 2, 4)]
        assert [page["total"] for page in pages] == [5, 5, 5]
        assert [len(page["items"]) for page in pages] == [2, 2, 1]
        names = [item["name"] for page in pages for item in page["items"]]
        assert sorted(names) == [f"道具{i}" for i in range(5)]

    def test_create_conflict_does_not_leave_orphan_file(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        img_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

        r1 = client.post(
            "/api/v1/assets",
            data={"type": "prop", "name": "玉佩"},
            files={"image": ("a.png", img_bytes, "image/png")},
        )
        assert r1.status_code == 200

        global_dir = pm.get_global_assets_root() / "prop"
        files_after_first = list(global_dir.iterdir())

        r2 = client.post(
            "/api/v1/assets",
            data={"type": "prop", "name": "玉佩"},
            files={"image": ("b.png", img_bytes, "image/png")},
        )
        assert r2.status_code == 409
        files_after_dup = list(global_dir.iterdir())
        assert len(files_after_dup) == len(files_after_first), "duplicate upload must not leave orphan files"

    def test_replace_image(self, assets_env):
        client = assets_env["client"]
        r = client.post("/api/v1/assets", data={"type": "scene", "name": "A"})
        aid = r.json()["asset"]["id"]

        img = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128
        r2 = client.post(
            f"/api/v1/assets/{aid}/image",
            files={"image": ("pic.png", img, "image/png")},
        )
        assert r2.status_code == 200
        assert r2.json()["asset"]["image_path"] is not None

    def test_replace_image_invalid_format_preserves_old_image(self, assets_env):
        """If new upload fails validation, old image must NOT be deleted."""
        client = assets_env["client"]
        pm = assets_env["pm"]

        img = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        r = client.post(
            "/api/v1/assets",
            data={"type": "scene", "name": "X"},
            files={"image": ("a.png", img, "image/png")},
        )
        assert r.status_code == 200
        old_rel = r.json()["asset"]["image_path"]
        assert old_rel
        assert (pm.data_root / old_rel).exists()

        aid = r.json()["asset"]["id"]

        bad = b"garbage"
        r2 = client.post(
            f"/api/v1/assets/{aid}/image",
            files={"image": ("bad.exe", bad, "application/octet-stream")},
        )
        assert r2.status_code == 415
        assert (pm.data_root / old_rel).exists(), "old image deleted on failed replace"


class TestFromProject:
    def test_exact_lookup_and_confirmed_overwrite_target_the_same_entry(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "Hero", "project description", "")
        character = client.post(
            "/api/v1/assets", data={"type": "character", "name": "Hero", "description": "original"}
        ).json()["asset"]
        scene = client.post("/api/v1/assets", data={"type": "scene", "name": "Hero", "description": "scene"}).json()[
            "asset"
        ]
        for i in range(100):
            response = client.post("/api/v1/assets", data={"type": "character", "name": f"Hero {i}"})
            assert response.status_code == 200, response.text

        page = client.get("/api/v1/assets", params={"type": "character", "q": "Hero"}).json()
        assert page["total"] == 101
        assert all(item["id"] != character["id"] for item in page["items"])
        lookup = client.get("/api/v1/assets/by-name", params={"type": "character", "name": "Hero"})
        assert lookup.status_code == 200, lookup.text
        assert lookup.json()["asset"] == {"id": character["id"], "type": "character", "name": "Hero"}

        request = {"project_name": "demo", "resource_type": "character", "resource_id": "Hero"}
        conflict = client.post("/api/v1/assets/from-project", json=request)
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["detail"]["existing"] == character
        assert client.get(f"/api/v1/assets/{character['id']}").json()["asset"] == character

        overwritten = client.post(
            "/api/v1/assets/from-project",
            json={**request, "overwrite": True, "overwrite_asset_id": character["id"]},
        )
        assert overwritten.status_code == 200, overwritten.text
        assert overwritten.json()["asset"]["id"] == character["id"]
        assert client.get(f"/api/v1/assets/{character['id']}").json()["asset"]["description"] == "project description"
        assert client.get(f"/api/v1/assets/{scene['id']}").json()["asset"] == scene

    def test_overwrite_rejects_a_replacement_with_the_same_name(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "Hero", "project description", "")

        original = client.post("/api/v1/assets", data={"type": "character", "name": "Hero"}).json()["asset"]
        assert client.delete(f"/api/v1/assets/{original['id']}").status_code == 204
        replacement = client.post("/api/v1/assets", data={"type": "character", "name": "Hero"}).json()["asset"]
        response = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "Hero",
                "overwrite": True,
                "overwrite_asset_id": original["id"],
            },
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["existing"] == replacement
        assert client.get(f"/api/v1/assets/{replacement['id']}").json()["asset"] == replacement

    def test_cross_type_name_does_not_conflict(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "Hero", "project description", "")
        scene = client.post("/api/v1/assets", data={"type": "scene", "name": "Hero"}).json()["asset"]

        lookup = client.get("/api/v1/assets/by-name", params={"type": "character", "name": "Hero"})
        assert lookup.status_code == 200, lookup.text
        assert lookup.json()["asset"] is None
        legacy_lookup = client.get("/api/v1/assets/by-name", params={"type": "character", "name": "a" * 256})
        assert legacy_lookup.status_code == 200, legacy_lookup.text
        assert legacy_lookup.json()["asset"] is None
        created = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "demo", "resource_type": "character", "resource_id": "Hero"},
        )
        assert created.status_code == 200, created.text
        assert created.json()["asset"]["type"] == "character"
        assert client.get(f"/api/v1/assets/{scene['id']}").json()["asset"] == scene

    def test_from_project_copies_image(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "王", "d", "")
        sheet_rel = "characters/王.png"
        (pm.projects_dir / "demo" / "characters").mkdir(parents=True, exist_ok=True)
        (pm.projects_dir / "demo" / sheet_rel).write_bytes(b"img")

        def _set_sheet(project):
            project["characters"]["王"]["character_sheet"] = sheet_rel

        pm.update_project("demo", _set_sheet)

        r = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "王",
            },
        )
        assert r.status_code == 200, r.text
        ip = r.json()["asset"]["image_path"]
        assert ip
        assert ip.startswith("global_assets/character/")
        assert (pm.data_root / ip).read_bytes() == b"img"

    def test_list_and_get_show_source_project_title_until_the_project_is_gone(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "雨夜茶馆")
        pm.add_project_character("demo", "王", "d", "")
        r = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "demo", "resource_type": "character", "resource_id": "王"},
        )
        assert r.status_code == 200, r.text
        asset_id = r.json()["asset"]["id"]

        listed = client.get("/api/v1/assets?type=character").json()["items"][0]
        assert (listed["source_project"], listed["source_project_title"]) == ("demo", "雨夜茶馆")
        assert client.get(f"/api/v1/assets/{asset_id}").json()["asset"]["source_project_title"] == "雨夜茶馆"

        pm.update_project("demo", lambda project: project.update(title=""))
        listed = client.get("/api/v1/assets?type=character").json()["items"][0]
        assert listed["source_project_title"] == "demo"
        assert client.get(f"/api/v1/assets/{asset_id}").json()["asset"]["source_project_title"] == "demo"

        (pm.projects_dir / "demo" / "project.json").unlink()
        listed = client.get("/api/v1/assets?type=character").json()["items"][0]
        assert (listed["source_project"], listed["source_project_title"]) == ("demo", None)
        assert client.get(f"/api/v1/assets/{asset_id}").json()["asset"]["source_project_title"] is None

    def test_from_project_conflict_409_and_overwrite(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "王", "d", "")

        r1 = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "王",
            },
        )
        assert r1.status_code == 200, r1.text

        r2 = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "王",
            },
        )
        assert r2.status_code == 409

        r3 = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "王",
                "overwrite": True,
            },
        )
        assert r3.status_code == 200

    def test_from_project_invalid_type_returns_400(self, assets_env):
        client = assets_env["client"]
        r = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "invalid",
                "resource_id": "X",
            },
        )
        assert r.status_code == 400

    def test_from_project_missing_project_returns_404(self, assets_env):
        client = assets_env["client"]
        r = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "nonexistent",
                "resource_type": "character",
                "resource_id": "X",
            },
        )
        assert r.status_code == 404

    def test_from_project_missing_resource_returns_404(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")

        r = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "ghost",
            },
        )
        assert r.status_code == 404

    def test_from_project_missing_resource_error_localizes_kind(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")

        zh = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "demo", "resource_type": "character", "resource_id": "ghost"},
            headers={"Accept-Language": "zh"},
        )
        en = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "demo", "resource_type": "character", "resource_id": "ghost"},
            headers={"Accept-Language": "en"},
        )
        vi = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "demo", "resource_type": "character", "resource_id": "ghost"},
            headers={"Accept-Language": "vi"},
        )

        assert "角色" in zh.json()["detail"]
        assert "character" not in zh.json()["detail"]
        assert en.json()["detail"] == translate_message(
            "asset_source_resource_not_found",
            locale="en",
            project="demo",
            kind=translate_message("asset_type_character", locale="en"),
            name="ghost",
        )
        assert "nhân vật" in vi.json()["detail"]
        assert "character" not in vi.json()["detail"]

    def test_from_project_copies_audio(self, assets_env):
        """character 的 reference_audio 随 character_sheet 一起复制到全局资产库。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "王", "d", "")
        audio_rel = "characters/refs_audio/王.wav"
        (pm.projects_dir / "demo" / "characters" / "refs_audio").mkdir(parents=True, exist_ok=True)
        (pm.projects_dir / "demo" / audio_rel).write_bytes(b"audio-bytes")
        pm.update_character_reference_audio("demo", "王", audio_rel)

        r = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "王",
            },
        )
        assert r.status_code == 200, r.text
        ap = r.json()["asset"]["audio_path"]
        assert ap
        assert ap.startswith("global_assets/character/")
        assert (pm.data_root / ap).read_bytes() == b"audio-bytes"

    def test_from_project_audio_copy_failure_cleans_up_image(self, assets_env, monkeypatch):
        """图片拷贝成功后音频拷贝失败：不留孤儿图片文件，异常正常传播。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "王", "d", "")
        sheet_rel = "characters/王.png"
        (pm.projects_dir / "demo" / "characters").mkdir(parents=True, exist_ok=True)
        (pm.projects_dir / "demo" / sheet_rel).write_bytes(b"img")
        audio_rel = "characters/refs_audio/王.wav"
        (pm.projects_dir / "demo" / "characters" / "refs_audio").mkdir(parents=True, exist_ok=True)
        (pm.projects_dir / "demo" / audio_rel).write_bytes(b"audio-bytes")

        def _set_fields(project):
            project["characters"]["王"]["character_sheet"] = sheet_rel
            project["characters"]["王"]["reference_audio"] = audio_rel

        pm.update_project("demo", _set_fields)

        real_copyfile = assets.shutil.copyfile

        def flaky_copyfile(src, dst, **kwargs):
            if str(src).endswith(".wav"):
                raise OSError("disk full")
            return real_copyfile(src, dst, **kwargs)

        monkeypatch.setattr(assets.shutil, "copyfile", flaky_copyfile)

        with pytest.raises(OSError, match=r"disk full"):
            client.post(
                "/api/v1/assets/from-project",
                json={"project_name": "demo", "resource_type": "character", "resource_id": "王"},
            )

        global_character_assets = pm.get_global_assets_root() / "character"
        leftover = list(global_character_assets.glob("*")) if global_character_assets.exists() else []
        assert leftover == []

    def test_from_project_ignores_reference_audio_outside_refs_audio_dir(self, assets_env):
        """reference_audio 可经通用角色 PATCH 被写成项目内任意字符串；仅路径不越界
        不足以防止把 project.json 等其它项目文件当作音频复制进全局库，须额外确认
        父目录命中 characters/refs_audio（与 files.py::_resolve_audio_ref_path 同口径）。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "王", "d", "")

        def _set_fields(project):
            project["characters"]["王"]["reference_audio"] = "project.json"

        pm.update_project("demo", _set_fields)

        r = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "demo", "resource_type": "character", "resource_id": "王"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["asset"]["audio_path"] is None

    def test_from_project_without_audio_has_null_audio_path(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "王", "d", "")

        r = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "王",
            },
        )
        assert r.status_code == 200
        assert r.json()["asset"]["audio_path"] is None

    def test_from_project_missing_audio_file_degrades_quietly(self, assets_env):
        """reference_audio 字段指向不存在的文件时静默降级为无音频，不中断入库。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "王", "d", "")
        pm.update_character_reference_audio("demo", "王", "characters/refs_audio/ghost.wav")

        r = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "王",
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["asset"]["audio_path"] is None

    def test_from_project_without_sheet_has_null_image_path(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_project_character("demo", "王", "d", "")

        r = client.post(
            "/api/v1/assets/from-project",
            json={
                "project_name": "demo",
                "resource_type": "character",
                "resource_id": "王",
            },
        )
        assert r.status_code == 200
        assert r.json()["asset"]["image_path"] is None


class TestApplyToProject:
    def test_apply_with_skip_policy(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        for n in ("A", "B"):
            client.post("/api/v1/assets", data={"type": "scene", "name": n})
        ids = [a["id"] for a in client.get("/api/v1/assets?type=scene").json()["items"]]

        sources: list[str] = []
        unregister = register_project_change_listener(lambda _name, source, _paths: sources.append(source))
        try:
            r = client.post(
                "/api/v1/assets/apply-to-project",
                json={
                    "asset_ids": ids,
                    "target_project": "target",
                    "conflict_policy": "skip",
                },
            )
        finally:
            unregister()
        assert sources
        assert set(sources) == {"webui"}
        assert r.status_code == 200
        body = r.json()
        assert len(body["succeeded"]) == 2
        data = pm.load_project("target")
        assert set(data["scenes"].keys()) == {"A", "B"}

        r2 = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": ids,
                "target_project": "target",
                "conflict_policy": "skip",
            },
        )
        body2 = r2.json()
        assert len(body2["succeeded"]) == 0
        assert len(body2["skipped"]) == 2

    def test_rename_policy_adds_numeric_suffix(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        client.post("/api/v1/assets", data={"type": "prop", "name": "玉佩"})
        aid = client.get("/api/v1/assets?type=prop").json()["items"][0]["id"]

        client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [aid],
                "target_project": "target",
                "conflict_policy": "rename",
            },
        )
        r = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [aid],
                "target_project": "target",
                "conflict_policy": "rename",
            },
        )
        assert r.status_code == 200
        assert r.json()["succeeded"][0]["name"] == "玉佩 (2)"
        data = pm.load_project("target")
        assert "玉佩" in data["props"]
        assert "玉佩 (2)" in data["props"]

    def test_overwrite_policy_replaces_existing(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        r0 = client.post(
            "/api/v1/assets",
            data={"type": "character", "name": "王", "description": "library desc"},
        )
        aid = r0.json()["asset"]["id"]

        pm.add_project_character("target", "王", "old desc", "")

        r = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [aid],
                "target_project": "target",
                "conflict_policy": "overwrite",
            },
        )
        assert r.status_code == 200
        assert len(r.json()["succeeded"]) == 1
        data = pm.load_project("target")
        assert data["characters"]["王"]["description"] == "library desc"

    def test_overwrite_policy_keeps_the_target_character_derivatives(self, assets_env):
        """库里那条角色没有衍生时，覆盖导入不得抹掉目标项目里已登记的衍生。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_character("target", "王", "old desc", "")
        table = {"战斗装": {"description": "黑甲", "character_sheet": ""}}

        def _register(entry: dict) -> None:
            entry["derivatives"] = table

        pm.update_asset_entry("character", "target", "王", _register)
        created = client.post(
            "/api/v1/assets",
            data={"type": "character", "name": "王", "description": "library desc"},
        )

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "overwrite",
            },
        )

        assert response.status_code == 200
        entry = pm.load_project("target")["characters"]["王"]
        assert entry["description"] == "library desc"
        assert entry["derivatives"] == table

    def test_imported_character_carries_an_empty_derivative_table(self, assets_env):
        """新建条目一律带空衍生表，与创建路径和迁移同一不变量。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        created = client.post(
            "/api/v1/assets",
            data={"type": "character", "name": "李", "description": "library desc"},
        )

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "skip",
            },
        )

        assert response.status_code == 200
        assert pm.load_project("target")["characters"]["李"]["derivatives"] == {}

    def test_overwrite_policy_registers_the_imported_formal_sheet_claim(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_scene("target", "A", "same description")
        pm.install_asset_sheet_bytes("scene", "target", "A", "scenes/A.png", b"old-sheet")
        project_dir = pm.get_project_path("target")
        key = ArtifactKey.asset_sheet("scene", "A")
        adapter = ProjectArtifactManifestAdapter(project_dir)
        adapter.put_entry(
            key,
            ArtifactManifestEntry("scenes/A.png", "sha256-v1:" + "a" * 64),
        )
        created = client.post(
            "/api/v1/assets",
            data={"type": "scene", "name": "A", "description": "same description"},
            files={"image": ("A.png", b"library-sheet", "image/png")},
        )

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "overwrite",
            },
        )

        assert response.status_code == 200
        assert (project_dir / "scenes" / "A.png").read_bytes() == b"library-sheet"
        assert adapter.get_entry(key) is not None
        assert (
            ArtifactCurrencyResolver(project_dir).compare(key, artifact_path="scenes/A.png").status
            is ArtifactStatus.CURRENT
        )

    def test_rename_policy_registers_the_imported_formal_sheet_claim(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_scene("target", "A", "existing description")
        created = client.post(
            "/api/v1/assets",
            data={"type": "scene", "name": "A", "description": "library description"},
            files={"image": ("A.png", b"library-sheet", "image/png")},
        )

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "rename",
            },
        )

        assert response.status_code == 200
        assert response.json()["succeeded"] == [{"id": created.json()["asset"]["id"], "name": "A (2)"}]
        project_dir = pm.get_project_path("target")
        key = ArtifactKey.asset_sheet("scene", "A (2)")
        assert (project_dir / "scenes" / "A (2).png").read_bytes() == b"library-sheet"
        assert (
            ArtifactCurrencyResolver(project_dir).compare(key, artifact_path="scenes/A (2).png").status
            is ArtifactStatus.CURRENT
        )

    def test_overwrite_policy_rolls_back_when_the_sheet_claim_commit_fails(self, assets_env, monkeypatch):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_scene("target", "A", "old description")
        pm.install_asset_sheet_bytes("scene", "target", "A", "scenes/A.png", b"old-sheet")
        project_dir = pm.get_project_path("target")
        key = ArtifactKey.asset_sheet("scene", "A")
        frozen = ArtifactManifestEntry("scenes/A.png", "sha256-v1:" + "a" * 64)
        adapter = ProjectArtifactManifestAdapter(project_dir)
        adapter.put_entry(key, frozen)
        created = client.post(
            "/api/v1/assets",
            data={"type": "scene", "name": "A", "description": "library description"},
            files={"image": ("A.png", b"library-sheet", "image/png")},
        )

        def _fail_claim_commit(*_args, **_kwargs):
            raise RuntimeError("injected claim failure")

        monkeypatch.setattr(assets, "register_artifact_entries_atomically", _fail_claim_commit)
        with pytest.raises(RuntimeError, match="injected claim failure"):
            client.post(
                "/api/v1/assets/apply-to-project",
                json={
                    "asset_ids": [created.json()["asset"]["id"]],
                    "target_project": "target",
                    "conflict_policy": "overwrite",
                },
            )

        assert (project_dir / "scenes" / "A.png").read_bytes() == b"old-sheet"
        assert pm.load_project("target")["scenes"]["A"]["description"] == "old description"
        assert ProjectArtifactManifestAdapter(project_dir).get_entry(key) == frozen

    def test_duplicate_overwrite_asset_id_is_idempotent(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        created = client.post(
            "/api/v1/assets",
            data={"type": "scene", "name": "A"},
            files={"image": ("A.png", b"image", "image/png")},
        )
        asset_id = created.json()["asset"]["id"]

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [asset_id, asset_id],
                "target_project": "target",
                "conflict_policy": "overwrite",
            },
        )

        assert response.status_code == 200
        assert response.json()["succeeded"] == [{"id": asset_id, "name": "A"}]
        assert (pm.projects_dir / "target" / "scenes" / "A.png").read_bytes() == b"image"

    def test_overwrite_policy_rejects_cross_type_name(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_character("target", "Shared", "character", "")
        created = client.post("/api/v1/assets", data={"type": "scene", "name": "Shared"})

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "overwrite",
            },
        )

        assert response.status_code == 200
        assert response.json()["failed"] == [{"id": created.json()["asset"]["id"], "reason": "project_name_conflict"}]
        assert pm.load_project("target")["scenes"] == {}

    @pytest.mark.parametrize(
        ("policy", "expected"),
        [
            ("overwrite", {"failed": [{"reason": "project_name_conflict"}], "scenes": ["Harbor"]}),
            ("skip", {"skipped": [{"name": "harbor"}], "scenes": ["Harbor"]}),
            ("rename", {"succeeded": [{"name": "harbor (2)"}], "scenes": ["Harbor", "harbor (2)"]}),
        ],
    )
    def test_a_name_differing_only_in_case_from_a_project_asset_is_taken(self, assets_env, policy, expected):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_scene("target", "Harbor", "project scene")
        created = client.post("/api/v1/assets", data={"type": "scene", "name": "harbor"})

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": policy,
            },
        )

        assert response.status_code == 200
        body = response.json()
        for outcome in ("succeeded", "skipped", "failed"):
            assert [
                {field: value for field, value in item.items() if field != "id"} for item in body[outcome]
            ] == expected.get(outcome, [])
        scenes = pm.load_project("target")["scenes"]
        assert list(scenes) == expected["scenes"]
        assert scenes["Harbor"]["description"] == "project scene"

    def test_overwrite_reaches_an_asset_already_differing_only_in_case_from_another(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_scene("target", "harbor", "project scene")
        project = pm.load_project("target")
        project["characters"] = {"Harbor": {"description": "character", "character_sheet": ""}}
        (pm.get_project_path("target") / "project.json").write_text(
            json.dumps(project, ensure_ascii=False), encoding="utf-8"
        )
        created = client.post("/api/v1/assets", data={"type": "scene", "name": "harbor", "description": "library"})

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "overwrite",
            },
        )

        assert response.status_code == 200
        assert response.json()["failed"] == []
        project = pm.load_project("target")
        assert project["scenes"]["harbor"]["description"] == "library"
        assert list(project["characters"]) == ["Harbor"]

    def test_rename_policy_uses_project_wide_occupancy(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_character("target", "Shared", "character", "")
        pm.add_prop("target", "Shared (2)", "prop")
        created = client.post("/api/v1/assets", data={"type": "scene", "name": "Shared"})

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "rename",
            },
        )

        assert response.status_code == 200
        assert response.json()["succeeded"][0]["name"] == "Shared (3)"
        assert "Shared (3)" in pm.load_project("target")["scenes"]

    @pytest.mark.parametrize(
        ("locale", "localized_fragment"),
        [("zh", "不能同名"), ("en", "unique names"), ("vi", "tên duy nhất")],
    )
    def test_concurrent_cross_type_conflict_returns_localized_409(
        self, assets_env, monkeypatch, locale, localized_fragment
    ):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        created = client.post("/api/v1/assets", data={"type": "scene", "name": "Shared"})
        original_update = pm.update_project
        original_transaction = pm.update_project_with_file_copies
        injected = False

        def racing_transaction(project_name, mutate, copies, *, on_commit=None):
            nonlocal injected
            if not injected:
                injected = True
                original_update(
                    project_name,
                    lambda project: project["characters"].update({"Shared": {"description": "character"}}),
                )
            return original_transaction(project_name, mutate, copies, on_commit=on_commit)

        monkeypatch.setattr(pm, "update_project_with_file_copies", racing_transaction)

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "overwrite",
            },
            headers={"Accept-Language": locale},
        )

        assert response.status_code == 409
        assert "Shared" in response.json()["detail"]
        assert localized_fragment in response.json()["detail"]
        assert pm.load_project("target")["scenes"] == {}

    def test_concurrent_same_type_conflict_reapplies_skip_inside_lock(self, assets_env, monkeypatch):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        created = client.post("/api/v1/assets", data={"type": "scene", "name": "Shared", "description": "library"})
        original_update = pm.update_project
        original_transaction = pm.update_project_with_file_copies

        def racing_transaction(project_name, mutate, copies, *, on_commit=None):
            original_update(
                project_name,
                lambda project: project["scenes"].update({"Shared": {"description": "concurrent"}}),
            )
            return original_transaction(project_name, mutate, copies, on_commit=on_commit)

        monkeypatch.setattr(pm, "update_project_with_file_copies", racing_transaction)

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "skip",
            },
        )

        assert response.status_code == 200
        assert response.json()["succeeded"] == []
        assert response.json()["skipped"] == [{"id": created.json()["asset"]["id"], "name": "Shared"}]
        assert pm.load_project("target")["scenes"]["Shared"]["description"] == "concurrent"

    def test_concurrent_same_type_conflict_reapplies_rename_inside_lock(self, assets_env, monkeypatch):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        created = client.post(
            "/api/v1/assets",
            data={"type": "scene", "name": "Shared", "description": "library"},
            files={"image": ("Shared.png", b"library-image", "image/png")},
        )
        original_update = pm.update_project
        original_transaction = pm.update_project_with_file_copies

        def racing_transaction(project_name, mutate, copies, *, on_commit=None):
            original_update(
                project_name,
                lambda project: project["scenes"].update({"Shared": {"description": "concurrent"}}),
            )
            return original_transaction(project_name, mutate, copies, on_commit=on_commit)

        monkeypatch.setattr(pm, "update_project_with_file_copies", racing_transaction)

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [created.json()["asset"]["id"]],
                "target_project": "target",
                "conflict_policy": "rename",
            },
        )

        assert response.status_code == 200
        assert response.json()["succeeded"] == [{"id": created.json()["asset"]["id"], "name": "Shared (2)"}]
        project = pm.load_project("target")
        assert project["scenes"]["Shared"]["description"] == "concurrent"
        assert project["scenes"]["Shared (2)"]["description"] == "library"
        assert (pm.projects_dir / "target" / "scenes" / "Shared (2).png").read_bytes() == b"library-image"

    def test_invalid_policy_returns_400(self, assets_env):
        client = assets_env["client"]
        r = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [],
                "target_project": "target",
                "conflict_policy": "nope",
            },
        )
        assert r.status_code == 400

    def test_missing_project_returns_404(self, assets_env):
        client = assets_env["client"]
        r = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [],
                "target_project": "nonexistent",
                "conflict_policy": "skip",
            },
        )
        assert r.status_code == 404

    def test_unknown_asset_id_listed_in_failed(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        r = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": ["00000000-0000-0000-0000-000000000000"],
                "target_project": "target",
                "conflict_policy": "skip",
            },
        )
        assert r.status_code == 200
        assert len(r.json()["failed"]) == 1
        assert r.json()["failed"][0]["reason"] == "not_found"

    def test_image_missing_adds_to_failed(self, assets_env):
        """If asset.image_path is set but the file on disk is gone, record as failed."""
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        img = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        r0 = client.post(
            "/api/v1/assets",
            data={"type": "scene", "name": "A"},
            files={"image": ("a.png", img, "image/png")},
        )
        aid = r0.json()["asset"]["id"]
        rel = r0.json()["asset"]["image_path"]

        (pm.data_root / rel).unlink()

        r = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [aid],
                "target_project": "target",
                "conflict_policy": "skip",
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert len(body["failed"]) == 1
        assert body["failed"][0]["id"] == aid
        assert body["failed"][0]["reason"] == "image_missing"
        data = pm.load_project("target")
        assert "A" not in (data.get("scenes") or {})

    def test_audio_missing_adds_to_failed(self, assets_env):
        """asset.audio_path 有值但磁盘文件缺失时记 failed，不中断整批（与 image_path 同口径）。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("source")
        pm.create_project_metadata("source", "Source")
        pm.add_project_character("source", "王", "d", "")
        audio_rel = "characters/refs_audio/王.wav"
        (pm.projects_dir / "source" / "characters" / "refs_audio").mkdir(parents=True, exist_ok=True)
        (pm.projects_dir / "source" / audio_rel).write_bytes(b"audio-bytes")
        pm.update_character_reference_audio("source", "王", audio_rel)

        r0 = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        )
        aid = r0.json()["asset"]["id"]
        ap = r0.json()["asset"]["audio_path"]

        (pm.data_root / ap).unlink()

        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        r = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [aid],
                "target_project": "target",
                "conflict_policy": "skip",
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert len(body["failed"]) == 1
        assert body["failed"][0]["id"] == aid
        assert body["failed"][0]["reason"] == "audio_missing"
        data = pm.load_project("target")
        assert "王" not in (data.get("characters") or {})

    def test_audio_copied_to_target_project(self, assets_env):
        """端到端：from-project → 资产库 → apply-to-project 把音频也随图一起复制回项目。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("source")
        pm.create_project_metadata("source", "Source")
        pm.add_project_character("source", "王", "d", "")
        audio_rel = "characters/refs_audio/王.wav"
        (pm.projects_dir / "source" / "characters" / "refs_audio").mkdir(parents=True, exist_ok=True)
        (pm.projects_dir / "source" / audio_rel).write_bytes(b"audio-bytes")
        pm.update_character_reference_audio("source", "王", audio_rel)

        r0 = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        )
        aid = r0.json()["asset"]["id"]

        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        r = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [aid],
                "target_project": "target",
                "conflict_policy": "skip",
            },
        )
        assert r.status_code == 200, r.text
        target_audio = pm.projects_dir / "target" / "characters" / "refs_audio" / "王.wav"
        assert target_audio.exists()
        assert target_audio.read_bytes() == b"audio-bytes"
        data = pm.load_project("target")
        assert data["characters"]["王"]["reference_audio"] == "characters/refs_audio/王.wav"
        assert data["characters"]["王"]["voice_updated_at"]

    def test_image_copied_to_target_project(self, assets_env):
        """End-to-end: from-project → asset library → apply-to-project copies the image too."""
        client = assets_env["client"]
        pm = assets_env["pm"]

        img = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        r0 = client.post(
            "/api/v1/assets",
            data={"type": "scene", "name": "A"},
            files={"image": ("a.png", img, "image/png")},
        )
        aid = r0.json()["asset"]["id"]

        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        r = client.post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": [aid],
                "target_project": "target",
                "conflict_policy": "skip",
            },
        )
        assert r.status_code == 200
        assert (pm.projects_dir / "target" / "scenes" / "A.png").exists()
        data = pm.load_project("target")
        assert data["scenes"]["A"]["scene_sheet"] == "scenes/A.png"

    def test_multi_file_copy_failure_rolls_back_batch(self, assets_env, monkeypatch):
        from lib.project import project_manager as project_manager_module

        client = assets_env["client"]
        pm = assets_env["pm"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        asset_ids = []
        for name, content in (("A", b"image-a"), ("B", b"image-b")):
            response = client.post(
                "/api/v1/assets",
                data={"type": "scene", "name": name},
                files={"image": (f"{name}.png", content, "image/png")},
            )
            asset_ids.append(response.json()["asset"]["id"])

        real_copyfile = project_manager_module.shutil.copyfile
        calls = 0

        def fail_second_copy(source, destination, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("injected second copy failure")
            return real_copyfile(source, destination, **kwargs)

        monkeypatch.setattr(project_manager_module.shutil, "copyfile", fail_second_copy)

        with pytest.raises(OSError, match="injected second copy failure"):
            client.post(
                "/api/v1/assets/apply-to-project",
                json={"asset_ids": asset_ids, "target_project": "target", "conflict_policy": "skip"},
            )

        assert pm.load_project("target")["scenes"] == {}
        target_dir = pm.projects_dir / "target" / "scenes"
        assert not (target_dir / "A.png").exists()
        assert not (target_dir / "B.png").exists()
        assert not list(target_dir.glob(".*.tmp"))
        assert not list(target_dir.glob(".*.bak"))

    def test_second_file_install_failure_restores_all_overwritten_media(self, assets_env, monkeypatch):
        from lib.project import project_manager as project_manager_module

        client = assets_env["client"]
        pm = assets_env["pm"]
        asset_ids = []
        for name, content in (("A", b"new-a"), ("B", b"new-b")):
            response = client.post(
                "/api/v1/assets",
                data={"type": "scene", "name": name, "description": f"new-{name}"},
                files={"image": (f"{name}.png", content, "image/png")},
            )
            asset_ids.append(response.json()["asset"]["id"])

        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        target_dir = pm.projects_dir / "target" / "scenes"
        target_dir.mkdir(parents=True, exist_ok=True)
        for name, content in (("A", b"old-a"), ("B", b"old-b")):
            (target_dir / f"{name}.png").write_bytes(content)
        pm.update_project(
            "target",
            lambda project: project["scenes"].update(
                {name: {"description": f"old-{name}", "scene_sheet": f"scenes/{name}.png"} for name in ("A", "B")}
            ),
        )

        real_replace = project_manager_module.os.replace

        def fail_second_install(source, destination):
            source_path = project_manager_module.Path(source)
            destination_path = project_manager_module.Path(destination)
            if source_path.suffix == ".tmp" and destination_path.name == "B.png":
                raise OSError("injected second install failure")
            return real_replace(source, destination)

        monkeypatch.setattr(project_manager_module.os, "replace", fail_second_install)

        with pytest.raises(OSError, match="injected second install failure"):
            client.post(
                "/api/v1/assets/apply-to-project",
                json={"asset_ids": asset_ids, "target_project": "target", "conflict_policy": "overwrite"},
            )

        project = pm.load_project("target")
        assert {name: project["scenes"][name]["description"] for name in ("A", "B")} == {
            "A": "old-A",
            "B": "old-B",
        }
        assert (target_dir / "A.png").read_bytes() == b"old-a"
        assert (target_dir / "B.png").read_bytes() == b"old-b"
        assert not list(target_dir.glob(".*.tmp"))
        assert not list(target_dir.glob(".*.bak"))

    def test_project_json_failure_restores_overwritten_media(self, assets_env, monkeypatch):

        client = assets_env["client"]
        pm = assets_env["pm"]
        created = client.post(
            "/api/v1/assets",
            data={"type": "scene", "name": "A", "description": "new"},
            files={"image": ("A.png", b"new-image", "image/png")},
        )
        asset_id = created.json()["asset"]["id"]

        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        target_image = pm.projects_dir / "target" / "scenes" / "A.png"
        target_image.parent.mkdir(parents=True, exist_ok=True)
        target_image.write_bytes(b"old-image")
        pm.update_project(
            "target",
            lambda project: project["scenes"].update({"A": {"description": "old", "scene_sheet": "scenes/A.png"}}),
        )
        project_file = pm.projects_dir / "target" / "project.json"
        fail_project_json_write(monkeypatch, project_file)

        with pytest.raises(OSError, match="injected project write failure"):
            client.post(
                "/api/v1/assets/apply-to-project",
                json={"asset_ids": [asset_id], "target_project": "target", "conflict_policy": "overwrite"},
            )

        project = pm.load_project("target")
        assert project["scenes"]["A"]["description"] == "old"
        assert project["scenes"]["A"]["scene_sheet"] == "scenes/A.png"
        assert target_image.read_bytes() == b"old-image"
        assert not list(target_image.parent.glob(".*.tmp"))
        assert not list(target_image.parent.glob(".*.bak"))


class TestDerivativesThroughTheLibrary:
    """角色的衍生随本体整套进出全局资产库（见 ``docs/adr/0072``）。"""

    @staticmethod
    def _seed_character_with_derivatives(pm, project: str, owner: str, derivatives: dict[str, tuple[str, bytes]]):
        """在项目里造一个带资产图的角色，并给它登记若干带图的衍生。"""
        pm.create_project(project)
        pm.create_project_metadata(project, project)
        pm.add_project_character(project, owner, "白衣少年", "清朗")
        pm.install_asset_sheet_bytes("character", project, owner, f"characters/{owner}.png", b"owner-sheet")

        project_dir = pm.get_project_path(project)
        table: dict[str, dict] = {}
        for derivative_name, (description, sheet_bytes) in derivatives.items():
            relative = derivative_sheet_relative_path(owner, derivative_name)
            sheet_file = project_dir / relative
            sheet_file.parent.mkdir(parents=True, exist_ok=True)
            sheet_file.write_bytes(sheet_bytes)
            table[derivative_name] = {"description": description, "character_sheet": relative}

        pm.update_asset_entry(
            "character",
            project,
            owner,
            lambda entry: entry.__setitem__(DERIVATIVES_FIELD, table),
        )
        return project_dir

    def test_from_project_stores_every_derivative_with_its_sheet(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        self._seed_character_with_derivatives(
            pm, "source", "王", {"战斗装": ("黑甲", b"battle-sheet"), "便装": ("布衣", b"casual-sheet")}
        )

        response = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        )

        assert response.status_code == 200, response.text
        stored = response.json()["asset"]["derivatives"]
        assert [(d["name"], d["description"]) for d in stored] == [("便装", "布衣"), ("战斗装", "黑甲")]
        by_name = {d["name"]: d for d in stored}
        assert (pm.data_root / by_name["战斗装"]["image_path"]).read_bytes() == b"battle-sheet"
        assert (pm.data_root / by_name["便装"]["image_path"]).read_bytes() == b"casual-sheet"

    def test_from_project_keeps_a_derivative_whose_sheet_file_is_gone(self, assets_env):
        """图缺失只丢那张图：名与描述才是衍生的身份，图可在目标项目里重新生成。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        project_dir = self._seed_character_with_derivatives(pm, "source", "王", {"战斗装": ("黑甲", b"battle-sheet")})
        (project_dir / derivative_sheet_relative_path("王", "战斗装")).unlink()

        response = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["asset"]["derivatives"] == [
            {"name": "战斗装", "description": "黑甲", "image_path": None}
        ]

    def test_from_project_overwrite_replaces_the_derivative_set_and_deletes_stale_files(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        self._seed_character_with_derivatives(
            pm, "source", "王", {"战斗装": ("黑甲", b"battle-sheet"), "便装": ("布衣", b"casual-sheet")}
        )
        first = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        )
        stale_paths = [d["image_path"] for d in first.json()["asset"]["derivatives"]]

        pm.update_asset_entry(
            "character",
            "source",
            "王",
            lambda entry: entry.__setitem__(
                DERIVATIVES_FIELD,
                {
                    "战斗装": {
                        "description": "改写后的黑甲",
                        "character_sheet": entry[DERIVATIVES_FIELD]["战斗装"]["character_sheet"],
                    }
                },
            ),
        )
        response = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王", "overwrite": True},
        )

        assert response.status_code == 200, response.text
        derivatives = response.json()["asset"]["derivatives"]
        assert [(d["name"], d["description"]) for d in derivatives] == [("战斗装", "改写后的黑甲")]
        for stale in stale_paths:
            assert not (pm.data_root / stale).exists()

    def test_delete_removes_the_derivative_rows_and_their_image_files(self, assets_env):
        client = assets_env["client"]
        pm = assets_env["pm"]
        self._seed_character_with_derivatives(pm, "source", "王", {"战斗装": ("黑甲", b"battle-sheet")})
        created = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        ).json()["asset"]
        derivative_image = pm.data_root / created["derivatives"][0]["image_path"]
        assert derivative_image.exists()

        assert client.delete(f"/api/v1/assets/{created['id']}").status_code == 204

        assert not derivative_image.exists()
        assert not (pm.data_root / created["image_path"]).exists()
        assert client.get("/api/v1/assets?type=character").json()["items"] == []

    def test_round_trip_restores_name_description_and_sheet_in_a_new_project(self, assets_env):
        """验收主线：带衍生的角色存入库后应用到新项目，三样完整还原且产物清单键正确。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        self._seed_character_with_derivatives(
            pm, "source", "王", {"战斗装": ("黑甲", b"battle-sheet"), "便装": ("布衣", b"casual-sheet")}
        )
        created = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        ).json()["asset"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={"asset_ids": [created["id"]], "target_project": "target", "conflict_policy": "skip"},
        )

        assert response.status_code == 200, response.text
        entry = pm.load_project("target")["characters"]["王"]
        assert entry[DERIVATIVES_FIELD] == {
            "便装": {"description": "布衣", "character_sheet": "characters/derivatives/王/便装.png"},
            "战斗装": {"description": "黑甲", "character_sheet": "characters/derivatives/王/战斗装.png"},
        }
        target_dir = pm.get_project_path("target")
        assert (target_dir / "characters/derivatives/王/战斗装.png").read_bytes() == b"battle-sheet"
        assert (target_dir / "characters/derivatives/王/便装.png").read_bytes() == b"casual-sheet"
        for derivative_name in ("战斗装", "便装"):
            key = derivative_artifact_key("王", derivative_name)
            assert ProjectArtifactManifestAdapter(target_dir).get_entry(key) is not None
            assert (
                ArtifactCurrencyResolver(target_dir)
                .compare(key, artifact_path=derivative_sheet_relative_path("王", derivative_name))
                .status
                is ArtifactStatus.CURRENT
            )

    def test_derivative_claim_failure_rolls_back_owner_and_project(self, assets_env, monkeypatch):
        client = assets_env["client"]
        pm = assets_env["pm"]
        self._seed_character_with_derivatives(pm, "source", "王", {"战斗装": ("黑甲", b"battle-sheet")})
        created = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        ).json()["asset"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        target_dir = pm.get_project_path("target")
        owner_key = ArtifactKey.asset_sheet("character", "王")
        derivative_key = derivative_artifact_key("王", "战斗装")

        def _fail_claim_commit(_project_dir, entries):
            assert set(entries) == {owner_key, derivative_key}
            assert all(entry is not None for entry in entries.values())
            raise RuntimeError("injected claim failure")

        monkeypatch.setattr(assets, "register_artifact_entries_atomically", _fail_claim_commit)
        with pytest.raises(RuntimeError, match="injected claim failure"):
            client.post(
                "/api/v1/assets/apply-to-project",
                json={"asset_ids": [created["id"]], "target_project": "target", "conflict_policy": "skip"},
            )

        assert "王" not in pm.load_project("target")["characters"]
        assert not (target_dir / "characters/王.png").exists()
        assert not (target_dir / derivative_sheet_relative_path("王", "战斗装")).exists()
        adapter = ProjectArtifactManifestAdapter(target_dir)
        assert adapter.get_entry(owner_key) is None
        assert adapter.get_entry(derivative_key) is None

    def test_rename_policy_puts_the_derivative_sheets_under_the_renamed_owner(self, assets_env):
        """冲突策略 rename 只改角色名；衍生名不变，图跟着搬到新本体名下的目录。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        self._seed_character_with_derivatives(pm, "source", "王", {"战斗装": ("黑甲", b"battle-sheet")})
        created = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        ).json()["asset"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_character("target", "王", "已有的王", "")

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={"asset_ids": [created["id"]], "target_project": "target", "conflict_policy": "rename"},
        )

        assert response.json()["succeeded"] == [{"id": created["id"], "name": "王 (2)"}]
        entry = pm.load_project("target")["characters"]["王 (2)"]
        assert entry[DERIVATIVES_FIELD]["战斗装"]["character_sheet"] == "characters/derivatives/王 (2)/战斗装.png"
        target_dir = pm.get_project_path("target")
        assert (target_dir / "characters/derivatives/王 (2)/战斗装.png").read_bytes() == b"battle-sheet"

    def test_overwrite_merges_library_derivatives_over_the_ones_already_in_the_project(self, assets_env):
        """库里带来的衍生按名覆盖，库里没有的存量衍生保留——覆盖导入不抹用户已登记的衍生。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        self._seed_character_with_derivatives(pm, "source", "王", {"战斗装": ("黑甲", b"battle-sheet")})
        created = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        ).json()["asset"]
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")
        pm.add_project_character("target", "王", "已有的王", "")
        pm.update_asset_entry(
            "character",
            "target",
            "王",
            lambda entry: entry.__setitem__(
                DERIVATIVES_FIELD,
                {
                    "战斗装": {"description": "项目里的旧描述", "character_sheet": ""},
                    "夜行衣": {"description": "只在项目里有", "character_sheet": ""},
                },
            ),
        )

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={"asset_ids": [created["id"]], "target_project": "target", "conflict_policy": "overwrite"},
        )

        assert response.status_code == 200, response.text
        assert pm.load_project("target")["characters"]["王"][DERIVATIVES_FIELD] == {
            "战斗装": {"description": "黑甲", "character_sheet": "characters/derivatives/王/战斗装.png"},
            "夜行衣": {"description": "只在项目里有", "character_sheet": ""},
        }

    def test_apply_writes_a_derivative_whose_library_image_file_is_gone(self, assets_env):
        """库里的图文件消失只丢那张图：整批不失败，衍生的名与描述照常落地。"""
        client = assets_env["client"]
        pm = assets_env["pm"]
        self._seed_character_with_derivatives(pm, "source", "王", {"战斗装": ("黑甲", b"battle-sheet")})
        created = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
        ).json()["asset"]
        (pm.data_root / created["derivatives"][0]["image_path"]).unlink()
        pm.create_project("target")
        pm.create_project_metadata("target", "Target")

        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={"asset_ids": [created["id"]], "target_project": "target", "conflict_policy": "skip"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["succeeded"] == [{"id": created["id"], "name": "王"}]
        entry = pm.load_project("target")["characters"]["王"]
        assert entry[DERIVATIVES_FIELD] == {"战斗装": {"description": "黑甲", "character_sheet": ""}}

    def test_scene_assets_never_carry_derivatives(self, assets_env):
        """只有 character 开启衍生能力；其它类型序列化恒为空列表。"""
        client = assets_env["client"]
        created = client.post("/api/v1/assets", data={"type": "scene", "name": "庙宇"})

        assert created.json()["asset"]["derivatives"] == []
