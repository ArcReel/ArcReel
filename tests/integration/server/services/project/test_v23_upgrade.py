"""A single real v0.40 export per case, replayed through all three project entry points."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from httpx2 import ASGITransport, AsyncClient

from lib.artifacts.artifact_activation import stage_preserved_artifact_claims
from lib.artifacts.artifact_manifest import ProjectArtifactManifestAdapter, decode_artifact_manifest_payload
from lib.episode.episode_deletion import episode_deletion_impact
from lib.project import deleted_projects
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_report import load_migration_report
from lib.project.project_migrations.runner import run_project_migrations
from lib.project.revision_store import RevisionStore
from server.services.project.project_archive import ARCHIVE_MANIFEST_NAME
from tests.integration.server.routers.projects_router_support import build_projects_client

pytestmark = pytest.mark.released_archive
_RELEASE = Path(__file__).resolve().parents[4] / "fixtures/released_archives/v0.40.0"


@pytest.fixture(params=["startup", "zip", "restore"])
async def upgraded_v22(request, tmp_path, monkeypatch, session_factory):
    manager = ProjectManager(tmp_path)
    app = build_projects_client(monkeypatch, manager, session_factory=session_factory).app

    async def upgrade(filename: str, digest: str, *, confirm: bool = False) -> Path:
        archive = _RELEASE / filename
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
        with ZipFile(archive) as zf:
            name = zf.namelist()[0].split("/")[0]
            assert json.loads(zf.read(f"{name}/project.json"))["schema_version"] == 22
        root = manager.projects_dir / name
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/v1/") as client:
            if request.param == "zip":
                files = {"file": (filename, archive.read_bytes())}
                response = await client.post("projects/import", files=files)
                if confirm:
                    assert response.status_code == 409, response.text
                    assert response.json()["migration_report"]["complete"]
                    assert not root.exists()
                    response = await client.post("projects/import", files=files, data={"confirm_report": "true"})
                assert response.status_code == 200, response.text
            else:
                with ZipFile(archive) as zf:
                    zf.extractall(manager.projects_dir)
                envelope = root / ARCHIVE_MANIFEST_NAME
                manifest = json.loads(envelope.read_bytes())["artifact_manifest"]
                envelope.unlink()
                stage_preserved_artifact_claims(root, decode_artifact_manifest_payload(manifest))
                if request.param == "restore":
                    deleted_projects.move_in(manager.layout, root, f"{name}#deleted-20261201T120000Z")
                    response = await client.post(f"deleted-projects/{name}%23deleted-20261201T120000Z/restore")
                    assert response.status_code == 200, response.text
                else:
                    assert run_project_migrations(manager.projects_dir).migrated == [name]
            response = await client.get(f"projects/{name}")
            assert response.status_code == 200, response.text
            assert response.json()["project"]["schema_version"] == 23
        before = {p: p.read_bytes() for p in root.rglob("*.json")}
        assert run_project_migrations(manager.projects_dir).skipped == [name]
        assert {p: p.read_bytes() for p in root.rglob("*.json")} == before
        return root

    return upgrade


async def test_planning_upgrade(upgraded_v22):
    root = await upgraded_v22(
        "planning-v22.zip", "94ac61aaaa946bf9491a3e6ef3459845cc504d12d63d272e4603a0bf12778ae1", confirm=True
    )
    project = json.loads((root / "project.json").read_bytes())
    assert [ep["item_id_high_water"] for ep in project["episodes"]] == [7, 4, 4]
    assert all("script_plan_review" not in ep for ep in project["episodes"])
    assert not list((root / "drafts").rglob("script_plan*.json"))
    assert all(
        key.kind.value != "episode-script-plan" for key in ProjectArtifactManifestAdapter(root).snapshot_entries()
    )
    assert not (root / "scripts/episode_2.json").exists()
    assert episode_deletion_impact(root, project, 1).edit_timeline_count == 1
    with ZipFile(_RELEASE / "planning-v22.zip") as archive:
        for path in archive.namelist():
            if path.startswith(("planning/source/", "planning/scripts/")) and not path.endswith("/"):
                assert (root.parent / path).read_bytes() == archive.read(path)
        old = json.loads(archive.read("planning/edit_timelines/episode_1/tl-3d7be782.json"))
        revision = RevisionStore(root, "timeline", old["id"]).read(1)
        assert revision.migrated
        expected = old["revisions"][0]["content"]
        expected["audio_clips"] = expected.pop("bgm")
        assert expected["audio_clips"] == []
        for clip in expected["clips"]:
            clip["source"] = {"kind": "shot", "unit_id": clip.pop("unit_id")}
        assert revision.content == expected
        assert json.loads((root / "edit_timelines/episode_1/tl-3d7be782.json").read_bytes())["schema_version"] == 3
        assert project["metadata"] == json.loads(archive.read("planning/project.json"))["metadata"]
    report = load_migration_report(root)
    assert report
    assert report.complete
    assert (report.from_schema_version, report.to_schema_version) == (22, 23)
    assert [(a.code, a.episode) for a in report.adjusted] == [
        ("script_plan_discarded", 1),
        ("script_plan_discarded", 2),
        ("timeline_range_unknown", 1),
        ("timeline_revisions_split", 1),
    ]


@pytest.mark.parametrize(
    ("kind", "key", "digest"),
    [
        ("scenes", "scene", "62e429e9829c8c5077cce47a9087c6e718fd8c7f9c4b7842c33bc72f82f2103d"),
        ("segments", "segment", "e3c0bbd8755a498fd9e2800d31dedcc836647088ed8c6df429b9d4018772bfc9"),
        ("shots", "shot", "9b3843a8449e4a3cb2c927822d6729492267fca094521251a2eda618b1e57600"),
        ("video_units", "unit", "824cbfc536d9e10b3bad33a176c748236f3b0d31b91ff71a3a157efb24757344"),
    ],
)
async def test_formal_speech_survives_upgrade_once(upgraded_v22, kind, key, digest):
    from lib.script.reference_video.prompt_render import render_video_unit_prompt
    from lib.script.reference_video.script_preview import build_script_preview
    from lib.script.reference_video.voice_settings import VoiceRenderSettings
    from lib.script.script_structure_validator import validate_script_structure
    from lib.speech.narration_delivery import canonical_narration_text
    from lib.speech.speech_artifact_provenance import project_subtitle_utterances
    from lib.speech.speech_composition import admit_script_unit
    from server.services.admission.prompt_preview import preview_item_prompts
    from server.services.admission.video_batch_admission import storyboard_video_prompt

    root = await upgraded_v22(f"prompt-{key}-v22.zip", digest)
    manager = ProjectManager(root.parent.parent)
    script = manager.load_script_readonly(root.name, "episode_1.json")
    project = manager.load_project(root.name)
    assert validate_script_structure(script).valid
    for item in script[kind]:
        assert item["duration_seconds"] == 5
        assert json.dumps(item).count("Wait here") == 1
        speech = admit_script_unit(kind, item).preparation
        assert [cue.text for cue in project_subtitle_utterances(speech)] == ["Wait here"]
        assert "utterances" not in item
        if kind == "video_units":
            assert item["unit_id"] == "E1U1"
            assert item["source_text"] == "Lantern"
            assert item["text"] == 'Harbor\n@[Lin] <say who="Lin">Wait here</say>'
            preview = build_script_preview(item["text"], project, VoiceRenderSettings())
            assert [u.text for u in preview.utterances] == ["Wait here"]
            assert render_video_unit_prompt(item, project, VoiceRenderSettings()).prompt.count("Wait here") == 1
            continue
        if kind == "scenes":
            assert item["source_text"] == "Lantern"
        elif kind == "segments":
            assert item["novel_text"] == "Wait here"
            assert canonical_narration_text(speech) == "Wait here"
        else:
            assert item["voiceover_text"] == ""
            assert "brief" not in project
            assert (root / "source/episode_1.txt").read_text() == "Harbor"
        assert item[f"characters_in_{key}"] == ["Lin"]
        assert item["image_prompt"] in (
            "Hand edit",
            "Scene: '@[Lin] at dusk'\nComposition:\n  shot_type: Close-up\n  lighting: Warm\n  ambiance: Calm",
        )
        expected_video_prompt = "Action: Wave\nCamera_Motion: Pan Left\nAmbiance_Audio: Wind"
        if kind != "segments":
            expected_video_prompt += '\n<say who="Lin">Wait here</say>'
        assert item["video_prompt"] == expected_video_prompt
        preview = await preview_item_prompts(root.name, "episode_1.json", item[f"{key}_id"], projects=manager)
        request = storyboard_video_prompt(item, content_mode=script["content_mode"], voice_characters=None)
        assert preview.video.text == request
        assert request.count("Wait here") == (0 if kind == "segments" else 1)
        assert request.count("Avoid:") == 1
