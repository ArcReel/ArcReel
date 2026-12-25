import asyncio
import io
import json
import os
import re
import shutil
import threading
import zipfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.artifacts.artifact_activation import register_current_artifact
from lib.artifacts.artifact_manifest import MANIFEST_FILENAME, ArtifactKey, ArtifactManifestError
from lib.artifacts.version_manager import VersionManager
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, create_download_token, get_current_user
from server.routers.projects import projects
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import export_exchange_history as use_legacy_history
from tests.fakes import use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _create_demo_project(pm: ProjectManager) -> None:
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    project = pm.load_project("demo")
    project["episodes"] = [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}]
    project["characters"] = {"Hero": {"description": "Lead", "character_sheet": "characters/Hero.png"}}
    project["props"] = {
        "Key": {
            "description": "Important",
            "prop_sheet": "props/Key.png",
        }
    }
    pm.save_project("demo", project)

    project_dir = pm.get_project_path("demo")
    _write_text(project_dir / "source" / "chapter.txt", "source")
    _write_bytes(project_dir / "characters" / "Hero.png", b"png")
    _write_bytes(project_dir / "props" / "Key.png", b"png")
    _write_bytes(project_dir / "storyboards" / "scene_E1S01.png", b"png")
    _write_bytes(project_dir / "videos" / "scene_E1S01.mp4", b"mp4")
    _write_json(
        project_dir / "scripts" / "episode_1.json",
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "novel": {"title": "Demo", "chapter": "第一章"},
            "segments": [
                {
                    "segment_id": "E1S01",
                    "duration_seconds": 4,
                    "novel_text": "原文",
                    "characters_in_segment": ["Hero"],
                    "scenes": [],
                    "props": ["Key"],
                    "image_prompt": "img",
                    "video_prompt": "vid",
                    "generated_assets": {
                        "storyboard_image": "storyboards/scene_E1S01.png",
                        "video_clip": "videos/scene_E1S01.mp4",
                        "video_uri": None,
                        "status": "completed",
                    },
                }
            ],
        },
    )


def _client(monkeypatch, pm: ProjectManager) -> TestClient:
    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(projects.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(projects.self_auth_router, prefix="/api/v1")
    return TestClient(app)


class TestProjectArchiveRoutes:
    def test_duplicate_retains_materials_under_an_independent_project_id(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        _create_demo_project(pm)
        (pm.get_project_path("demo") / "notes.txt").write_text("custom")
        with _client(monkeypatch, pm) as client:
            response = client.post("/api/v1/projects/demo/duplicate")
            assert response.status_code == 200, response.text
            warnings = response.json()["diagnostics"]["warnings"]
            assert any(
                item["code"] == "non_standard_entry_excluded" and item["location"] == "notes.txt" for item in warnings
            )
            copy = response.json()["name"]
            assert copy != "demo"
            assert pm.load_project(copy)["title"] == "Demo"
            assert (pm.get_project_path(copy) / "characters/Hero.png").read_bytes() == b"png"
            pm.update_project(copy, lambda project: project.update(title="Changed"))
            assert pm.load_project("demo")["title"] == "Demo"

    def test_export_route_streams_zip(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        _create_demo_project(pm)
        client = _client(monkeypatch, pm)

        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": "test-secret-key-that-is-at-least-32-bytes"}):
            token = create_download_token("testuser", "demo")
            with client:
                response = client.get(f"/api/v1/projects/demo/export?download_token={token}")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        assert 'filename="demo-' in response.headers["content-disposition"]

        archive_path = tmp_path / "download.zip"
        archive_path.write_bytes(response.content)
        with zipfile.ZipFile(archive_path) as archive:
            assert "demo/project.json" in archive.namelist()
            assert "demo/arcreel-export.json" in archive.namelist()

    @pytest.mark.parametrize(("scope", "cleared"), [("full", False), ("current", True)])
    def test_missing_sheet_round_trips_without_changing_source(self, tmp_path, monkeypatch, scope, cleared):
        pm = ProjectManager(tmp_path)
        _create_demo_project(pm)
        root = pm.get_project_path("demo")
        hero = ArtifactKey.asset_sheet("character", "Hero")
        prop = ArtifactKey.asset_sheet("prop", "Key")
        register_current_artifact(root, hero)
        register_current_artifact(root, prop)
        # 道具图也被删了，但有可恢复的版本，仍应保留在包里。
        prop_path = root / "props/Key.png"
        VersionManager(root).add_version("props", "Key", "generated", source_file=prop_path)
        prop_path.unlink()
        path = "characters/Hero.png"
        (root / path).unlink()
        project = pm.load_project("demo")
        project["characters"]["Hero"].update(character_sheet="" if cleared else path, reference_image=path)
        _write_json(root / "project.json", project)
        original = (root / MANIFEST_FILENAME).read_bytes()
        monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-secret-key-that-is-at-least-32-bytes")

        with _client(monkeypatch, pm) as client:
            token = client.post("/api/v1/projects/demo/export/token", params={"scope": scope})
            assert token.status_code == 200, token.text
            diagnostics = token.json()["diagnostics"]
            assert not diagnostics["blocking"]
            assert any(
                item["code"] == "missing_asset_sheet_omitted" and item["location"] == path
                for item in diagnostics["warnings"]
            )
            response = client.get(
                "/api/v1/projects/demo/export",
                params={"download_token": token.json()["download_token"], "scope": scope},
            )
            assert response.status_code == 200
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                envelope = json.loads(archive.read("demo/arcreel-export.json"))
                claims = envelope["artifact_manifest"]["entries"]
                assert hero.encode() not in claims
                assert prop.encode() in claims
                assert archive.read("demo/props/Key.png") == b"png"
            imported = client.post(
                "/api/v1/projects/import",
                data={"conflict_policy": "rename"},
                files={"file": ("demo.zip", response.content, "application/zip")},
            )
            assert imported.status_code == 200, imported.text
        restored = imported.json()["project"]["characters"]["Hero"]
        assert not restored.get("character_sheet")
        assert not restored.get("reference_image")
        assert (root / MANIFEST_FILENAME).read_bytes() == original
        assert pm.load_project("demo")["characters"] == project["characters"]

    @pytest.mark.parametrize(
        "damage", ["present", "symlink", "missing_version", "untracked_snapshot", "invalid_digest", "storyboard"]
    )
    def test_unprovable_claims_still_block_both_export_routes(self, tmp_path, monkeypatch, damage):
        pm = ProjectManager(tmp_path)
        _create_demo_project(pm)
        root = pm.get_project_path("demo")
        key = ArtifactKey.asset_sheet("character", "Hero")
        register_current_artifact(root, key)
        sheet = root / "characters/Hero.png"
        if damage in {"present", "untracked_snapshot"}:
            pm.update_project("demo", lambda project: project["characters"]["Hero"].update(character_sheet=""))
        if damage == "missing_version":
            versions = VersionManager(root)
            versions.add_version("characters", "Hero", "generated", source_file=sheet)
            record = versions.get_versions("characters", "Hero")["versions"][0]
            (root / record["file"]).unlink()
        sheet.unlink()
        if damage == "present":
            sheet.write_bytes(b"tampered")
        elif damage == "untracked_snapshot":
            _write_bytes(root / "versions/characters/Hero_v1_old.png", b"original")
        elif damage == "symlink":
            sheet.symlink_to(root / "props/Key.png")
        elif damage == "invalid_digest":
            manifest = json.loads((root / MANIFEST_FILENAME).read_bytes())
            manifest["entries"][key.encode()]["basis_digest"] = "bad"
            _write_json(root / MANIFEST_FILENAME, manifest)
        elif damage == "storyboard":
            key = ArtifactKey.episode_storyboard(1, "E1S01")
            register_current_artifact(root, key)
            (root / "storyboards/scene_E1S01.png").unlink()

        monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-secret-key-that-is-at-least-32-bytes")
        with _client(monkeypatch, pm) as client:
            token = create_download_token("testuser", "demo")
            for method, route in (("POST", "export/token"), ("GET", "export")):
                with pytest.raises((ValueError, ArtifactManifestError)) as exc:
                    client.request(method, f"/api/v1/projects/demo/{route}", params={"download_token": token})
                assert key.encode() in str(exc.value)

    def test_import_route_returns_structured_validation_errors(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        client = _client(monkeypatch, pm)
        archive_path = tmp_path / "broken.zip"

        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("demo/source/chapter.txt", "source")

        with client:
            response = client.post(
                "/api/v1/projects/import",
                data={"conflict_policy": "rename"},
                files={"file": ("broken.zip", archive_path.read_bytes(), "application/zip")},
            )

        assert response.status_code == 400
        assert response.json()["detail"] == "导入包校验失败"
        assert any("project.json" in error for error in response.json()["errors"])
        assert "diagnostics" in response.json()

    def test_import_route_returns_conflict_payload_for_secondary_confirmation(
        self,
        tmp_path,
        monkeypatch,
    ):
        pm = ProjectManager(tmp_path / "projects")
        _create_demo_project(pm)
        client = _client(monkeypatch, pm)

        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": "test-secret-key-that-is-at-least-32-bytes"}):
            token = create_download_token("testuser", "demo")
            with client:
                export_response = client.get(f"/api/v1/projects/demo/export?download_token={token}")
                response = client.post(
                    "/api/v1/projects/import",
                    files={
                        "file": (
                            "demo.zip",
                            export_response.content,
                            "application/zip",
                        )
                    },
                )

        assert response.status_code == 409
        assert response.json()["detail"] == "检测到项目编号冲突"
        assert response.json()["conflict_project_name"] == "demo"

    def test_import_route_asks_for_confirmation_before_the_project_appears(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        _create_demo_project(pm)
        project_dir = pm.get_project_path("demo")
        script_path = project_dir / "scripts" / "episode_1.json"
        script = json.loads(script_path.read_text(encoding="utf-8"))
        script["segments"][0]["scenes"] = ["雨巷"]
        _write_json(script_path, script)
        archive_path = tmp_path / "manual.zip"
        use_legacy_history(project_dir)
        with zipfile.ZipFile(archive_path, "w") as archive:
            for path in sorted(project_dir.rglob("*")):
                if path.is_file() and not path.name.startswith("."):
                    archive.write(path, f"demo/{path.relative_to(project_dir).as_posix()}")
        shutil.rmtree(project_dir)
        client = _client(monkeypatch, pm)
        upload = {"file": ("manual.zip", archive_path.read_bytes(), "application/zip")}

        with client:
            asked = client.post("/api/v1/projects/import", files=upload)
            assert pm.list_projects() == []
            confirmed = client.post("/api/v1/projects/import", data={"confirm_report": "true"}, files=upload)

        assert asked.status_code == 409
        payload = asked.json()
        assert payload["confirmation_required"] is True
        assert {"asset_type": "scene", "name": "雨巷"} in [
            item["params"] for item in payload["migration_report"]["adjusted"]
        ]
        assert confirmed.status_code == 200
        assert "雨巷" in confirmed.json()["project"]["scenes"]

    def test_export_with_wrong_project_token(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        _create_demo_project(pm)
        client = _client(monkeypatch, pm)

        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": "test-secret-key-that-is-at-least-32-bytes"}):
            download_token = create_download_token("admin", "other-project")
            with client:
                response = client.get(
                    f"/api/v1/projects/demo/export?download_token={download_token}",
                )

        assert response.status_code == 403


def _has_cjk(payload: object) -> bool:
    """响应体里是否残留中日韩表意文字——en/vi 请求下的诊断文案不应命中。"""
    return bool(re.search(r"[一-鿿]", json.dumps(payload, ensure_ascii=False)))


class TestProjectArchiveDiagnosticsLocalization:
    """归档导入/导出诊断按 Accept-Language 渲染（结构化消息在 router 边界成文）。"""

    def test_import_failure_payload_uses_request_locale(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        client = _client(monkeypatch, pm)
        archive_path = tmp_path / "broken.zip"

        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("demo/source/chapter.txt", "source")

        with client:
            response = client.post(
                "/api/v1/projects/import",
                data={"conflict_policy": "rename"},
                files={"file": ("broken.zip", archive_path.read_bytes(), "application/zip")},
                headers={"Accept-Language": "en-US,en;q=0.9"},
            )

        assert response.status_code == 400
        payload = response.json()
        assert payload["detail"] == "Import package validation failed"
        assert payload["errors"] == ["No project.json found in the ZIP"]
        assert not _has_cjk(payload)


async def test_export_cancelled_while_packing_leaves_no_archive(tmp_path, monkeypatch):
    """打包进行中被取消：等线程打包完再传播取消，调用方按登记回收 zip。"""
    started = threading.Event()
    release = threading.Event()
    packed = threading.Event()
    archive_path = tmp_path / "demo-export.zip"

    class _BlockingArchiveService:
        @asynccontextmanager
        async def export_materials_held(self, project_name: str, *, scope: str = "full") -> AsyncGenerator[None]:
            yield

        def export_project(self, project_name: str, *, scope: str = "full") -> tuple[Path, str]:
            started.set()
            release.wait(5)
            try:
                archive_path.write_bytes(b"zip")
                return archive_path, f"{project_name}.zip"
            finally:
                packed.set()

    monkeypatch.setattr("server.routers.projects.archive_routes.verify_download_token", lambda *_args: None)
    task = asyncio.create_task(
        projects.export_project_archive(
            name="demo",
            _t=lambda key, **_kwargs: key,
            archive_service=_BlockingArchiveService(),
            download_token="token",
            scope="full",
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(packed.wait, 5)

    assert not archive_path.exists()


class TestPreparedExportReuseAndCleanup:
    """POST /export/token 预打包复用，以及消费/过期/驱逐/断连/关闭时零临时文件残留。"""

    def test_token_and_download_build_archive_once_and_clean_up(self, tmp_path: Path, monkeypatch) -> None:
        from server.routers.projects.archive_routes import PreparedExportStore, bind_prepared_export_store
        from server.services.project.project_archive import ProjectArchiveService

        pm = ProjectManager(tmp_path / "projects")
        _create_demo_project(pm)
        monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-secret-key-that-is-at-least-32-bytes")

        export_calls: list[str] = []
        created_zips: list[Path] = []
        original_export = ProjectArchiveService.export_project_with_diagnostics

        def _spy_export(self, project_name: str, *, scope: str = "full"):
            export_calls.append(scope)
            path, filename, diagnostics = original_export(self, project_name, scope=scope)
            created_zips.append(path)
            return path, filename, diagnostics

        monkeypatch.setattr(ProjectArchiveService, "export_project_with_diagnostics", _spy_export)

        with bind_prepared_export_store(PreparedExportStore()) as store, _client(monkeypatch, pm) as client:
            tok = client.post("/api/v1/projects/demo/export/token", params={"scope": "full"})
            assert tok.status_code == 200, tok.text
            assert export_calls == ["full"]
            assert len(store) == 1
            assert created_zips[0].is_file()

            dl = client.get(
                "/api/v1/projects/demo/export",
                params={"download_token": tok.json()["download_token"], "scope": "full"},
            )
            assert dl.status_code == 200
            # Reused the prepared ZIP: export_project_with_diagnostics still called only ONCE.
            assert export_calls == ["full"]
            assert len(store) == 0
            assert not created_zips[0].exists()
            with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
                assert "demo/project.json" in zf.namelist()

            # Reusing the same token a second time falls back cleanly without failing.
            dl2 = client.get(
                "/api/v1/projects/demo/export",
                params={"download_token": tok.json()["download_token"], "scope": "full"},
            )
            assert dl2.status_code == 200
            assert len(export_calls) == 2
            assert not created_zips[1].exists()

    @pytest.mark.parametrize("recreate", [False, True])
    def test_scope_mismatch_and_deleted_project_do_not_serve_stale_prepared_zip(
        self, tmp_path: Path, monkeypatch, recreate: bool
    ) -> None:
        from server.routers.projects.archive_routes import PreparedExportStore, bind_prepared_export_store

        pm = ProjectManager(tmp_path / "projects")
        _create_demo_project(pm)
        monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-secret-key-that-is-at-least-32-bytes")

        with bind_prepared_export_store(PreparedExportStore()) as store, _client(monkeypatch, pm) as client:
            tok = client.post("/api/v1/projects/demo/export/token", params={"scope": "full"})
            assert tok.status_code == 200
            download_token = tok.json()["download_token"]

            # Different scope bypasses full prepared archive and exports current scope.
            dl_current = client.get(
                "/api/v1/projects/demo/export",
                params={"download_token": download_token, "scope": "current"},
            )
            assert dl_current.status_code == 200
            with zipfile.ZipFile(io.BytesIO(dl_current.content)) as zf:
                manifest = json.loads(zf.read("demo/arcreel-export.json"))
                assert manifest["scope"] == "current"

            # Deleting project after token issue rejects download with NotFoundError and cleans prepared zip.
            from lib.infra.api_errors import NotFoundError

            shutil.rmtree(pm.get_project_path("demo"))
            if recreate:
                _create_demo_project(pm)
            with pytest.raises(NotFoundError):
                client.get(
                    "/api/v1/projects/demo/export",
                    params={"download_token": download_token, "scope": "full"},
                )
            assert len(store) == 0

    def test_prepared_export_store_cleans_on_expiry_eviction_and_shutdown(self, tmp_path: Path) -> None:
        from server.routers.projects.archive_routes import PreparedExportStore, shutdown_prepared_exports

        store = PreparedExportStore(max_entries=2, default_ttl_seconds=60.0)
        z1 = tmp_path / "z1.zip"
        z2 = tmp_path / "z2.zip"
        z3 = tmp_path / "z3.zip"
        z_exp = tmp_path / "z_exp.zip"
        for z in (z1, z2, z3, z_exp):
            z.write_bytes(b"zip")

        project = {"project_name": "demo", "project_identity": (1, 2, None), "scope": "full"}

        # 1. TTL expiry timer unlinks without requiring another request.
        import time

        store.put("tok-exp", **project, archive_path=z_exp, download_name="a.zip", ttl_seconds=0.05)
        for _ in range(50):
            if not z_exp.exists():
                break
            time.sleep(0.02)
        assert not z_exp.exists()
        assert len(store) == 0

        # 2. LRU eviction unlinks oldest file when capacity exceeded.
        store.put("tok-1", **project, archive_path=z1, download_name="1.zip")
        store.put("tok-2", **project, archive_path=z2, download_name="2.zip")
        store.put("tok-3", **project, archive_path=z3, download_name="3.zip")
        assert not z1.exists()
        assert z2.exists()
        assert z3.exists()

        # 3. Shutdown cleans all remaining temp archives.
        shutdown_prepared_exports()
        assert not z2.exists()
        assert not z3.exists()
        assert len(store) == 0

    async def test_dropped_download_still_unlinks_temp_archive(self, tmp_path: Path) -> None:
        from server.routers.projects.archive_routes import _CleanupFileResponse

        archive_path = tmp_path / "dropped.zip"
        archive_path.write_bytes(b"0123456789" * 10000)
        response = _CleanupFileResponse(archive_path, filename="demo.zip")

        sent_chunks = 0

        async def _aborting_send(message):
            nonlocal sent_chunks
            sent_chunks += 1
            if sent_chunks >= 2:
                raise ConnectionResetError("client disconnected mid-stream")

        async def _receive():
            await asyncio.sleep(10)
            return {"type": "http.disconnect"}

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "GET",
            "path": "/api/v1/projects/demo/export",
            "headers": [],
        }

        with pytest.raises(ConnectionResetError):
            await response(scope, _receive, _aborting_send)
        assert not archive_path.exists()
