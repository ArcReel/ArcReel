import dataclasses
import os
import shutil
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import lib.project.project_manager as project_manager_module
from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, register_current_resource_artifact
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.backends.providers import CallPurpose
from lib.i18n.zh import assets as zh_assets
from lib.i18n.zh import errors as zh_errors
from lib.project import project_trash
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.project_summary import ProjectSummaryService
from lib.prompts.prompt_templates.builtin import builtin_templates
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.projects import files
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import wav_bytes
from tests.fakes import (
    fail_project_json_write,
    use_project_manager,
    use_text_generator,
    use_upload_claim_registration,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class _FakeTextBackend:
    requests: ClassVar[list] = []

    @property
    def name(self):
        return "fake"

    @property
    def model(self):
        return "fake-model"

    @property
    def capabilities(self):
        return set()

    async def generate(self, request):
        from lib.backends.text_backends.base import TextGenerationResult

        _FakeTextBackend.requests.append(request)
        return TextGenerationResult(text="cinematic, high contrast", provider="fake", model="fake-model")


async def _fake_create_backend(*args, **kwargs):
    return _FakeTextBackend(), SimpleNamespace(
        provider_id="fake", max_output_tokens=None, is_custom=False, reasoning_effort=None
    )


def _img_bytes(fmt="JPEG", color=(255, 0, 0)):
    image = Image.new("RGB", (8, 8), color)
    buf = BytesIO()
    image.save(buf, format=fmt)
    return buf.getvalue()


def _client(monkeypatch, tmp_path):
    pm = project_manager_module.ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.add_character("demo", "Alice", "desc")
    pm.add_prop("demo", "玉佩", "古玉")
    pm.add_product("demo", "保温杯", "不锈钢保温杯")

    use_project_manager(monkeypatch, pm)
    monkeypatch.setattr("lib.backends.text_generator.resolve_and_assemble_text", _fake_create_backend)

    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(files.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(files.public_router, prefix="/api/v1")
    return TestClient(app, raise_server_exceptions=False), pm


class TestFilesRouter:
    def test_source_and_file_endpoints(self, tmp_path, monkeypatch):
        client, _ = _client(monkeypatch, tmp_path)

        with client:
            upload = client.post(
                "/api/v1/projects/demo/upload/source",
                files={"file": ("chapter.txt", "hello", "text/plain")},
            )
            assert upload.status_code == 200
            path = upload.json()["path"]
            assert path == "source/chapter.txt"

            listed = client.get("/api/v1/projects/demo/files")
            assert listed.status_code == 200
            assert any(item["name"] == "chapter.txt" for item in listed.json()["files"]["source"])

            served = client.get("/api/v1/files/demo/source/chapter.txt")
            assert served.status_code == 404

            get_source = client.get("/api/v1/projects/demo/source/chapter.txt")
            assert get_source.status_code == 200
            assert get_source.text == "hello"

            update_source = client.put(
                "/api/v1/projects/demo/source/chapter.txt",
                content="updated",
                headers={"content-type": "text/plain"},
            )
            assert update_source.status_code == 200

            delete_source = client.delete("/api/v1/projects/demo/source/chapter.txt")
            assert delete_source.status_code == 200

            missing = client.get("/api/v1/projects/demo/source/missing.txt")
            assert missing.status_code == 404

    def test_episode_role_upload_registers_an_own_source_episode_at_the_end(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        pm.update_project(
            "demo",
            lambda project: project.update(
                episodes=[
                    {"episode": 4, "title": "已有", "script_file": "scripts/episode_4.json", "source_origin": "none"}
                ],
                episode_id_high_water=4,
            ),
        )

        with client:
            upload = client.post(
                "/api/v1/projects/demo/upload/source?role=episode",
                files={"file": ("第五集.txt", "第五集的原文\r\n第二行".encode(), "text/plain")},
            )

        assert upload.status_code == 200
        assert upload.json()["episode"] == 5
        assert upload.json()["path"] == "source/episode_5.txt"
        project = pm.load_project("demo")
        assert [(e["episode"], e["source_origin"]) for e in project["episodes"]] == [(4, "none"), (5, "own")]
        assert project["whole_source_files"] == []
        episode_file = pm.get_project_path("demo") / "source" / "episode_5.txt"
        assert episode_file.read_text(encoding="utf-8") == "第五集的原文\n第二行"
        summary = ProjectSummaryService(pm).get_project_summary("demo")
        assert [episode.episode for episode in summary.episodes] == [4, 5]

    def test_source_writes_refuse_while_the_project_migration_is_blocked(self, tmp_path, monkeypatch):
        from lib.project.project_migration_failure import MIGRATION_FAILURE_CODE, record_migration_failure

        client, pm = _client(monkeypatch, tmp_path)
        use_project_manager(monkeypatch, pm)
        source_dir = pm.get_project_path("demo") / "source"
        (source_dir / "novel.txt").write_text("旧整本源文", encoding="utf-8")
        record_migration_failure(
            pm.get_project_path("demo"), RuntimeError("step failed"), schema_version=CURRENT_PROJECT_SCHEMA_VERSION
        )
        before = pm.load_project("demo")
        refusal = zh_errors.MESSAGES[MIGRATION_FAILURE_CODE].split("{")[0]

        with client:
            responses = [
                client.post("/api/v1/projects/demo/upload/source", files={"file": ("new.txt", "新文件", "text/plain")}),
                client.post(
                    "/api/v1/projects/demo/upload/source?role=episode",
                    files={"file": ("ep.txt", "一集原文", "text/plain")},
                ),
                client.put(
                    "/api/v1/projects/demo/source/new.txt", content="新文件", headers={"content-type": "text/plain"}
                ),
                client.delete("/api/v1/projects/demo/source/novel.txt"),
            ]

        for resp in responses:
            assert resp.status_code == 409
            assert resp.json()["detail"].startswith(refusal)
        assert pm.load_project("demo") == before
        assert sorted(path.name for path in source_dir.iterdir() if path.is_file()) == ["novel.txt"]

    def test_delete_source_keeps_the_file_when_the_ledger_cannot_be_written(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        source_dir = pm.get_project_path("demo") / "source"
        (source_dir / "novel.txt").write_bytes("整本源文\r\n第二行".encode())
        pm.update_project(
            "demo", lambda project: project.update(whole_source_files=[{"source_file": "source/novel.txt"}])
        )
        project_file = pm.get_project_path("demo") / "project.json"
        fail_project_json_write(monkeypatch, project_file)

        with client:
            resp = client.delete("/api/v1/projects/demo/source/novel.txt")

        assert resp.status_code == 500
        assert (source_dir / "novel.txt").read_bytes() == "整本源文\r\n第二行".encode()
        assert pm.load_project("demo")["whole_source_files"] == [{"source_file": "source/novel.txt"}]

    def test_registered_whole_source_writes_go_through_the_remap(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        source_dir = pm.get_project_path("demo") / "source"
        (source_dir / "a.txt").write_text("甲乙丙丁", encoding="utf-8")
        (source_dir / "b.txt").write_text("戊己庚辛", encoding="utf-8")
        (source_dir / "episode_1.txt").write_text("丙丁戊己", encoding="utf-8")
        crossing = {
            "episode": 1,
            "title": "",
            "script_file": "scripts/episode_1.json",
            "source_origin": "whole_source",
            "source_range": {"source_file": "source/a.txt", "start": 2, "end_file": "source/b.txt", "end": 2},
            "ledger_status": "planned",
        }
        pm.update_project(
            "demo",
            lambda project: project.update(
                whole_source_files=[{"source_file": "source/a.txt"}, {"source_file": "source/b.txt"}],
                episodes=[crossing],
                episode_id_high_water=1,
            ),
        )

        with client:
            inserted = client.post(
                "/api/v1/projects/demo/upload/source?insert_at=1", files={"file": ("插.txt", "插叙", "text/plain")}
            )
            written_before_confirm = (source_dir / "插.txt").exists()
            confirmed = client.post(
                f"/api/v1/projects/demo/upload/source?insert_at=1&revision={inserted.json()['revision']}",
                files={"file": ("插.txt", "插叙", "text/plain")},
            )
            put = client.put(
                "/api/v1/projects/demo/source/b.txt", content="戊己庚辛壬", headers={"content-type": "text/plain"}
            )
            deleted = client.delete("/api/v1/projects/demo/source/a.txt")

        assert (inserted.json()["status"], inserted.json()["success"]) == ("confirmation_required", False)
        assert inserted.json()["impact"]["changed_without_products"] == [1]
        assert written_before_confirm is False
        assert (confirmed.json()["status"], confirmed.json()["filename"]) == ("applied", "插.txt")
        assert (source_dir / "episode_1.txt").read_text(encoding="utf-8") == "丙丁插叙戊己"
        assert put.json()["status"] == "applied"
        assert (deleted.status_code, deleted.json()["status"]) == (200, "confirmation_required")
        assert (source_dir / "a.txt").exists()

    def test_deleting_a_whole_source_file_is_refused_while_a_removed_episode_has_active_tasks(
        self,
        tmp_path,
        monkeypatch,
        active_episode_tasks,
    ):
        client, pm = _client(monkeypatch, tmp_path)
        source_dir = pm.get_project_path("demo") / "source"
        (source_dir / "a.txt").write_text("甲乙丙丁", encoding="utf-8")
        pm.update_project(
            "demo",
            lambda project: project.update(
                whole_source_files=[{"source_file": "source/a.txt"}],
                episodes=[
                    {
                        "episode": 1,
                        "title": "",
                        "script_file": "scripts/episode_1.json",
                        "source_origin": "whole_source",
                        "source_range": {"source_file": "source/a.txt", "start": 0, "end": 4},
                        "ledger_status": "planned",
                    }
                ],
                episode_id_high_water=1,
            ),
        )

        active_episode_tasks["queued"] = [
            {"resource_id": "script_plan", "script_file": None, "payload": {"episode": 1}}
        ]

        with client:
            preview = client.delete("/api/v1/projects/demo/source/a.txt")
            refused = client.delete(f"/api/v1/projects/demo/source/a.txt?revision={preview.json()['revision']}")

        assert preview.json()["impact"]["removed"] == [1]
        assert refused.status_code == 409
        assert (source_dir / "a.txt").exists()
        assert [entry["episode"] for entry in pm.load_project("demo")["episodes"]] == [1]

    def test_source_upload_race_project_deleted_reports_project_not_found(self, tmp_path, monkeypatch):
        client, _ = _client(monkeypatch, tmp_path)

        class _RaceLoader:
            @staticmethod
            def load(*args, **kwargs):
                shutil.rmtree(tmp_path / "projects" / "demo")
                raise FileNotFoundError("/server/projects/demo/source gone")

        monkeypatch.setattr(files, "SourceLoader", _RaceLoader)
        with client:
            resp = client.post(
                "/api/v1/projects/demo/upload/source",
                files={"file": ("chapter.txt", BytesIO(b"hello"), "text/plain")},
            )
            assert resp.status_code == 404
            assert resp.json()["detail"] == zh_errors.MESSAGES["project_not_found"].format(name="demo")

    def test_formal_sheet_upload_registration_failure_restores_file_and_metadata(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        with client:
            first = client.post(
                "/api/v1/projects/demo/upload/character?name=Alice",
                files={"file": ("alice.png", _img_bytes("PNG"), "image/png")},
            )
            assert first.status_code == 200, first.text

            project_dir = pm.get_project_path("demo")
            target = project_dir / first.json()["path"]
            manifest = project_dir / ".arcreel_artifacts.json"
            from tests.factories import read_version_history

            def _durable_state():
                snapshots = sorted(path.name for path in (project_dir / "versions" / "characters").iterdir())
                return (
                    target.read_bytes(),
                    (project_dir / "project.json").read_bytes(),
                    manifest.read_bytes(),
                    read_version_history(project_dir),
                    snapshots,
                )

            before = _durable_state()

            def _fail(*_args, **_kwargs):
                raise RuntimeError("injected manifest failure")

            use_upload_claim_registration(monkeypatch, _fail)
            failed = client.post(
                "/api/v1/projects/demo/upload/character?name=Alice",
                files={"file": ("replacement.png", _img_bytes("PNG", (0, 0, 255)), "image/png")},
            )

            assert failed.status_code == 500
            assert _durable_state() == before

    def test_formal_sheet_upload_rechecks_a_definition_created_before_install(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        name = "Late Arrival"
        project_dir = pm.get_project_path("demo")
        relative_path = f"characters/{name}.png"
        generated = _img_bytes("PNG", (10, 20, 30))
        uploaded = _img_bytes("PNG", (40, 50, 60))
        real_install = pm.install_asset_sheet_bytes
        delegated = False

        def _create_then_install(
            asset_type, project_name, asset_name, sheet_path, content, *, on_commit=None, require_asset=False
        ):
            nonlocal delegated
            assert delegated is False
            delegated = True
            pm.add_character("demo", name, "created while upload was waiting")
            real_install(
                "character",
                "demo",
                name,
                relative_path,
                generated,
                on_commit=lambda _target: register_current_resource_artifact(
                    project_dir,
                    resource_type="characters",
                    resource_id=name,
                ),
            )
            return real_install(
                asset_type,
                project_name,
                asset_name,
                sheet_path,
                content,
                on_commit=on_commit,
                require_asset=require_asset,
            )

        monkeypatch.setattr(pm, "install_asset_sheet_bytes", _create_then_install)

        with client:
            response = client.post(
                f"/api/v1/projects/demo/upload/character?name={name}",
                files={"file": ("late.png", uploaded, "image/png")},
            )

        assert response.status_code == 200, response.text
        assert delegated is True
        assert (project_dir / relative_path).read_bytes() == uploaded
        assert pm.load_project("demo")["characters"][name]["character_sheet"] == relative_path
        key = ArtifactKey.asset_sheet("character", name)
        entry = ProjectArtifactManifestAdapter(project_dir).get_entry(key)
        assert entry is not None
        assert (
            ArtifactCurrencyResolver(project_dir).compare(key, artifact_path=entry.artifact_path).status
            is ArtifactStatus.CURRENT
        )

    def test_bgm_upload_registers_the_track_and_lists_it_for_playback(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        with client:
            upload = client.post(
                "/api/v1/projects/demo/upload/bgm",
                files={"file": ("雨夜.wav", wav_bytes(1.0, tone_hz=330), "audio/wav")},
            )
            assert upload.status_code == 200
            bgm = upload.json()["bgm"]
            assert (bgm["name"], bgm["duration"]) == ("雨夜", 1.0)
            assert bgm["path"] == f"bgm/{bgm['id']}.wav"
            assert 0 < bgm["gain"] < 1

            listed = client.get("/api/v1/projects/demo/bgm")
            assert listed.status_code == 200
            assert listed.json() == {"bgm": [bgm]}

            played = client.get(bgm["url"])
            assert played.status_code == 200
            assert played.content == wav_bytes(1.0, tone_hz=330)
        assert set(pm.load_project("demo")["bgm"]) == {bgm["id"]}

    @pytest.mark.parametrize(
        ("filename", "content", "message_key", "params"),
        [
            ("silence.wav", wav_bytes(1.0), "bgm_silent", {}),
            ("broken.mp3", b"not audio", "invalid_audio_file", {}),
            ("cover.jpg", b"jpeg", "unsupported_audio_type", {"ext": ".jpg", "allowed": ".mp3, .wav, .m4a"}),
        ],
    )
    def test_bgm_upload_refuses_unusable_audio_with_a_localized_reason(
        self, tmp_path, monkeypatch, filename, content, message_key, params
    ):
        client, pm = _client(monkeypatch, tmp_path)
        with client:
            resp = client.post("/api/v1/projects/demo/upload/bgm", files={"file": (filename, content, "audio/wav")})
            assert resp.status_code == 400
            assert resp.json()["detail"] == zh_errors.MESSAGES[message_key].format(**params)
        assert "bgm" not in pm.load_project("demo")

    def test_character_audio_ref_without_name_is_rejected_without_writing_an_orphan(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        with client:
            resp = client.post(
                "/api/v1/projects/demo/upload/character_audio_ref",
                files={"file": ("orphan.wav", wav_bytes(3), "audio/wav")},
            )

            assert resp.status_code == 404
            refs_dir = pm.get_project_path("demo") / "characters" / "refs_audio"
            assert not refs_dir.exists() or not any(refs_dir.iterdir())

    def test_character_audio_ref_rejects_duration_out_of_range(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        with client:
            resp = client.post(
                "/api/v1/projects/demo/upload/character_audio_ref?name=Alice",
                files={"file": ("alice_voice.wav", wav_bytes(1), "audio/wav")},
            )
            assert resp.status_code == 400
            assert resp.json()["detail"] == zh_errors.MESSAGES["audio_duration_out_of_range"].format(
                min_seconds=2, max_seconds=10
            )
            assert pm.load_project("demo")["characters"]["Alice"].get("reference_audio", "") == ""

    def test_character_audio_ref_replace_moves_stale_extension_to_trash(self, tmp_path, monkeypatch):
        """替换参考音频且新旧扩展名不同（wav -> mp3）时旧文件移入回收站并激活新文件。"""
        client, pm = _client(monkeypatch, tmp_path)

        async def _fake_duration(content, suffix):
            return 3.0

        monkeypatch.setattr(files, "probe_audio_duration_seconds", _fake_duration)

        with client:
            for name in ("v1.wav", "v2.mp3"):
                response = client.post(
                    "/api/v1/projects/demo/upload/character_audio_ref?name=Alice",
                    files={"file": (name, b"fake-audio-bytes", "audio/mpeg")},
                )
                assert response.status_code == 200
            project_dir = pm.get_project_path("demo")
            (record,) = project_trash.list_records(project_dir)
            assert record.files == ("characters/refs_audio/Alice.wav",)
            assert not (project_dir / "characters" / "refs_audio" / "Alice.wav").exists()
            assert (project_dir / "characters" / "refs_audio" / "Alice.mp3").exists()
            assert (
                pm.load_project("demo")["characters"]["Alice"]["reference_audio"] == "characters/refs_audio/Alice.mp3"
            )

    def test_delete_character_reference_audio_preserves_file_when_project_commit_fails(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        with client:
            upload = client.post(
                "/api/v1/projects/demo/upload/character_audio_ref?name=Alice",
                files={"file": ("alice_voice.wav", wav_bytes(3), "audio/wav")},
            )
            assert upload.status_code == 200
            project_dir = pm.get_project_path("demo")
            project_file = project_dir / "project.json"
            audio_path = project_dir / "characters" / "refs_audio" / "Alice.wav"
            fail_project_json_write(monkeypatch, project_file)

            resp = client.delete("/api/v1/projects/demo/characters/Alice/reference-audio")
            assert resp.status_code == 500
            assert (
                pm.load_project("demo")["characters"]["Alice"]["reference_audio"] == "characters/refs_audio/Alice.wav"
            )
            assert audio_path.exists()

    @pytest.mark.parametrize("stale_path", ["../../outsider.wav", "project.json"])
    def test_delete_and_replace_character_reference_audio_ignore_outside_refs_audio(
        self, tmp_path, monkeypatch, stale_path
    ):
        """越界或落在 refs_audio 目录外的存量 reference_audio 在删除与替换时均不得删目标文件。"""
        client, pm = _client(monkeypatch, tmp_path)
        outsider = tmp_path / "outsider.wav"
        outsider.write_bytes(b"do-not-delete")
        protected = outsider if stale_path.startswith("..") else pm.get_project_path("demo") / "project.json"
        pm.update_character_reference_audio("demo", "Alice", stale_path)

        async def _fake_duration(content, suffix):
            return 3.0

        monkeypatch.setattr(files, "probe_audio_duration_seconds", _fake_duration)

        with client:
            deleted = client.delete("/api/v1/projects/demo/characters/Alice/reference-audio")
            assert deleted.status_code == 200
            assert protected.exists()
            assert pm.load_project("demo")["characters"]["Alice"].get("reference_audio") == ""

            pm.update_character_reference_audio("demo", "Alice", stale_path)
            replaced = client.post(
                "/api/v1/projects/demo/upload/character_audio_ref?name=Alice",
                files={"file": ("v2.mp3", b"fake-mp3-bytes", "audio/mpeg")},
            )
            assert replaced.status_code == 200
            assert protected.exists()
            assert (
                pm.load_project("demo")["characters"]["Alice"]["reference_audio"] == "characters/refs_audio/Alice.mp3"
            )

    def test_product_ref_upload_preserves_original_bytes(self, tmp_path, monkeypatch):
        """商品原图是保真验收锚点：保存管线保留原件字节，不做阈值压缩/重编码。"""
        client, pm = _client(monkeypatch, tmp_path)

        import os as _os

        image = Image.frombytes("RGB", (1200, 1200), _os.urandom(1200 * 1200 * 3))
        buf = BytesIO()
        image.save(buf, format="PNG")
        original = buf.getvalue()
        assert len(original) > 2 * 1024 * 1024

        with client:
            resp = client.post(
                "/api/v1/projects/demo/upload/product_ref?name=保温杯",
                files={"file": ("photo.png", original, "image/png")},
            )
            assert resp.status_code == 200
            path = resp.json()["path"]
            assert path.startswith("products/refs/")
            assert path.endswith(".png")

            saved = pm.get_project_path("demo") / path
            assert saved.read_bytes() == original

            project = pm.load_project("demo")
            assert project["products"]["保温杯"]["reference_images"] == [path]

    def test_product_ref_multiple_uploads_accumulate(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        with client:
            paths = []
            payloads = [_img_bytes("JPEG", (255, 0, 0)), _img_bytes("JPEG", (0, 255, 0))]
            for fname, raw in zip(("front.jpg", "back.jpg"), payloads, strict=True):
                resp = client.post(
                    "/api/v1/projects/demo/upload/product_ref?name=保温杯",
                    files={"file": (fname, raw, "image/jpeg")},
                )
                assert resp.status_code == 200
                paths.append(resp.json()["path"])

            assert len(set(paths)) == 2
            project = pm.load_project("demo")
            assert project["products"]["保温杯"]["reference_images"] == paths
            project_dir = pm.get_project_path("demo")
            for p, raw in zip(paths, payloads, strict=True):
                assert (project_dir / p).read_bytes() == raw
                served = client.get(f"/api/v1/files/demo/{p}")
                assert served.status_code == 200
                assert served.content == raw

    def test_style_image_endpoints(self, tmp_path, monkeypatch):
        from lib.backends.text_generator import TextGenerator

        client, pm = _client(monkeypatch, tmp_path)
        captured: dict[str, object] = {}
        original_create = TextGenerator.create

        async def capture_create(task_type, project_name=None, *, purpose):
            captured["purpose"] = purpose
            return await original_create(task_type, project_name, purpose=purpose)

        use_text_generator(monkeypatch, capture_create)
        monkeypatch.setattr(_FakeTextBackend, "requests", [])

        project = pm.load_project("demo")
        project["style_template_id"] = "live_premium_drama"
        project["style"] = "画风：真人电视剧风格，精品短剧画风，大师级构图"
        pm.save_project("demo", project)

        with client:
            upload_style = client.post(
                "/api/v1/projects/demo/style-image",
                files={"file": ("style.jpg", _img_bytes("JPEG"), "image/jpeg")},
            )
            assert upload_style.status_code == 200
            assert upload_style.json()["style_description"] == "cinematic, high contrast"
            assert captured["purpose"] is CallPurpose.STYLE_ANALYSIS
            (request,) = _FakeTextBackend.requests
            assert request.prompt == builtin_templates.render("text/style_analysis")
            assert "Do NOT describe the subject matter" in request.prompt
            after = pm.load_project("demo")
            assert after.get("style_image", "").startswith("style_reference")
            assert "style_template_id" not in after
            assert after.get("style", "") == ""

            bad_style_ext = client.post(
                "/api/v1/projects/demo/style-image",
                files={"file": ("style.gif", b"gif", "image/gif")},
            )
            assert bad_style_ext.status_code == 400

    def test_upload_rejects_unsafe_name_for_every_type(self, tmp_path, monkeypatch):
        """name 会被拼进落盘路径：含分隔符 / .. / 控制字符的名字在所有上传类型下都应被 400 拒绝。"""
        client, _ = _client(monkeypatch, tmp_path)

        def _snapshot() -> dict[Path, bytes]:
            return {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

        project_dir = tmp_path / "projects" / "demo"
        for spec in files.UPLOAD_SPECS.values():
            parent = project_dir.joinpath(*spec.subdir).parent
            parent.mkdir(parents=True, exist_ok=True)
            for ext in (".png", ".jpg", ".wav", ".txt"):
                (parent / f"existing{ext}").write_bytes(b"original")

        before = _snapshot()
        unsafe_names = [
            "../existing",
            "../../evil",
            "../../../evil",
            str(tmp_path / "absolute-escape"),
            "sub/dir",
            "back\\slash",
            "..",
            "trailing.",
            "CON",
            "ctrl\x01char",
        ]
        payloads = {
            "character_audio_ref": ("v.wav", wav_bytes(3), "audio/wav"),
            "bgm": ("m.wav", wav_bytes(3), "audio/wav"),
            "source": ("novel.txt", b"chapter one", "text/plain"),
        }
        default_payload = ("x.jpg", _img_bytes("JPEG"), "image/jpeg")

        with client:
            for upload_type in files.UPLOAD_SPECS:
                for unsafe in unsafe_names:
                    resp = client.post(
                        f"/api/v1/projects/demo/upload/{upload_type}",
                        params={"name": unsafe},
                        files={"file": payloads.get(upload_type, default_payload)},
                    )
                    assert resp.status_code == 400, (upload_type, unsafe, resp.status_code)
                    assert resp.json()["detail"] == zh_assets.MESSAGES["asset_invalid_name"].format(name=unsafe)

            assert _snapshot() == before

    def test_upload_spec_host_fields_must_be_paired(self):
        """登记宿主约束却漏配 404 文案时，构造期即失败，而非拒收时取到空翻译 key。"""
        with pytest.raises(ValueError, match=r"host_bucket 与 host_not_found_key 必须成对登记"):
            files.UploadSpec(
                allowed_exts=(".png",),
                subdir=("x",),
                naming="stable_png",
                content_check="validate_image",
                host_bucket="products",
            )
        with pytest.raises(ValueError, match=r"host_bucket 与 host_not_found_key 必须成对登记"):
            files.UploadSpec(
                allowed_exts=(".png",),
                subdir=("x",),
                naming="stable_png",
                content_check="validate_image",
                host_not_found_key="product_not_found",
            )

        with pytest.raises(ValueError, match=r"tracks_stale_audio 必须登记宿主约束"):
            files.UploadSpec(
                allowed_exts=(".wav",),
                subdir=("x",),
                naming="keep_ext",
                content_check="audio",
                tracks_stale_audio=True,
            )

    def test_upload_rejects_oversized_payload_for_any_type(self, tmp_path, monkeypatch):
        """max_bytes 是通用请求体闸门：登记了上限的类型无论 content_check 为何都应拒收超限请求。"""
        client, _ = _client(monkeypatch, tmp_path)
        limit = 1024 * 1024
        monkeypatch.setitem(
            files.UPLOAD_SPECS,
            "prop",
            dataclasses.replace(files.UPLOAD_SPECS["prop"], max_bytes=limit),
        )
        with client:
            resp = client.post(
                "/api/v1/projects/demo/upload/prop",
                params={"name": "道具"},
                files={"file": ("x.jpg", b"\x00" * (limit + 1), "image/jpeg")},
            )
            assert resp.status_code == 400
            assert resp.json()["detail"] == zh_errors.MESSAGES["upload_too_large"].format(max_mb=1)

    def test_cache_control_immutable_with_version_param(self, tmp_path, monkeypatch):
        """带 ?v= 参数时应返回 immutable 缓存头"""
        client, pm = _client(monkeypatch, tmp_path)
        project_path = pm.get_project_path("demo")
        (project_path / "storyboards").mkdir(exist_ok=True)
        (project_path / "storyboards" / "test.png").write_bytes(b"img")

        with client:
            resp = client.get("/api/v1/files/demo/storyboards/test.png?v=1710288000")
            assert resp.status_code == 200
            assert "immutable" in resp.headers.get("cache-control", "")
            assert "max-age=31536000" in resp.headers.get("cache-control", "")

    def test_revalidate_without_version(self, tmp_path, monkeypatch):
        """无 ?v= 参数且非 versions 路径时要求每次再验证；ETag 命中回 304，文件变更后回新内容"""
        client, pm = _client(monkeypatch, tmp_path)
        project_path = pm.get_project_path("demo")
        (project_path / "storyboards").mkdir(exist_ok=True)
        target = project_path / "storyboards" / "test.png"
        target.write_bytes(b"img")
        os.utime(target, (1_700_000_000, 1_700_000_000))

        with client:
            resp = client.get("/api/v1/files/demo/storyboards/test.png")
            assert resp.status_code == 200
            assert resp.headers["cache-control"] == "no-cache"
            etag = resp.headers["etag"]

            revalidated = client.get("/api/v1/files/demo/storyboards/test.png", headers={"If-None-Match": etag})
            assert revalidated.status_code == 304
            assert revalidated.content == b""

            target.write_bytes(b"img-v2")
            os.utime(target, (1_700_000_060, 1_700_000_060))
            changed = client.get("/api/v1/files/demo/storyboards/test.png", headers={"If-None-Match": etag})
            assert changed.status_code == 200
            assert changed.content == b"img-v2"

    def test_range_request_still_partial(self, tmp_path, monkeypatch):
        """视频拖动依赖的 Range 请求仍返回 206"""
        client, pm = _client(monkeypatch, tmp_path)
        project_path = pm.get_project_path("demo")
        (project_path / "videos").mkdir(exist_ok=True)
        (project_path / "videos" / "clip.mp4").write_bytes(b"0123456789")

        with client:
            resp = client.get("/api/v1/files/demo/videos/clip.mp4?v=1", headers={"Range": "bytes=2-5"})
            assert resp.status_code == 206
            assert resp.content == b"2345"

    def test_global_asset_symlink_escape_returns_403(self, tmp_path, monkeypatch):
        """在 global_assets/character/ 里放一个指向外部文件的 symlink,应被 resolve-relative 检查拦截为 403。"""
        import os
        import sys

        if sys.platform == "win32":
            import pytest

            pytest.skip("symlinks require admin on Windows")

        client, pm = _client(monkeypatch, tmp_path)

        outside = tmp_path / "outside.png"
        outside.write_bytes(b"secret")

        global_dir = pm.get_global_assets_root() / "character"
        global_dir.mkdir(parents=True, exist_ok=True)
        link = global_dir / "evil.png"
        os.symlink(outside, link)

        with client:
            r = client.get("/api/v1/global-assets/character/evil.png")
            assert r.status_code == 403


class TestPublicFileRouteServesMediaOnly:
    """公开文件路由只放行媒体目录内的媒体扩展名文件，其余与文件不存在同形返回 404。"""

    @pytest.mark.parametrize(
        "rel_path",
        [
            "storyboards/scene_E1S01.png",
            "end_frames/scene_E1S01.png",
            "videos/scene_E1S01.mp4",
            "renders/episode_1/tl-0000abcd/final_cut.without_narration.no_subtitles.mp4",
            "reference_videos/E1U1.mp4",
            "reference_videos/thumbnails/E1U1.jpg",
            "thumbnails/scene_E1S01.jpg",
            "characters/Alice.png",
            "characters/refs/Alice.webp",
            "characters/refs_audio/Alice.mp3",
            "characters/derivatives/Alice/young.png",
            "scenes/酒馆.jpeg",
            "props/玉佩.png",
            "products/refs/cup_1.jpg",
            "grids/grid_1.png",
            "audio/segment_E1S01.wav",
            "versions/storyboards/scene_E1S01_v1_20260101T000000.png",
            "versions/audio/segment_E1S01_v2_20260101T000000.wav",
            "style_reference.png",
        ],
    )
    def test_media_file_is_served_with_nosniff(self, tmp_path, monkeypatch, rel_path):
        client, pm = _client(monkeypatch, tmp_path)
        target = pm.get_project_path("demo") / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"media-bytes")

        with client:
            resp = client.get(f"/api/v1/files/demo/{rel_path}")
        assert resp.status_code == 200
        assert resp.content == b"media-bytes"
        assert resp.headers["x-content-type-options"] == "nosniff"

    @pytest.mark.parametrize(
        "rel_path",
        [
            "project.json",
            "scripts/episode_1.json",
            "source/chapter.txt",
            "drafts/episode_1/step1_segments.md",
            "subtitles/episode_1/segments.json",
            "output/final.mp4",
            "renders/episode_1/tl-0000abcd/.final_cut.abcd.partial.mp4",
            "renders/episode_1/tl-0000abcd/.final_cut.abcd.work/segment_0000.mp4",
            "renders/episode_1/tl-0000abcd/final_cut.render.json",
            "renders/episode_1/tl-0000abcd/jianying_draft.without_narration.zip",
            "renders/episode_1/tl-0000abcd/.jianying_draft.with_narration.abcd.partial.zip",
            "renders/episode_1/tl-0000abcd/.jianying_draft.with_narration.abcd.work/c1.png",
            "renders/episode_1/tl-0000abcd/jianying_draft.with_narration.render.json",
            "versions/versions.json",
            "grids/grid_1.json",
            "storyboards/page.html",
            "storyboards/page.htm",
            "characters/icon.svg",
            "videos/meta.xml",
            "audio/notes.txt",
            "thumbnails/app.js",
            "versions/scripts/episode_1.png",
            "versions/scene_E1S01.png",
            "style_reference.svg",
            "style_reference.mp4",
            "STYLE_REFERENCE.png",
            "Storyboards/scene_E1S01.png",
            "videos/scene_E1S01.webm",
            "cover.png",
            ".claude/settings.json",
        ],
    )
    def test_non_media_file_returns_404(self, tmp_path, monkeypatch, rel_path):
        client, pm = _client(monkeypatch, tmp_path)
        target = pm.get_project_path("demo") / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"content")

        with client:
            resp = client.get(f"/api/v1/files/demo/{rel_path}")
        assert resp.status_code == 404
        assert b"content" not in resp.content

    def test_media_named_symlink_to_non_media_file_returns_404(self, tmp_path, monkeypatch):
        if sys.platform == "win32":
            pytest.skip("symlinks require admin on Windows")
        client, pm = _client(monkeypatch, tmp_path)
        project_dir = pm.get_project_path("demo")
        link = project_dir / "storyboards" / "scene_E1S01.png"
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(project_dir / "project.json", link)

        with client:
            resp = client.get("/api/v1/files/demo/storyboards/scene_E1S01.png")
        assert resp.status_code == 404


def _write_png(path: Path, size: tuple[int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (255, 0, 0)).save(path, format="PNG")
    return path


class TestServeProjectFileThumbnails:
    """公开文件路由的 ?w= 缩略图：WebP、档位吸附、小图回原图、非图片忽略，白名单与缓存头不变。"""

    def test_thumbnail_etag_differs_from_original_and_revalidates_to_304(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        _write_png(pm.get_project_path("demo") / "storyboards" / "a.png", (1600, 800))

        with client:
            original = client.get("/api/v1/files/demo/storyboards/a.png")
            thumb = client.get("/api/v1/files/demo/storyboards/a.png?w=320")
            assert thumb.headers["cache-control"] == "no-cache"
            assert thumb.headers["etag"] != original.headers["etag"]
            assert thumb.headers["content-length"] == str(len(thumb.content))

            revalidated = client.get(
                "/api/v1/files/demo/storyboards/a.png?w=320", headers={"If-None-Match": thumb.headers["etag"]}
            )
            assert revalidated.status_code == 304
            assert revalidated.content == b""

            mismatched = client.get(
                "/api/v1/files/demo/storyboards/a.png?w=320", headers={"If-None-Match": original.headers["etag"]}
            )
            assert mismatched.status_code == 200

    def test_source_change_produces_a_new_thumbnail(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        source = _write_png(pm.get_project_path("demo") / "storyboards" / "a.png", (1600, 800))
        os.utime(source, (1_700_000_000, 1_700_000_000))

        with client:
            first = client.get("/api/v1/files/demo/storyboards/a.png?w=320")
            _write_png(source, (1600, 1600))
            os.utime(source, (1_700_000_060, 1_700_000_060))
            second = client.get(
                "/api/v1/files/demo/storyboards/a.png?w=320", headers={"If-None-Match": first.headers["etag"]}
            )

        assert second.status_code == 200
        with Image.open(BytesIO(second.content)) as thumbnail:
            assert thumbnail.size == (320, 320)

    def test_source_replaced_while_thumbnailing_falls_back_to_the_current_original(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        source = _write_png(pm.get_project_path("demo") / "storyboards" / "a.png", (1600, 800))
        os.utime(source, (1_700_000_000, 1_700_000_000))

        real_open = Image.open
        replaced: list[bool] = []

        def _replaced_while_decoding(fp, *args, **kwargs):
            if not replaced and Path(fp) == source:
                replaced.append(True)
                _write_png(source, (2400, 1800))
                os.utime(source, (1_700_000_060, 1_700_000_060))
            return real_open(fp, *args, **kwargs)

        monkeypatch.setattr(Image, "open", _replaced_while_decoding)

        with client:
            resp = client.get("/api/v1/files/demo/storyboards/a.png?w=320")
            current = client.get("/api/v1/files/demo/storyboards/a.png")

        assert resp.status_code == 200
        assert resp.content == source.read_bytes()
        assert resp.headers["content-length"] == str(len(resp.content))
        assert resp.headers["etag"] == current.headers["etag"]

    def test_traversal_with_width_is_still_forbidden(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        _write_png(tmp_path / "projects" / "outside.png", (1600, 800))

        with client:
            resp = client.get("/api/v1/files/demo/%2E%2E/outside.png?w=320")

        assert resp.status_code == 403
        assert not pm.layout.image_thumbnail_cache_dir.exists()


def _upload_source(client, project_name: str, filename: str, content: bytes, on_conflict: str | None = None):
    url = f"/api/v1/projects/{project_name}/upload/source"
    if on_conflict:
        url += f"?on_conflict={on_conflict}"
    return client.post(
        url,
        files={"file": (filename, BytesIO(content), "application/octet-stream")},
    )


class TestSourceMultiFormatUpload:
    def test_upload_source_utf8_and_gbk_normalization_and_listing(self, tmp_path, monkeypatch):
        client, _ = _client(monkeypatch, tmp_path)
        with client:
            utf8 = _upload_source(client, "demo", "novel.txt", "纯 UTF-8".encode())
            assert utf8.status_code == 200, utf8.text
            assert (utf8.json()["normalized"], utf8.json()["used_encoding"], utf8.json()["original_kept"]) == (
                True,
                "utf-8",
                False,
            )

            gbk = _upload_source(client, "demo", "old.txt", ("第一章\n" * 30).encode("gbk"))
            assert gbk.status_code == 200, gbk.text
            assert gbk.json()["normalized"] is True
            assert gbk.json()["used_encoding"]
            assert gbk.json()["used_encoding"].lower() != "utf-8"
            assert gbk.json()["original_kept"] is True

            source = client.get("/api/v1/projects/demo/files").json()["files"]["source"]
            by_name = {entry["name"]: entry for entry in source}
            assert by_name["novel.txt"]["raw_filename"] is None
            assert by_name["old.txt"]["raw_filename"] == "old.txt"

    def test_replacing_a_source_file_moves_the_old_file_and_raw_to_trash(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        project_dir = pm.get_project_path("demo")
        with client:
            _upload_source(client, "demo", "old.txt", ("旧章\n" * 30).encode("gbk"))
            resp = _upload_source(client, "demo", "old.txt", "新内容".encode(), on_conflict="replace")
            assert resp.status_code == 200, resp.text
        assert (project_dir / "source/old.txt").read_text(encoding="utf-8") == "新内容"
        assert not (project_dir / "source/raw/old.txt").exists()
        (record,) = project_trash.list_records(project_dir)
        assert sorted(record.files) == ["source/old.txt", "source/raw/old.txt"]

        result = project_trash.restore(project_dir, record.id)
        assert sorted(item.path for item in result.restored) == ["source/old (1).txt", "source/raw/old (1).txt"]
        assert (project_dir / "source/old.txt").read_text(encoding="utf-8") == "新内容"

    def test_failed_replace_of_an_unregistered_file_keeps_the_old_file(self, tmp_path, monkeypatch):
        client, pm = _client(monkeypatch, tmp_path)
        project_dir = pm.get_project_path("demo")
        (project_dir / "source/raw").mkdir(parents=True)
        (project_dir / "source/extra.txt").write_text("旧内容", encoding="utf-8")
        (project_dir / "source/raw/extra.docx").write_bytes(b"docx")
        fail_project_json_write(monkeypatch, project_dir / "project.json")
        with (
            TestClient(client.app, raise_server_exceptions=True) as raising_client,
            pytest.raises(OSError, match="injected project write failure"),
        ):
            _upload_source(raising_client, "demo", "extra.txt", "新内容".encode(), on_conflict="replace")
        assert (project_dir / "source/extra.txt").read_text(encoding="utf-8") == "旧内容"
        assert (project_dir / "source/raw/extra.docx").read_bytes() == b"docx"
        assert project_trash.list_records(project_dir) == []


class TestStyleImageDomainErrors:
    """风格图上传的领域错误映射（400 vision / 422 reasoning / 后端 ValueError 不降级为 400）。"""

    def test_upload_style_image_backend_value_error_maps_to_500_not_leaked(self, tmp_path, monkeypatch):
        """非 vision 校验的后端构造 ValueError（如凭证文件路径缺失 project_id）不得原样透出为 400。"""
        sentinel = "/secret/vertex_keys/service-account-9f8e.json"

        async def _raise_backend_error(*args, **kwargs):
            raise ValueError(f"凭证文件 {sentinel} 中未找到 project_id")

        client, _ = _client(monkeypatch, tmp_path)
        monkeypatch.setattr("lib.backends.text_generator.resolve_and_assemble_text", _raise_backend_error)
        with client:
            resp = client.post(
                "/api/v1/projects/demo/style-image",
                files={"file": ("style.jpg", _img_bytes("JPEG"), "image/jpeg")},
            )
        assert resp.status_code == 500
        assert sentinel not in resp.text
