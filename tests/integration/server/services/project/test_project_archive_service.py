import asyncio
import hashlib
import json
import re
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread

import pytest

from lib.artifacts.artifact_activation import (
    ArtifactCurrencyResolver,
    stage_preserved_artifact_claims,
    take_migrated_artifact_claims,
)
from lib.artifacts.artifact_currency import read_artifact_content_digest
from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactBasis,
    ArtifactBasisDescriptor,
    ArtifactKey,
    ArtifactManifestArchiveSnapshot,
    ArtifactManifestEntry,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.rendered_artifact import commit_rendered_artifact
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.artifacts.version_manager import VersionManager
from lib.bgm.library import bgm_key
from lib.bgm.service import BgmLibraryService
from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.final_cut.basis import FinalCutVariant, final_cut_artifact_path, final_cut_key
from lib.i18n import _
from lib.infra.validation_messages import default_translate
from lib.jianying_draft.basis import jianying_draft_artifact_path, jianying_draft_key
from lib.project import deleted_projects, project_trash
from lib.project.asset_derivatives import derivative_artifact_key
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_report import load_migration_report
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.revision_store import RevisionStore
from lib.speech.narration_delivery import TtsSynthesisSettings, build_narration_audio_basis_from_canonical_text
from server.services.project import project_archive as project_archive_module
from server.services.project.project_archive import (
    ARCHIVE_MANIFEST_NAME,
    ProjectArchiveService,
    ProjectArchiveValidationError,
)
from tests.factories import activate_project_manifest, wav_bytes
from tests.integration.server.services.project.archive_support import write_bytes as _write_bytes
from tests.integration.server.services.project.archive_support import write_json as _write_json


class _RetireRecorder:
    """记下覆盖导入收尾的项目目录名，可在目录替换之后模拟提交失败。数据库那一半由导入路由的测试覆盖。"""

    def __init__(self, *, fail_after_replace: bool = False) -> None:
        self.retired: list[str] = []
        self._fail_after_replace = fail_after_replace

    @contextmanager
    def __call__(self, project_dir: Path) -> Generator[str]:
        self.retired.append(project_dir.name)
        yield f"{project_dir.name}#deleted-20261025T000000Z"
        if self._fail_after_replace:
            raise RuntimeError("commit failed")


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _build_episode_payload(*, video_uri: str | None = None) -> dict:
    return {
        "episode": 1,
        "title": "第一集",
        "content_mode": "narration",
        "duration_seconds": 4,
        "summary": "",
        "novel": {
            "title": "Demo",
            "chapter": "第一章",
        },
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
                    "video_uri": video_uri,
                    "status": "completed",
                },
            }
        ],
    }


def _create_project(
    pm: ProjectManager,
    *,
    name: str = "demo",
    title: str = "Demo",
    style: str = "水墨风格，淡彩",
    video_uri: str | None = None,
) -> Path:
    pm.create_project(name)
    pm.create_project_metadata(name, title, style, "narration")

    project_dir = pm.get_project_path(name)
    project = pm.load_project(name)
    project["style_image"] = "style_reference.png"
    project["characters"] = {
        "Hero": {
            "description": "Lead",
            "character_sheet": "characters/Hero.png",
            "reference_image": "characters/refs/Hero.png",
        }
    }
    project["props"] = {
        "Key": {
            "description": "Important prop",
            "prop_sheet": "props/Key.png",
        }
    }
    project["episodes"] = [
        {
            "episode": 1,
            "title": "第一集",
            "script_file": "scripts/episode_1.json",
        }
    ]
    pm.save_project(name, project)

    _write_text(project_dir / "source" / "chapter.txt", "source")
    _write_text(project_dir / "drafts" / "episode_1" / "script_plan_segments.md", "draft")
    (project_dir / "drafts" / "episode_2").mkdir(parents=True, exist_ok=True)
    _write_bytes(project_dir / "style_reference.png", b"png")
    _write_bytes(project_dir / "characters" / "Hero.png", b"png")
    _write_bytes(project_dir / "characters" / "refs" / "Hero.png", b"png")
    _write_bytes(project_dir / "props" / "Key.png", b"png")
    _write_bytes(project_dir / "storyboards" / "scene_E1S01.png", b"png")
    _write_bytes(project_dir / "videos" / "scene_E1S01.mp4", b"mp4")
    _write_bytes(project_dir / "output" / "final.mp4", b"mp4")
    _write_bytes(project_dir / "versions" / "storyboards" / "E1S01_v1.png", b"png")
    _write_json(
        project_dir / "scripts" / "episode_1.json",
        _build_episode_payload(video_uri=video_uri),
    )

    _write_text(project_dir / ".DS_Store", "hidden")
    _write_text(project_dir / ".hidden" / "secret.txt", "hidden")
    return project_dir


def _create_current_project(pm: ProjectManager) -> Path:
    project_dir = _create_project(pm)
    project = pm.load_project("demo")
    project["schema_version"] = CURRENT_PROJECT_SCHEMA_VERSION
    _write_json(project_dir / "project.json", project)
    return project_dir


def _add_agent_runtime_symlinks(project_dir: Path) -> None:
    """Simulate legacy production layout: create agent_runtime_profile and symlinks.

    ``create_project`` 会把 ``.claude`` / ``CLAUDE.md`` 物化为真目录/真文件 + 写
    manifest，与本 helper 要测的"旧 symlink 部署遗留"场景冲突。这里先清理 dest 再
    symlink 模拟老版本 docker volume 持久化下来的旧项目目录形态。
    """
    project_root = project_dir.parent.parent
    profile_claude = project_root / "agent_runtime_profile" / ".claude"
    profile_claude.mkdir(parents=True, exist_ok=True)
    (profile_claude / "settings.json").write_text("{}", encoding="utf-8")
    profile_md = project_root / "agent_runtime_profile" / "CLAUDE.md"
    profile_md.write_text("# Agent Runtime", encoding="utf-8")

    if (project_dir / ".claude").exists() or (project_dir / ".claude").is_symlink():
        if (project_dir / ".claude").is_symlink() or (project_dir / ".claude").is_file():
            (project_dir / ".claude").unlink()
        else:
            shutil.rmtree(project_dir / ".claude")
    if (project_dir / "CLAUDE.md").exists() or (project_dir / "CLAUDE.md").is_symlink():
        (project_dir / "CLAUDE.md").unlink()
    manifest_path = project_dir / ".arcreel_profile_manifest.json"
    if manifest_path.exists() or manifest_path.is_symlink():
        manifest_path.unlink()

    (project_dir / ".claude").symlink_to(Path("../../agent_runtime_profile/.claude"))
    (project_dir / "CLAUDE.md").symlink_to(Path("../../agent_runtime_profile/CLAUDE.md"))


def _make_manual_zip(project_dir: Path, zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        manager = VersionManager(project_dir)
        if manager.sqlite.is_enabled() and not manager.versions_file.exists():
            with tempfile.TemporaryDirectory() as temp:
                exchange = Path(temp) / "versions.json"
                manager.sqlite.export_json(exchange)
                archive.write(exchange, arcname="versions/versions.json")
        for item in sorted(project_dir.rglob("*")):
            if item == manager.sqlite.path:
                continue
            relative = item.relative_to(project_dir)
            if item.is_dir():
                info = zipfile.ZipInfo(relative.as_posix().rstrip("/") + "/")
                archive.writestr(info, b"")
            else:
                archive.write(item, arcname=relative.as_posix())


def _stage_legacy_narration_archive(pm: ProjectManager, project_dir: Path, archive_path: Path) -> None:
    """把 demo 项目改写成需要自动修复的旧格式，并打包成归档（原目录随之移除）。"""

    project = pm.load_project("demo")
    project["characters"] = {}
    pm.save_project("demo", project)

    source_dir = project_dir / "source"
    (source_dir / "chapter.txt").unlink()
    _write_text(source_dir / "1-7-0227.txt", "source")

    _write_json(
        project_dir / "versions" / "versions.json",
        {
            "videos": {
                "E1S01_1": {
                    "current_version": 1,
                    "versions": [
                        {
                            "version": 1,
                            "file": "versions/videos/E1S01_1_v1.mp4",
                            "prompt": "vp1",
                            "created_at": "2024-01-01",
                        }
                    ],
                }
            }
        },
    )
    _write_bytes(project_dir / "versions" / "videos" / "E1S01_1_v1.mp4", b"mp4-v1")

    _write_json(
        project_dir / "scripts" / "episode_1.json",
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "novel": {
                "title": "Demo",
                "chapter": "第一章",
                "source_file": "source/1-7-0227.txt",
            },
            "segments": [
                {
                    "segment_id": "E1S01_1",
                    "duration_seconds": 4,
                    "novel_text": "原文",
                    "characters_in_segment": ["Ghost"],
                    "image_prompt": "img",
                    "video_prompt": "vid",
                    "generated_assets": {
                        "storyboard_image": "storyboards/scene_E1S01.png",
                        "video_clip": "versions/videos/E1S01_1_v9.mp4",
                        "video_uri": None,
                        "status": "completed",
                    },
                }
            ],
        },
    )

    _make_manual_zip(project_dir, archive_path)
    shutil.rmtree(project_dir)


class TestProjectArchiveService:
    def test_export_includes_full_snapshot_and_empty_dirs(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        VersionManager(project_dir).add_version(
            "storyboards", "E1S01", "sqlite-storyboard", source_file=project_dir / "storyboards/scene_E1S01.png"
        )
        service = ProjectArchiveService(pm)

        def reject_bulk_read(*args):
            pytest.fail("export must stream history by resource")

        _write_text(project_dir / "versions/versions.json.bak.v20-1", "old")
        _write_text(project_dir / "versions/versions.json", "invalid stale history")
        _write_text(project_dir / "source/history.sqlite3-notes.txt", "notes")
        monkeypatch.setattr(SQLiteHistory, "snapshot", reject_bulk_read)
        archive_path, download_name = service.export_project("demo")
        assert download_name.startswith("demo-")
        assert download_name.endswith(".zip")

        with zipfile.ZipFile(archive_path) as archive:
            names = set(archive.namelist())
            assert f"demo/{ARCHIVE_MANIFEST_NAME}" in names
            history = json.loads(archive.read("demo/versions/versions.json"))
            (entry,) = history["storyboards"]["E1S01"]["versions"]
            assert entry["prompt"] == "sqlite-storyboard"
            assert archive.read("demo/source/history.sqlite3-notes.txt") == b"notes"
            assert not any(
                "demo/versions/history.sqlite3" in name or ".bak.v" in name or ".history-undo" in name for name in names
            )
            assert "demo/project.json" in names
            assert "demo/source/chapter.txt" in names
            assert "demo/scripts/episode_1.json" in names
            assert "demo/drafts/episode_1/script_plan_segments.md" in names
            assert "demo/drafts/episode_2/" in names
            assert "demo/characters/Hero.png" in names
            assert "demo/characters/refs/Hero.png" in names
            assert "demo/props/Key.png" in names
            assert "demo/storyboards/scene_E1S01.png" in names
            assert "demo/videos/scene_E1S01.mp4" in names
            assert "demo/output/final.mp4" in names
            assert "demo/versions/storyboards/E1S01_v1.png" in names
            assert "demo/style_reference.png" in names
            assert "demo/.DS_Store" not in names
            assert "demo/.hidden/secret.txt" not in names

    @pytest.mark.parametrize("scope", ["full", "current"])
    async def test_edit_timelines_round_trip_through_archive(self, tmp_path, scope):
        """剪辑时间线是正式内容：随归档导出，导入后原样可读。"""
        pm = ProjectManager(tmp_path / "projects")
        _create_project(pm)
        timelines = EditTimelineService(pm)
        created = await timelines.create_from_script(
            "demo", episode=1, name="完整版", author=RevisionAuthor(kind="creator")
        )
        service = ProjectArchiveService(pm)

        archive_path, _ = service.export_project("demo", scope=scope)
        shutil.rmtree(pm.get_project_path("demo"))
        service.import_project_archive(archive_path, uploaded_filename="demo.zip")

        imported = await timelines.read("demo", created.timeline.id)
        assert imported == created

    @pytest.mark.parametrize("scope", ["full", "current"])
    async def test_uploaded_bgm_round_trips_through_archive_with_a_current_claim(self, tmp_path, scope):
        """BGM 是按字节登记的项目级产物：文件、登记与产物清单条目都随归档往返，导入后仍是 current。"""
        pm = ProjectManager(tmp_path / "projects")
        _create_project(pm)
        track = await BgmLibraryService(pm).upload("demo", filename="主题曲.wav", content=wav_bytes(1.0, tone_hz=330))
        service = ProjectArchiveService(pm)

        archive_path, _ = service.export_project("demo", scope=scope)
        with zipfile.ZipFile(archive_path) as archive:
            assert f"demo/{track.file}" in set(archive.namelist())
        shutil.rmtree(pm.get_project_path("demo"))
        service.import_project_archive(archive_path, uploaded_filename="demo.zip")

        assert await BgmLibraryService(pm).list("demo") == (track,)
        project_dir = pm.get_project_path("demo")
        resolver = ArtifactCurrencyResolver(project_dir)
        assert resolver.compare(bgm_key(track.id), artifact_path=track.file).status is ArtifactStatus.CURRENT

    async def test_rendered_artifacts_stay_out_of_the_archive_and_read_missing_after_import(self, tmp_path):
        """成片与剪映草稿可随时重新渲染：文件与清单条目都不进归档，导出不报未知条目，导入后这些身份读 missing。"""
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        created = await EditTimelineService(pm).create_from_script(
            "demo", episode=1, name="完整版", author=RevisionAuthor(kind="creator")
        )
        timeline_id = created.timeline.id
        rendered = {
            final_cut_key(1, timeline_id, FinalCutVariant()): final_cut_artifact_path(
                1, timeline_id, FinalCutVariant()
            ),
            jianying_draft_key(1, timeline_id, "with_narration"): jianying_draft_artifact_path(
                1, timeline_id, "with_narration"
            ),
        }

        async def render(output: Path, _workspace: Path) -> None:
            await asyncio.to_thread(output.write_bytes, b"rendered")

        async def accept(_output: Path) -> None:
            return None

        for key, artifact_path in rendered.items():
            await commit_rendered_artifact(
                project_dir,
                key=key,
                artifact_path=artifact_path,
                basis=ArtifactBasis.build("test/rendered", kind_version=1, inputs={"timeline_id": timeline_id}),
                render=render,
                accept=accept,
            )
            assert ProjectArtifactManifestAdapter(project_dir).get_entry(key) is not None
        service = ProjectArchiveService(pm)

        archive_path, _diagnostics = service.export_project("demo")
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            archive_manifest = json.loads(archive.read(f"demo/{ARCHIVE_MANIFEST_NAME}"))
        shutil.rmtree(project_dir)
        service.import_project_archive(archive_path, uploaded_filename="demo.zip")

        assert not [name for name in names if name.startswith("demo/renders")]
        assert not {key.encode() for key in rendered} & set(archive_manifest["artifact_manifest"]["entries"])
        assert "renders" not in archive_manifest["pass_through_entries"]
        assert "renders" not in json.dumps(archive_manifest["export_diagnostics"], ensure_ascii=False)
        assert not (pm.get_project_path("demo") / "renders").exists()
        imported = ProjectArtifactManifestAdapter(pm.get_project_path("demo"))
        assert all(imported.get_entry(key) is None for key in rendered)

    def test_export_excludes_agent_runtime_symlinks(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        _add_agent_runtime_symlinks(project_dir)

        assert (project_dir / ".claude").is_symlink()
        assert (project_dir / "CLAUDE.md").is_symlink()

        service = ProjectArchiveService(pm)
        archive_path, _ = service.export_project("demo")

        with zipfile.ZipFile(archive_path) as archive:
            names = set(archive.namelist())
            assert not any(".claude" in n for n in names)
            assert not any("CLAUDE.md" in n for n in names)
            assert "demo/project.json" in names
            assert "demo/source/chapter.txt" in names

    def test_import_official_export_round_trip(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_current_project(pm)
        (project_dir / MANIFEST_FILENAME).unlink(missing_ok=True)
        activate_project_manifest(project_dir)
        original = pm.load_script("demo", "episode_1.json")
        with pm.locked_script("demo", "episode_1.json") as script:
            script["segments"][0]["novel_text"] = "改写"
        history = RevisionStore(project_dir, "script", "1").history()
        startup_manifest = json.loads((project_dir / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        service = ProjectArchiveService(pm)

        archive_path, _ = service.export_project("demo")
        with zipfile.ZipFile(archive_path) as archive:
            assert not any(name.endswith(f"/{MANIFEST_FILENAME}") for name in archive.namelist())
        shutil.rmtree(pm.get_project_path("demo"))

        result = service.import_project_archive(
            archive_path,
            uploaded_filename="demo.zip",
        )

        assert result.project_name == "demo"
        assert result.conflict_resolution == "none"
        assert (pm.get_project_path("demo") / "videos" / "scene_E1S01.mp4").exists()
        assert (pm.get_project_path("demo") / "drafts" / "episode_2").is_dir()
        imported_manifest = json.loads((pm.get_project_path("demo") / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        revisions = RevisionStore(pm.get_project_path("demo"), "script", "1")
        assert revisions.history() == history
        assert revisions.read(1).content == original
        assert imported_manifest == startup_manifest

    @pytest.mark.parametrize("artifact", ["characters/Hero.png", "scripts/episode_1.json"])
    def test_import_rejects_official_manifest_claim_when_formal_bytes_were_replaced(self, tmp_path, artifact):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_current_project(pm)
        activate_project_manifest(project_dir)

        service = ProjectArchiveService(pm)
        archive_path, _ = service.export_project("demo")
        tampered_path = tmp_path / "tampered.zip"

        def _tamper(name: str, content: bytes) -> bytes:
            if name != f"demo/{artifact}":
                return content
            if not artifact.endswith(".json"):
                return b"replaced-formal-bytes"
            # Even an output-only change must invalidate an archived script's byte digest.
            script = json.loads(content)
            script["segments"][0]["generated_assets"]["status"] = "pending"
            return json.dumps(script).encode()

        self._rewrite_archive(archive_path, tampered_path, rewrite=_tamper)
        shutil.rmtree(project_dir)

        with pytest.raises(ProjectArchiveValidationError) as exc_info:
            service.import_project_archive(tampered_path, uploaded_filename="tampered.zip")

        assert any(item.code == "artifact_activation_failed" for item in exc_info.value.diagnostics.blocking)
        assert not (pm.projects_dir / "demo").exists()

    @staticmethod
    def _rewrite_archive(source_path: Path, target_path: Path, *, rewrite) -> None:
        """按成员名逐个改写归档内容，其余成员原样复制。"""
        with (
            zipfile.ZipFile(source_path) as source,
            zipfile.ZipFile(target_path, "w", compression=zipfile.ZIP_DEFLATED) as target,
        ):
            for member in source.infolist():
                target.writestr(member, rewrite(member.filename, source.read(member)))

    def test_official_round_trip_preserves_a_stale_asset_claim(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_current_project(pm)
        activate_project_manifest(project_dir)

        key = ArtifactKey.asset_sheet("character", "Hero")
        before = ProjectArtifactManifestAdapter(project_dir).get_entry(key)
        assert before is not None
        project = pm.load_project("demo")
        project["characters"]["Hero"]["description"] = "Changed after generation"
        _write_json(project_dir / "project.json", project)
        assert (
            ArtifactCurrencyResolver(project_dir).compare(key, artifact_path="characters/Hero.png").status
            is ArtifactStatus.STALE
        )

        archive_path, _ = ProjectArchiveService(pm).export_project("demo")
        with zipfile.ZipFile(archive_path) as archive:
            archive_manifest = json.loads(archive.read(f"demo/{ARCHIVE_MANIFEST_NAME}"))
            assert archive_manifest["artifact_manifest"]["entries"][key.encode()]["basis_digest"] == before.basis_digest
            assert not any(name.endswith(f"/{MANIFEST_FILENAME}") for name in archive.namelist())
        shutil.rmtree(project_dir)

        ProjectArchiveService(pm).import_project_archive(archive_path, uploaded_filename="demo.zip")

        imported_dir = pm.get_project_path("demo")
        assert ProjectArtifactManifestAdapter(imported_dir).get_entry(key) == before
        assert (
            ArtifactCurrencyResolver(imported_dir).compare(key, artifact_path="characters/Hero.png").status
            is ArtifactStatus.STALE
        )

    def test_official_round_trip_preserves_a_stale_script_claim(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_current_project(pm)
        _write_text(project_dir / "source" / "episode_1.txt", "原文")
        activate_project_manifest(project_dir)

        key = ArtifactKey.episode_script(1)
        before = ProjectArtifactManifestAdapter(project_dir).get_entry(key)
        assert before is not None
        assert (
            ArtifactCurrencyResolver(project_dir).compare(key, artifact_path="scripts/episode_1.json").status
            is ArtifactStatus.CURRENT
        )
        project = pm.load_project("demo")
        project["overview"] = {"synopsis": "改写后的项目概述"}
        _write_json(project_dir / "project.json", project)
        assert (
            ArtifactCurrencyResolver(project_dir).compare(key, artifact_path="scripts/episode_1.json").status
            is ArtifactStatus.STALE
        )
        archive_path, _ = ProjectArchiveService(pm).export_project("demo")
        with zipfile.ZipFile(archive_path) as archive:
            archive_manifest = json.loads(archive.read(f"demo/{ARCHIVE_MANIFEST_NAME}"))
            entry = archive_manifest["artifact_manifest"]["entries"][key.encode()]
            content_digest = hashlib.sha256(archive.read(f"demo/{before.artifact_path}")).hexdigest()
            assert entry == {
                "artifact_path": before.artifact_path,
                "basis_digest": before.basis_digest,
                "content_digest": content_digest,
            }
        shutil.rmtree(project_dir)

        ProjectArchiveService(pm).import_project_archive(archive_path, uploaded_filename="demo.zip")

        imported_dir = pm.get_project_path("demo")
        assert ProjectArtifactManifestAdapter(imported_dir).get_entry(key) == before
        assert (
            ArtifactCurrencyResolver(imported_dir).compare(key, artifact_path="scripts/episode_1.json").status
            is ArtifactStatus.STALE
        )

    def test_export_waits_for_a_formal_commit_before_snapshotting(self, tmp_path, monkeypatch):
        import server.services.project.archive.export_pipeline as export_pipeline_module

        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_current_project(pm)
        activate_project_manifest(project_dir)

        key = ArtifactKey.asset_sheet("character", "Hero")
        artifact_path = project_dir / "characters" / "Hero.png"
        history = VersionManager(project_dir).sqlite
        adapter = ProjectArtifactManifestAdapter(project_dir)
        service = ProjectArchiveService(pm)
        formal_midpoint = Event()
        release_formal_commit = Event()
        copied_while_formal_commit_was_open = Event()
        failures: list[BaseException] = []
        archive_result: list[Path] = []

        original_copystat = export_pipeline_module.shutil.copystat

        def _observe_copystat(src, dst, *, follow_symlinks=True):
            if formal_midpoint.is_set() and not release_formal_commit.is_set():
                copied_while_formal_commit_was_open.set()
            return original_copystat(src, dst, follow_symlinks=follow_symlinks)

        def _formal_commit() -> None:
            try:
                with project_metadata_lock(project_dir):
                    artifact_path.write_bytes(b"new-formal-bytes")
                    batch = history.resources([("characters", "Hero")])
                    batch["characters"] = {"Hero": {"current_version": 2, "versions": []}}
                    history.save(batch)
                    formal_midpoint.set()
                    if not release_formal_commit.wait(timeout=5):
                        raise TimeoutError("archive did not finish observing the held formal commit")
                    adapter.put_entry(
                        key,
                        ArtifactManifestEntry(
                            artifact_path="characters/Hero.png",
                            basis_digest=f"sha256-v1:{'f' * 64}",
                        ),
                    )
            except BaseException as exc:  # pragma: no cover - asserted through the parent thread
                failures.append(exc)

        def _export() -> None:
            try:
                archive_result.append(service.export_project("demo")[0])
            except BaseException as exc:  # pragma: no cover - asserted through the parent thread
                failures.append(exc)

        monkeypatch.setattr(export_pipeline_module.shutil, "copystat", _observe_copystat)
        writer = Thread(target=_formal_commit)
        exporter = Thread(target=_export)
        writer.start()
        assert formal_midpoint.wait(timeout=5)
        exporter.start()
        copied_early = copied_while_formal_commit_was_open.wait(timeout=0.5)
        release_formal_commit.set()
        writer.join(timeout=5)
        exporter.join(timeout=5)

        assert not writer.is_alive()
        assert not exporter.is_alive()
        assert failures == []
        assert copied_early is False
        with zipfile.ZipFile(archive_result[0]) as archive:
            assert archive.read("demo/characters/Hero.png") == b"new-formal-bytes"
            archive_manifest = json.loads(archive.read(f"demo/{ARCHIVE_MANIFEST_NAME}"))
        assert archive_manifest["artifact_manifest"]["entries"][key.encode()] == {
            "artifact_path": "characters/Hero.png",
            "basis_digest": f"sha256-v1:{'f' * 64}",
            "content_digest": hashlib.sha256(b"new-formal-bytes").hexdigest(),
        }

    def test_current_export_keeps_selected_typed_snapshot_for_import_activation(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        script_path = project_dir / "scripts" / "episode_1.json"
        script = json.loads(script_path.read_text(encoding="utf-8"))
        script["segments"][0]["generated_assets"]["narration_audio"] = "audio/segment_E1S01.wav"
        _write_json(script_path, script)

        audio = project_dir / "audio" / "segment_E1S01.wav"
        _write_bytes(audio, b"typed-audio")
        settings = TtsSynthesisSettings("dashscope", "qwen3-tts-flash", "Cherry", None)
        descriptor = ArtifactBasisDescriptor.from_basis(build_narration_audio_basis_from_canonical_text("原文"))
        manager = VersionManager(project_dir)
        selected_version = manager.add_version(
            "audio",
            "E1S01",
            "原文",
            source_file=audio,
            artifact_episode=1,
            artifact_audio_basis=descriptor.to_dict(),
            execution_script_file="episode_1.json",
            tts_actual_duration_seconds=4.0,
            tts_provider_id=settings.provider_id,
            tts_model_id=settings.model_id,
            tts_voice=settings.voice,
            tts_speed=settings.speed,
            tts_basis_digest=descriptor.digest,
        )
        record = next(
            item for item in manager.get_versions("audio", "E1S01")["versions"] if item["version"] == selected_version
        )
        selected_snapshot = record["file"]

        activate_project_manifest(project_dir)
        key = ArtifactKey.episode_audio(1, "E1S01").encode()
        startup_manifest = json.loads((project_dir / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        assert key in startup_manifest["entries"]

        service = ProjectArchiveService(pm)
        archive_path, _ = service.export_project("demo", scope="current")
        with zipfile.ZipFile(archive_path) as archive:
            assert f"demo/{selected_snapshot}" in archive.namelist()

        shutil.rmtree(project_dir)
        service.import_project_archive(archive_path, uploaded_filename="demo.zip")
        imported_manifest = json.loads((pm.get_project_path("demo") / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        imported_entry = imported_manifest["entries"][key]
        claim_fields = ("artifact_path", "basis_digest")
        startup_entry = startup_manifest["entries"][key]
        assert {field: imported_entry[field] for field in claim_fields} == {
            field: startup_entry[field] for field in claim_fields
        }
        imported_audio = pm.get_project_path("demo") / "audio" / "segment_E1S01.wav"
        assert (
            imported_entry["content_digest"],
            imported_entry["content_size"],
            imported_entry["content_mtime_ns"],
        ) == (
            hashlib.sha256(imported_audio.read_bytes()).hexdigest(),
            imported_audio.stat().st_size,
            imported_audio.stat().st_mtime_ns,
        )

    def test_import_reports_artifact_activation_failure_as_archive_validation(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        archive_path = tmp_path / "manual.zip"
        _make_manual_zip(project_dir, archive_path)
        shutil.rmtree(project_dir)

        monkeypatch.setattr(
            project_archive_module,
            "ensure_imported_artifact_target_state",
            lambda _path, **_kwargs: (_ for _ in ()).throw(ValueError("injected activation failure")),
        )

        with pytest.raises(ProjectArchiveValidationError) as exc_info:
            ProjectArchiveService(pm).import_project_archive(archive_path, uploaded_filename="manual.zip")

        assert any(item.code == "artifact_activation_failed" for item in exc_info.value.diagnostics.blocking)

    def test_import_rejects_missing_project_json(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        service = ProjectArchiveService(pm)
        archive_path = tmp_path / "missing-project-json.zip"

        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("demo/source/chapter.txt", "source")

        with pytest.raises(ProjectArchiveValidationError) as exc_info:
            service.import_project_archive(archive_path, uploaded_filename="broken.zip")

        assert exc_info.value.detail.render(default_translate) == "导入包校验失败"
        assert any("project.json" in error for error in exc_info.value.render_errors())

    @pytest.mark.parametrize(
        "snapshot",
        [
            "../outside/E1S01_v1.png",
            "/tmp/E1S01_v1.png",
            "versions\\storyboards\\E1S01_v1.png",
            "versions/characters/E1S01_v1.png",
            "versions/storyboards/E1S01_v1.txt",
            "versions/storyboards/E1S01\x00_v1.png",
        ],
    )
    def test_import_rejects_unmanaged_version_snapshot_paths(self, tmp_path, snapshot):
        self._assert_import_rejects_storyboard_version_record(tmp_path, {"version": 1, "file": snapshot})

    @pytest.mark.parametrize("record", ["versions/storyboards/E1S01_v1.png", None, 1])
    def test_import_rejects_non_object_version_records(self, tmp_path, record):
        self._assert_import_rejects_storyboard_version_record(tmp_path, record)

    @pytest.mark.parametrize(
        ("storyboards", "location"),
        [
            ([], "storyboards"),
            ({"E1S01": "versions/storyboards/E1S01_v1.png"}, "storyboards/E1S01"),
            ({"E1S01": {"current_version": 1, "versions": {"1": {"version": 1}}}}, "storyboards/E1S01"),
        ],
    )
    def test_import_rejects_malformed_version_history_containers(self, tmp_path, storyboards, location):
        self._assert_import_rejects_versions_payload(tmp_path, {"storyboards": storyboards}, location)

    @classmethod
    def _assert_import_rejects_storyboard_version_record(cls, tmp_path, record):
        cls._assert_import_rejects_versions_payload(
            tmp_path, {"storyboards": {"E1S01": {"current_version": 1, "versions": [record]}}}, "storyboards/E1S01"
        )

    @staticmethod
    def _assert_import_rejects_versions_payload(tmp_path, payload, location):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        service = ProjectArchiveService(pm)
        _write_json(project_dir / "versions" / "versions.json", payload)
        archive_path = tmp_path / "unmanaged-snapshot.zip"
        _make_manual_zip(project_dir, archive_path)
        shutil.rmtree(project_dir)

        with pytest.raises(ProjectArchiveValidationError) as exc_info:
            service.import_project_archive(archive_path, uploaded_filename="unmanaged-snapshot.zip")

        assert exc_info.value.detail.render(default_translate) == "导入包校验失败"
        assert any(error.startswith(f"{location}:") for error in exc_info.value.render_errors())
        assert list(pm.projects_dir.iterdir()) == []

    @pytest.mark.parametrize(
        ("field_name", "target_path"),
        [
            ("characters[Hero].character_sheet", ("characters", "Hero.png")),
            ("props[Key].prop_sheet", ("props", "Key.png")),
            (
                "segments[0].generated_assets.storyboard_image",
                ("storyboards", "scene_E1S01.png"),
            ),
            (
                "segments[0].generated_assets.video_clip",
                ("videos", "scene_E1S01.mp4"),
            ),
        ],
    )
    def test_import_rejects_missing_asset_references(
        self,
        tmp_path,
        field_name,
        target_path,
    ):
        pm = ProjectManager(tmp_path / "projects")
        _create_project(pm)
        service = ProjectArchiveService(pm)
        project_dir = pm.get_project_path("demo")
        (project_dir.joinpath(*target_path)).unlink()
        if field_name == "segments[0].generated_assets.storyboard_image":
            (project_dir / "versions" / "storyboards" / "E1S01_v1.png").unlink()

        archive_path = tmp_path / f"{field_name}.zip"
        _make_manual_zip(project_dir, archive_path)

        with pytest.raises(ProjectArchiveValidationError) as exc_info:
            service.import_project_archive(archive_path, uploaded_filename="broken.zip")

        assert any(field_name in error for error in exc_info.value.render_errors())

    @pytest.mark.parametrize(
        "archive_builder",
        ["absolute_path", "traversal", "symlink", "encrypted"],
    )
    def test_import_rejects_unsafe_zip_members(self, tmp_path, archive_builder):
        pm = ProjectManager(tmp_path / "projects")
        service = ProjectArchiveService(pm)
        archive_path = tmp_path / f"{archive_builder}.zip"

        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("demo/project.json", json.dumps({"title": "Demo"}))
            if archive_builder == "absolute_path":
                archive.writestr("/demo/scripts/episode_1.json", "{}")
            elif archive_builder == "traversal":
                archive.writestr("../demo/scripts/episode_1.json", "{}")
            elif archive_builder == "symlink":
                info = zipfile.ZipInfo("demo/source/link.txt")
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, "target")
            elif archive_builder == "encrypted":
                archive.writestr("demo/source/chapter.txt", "source")

        if archive_builder == "encrypted":
            # writestr 会重置加密标志，写完再设置末条记录的本地头与中央目录标志。
            data = bytearray(archive_path.read_bytes())
            data[data.rindex(b"PK\x03\x04") + 6] |= 1
            data[data.rindex(b"PK\x01\x02") + 8] |= 1
            archive_path.write_bytes(data)

        with pytest.raises(ProjectArchiveValidationError) as exc:
            service.import_project_archive(archive_path, uploaded_filename="unsafe.zip")
        assert [error.key for error in exc.value.errors] == [f"arch_zip_{archive_builder}_entry"]

    def test_import_overwrite_replaces_existing_project(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        _create_project(pm, style="Fresh")
        retire = _RetireRecorder()
        service = ProjectArchiveService(pm, retire_project=retire)
        archive_path, _ = service.export_project("demo")

        project = pm.load_project("demo")
        project["style"] = "Stale"
        pm.save_project("demo", project)
        _write_text(pm.get_project_path("demo") / "source" / "chapter.txt", "stale")

        result = service.import_project_archive(
            archive_path,
            uploaded_filename="demo.zip",
            conflict_policy="overwrite",
        )

        assert result.project_name == "demo"
        assert result.conflict_resolution == "overwritten"
        assert pm.load_project("demo")["style"] == "Fresh"
        assert (pm.get_project_path("demo") / "source" / "chapter.txt").read_text(encoding="utf-8") == "source"
        assert retire.retired == ["demo"]
        assert not list(pm.projects_dir.glob(".import-*"))
        [replaced] = deleted_projects.list_entries(pm.layout)
        assert replaced.name == "demo"
        replaced_dir = pm.layout.deleted_projects_dir / replaced.id
        assert json.loads((replaced_dir / "project.json").read_text(encoding="utf-8"))["style"] == "Stale"

    def test_export_omits_project_memory_and_trash(self, tmp_path):
        """项目私有区（项目记忆与项目回收站）都不随归档导出。"""
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        _write_text(project_dir / ".arcreel" / "memory" / "MEMORY.md", "index")
        _write_text(project_dir / "notes.txt", "deleted later")
        project_trash.record_deletion(project_dir, {"kind": "file", "path": "notes.txt"}, ["notes.txt"])

        service = ProjectArchiveService(pm)
        archive_path, _ = service.export_project("demo")

        with zipfile.ZipFile(archive_path) as archive:
            assert not [name for name in archive.namelist() if ".arcreel/" in name]
        assert (project_dir / ".arcreel" / "memory" / "MEMORY.md").read_text(encoding="utf-8") == "index"

    def test_rename_import_drops_project_memory_carried_by_the_archive(self, tmp_path):
        """导入侧的点目录过滤：归档里夹带的 .arcreel/memory/ 不落进新项目。"""
        pm = ProjectManager(tmp_path / "projects")
        _create_project(pm)
        service = ProjectArchiveService(pm)
        archive_path, _ = service.export_project("demo")

        smuggled_path = tmp_path / "smuggled.zip"
        with (
            zipfile.ZipFile(archive_path) as source,
            zipfile.ZipFile(smuggled_path, "w", compression=zipfile.ZIP_DEFLATED) as target,
        ):
            for member in source.infolist():
                target.writestr(member, source.read(member))
            target.writestr("demo/.arcreel/memory/MEMORY.md", "index")

        result = service.import_project_archive(
            smuggled_path,
            uploaded_filename="smuggled.zip",
            conflict_policy="rename",
        )

        assert result.project_name != "demo"
        assert not (pm.get_project_path(result.project_name) / ".arcreel").exists()

    def test_import_materializes_claude_with_manifest(self, tmp_path, monkeypatch):
        """导入项目应物化 .agents/skills/ + AGENTS.md、生成 Claude 投影并写 manifest。"""
        from lib.agent.profile_manifest import CLAUDE_BRIDGE_CONTENT, MANIFEST_FILENAME

        profile_dir = tmp_path / "agent_runtime_profile"
        (profile_dir / ".agents" / "skills" / "demo").mkdir(parents=True)
        (profile_dir / ".agents" / "skills" / "demo" / "SKILL.md").write_text("demo")
        (profile_dir / "AGENTS.md").write_text("prompt")
        monkeypatch.setenv("ARCREEL_PROFILE_DIR", str(profile_dir))

        pm = ProjectManager(tmp_path / "projects")
        _create_project(pm)
        service = ProjectArchiveService(pm)
        archive_path, _ = service.export_project("demo")

        result = service.import_project_archive(
            archive_path,
            uploaded_filename="demo.zip",
            conflict_policy="rename",
        )

        imported_dir = pm.get_project_path(result.project_name)
        agents_dir = imported_dir / ".agents"
        assert agents_dir.is_dir()
        assert not agents_dir.is_symlink()
        assert (imported_dir / "AGENTS.md").read_text() == "prompt"
        assert (imported_dir / "CLAUDE.md").read_text() == CLAUDE_BRIDGE_CONTENT
        assert (imported_dir / MANIFEST_FILENAME).is_file()
        assert (agents_dir / "skills" / "demo" / "SKILL.md").read_text() == "demo"
        assert (imported_dir / ".claude" / "skills" / "demo").is_symlink()
        assert (imported_dir / ".claude" / "skills" / "demo" / "SKILL.md").read_text() == "demo"

    def test_import_overwrite_rolls_back_on_install_failure(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        _create_project(pm, style="Fresh")
        retire = _RetireRecorder()
        service = ProjectArchiveService(pm, retire_project=retire)
        archive_path, _ = service.export_project("demo")

        project = pm.load_project("demo")
        project["style"] = "Stale"
        pm.save_project("demo", project)

        original_move = project_archive_module.shutil.move

        def boom(src, dst):
            raise RuntimeError("move failed")

        monkeypatch.setattr(project_archive_module.shutil, "move", boom)

        with pytest.raises(RuntimeError):
            service.import_project_archive(
                archive_path,
                uploaded_filename="demo.zip",
                conflict_policy="overwrite",
            )

        monkeypatch.setattr(project_archive_module.shutil, "move", original_move)
        assert pm.load_project("demo")["style"] == "Stale"
        assert retire.retired == []

    def test_import_overwrite_rolls_back_on_profile_sync_failure(self, tmp_path, monkeypatch):
        """sync_agent_profile 失败时现有项目原样保留，它的记录也不收尾。"""
        from lib.agent.profile_manifest import ProfileMissingError

        pm = ProjectManager(tmp_path / "projects")
        _create_project(pm, style="Fresh")
        retire = _RetireRecorder()
        service = ProjectArchiveService(pm, retire_project=retire)
        archive_path, _ = service.export_project("demo")

        project = pm.load_project("demo")
        project["style"] = "Stale"
        pm.save_project("demo", project)

        monkeypatch.setenv("ARCREEL_PROFILE_DIR", str(tmp_path / "missing-profile"))

        with pytest.raises(ProfileMissingError):
            service.import_project_archive(
                archive_path,
                uploaded_filename="demo.zip",
                conflict_policy="overwrite",
            )

        monkeypatch.undo()
        assert pm.load_project("demo")["style"] == "Stale"
        assert retire.retired == []
        assert not list(pm.projects_dir.glob(".import-*"))

    def test_import_overwrite_restores_the_old_directory_when_retirement_fails_after_replacing(self, tmp_path):
        """目录已替换、记录提交失败时，旧目录连同项目记忆原样还原。"""
        pm = ProjectManager(tmp_path / "projects")
        _create_project(pm, style="Fresh")
        service = ProjectArchiveService(pm, retire_project=_RetireRecorder(fail_after_replace=True))
        archive_path, _ = service.export_project("demo")

        project = pm.load_project("demo")
        project["style"] = "Stale"
        pm.save_project("demo", project)
        _write_text(pm.get_project_path("demo") / ".arcreel" / "memory" / "MEMORY.md", "index")

        with pytest.raises(RuntimeError, match="commit failed"):
            service.import_project_archive(
                archive_path,
                uploaded_filename="demo.zip",
                conflict_policy="overwrite",
            )

        assert pm.load_project("demo")["style"] == "Stale"
        memory = pm.get_project_path("demo") / ".arcreel" / "memory" / "MEMORY.md"
        assert memory.read_text(encoding="utf-8") == "index"
        assert not list(pm.projects_dir.glob(".import-*"))

    def test_import_repairs_legacy_narration_payload(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        service = ProjectArchiveService(pm)
        archive_path = tmp_path / "legacy.zip"
        _stage_legacy_narration_archive(pm, project_dir, archive_path)

        result = service.import_project_archive(
            archive_path,
            confirm_report=True,
            uploaded_filename="legacy.zip",
        )

        imported_project = pm.load_project(result.project_name)
        imported_script = json.loads(
            (pm.get_project_path(result.project_name) / "scripts" / "episode_1.json").read_text(encoding="utf-8")
        )

        assert "Ghost" in imported_project["characters"]
        assert "source_file" not in imported_script["novel"]
        assert imported_script["segments"][0]["scenes"] == []
        assert imported_script["segments"][0]["props"] == []
        assert "clues_in_segment" not in imported_script["segments"][0]
        assert imported_script["segments"][0]["generated_assets"]["video_clip"] == "videos/scene_E1S01_1.mp4"
        assert result.diagnostics["auto_fixed"]

    def test_a_current_schema_archive_with_an_unreadable_record_asks_for_confirmation(self, tmp_path):
        """导入激活没能登记的条目也进报告，不分归档的 schema 版本：确认前项目不出现，确认后照常导入。"""
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        service = ProjectArchiveService(pm)
        (project_dir / "grids").mkdir(exist_ok=True)
        (project_dir / "grids" / "grid_0123456789ab.json").write_text("{broken", encoding="utf-8")
        archive_path = tmp_path / "unreadable-grid.zip"
        _make_manual_zip(project_dir, archive_path)
        shutil.rmtree(project_dir)

        with pytest.raises(ProjectArchiveValidationError) as exc_info:
            service.import_project_archive(archive_path, uploaded_filename="unreadable-grid.zip")

        assert exc_info.value.status_code == 409
        skipped = exc_info.value.extra["migration_report"]["skipped"]
        assert ("episode-grid", "grids/grid_0123456789ab.json") in [
            (item["kind"], item["artifact_path"]) for item in skipped
        ]
        assert pm.list_projects() == []

        result = service.import_project_archive(
            archive_path, uploaded_filename="unreadable-grid.zip", confirm_report=True
        )

        imported_dir = pm.get_project_path(result.project_name)
        assert (imported_dir / "grids" / "grid_0123456789ab.json").read_text(encoding="utf-8") == "{broken"
        report = load_migration_report(imported_dir)
        assert report is not None
        assert "grids/grid_0123456789ab.json" in [item.artifact_path for item in report.skipped]

    def test_export_dirty_project_emits_diagnostics_and_repairs_snapshot(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        service = ProjectArchiveService(pm)

        _write_text(project_dir / "run_video_gen.py", "print('helper')")
        _write_json(
            project_dir / "versions" / "versions.json",
            {
                "videos": {
                    "E1S01": {
                        "current_version": 1,
                        "versions": [
                            {
                                "version": 1,
                                "file": "versions/videos/E1S01_v1.mp4",
                                "prompt": "vp1",
                                "created_at": "2024-01-01",
                            }
                        ],
                    }
                }
            },
        )
        _write_bytes(project_dir / "versions" / "videos" / "E1S01_v1.mp4", b"mp4-v1")
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {
                "episode": 1,
                "title": "第一集",
                "content_mode": "narration",
                "novel": {
                    "title": "Demo",
                    "chapter": "第一章",
                },
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "duration_seconds": 4,
                        "novel_text": "原文",
                        "characters_in_segment": ["Hero"],
                        "image_prompt": "img",
                        "video_prompt": "vid",
                        "generated_assets": {
                            "storyboard_image": "storyboards/scene_E1S01.png",
                            "video_clip": "versions/videos/E1S01_v9.mp4",
                            "video_uri": None,
                            "status": "completed",
                        },
                    }
                ],
            },
        )

        archive_path, _ = service.export_project("demo", scope="full")

        with zipfile.ZipFile(archive_path) as archive:
            manifest = json.loads(archive.read(f"demo/{ARCHIVE_MANIFEST_NAME}"))
            exported_script = json.loads(archive.read("demo/scripts/episode_1.json"))

        assert manifest["format_version"] == 2
        assert manifest["script_schema_version"] == 2
        assert "run_video_gen.py" in manifest["pass_through_entries"]
        assert manifest["export_diagnostics"]["auto_fixed"]
        assert exported_script["segments"][0]["scenes"] == []
        assert exported_script["segments"][0]["props"] == []
        assert "clues_in_segment" not in exported_script["segments"][0]
        assert exported_script["segments"][0]["generated_assets"]["video_clip"] == "videos/scene_E1S01.mp4"


class TestExportScope:
    def _create_project_with_versions(self, pm: ProjectManager) -> Path:
        project_dir = _create_project(pm)

        _write_bytes(project_dir / "versions" / "storyboards" / "E1S01_v1.png", b"png-v1")
        _write_bytes(project_dir / "versions" / "storyboards" / "E1S01_v2.png", b"png-v2")
        _write_bytes(project_dir / "versions" / "videos" / "E1S01_v1.mp4", b"mp4-v1")
        _write_bytes(project_dir / "versions" / "characters" / "Hero_v1.png", b"char-v1")
        _write_bytes(project_dir / "versions" / "scenes" / "Temple_v1.png", b"scene-v1")
        _write_bytes(project_dir / "versions" / "props" / "Key_v1.png", b"prop-v1")

        versions_data = {
            "storyboards": {
                "E1S01": {
                    "current_version": 3,
                    "versions": [
                        {"version": 1, "prompt": "p1", "created_at": "2024-01-01"},
                        {"version": 2, "prompt": "p2", "created_at": "2024-01-02"},
                        {"version": 3, "prompt": "p3", "created_at": "2024-01-03"},
                    ],
                }
            },
            "videos": {
                "E1S01": {
                    "current_version": 2,
                    "versions": [
                        {"version": 1, "prompt": "vp1", "created_at": "2024-01-01"},
                        {"version": 2, "prompt": "vp2", "created_at": "2024-01-02"},
                    ],
                }
            },
        }
        history = VersionManager(project_dir).sqlite
        batch = history.resources((kind, name) for kind, bucket in versions_data.items() for name in bucket)
        batch.update(versions_data)
        history.save(batch)
        return project_dir

    def test_export_scope_current_skips_version_history_files(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        self._create_project_with_versions(pm)
        service = ProjectArchiveService(pm)

        archive_path, _ = service.export_project("demo", scope="current")

        with zipfile.ZipFile(archive_path) as archive:
            names = set(archive.namelist())
            assert "demo/versions/storyboards/E1S01_v1.png" not in names
            assert "demo/versions/storyboards/E1S01_v2.png" not in names
            assert "demo/versions/videos/E1S01_v1.mp4" not in names
            assert "demo/versions/characters/Hero_v1.png" not in names
            assert "demo/versions/scenes/Temple_v1.png" not in names
            assert "demo/versions/props/Key_v1.png" not in names
            assert "demo/storyboards/scene_E1S01.png" in names
            assert "demo/videos/scene_E1S01.mp4" in names
            assert "demo/versions/versions.json" in names

    def test_export_scope_current_trims_versions_json(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        self._create_project_with_versions(pm)
        service = ProjectArchiveService(pm)

        archive_path, _ = service.export_project("demo", scope="current")

        with zipfile.ZipFile(archive_path) as archive:
            versions_content = json.loads(archive.read("demo/versions/versions.json"))
            assert "storyboards" not in versions_content
            vid_versions = versions_content["videos"]["E1S01"]["versions"]
            assert len(vid_versions) == 1
            assert vid_versions[0]["version"] == 2


class TestArchiveDiagnosticsLocalization:
    """结构化诊断在传入 translator 时按目标语言成文（成功导入路径含 auto_fixed 家族）。"""

    @staticmethod
    def _en(key: str, **kwargs: object) -> str:
        return _(key, locale="en", **kwargs)

    def test_import_success_diagnostics_render_in_target_language(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = _create_project(pm)
        service = ProjectArchiveService(pm)
        archive_path = tmp_path / "legacy.zip"
        _stage_legacy_narration_archive(pm, project_dir, archive_path)

        result = service.import_project_archive(
            archive_path,
            confirm_report=True,
            uploaded_filename="legacy.zip",
            translate=self._en,
        )

        assert result.diagnostics["auto_fixed"]
        rendered = json.dumps(result.diagnostics, ensure_ascii=False) + json.dumps(
            [warning.render(self._en) for warning in result.warnings], ensure_ascii=False
        )
        assert not re.search(r"[一-鿿]", rendered)


def test_claims_the_migration_chain_rekeys_keep_their_archived_content_digests(tmp_path):
    """迁移给 claim 换键并搬图（依据摘要与字节不变）时，新键沿用信封里旧键的内容摘要；同字节的两条各自沿用。

    迁移补录的条目对不上旧 claim，不带摘要。
    """
    project_dir = tmp_path / "staging"
    _write_json(project_dir / "project.json", {"schema_version": CURRENT_PROJECT_SCHEMA_VERSION - 1})
    basis = ArtifactBasis.build("test/uploaded-sheet", kind_version=1, inputs={"bytes": "same"})
    moves = {
        derivative_artifact_key("character", "Ann", name): (
            derivative_artifact_key("character", "Alice", name),
            f"characters/derivatives/Ann/{name}.png",
            f"characters/derivatives/Alice/{name}.png",
        )
        for name in ("Hat", "Cap")
    }
    for _new_key, old_path, _new_path in moves.values():
        _write_bytes(project_dir / old_path, b"same bytes")
    _write_bytes(project_dir / "characters/Bob.png", b"bob")
    claims = {
        old_key: ArtifactManifestEntry(artifact_path=old_path, basis_digest=basis.digest)
        for old_key, (_new_key, old_path, _new_path) in moves.items()
    }
    adapter = ProjectArtifactManifestAdapter(project_dir)
    digest = read_artifact_content_digest(adapter, next(iter(claims.values())).artifact_path)
    preserved = ArtifactManifestArchiveSnapshot(entries=claims, content_digests=dict.fromkeys(claims, digest))

    assert stage_preserved_artifact_claims(project_dir, preserved)
    (project_dir / "characters/derivatives/Alice").mkdir(parents=True)
    replacements: dict[ArtifactKey, ArtifactManifestEntry | None] = {}
    for old_key, (new_key, old_path, new_path) in moves.items():
        (project_dir / old_path).rename(project_dir / new_path)
        replacements[old_key] = None
        replacements[new_key] = replace(claims[old_key], artifact_path=new_path)
    bob_basis = ArtifactBasis.build("test/asset-sheet", kind_version=1, inputs={"sheet": "bob"})
    replacements[_BOB_SHEET] = ArtifactManifestEntry(artifact_path="characters/Bob.png", basis_digest=bob_basis.digest)
    assert adapter.replace_entries_if_matches_atomically(expected=claims, replacements=replacements)

    carried = take_migrated_artifact_claims(project_dir, preserved)

    assert carried.entries == {new_key: replacements[new_key] for new_key, _old, _new in moves.values()}
    assert carried.content_digests == {new_key: digest for new_key, _old, _new in moves.values()}
    assert not (project_dir / MANIFEST_FILENAME).exists()


_BOB_SHEET = ArtifactKey.asset_sheet("character", "Bob")


def test_export_snapshot_rejects_concurrent_sqlite_history_mutation(tmp_path: Path, monkeypatch) -> None:
    from lib.artifacts.artifact_manifest import ArtifactManifestError
    from lib.artifacts.sqlite_history import SQLiteHistory
    from lib.artifacts.version_manager import VersionManager

    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    project_dir = pm.get_project_path("demo")
    sheet = project_dir / "characters" / "hero.png"
    sheet.parent.mkdir(parents=True, exist_ok=True)
    sheet.write_bytes(b"v1")
    vm = VersionManager(project_dir)
    vm.add_version("characters", "hero", "", source_file=sheet)

    original_backup = SQLiteHistory.backup_to
    counter = {"n": 0}

    def mutate_during_backup(self: SQLiteHistory, target: SQLiteHistory) -> None:
        original_backup(self, target)
        counter["n"] += 1
        batch = self.resources([("characters", "hero")])
        batch["characters"]["hero"]["versions"][0]["prompt"] = f"mutated-{counter['n']}"
        self.save(batch)

    monkeypatch.setattr(SQLiteHistory, "backup_to", mutate_during_backup)
    service = ProjectArchiveService(pm)
    with pytest.raises(ArtifactManifestError, match="project changed repeatedly"):
        service.export_project("demo", scope="full")
    assert counter["n"] == 3


def test_import_rejects_case_colliding_project_json_variants_before_extraction(tmp_path: Path) -> None:
    """大小写冲突的 project.json 与 PROJECT.JSON 必须在预检阶段拒绝，防止大小写不敏感卷绕过版本校验。"""
    pm = ProjectManager(tmp_path / "projects")
    service = ProjectArchiveService(pm)
    archive_path = tmp_path / "case-collision.zip"
    with zipfile.ZipFile(archive_path, "w") as zf:
        zf.writestr("demo/project.json", json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "title": "v22"}))
        zf.writestr("demo/PROJECT.JSON", json.dumps({"schema_version": 21, "title": "v21"}))

    with pytest.raises(ProjectArchiveValidationError) as exc_info:
        service.import_project_archive(archive_path, uploaded_filename="case-collision.zip")

    assert any(err.key == "arch_multiple_project_json" for err in exc_info.value.errors)
    assert pm.list_projects() == []


@pytest.mark.parametrize("absolute", [False, True])
def test_repair_rejects_script_outside_staging_before_editing_it(tmp_path, absolute):
    staging = tmp_path / "staging"
    other = tmp_path / "other.json"
    _write_json(other, {"content_mode": "narration", "characters_in_episode": []})
    original = other.read_bytes()
    _write_json(staging / "project.json", {"episodes": [{"script_file": str(other) if absolute else "../other.json"}]})

    with pytest.raises(ProjectArchiveValidationError):
        ProjectArchiveService(ProjectManager(tmp_path))._repair_project_tree(staging)
    assert other.read_bytes() == original


def test_repair_confines_restoration_target_even_with_valid_snapshot(tmp_path):
    staging = tmp_path / "staging"
    name = "../../other"
    _write_json(staging / "project.json", {"characters": {name: {"character_sheet": "missing.png"}}})
    snapshot = "versions/characters/sheet_v1.png"
    _write_bytes(staging / snapshot, b"sheet")
    _write_json(
        staging / "versions/versions.json",
        {"characters": {name: {"current_version": 1, "versions": [{"version": 1, "file": snapshot}]}}},
    )

    with pytest.raises(ProjectArchiveValidationError):
        ProjectArchiveService(ProjectManager(tmp_path))._repair_project_tree(staging)
    assert not (tmp_path / "other.png").exists()


def test_import_keeps_scene_view_reference_without_creating_a_second_scene(tmp_path):
    pm = ProjectManager(tmp_path / "projects")
    directory = _create_project(pm)
    pm.upsert_assets(
        "demo", "scenes", {"客厅": {"description": "白墙", "derivatives": {"反打": {"description": "朝门口看"}}}}
    )
    script = _build_episode_payload()
    script["segments"][0]["scenes"] = ["客厅/反打"]
    _write_json(directory / "scripts/episode_1.json", script)
    service = ProjectArchiveService(pm)
    archive, _ = service.export_project("demo")
    shutil.rmtree(directory)
    service.import_project_archive(archive, uploaded_filename="demo.zip")
    assert set(pm.load_project("demo")["scenes"]) == {"客厅"}
    assert pm.load_script("demo", "episode_1.json")["segments"][0]["scenes"] == ["客厅/反打"]


@pytest.mark.parametrize("direct", [True, False])
def test_import_restores_derivative_from_its_own_snapshot_directory(tmp_path, direct):
    from tests.integration.server.derivative_sheet_support import seed_derivative_project, solid_png_bytes

    pm, root = seed_derivative_project(tmp_path, owner="甲", derivative="冬装")
    current = "characters/derivatives/甲/冬装.png"
    snapshot = "versions/characters/derivatives/甲/冬装_v1_20260101.png"
    pixels = solid_png_bytes((10, 20, 30))
    _write_bytes(root / snapshot, pixels)
    _write_bytes(root / snapshot.replace("甲", "乙"), solid_png_bytes((30, 20, 10)))
    project = pm.load_project("demo")
    project["characters"]["甲"]["derivatives"]["冬装"]["character_sheet"] = snapshot if direct else current
    _write_json(root / "project.json", project)
    archive = tmp_path / "demo.zip"
    _make_manual_zip(root, archive)
    shutil.rmtree(root)
    result = ProjectArchiveService(pm).import_project_archive(archive, uploaded_filename="demo.zip")
    assert (pm.get_project_path(result.project_name) / current).read_bytes() == pixels
    assert result.project["characters"]["甲"]["derivatives"]["冬装"]["character_sheet"] == current
