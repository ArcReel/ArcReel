"""assets 路由基础 CRUD 测试。"""

import json

import pytest

from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ProjectArtifactManifestAdapter,
)
from lib.project.asset_derivatives import derivative_artifact_key, derivative_sheet_relative_path
from lib.project.asset_types import DERIVATIVES_FIELD
from server.services.assets import global_library


class TestAssetsCRUD:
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

    def test_invalid_type_returns_400(self, assets_env):
        client = assets_env["client"]
        r = client.post("/api/v1/assets", data={"type": "invalid", "name": "X"})
        assert r.status_code == 400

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


class TestFromProject:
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

        real_copyfile = global_library.shutil.copyfile

        def flaky_copyfile(src, dst, **kwargs):
            if str(src).endswith(".wav"):
                raise OSError("disk full")
            return real_copyfile(src, dst, **kwargs)

        monkeypatch.setattr(global_library.shutil, "copyfile", flaky_copyfile)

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


class TestApplyToProject:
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


class TestDerivativesThroughTheLibrary:
    """角色的衍生随本体整套进出全局资产库。"""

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

        monkeypatch.setattr(global_library, "register_artifact_entries_atomically", _fail_claim_commit)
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

    def test_apply_rejects_derivative_whose_library_image_file_is_gone_but_allows_imageless_derivative(
        self, assets_env
    ):
        """库条目登记了衍生图但磁盘文件丢失时记 image_missing（与主图/音频及 MCP 口径一致）；
        库里本身无图（image_path=None）的衍生照常落地名与描述。"""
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

        missing_resp = client.post(
            "/api/v1/assets/apply-to-project",
            json={"asset_ids": [created["id"]], "target_project": "target", "conflict_policy": "skip"},
        )
        assert missing_resp.status_code == 200, missing_resp.text
        assert missing_resp.json()["failed"] == [{"id": created["id"], "reason": "image_missing"}]
        assert "王" not in pm.load_project("target")["characters"]

        # 源项目本身无图入库（image_path=None）再应用到目标项目：名与描述照常落地
        source_dir = pm.get_project_path("source")
        (source_dir / derivative_sheet_relative_path("王", "战斗装")).unlink()
        re_saved = client.post(
            "/api/v1/assets/from-project",
            json={"project_name": "source", "resource_type": "character", "resource_id": "王", "overwrite": True},
        )
        assert re_saved.status_code == 200, re_saved.text
        assert re_saved.json()["asset"]["derivatives"] == [
            {"name": "战斗装", "description": "黑甲", "image_path": None}
        ]
        response = client.post(
            "/api/v1/assets/apply-to-project",
            json={"asset_ids": [created["id"]], "target_project": "target", "conflict_policy": "skip"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["succeeded"] == [{"id": created["id"], "name": "王"}]
        entry = pm.load_project("target")["characters"]["王"]
        assert entry[DERIVATIVES_FIELD] == {"战斗装": {"description": "黑甲", "character_sheet": ""}}


def test_from_project_missing_source_reports_project_not_found(assets_env):
    response = assets_env["client"].post(
        "/api/v1/assets/from-project",
        json={"project_name": "missing", "resource_type": "character", "resource_id": "Alice"},
    )
    assert response.status_code == 404
    from lib.i18n import _

    assert response.json()["detail"] == _("project_not_found", name="missing")
