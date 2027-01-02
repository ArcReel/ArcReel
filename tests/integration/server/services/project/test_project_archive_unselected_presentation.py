"""单元换了选中媒体后，基于旧媒体版本物化的字幕与呈现登记在导出与导入时暂不适用，不让导出失败。"""

import json
import shutil
import zipfile
from pathlib import Path

import pytest

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import VersionManager, selected_manual_upload_snapshot
from lib.infra.app_data_dir import AppDataDirStore, set_app_data_dir_store
from lib.project.project_manager import ProjectManager, bind_project_manager
from lib.project.project_migrations.runner import migrate_project_dir
from lib.speech.speech_presentation import presentation_artifact_paths
from server.services.currency import upload_finalize
from server.services.currency.typed_media_restore import restore_typed_media_resource
from server.services.presentation.presentation_read_model import PresentationReadModelService
from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService
from server.services.project.project_archive import ARCHIVE_MANIFEST_NAME, ProjectArchiveService
from tests.factories import make_test_video
from tests.integration.server.services.presentation.timeline_render_support import (
    _install_narration,
    edited_timeline,
    narration_segment,
    setup_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")

_SUBTITLE = ArtifactKey.episode_subtitle(1, "E1S01", "use_tts")
_PRESENTATION = ArtifactKey.episode_presentation(1, "E1S01", "use_tts")
_SUBTITLE_PATH, _PRESENTATION_PATH = presentation_artifact_paths(1, "E1S01", "use_tts")


@pytest.fixture(scope="module")
async def presentation_template(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """两个分镜都有 AI 视频，导出过带旁白的剪映草稿，字幕与呈现已物化并登记。"""

    pm, project_path = setup_project(tmp_path_factory.mktemp("presentation-template"))
    migrate_project_dir(project_path)
    with pm.locked_script("demo", "episode_1.json", validate=False) as script:
        script["title"] = "One"
        for segment in script["segments"]:
            segment["characters_in_segment"] = []
    timeline_id = await edited_timeline(pm)
    await TimelineJianyingDraftService(pm).render("demo", timeline_id, narration="with_narration")
    entries = ProjectArtifactManifestAdapter(project_path).snapshot_entries()
    assert {_SUBTITLE, _PRESENTATION} <= set(entries)
    return project_path, timeline_id


@pytest.fixture
def materialized_project(tmp_path: Path, presentation_template: tuple[Path, str]) -> tuple[ProjectManager, Path, str]:
    template, timeline_id = presentation_template
    pm = ProjectManager(tmp_path)
    project_path = tmp_path / "projects" / "demo"
    shutil.copytree(template, project_path)
    return pm, project_path, timeline_id


async def _upload_e1s01_video(pm: ProjectManager, project_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(pm.data_root))
    set_app_data_dir_store(AppDataDirStore(pm.data_root))
    source = project_path.parent.parent / "upload" / "clip.mp4"
    make_test_video(source, duration_sec=1.0, fps=10)
    target = project_path / "videos" / "scene_E1S01.mp4"
    with bind_project_manager(pm):
        with source.open("rb") as stream:
            staged = await upload_finalize.stage_uploaded_video_stream(stream, target, max_bytes=50 * 1024 * 1024)
        await upload_finalize.finalize_shot_video_upload(
            project_name="demo",
            script_file="episode_1.json",
            shot_id="E1S01",
            project_path=project_path,
            video_rel="videos/scene_E1S01.mp4",
            staged_video=staged,
            versions=VersionManager(project_path),
            original_filename="clip.mp4",
        )
    history = VersionManager(project_path).get_versions("videos", "E1S01")
    assert selected_manual_upload_snapshot(history, "videos") is not None


async def _restore_e1s01_video(pm: ProjectManager, project_path: Path, version: int) -> None:
    await restore_typed_media_resource(
        project_manager=pm,
        versions=VersionManager(project_path),
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        version=version,
    )


def _archived_claims(archive_path: Path) -> set[str]:
    with zipfile.ZipFile(archive_path) as archive:
        envelope = json.loads(archive.read(f"demo/{ARCHIVE_MANIFEST_NAME}"))
    return set(envelope["artifact_manifest"]["entries"])


def _status(project_path: Path, key: ArtifactKey, artifact_path: str) -> ArtifactStatus:
    return ArtifactCurrencyResolver(project_path).compare(key, artifact_path=artifact_path).status


async def test_manual_upload_keeps_export_available_and_full_archive_keeps_the_old_claims(
    materialized_project, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm, project_path, timeline_id = materialized_project
    claims_before = ProjectArtifactManifestAdapter(project_path).snapshot_entries()

    await _upload_e1s01_video(pm, project_path, monkeypatch)

    directory = pm.data_root / "download"
    directory.mkdir()
    package, _name = await TimelineJianyingDraftService(pm).package_download(
        "demo",
        timeline_id,
        directory=directory,
        narration="with_narration",
        draft_root="/Users/me/JianyingPro Drafts",
        jianying_version="6",
    )
    shutil.rmtree(package.parent)

    claims_after = ProjectArtifactManifestAdapter(project_path).snapshot_entries()
    assert {key: claims_after[key] for key in (_SUBTITLE, _PRESENTATION)} == {
        key: claims_before[key] for key in (_SUBTITLE, _PRESENTATION)
    }
    service = ProjectArchiveService(pm)
    for scope in ("current", "full"):
        service.get_export_diagnostics("demo", scope=scope)

    current_archive, _ = service.export_project("demo", scope="current")
    assert not {_SUBTITLE.encode(), _PRESENTATION.encode()} & _archived_claims(current_archive)
    full_archive, _ = service.export_project("demo", scope="full")
    assert {_SUBTITLE.encode(), _PRESENTATION.encode()} <= _archived_claims(full_archive)

    shutil.rmtree(project_path)
    service.import_project_archive(full_archive, uploaded_filename="demo.zip")
    imported = pm.get_project_path("demo")
    imported_claims = ProjectArtifactManifestAdapter(imported).snapshot_entries()
    assert imported_claims[_SUBTITLE] == claims_before[_SUBTITLE]
    await _restore_e1s01_video(pm, imported, 1)
    assert _status(imported, _SUBTITLE, _SUBTITLE_PATH) is ArtifactStatus.CURRENT
    assert _status(imported, _PRESENTATION, _PRESENTATION_PATH) is ArtifactStatus.CURRENT


async def test_old_claims_that_do_not_hold_for_their_own_video_version_still_fail_export(
    materialized_project, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm, project_path, _timeline_id = materialized_project
    await _upload_e1s01_video(pm, project_path, monkeypatch)
    subtitle_file = project_path / _SUBTITLE_PATH
    subtitle = json.loads(subtitle_file.read_text(encoding="utf-8"))
    subtitle["cues"][0]["text"] = "被改过的字幕"
    subtitle_file.write_text(json.dumps(subtitle, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError, match="unprovable formal claims"):
        ProjectArchiveService(pm).get_export_diagnostics("demo", scope="current")


async def test_old_claims_naming_a_missing_video_version_still_fail_export(
    materialized_project, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm, project_path, _timeline_id = materialized_project
    await _upload_e1s01_video(pm, project_path, monkeypatch)
    store = VersionManager(project_path).sqlite
    versions = store.resources([("videos", "E1S01")])
    bucket = versions["videos"]["E1S01"]
    bucket["versions"] = [record for record in bucket["versions"] if record["version"] != 1]
    store.save(versions)

    with pytest.raises(ValueError, match="unprovable formal claims"):
        ProjectArchiveService(pm).get_export_diagnostics("demo", scope="current")


@pytest.mark.parametrize(
    "damage", ["subtitle", "snapshot", "record", "basis", "currency", "current_video", "current_audio"]
)
async def test_unprovable_old_audio_claims_still_fail_export(materialized_project, damage: str) -> None:
    pm, project_path, _ = materialized_project
    _install_narration(project_path, narration_segment("E1S01", "旁白一句"), 1.4)
    store = VersionManager(project_path).sqlite
    versions = store.resources([("audio", "E1S01")])
    old_audio = versions["audio"]["E1S01"]["versions"][0]
    if damage == "subtitle":
        path = project_path / _SUBTITLE_PATH
        subtitle = json.loads(path.read_text(encoding="utf-8"))
        subtitle["cues"][0]["text"] = "被改过的字幕"
        path.write_text(json.dumps(subtitle, ensure_ascii=False), encoding="utf-8")
    elif damage == "snapshot":
        (project_path / old_audio["file"]).write_bytes(b"corrupted audio")
    elif damage == "record":
        versions["audio"]["E1S01"]["versions"].remove(old_audio)
        store.save(versions)
    elif damage == "basis":
        old_audio["artifact_audio_basis"]["digest"] = "sha256-v1:" + "0" * 64
        store.save(versions)
    elif damage == "currency":
        path = project_path / _PRESENTATION_PATH
        presentation = json.loads(path.read_text(encoding="utf-8"))
        presentation["video"]["currency"] = []
        path.write_text(json.dumps(presentation, ensure_ascii=False), encoding="utf-8")
    elif damage == "current_video":
        (project_path / "videos/scene_E1S01.mp4").write_bytes(b"corrupted current video")
    else:
        (project_path / "audio/segment_E1S01.wav").write_bytes(b"corrupted current audio")

    for scope in ("current", "full"):
        with pytest.raises(ValueError, match="unprovable formal claims") as exc:
            ProjectArchiveService(pm).get_export_diagnostics("demo", scope=scope)
        assert _SUBTITLE.encode() in str(exc.value)
        assert _PRESENTATION.encode() in str(exc.value)


@pytest.mark.parametrize("switch_to_generated", [False, True])
async def test_uploaded_presentation_claims_round_trip_with_their_selected_snapshots(
    materialized_project, monkeypatch: pytest.MonkeyPatch, switch_to_generated: bool
) -> None:
    pm, project_path, _ = materialized_project
    await _upload_e1s01_video(pm, project_path, monkeypatch)
    await PresentationReadModelService(pm).materialize_unit(
        project_name="demo", resource_type="videos", resource_id="E1S01", variant="use_tts"
    )
    if switch_to_generated:
        await _restore_e1s01_video(pm, project_path, 1)
    service = ProjectArchiveService(pm)
    archives = {scope: service.export_project("demo", scope=scope)[0] for scope in ("current", "full")}
    for scope, archive in archives.items():
        shutil.rmtree(project_path)
        service.import_project_archive(archive, uploaded_filename="demo.zip")
        entries = ProjectArtifactManifestAdapter(project_path).snapshot_entries()
        for key in (_SUBTITLE, _PRESENTATION):
            assert (key in entries) == (scope == "full" or not switch_to_generated), (scope, key)


def test_evicted_media_still_proves_narrated_presentation(materialized_project):
    from lib.artifacts.artifact_planner import TargetStatePlanner
    from lib.material.storage import ObjectLocator
    from lib.project.resource_paths import resource_relative_path

    _, root, _ = materialized_project
    store = VersionManager(root).sqlite
    before = TargetStatePlanner(root).plan().entries
    assert _PRESENTATION in before
    for kind in ("videos", "audio"):
        batch = store.resources([(kind, "E1S01")])
        resource = batch[kind]["E1S01"]
        record = next(r for r in resource["versions"] if r["version"] == resource["current_version"])
        record["storage"] = ObjectLocator(1, "bucket", kind).to_record()
        store.save(batch)
        (root / record["file"]).unlink()
        (root / resource_relative_path(kind, "E1S01")).unlink()

    after = TargetStatePlanner(root).plan().entries
    assert after[_PRESENTATION] == before[_PRESENTATION]
    assert after[_SUBTITLE] == before[_SUBTITLE]
    assert _PRESENTATION_PATH in {p for _, p, *_ in TargetStatePlanner(root).proven_narrated_presentations()}
