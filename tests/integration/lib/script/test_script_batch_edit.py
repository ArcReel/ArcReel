import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactObservation,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.artifact_provenance import build_episode_script_basis
from lib.artifacts.version_manager import VersionManager
from lib.material.project_media import commit_unversioned_media_bytes, get_unversioned_media_locator
from lib.project import project_trash, revision_store
from lib.project.project_change_hints import register_project_change_batch_listener
from lib.project.project_manager import ProjectManager
from lib.project.revision_store import RevisionStore
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration
from lib.script.script_batch_edit import (
    ScriptBatchEditCommand,
    ScriptBatchEditor,
    script_revision,
)
from tests.factories import export_exchange_history
from tests.invariant_profiles import io_property_settings


def _segment(segment_id: str, *, text: str = "风吹过旷野。") -> dict[str, Any]:
    return {
        "segment_id": segment_id,
        "duration_seconds": 4,
        "novel_text": text,
        "characters_in_segment": [],
        "image_prompt": "荒野",
        "video_prompt": "转身",
        "generated_assets": {},
    }


def _script() -> dict[str, Any]:
    return {
        "episode": 1,
        "title": "第一集",
        "content_mode": "narration",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第一章"},
        "segments": [_segment("E1S01"), _segment("E1S02"), _segment("E1S03")],
    }


@pytest.fixture
def editor(tmp_path: Path) -> tuple[ProjectManager, ScriptBatchEditor, Path]:
    return _make_editor(tmp_path)


def _make_editor(tmp_path: Path, *, media: bool = False) -> tuple[ProjectManager, ScriptBatchEditor, Path]:
    pm = ProjectManager(str(tmp_path))
    pm.create_project("demo", content_mode="narration")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    project_dir = pm.get_project_path("demo")
    script = _script()
    if media:
        image = "storyboards/scene_E1S02.png"
        (project_dir / image).write_bytes(b"original")
        VersionManager(project_dir).add_version("storyboards", "E1S02", "荒野", source_file=project_dir / image)
        script["segments"][1]["generated_assets"] = {"storyboard_image": image}
    pm.save_script("demo", script, "episode_1.json")
    (project_dir / ".arcreel_artifacts.json").unlink()
    source = project_dir / "source" / "episode_1.txt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("风吹过旷野。", encoding="utf-8")
    return pm, ScriptBatchEditor(pm), project_dir


def _command(pm: ProjectManager, operations: list[dict[str, Any]]) -> ScriptBatchEditCommand:
    current = pm.load_script("demo", "episode_1.json")
    return ScriptBatchEditCommand.model_validate(
        {
            "script": "episode_1.json",
            "expected_revision": script_revision(current),
            "operations": operations,
        }
    )


def _item_claims(resource_id: str) -> dict[ArtifactKey, ArtifactManifestEntry]:
    digest = f"sha256-v1:{'a' * 64}"
    paths = {
        ArtifactKey.episode_storyboard(1, resource_id): f"storyboards/scene_{resource_id}.png",
        ArtifactKey.episode_video(1, resource_id): f"videos/scene_{resource_id}.mp4",
        ArtifactKey.episode_audio(1, resource_id): f"audio/segment_{resource_id}.wav",
        ArtifactKey.episode_subtitle(1, resource_id, "post_production"): f"subtitles/{resource_id}.json",
        ArtifactKey.episode_subtitle(1, resource_id, "use_tts"): f"subtitles/{resource_id}-tts.json",
        ArtifactKey.episode_presentation(1, resource_id, "post_production"): f"output/{resource_id}.json",
        ArtifactKey.episode_presentation(1, resource_id, "use_tts"): f"output/{resource_id}-tts.json",
    }
    return {key: ArtifactManifestEntry(artifact_path=path, basis_digest=digest) for key, path in paths.items()}


def test_multi_operation_commit_updates_manifest_and_returns_revision(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, service, project_dir = editor
    before = pm.load_script("demo", "episode_1.json")

    result = service.execute(
        "demo",
        _command(
            pm,
            [
                {"op": "update", "id": "E1S01", "fields": {"note": "保留"}},
                {"op": "move_after", "id": "E1S03", "after_id": None},
                {"op": "insert_after", "after_id": "E1S01", "item": _segment("E1S04")},
                {"op": "remove", "id": "E1S02"},
            ],
        ),
    )

    assert result.success is True
    assert result.before_revision == script_revision(before)
    saved = pm.load_script("demo", "episode_1.json")
    assert result.revision == script_revision(saved)
    assert result.revision != result.before_revision
    assert [segment["segment_id"] for segment in saved["segments"]] == ["E1S03", "E1S01", "E1S04"]
    assert saved["segments"][1]["note"] == "保留"

    adapter = ProjectArtifactManifestAdapter(project_dir)
    entry = adapter.get_entry(ArtifactKey.episode_script(1))
    assert entry is not None
    project = pm.load_project("demo")
    assert entry.basis_digest == build_episode_script_basis(project=project).digest
    assert entry.artifact_path == "scripts/episode_1.json"


def test_batch_reports_only_changed_shots_and_episode_order(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, service, _project_dir = editor
    changes = []
    unregister = register_project_change_batch_listener(lambda name, source, batch: changes.extend(batch))
    try:
        result = service.execute(
            "demo",
            _command(
                pm,
                [
                    {"op": "update", "id": "E1S01", "fields": {"note": "保留"}},
                    {"op": "update", "id": "E1S02", "fields": {"novel_text": "临时修改"}},
                    {"op": "update", "id": "E1S02", "fields": {"novel_text": "风吹过旷野。"}},
                    {"op": "move_after", "id": "E1S03", "after_id": None},
                ],
            ),
        )
    finally:
        unregister()

    assert result.success, result.problems
    assert [(change["entity_id"], change["fields"], change["important"]) for change in changes] == [
        ("E1S01", ["note"], True),
        ("1", ["segments"], False),
    ]


def test_permanent_remove_forgets_all_item_claims_in_one_manifest_commit(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, service, project_dir = editor
    adapter = ProjectArtifactManifestAdapter(project_dir)
    removed_claims = _item_claims("E1S02")
    unrelated_claim = _item_claims("E1S03")[ArtifactKey.episode_video(1, "E1S03")]
    for key, entry in removed_claims.items():
        adapter.put_entry(key, entry)
    adapter.put_entry(ArtifactKey.episode_video(1, "E1S03"), unrelated_claim)

    result = service.execute("demo", _command(pm, [{"op": "remove", "id": "E1S02"}]))

    assert result.success is True
    snapshot = adapter.snapshot_entries()
    assert not removed_claims.keys() & snapshot.keys()
    assert snapshot[ArtifactKey.episode_video(1, "E1S03")] == unrelated_claim
    assert ArtifactKey.episode_script(1) in snapshot


def test_permanent_remove_forgets_grids_that_reference_removed_items(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, service, project_dir = editor
    adapter = ProjectArtifactManifestAdapter(project_dir)

    def _completed_grid(scene_ids: list[str]) -> tuple[ArtifactKey, ArtifactManifestEntry]:
        grid = GridGeneration.create(
            episode=1,
            script_file="episode_1.json",
            scene_ids=scene_ids,
            rows=1,
            cols=2,
            grid_size="2K",
            provider="openai",
            model="gpt-image-2",
            video_aspect_ratio="9:16",
        )
        grid.status = "completed"
        grid.grid_image_path = f"grids/{grid.id}.png"
        (project_dir / grid.grid_image_path).write_bytes(b"grid")
        GridManager(project_dir).save(grid)
        key = ArtifactKey.episode_grid(1, grid.id)
        entry = ArtifactManifestEntry(
            artifact_path=grid.grid_image_path,
            basis_digest=f"sha256-v1:{'a' * 64}",
        )
        adapter.put_entry(key, entry)
        return key, entry

    orphaned_key, _orphaned_entry = _completed_grid(["E1S01", "E1S02"])
    retained_key, retained_entry = _completed_grid(["E1S01", "E1S03"])

    result = service.execute("demo", _command(pm, [{"op": "remove", "id": "E1S02"}]))

    assert result.success is True
    assert adapter.get_entry(orphaned_key) is None
    assert adapter.get_entry(retained_key) == retained_entry


@pytest.mark.parametrize("failure_index", [0, 1, 2])
def test_invalid_operation_at_any_position_writes_nothing(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path], failure_index: int
) -> None:
    pm, service, project_dir = editor
    script_path = project_dir / "scripts" / "episode_1.json"
    project_path = project_dir / "project.json"
    before_script = script_path.read_bytes()
    before_project = project_path.read_bytes()
    operations = [
        {"op": "update", "id": "E1S01", "fields": {"note": "one"}},
        {"op": "update", "id": "E1S02", "fields": {"note": "two"}},
        {"op": "update", "id": "E1S03", "fields": {"note": "three"}},
    ]
    operations[failure_index] = {"op": "remove", "id": "missing"}

    result = service.execute("demo", _command(pm, operations))

    assert result.success is False
    assert result.problems[0].code == "operation_invalid"
    assert result.problems[0].operation_index == failure_index
    assert script_path.read_bytes() == before_script
    assert project_path.read_bytes() == before_project
    assert not (project_dir / ".arcreel_artifacts.json").exists()


def test_rejected_edit_does_not_persist_project_read_migration(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    from lib.project.project_change_hints import register_project_change_listener

    pm, service, project_dir = editor
    project_path = project_dir / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project.pop("style_template_id", None)
    project["style"] = "Anime"
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    before_project = project_path.read_bytes()
    script_path = project_dir / "scripts" / "episode_1.json"
    before_script = script_path.read_bytes()
    command = _command(pm, [{"op": "update", "id": "E1S01", "fields": {"note": "stale"}}])
    command = command.model_copy(update={"expected_revision": 9999})
    events: list[tuple[str, str, tuple[str, ...]]] = []
    unregister = register_project_change_listener(lambda name, source, paths: events.append((name, source, paths)))

    try:
        result = service.execute("demo", command)
    finally:
        unregister()

    assert result.success is False
    assert result.problems[0].code == "revision_conflict"
    assert project_path.read_bytes() == before_project
    assert script_path.read_bytes() == before_script
    assert events == []


def test_episode_rebound_to_another_script_conflicts_without_writing(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    """账本此刻绑的已不是调用方读到的那份剧本：按改绑冲突拒绝，两份剧本都不写。"""

    pm, service, project_dir = editor
    current = pm.load_script("demo", "episode_1.json")
    command = ScriptBatchEditCommand.model_validate(
        {
            "episode": 1,
            "expected_script_file": "scripts/episode_1.json",
            "expected_revision": script_revision(current),
            "operations": [{"op": "update", "id": "E1S01", "fields": {"note": "stale"}}],
        }
    )
    pm.save_script("demo", {**copy.deepcopy(current), "episode": 2}, "episode_2.json")

    def _rebind(project: dict) -> None:
        next(entry for entry in project["episodes"] if entry["episode"] == 1)["script_file"] = "scripts/episode_2.json"

    pm.update_project("demo", _rebind)
    original_path = project_dir / "scripts" / "episode_1.json"
    rebound_path = project_dir / "scripts" / "episode_2.json"
    before_original = original_path.read_bytes()
    before_rebound = rebound_path.read_bytes()

    result = service.execute("demo", command)

    assert result.success is False
    assert result.script == "episode_1.json"
    assert result.problems[0].code == "revision_conflict"
    assert result.problems[0].reason == "script_binding_changed"
    assert original_path.read_bytes() == before_original
    assert rebound_path.read_bytes() == before_rebound


class _FailingManifestAdapter:
    def __init__(self, project_dir: Path):
        self._delegate = ProjectArtifactManifestAdapter(project_dir)

    def inspect_artifact(self, artifact_path: str) -> ArtifactObservation:
        return self._delegate.inspect_artifact(artifact_path)

    def get_entry(self, key: ArtifactKey):
        return self._delegate.get_entry(key)

    def snapshot_entries(self):
        return self._delegate.snapshot_entries()

    def put_entry(self, key: ArtifactKey, entry) -> bool:
        raise ArtifactManifestError("injected manifest write failure")

    def delete_entry(self, key: ArtifactKey) -> bool:
        return self._delegate.delete_entry(key)

    def replace_entries_if_matches_atomically(self, *, expected, replacements) -> bool:
        raise ArtifactManifestError("injected manifest write failure")

    def replace_entries_atomically(self, entries) -> bool:
        return self._delegate.replace_entries_atomically(entries)


class _WriteThenFailManifestAdapter(_FailingManifestAdapter):
    def __init__(self, project_dir: Path):
        super().__init__(project_dir)
        self._failed = False

    def put_entry(self, key: ArtifactKey, entry) -> bool:
        changed = self._delegate.put_entry(key, entry)
        if not self._failed:
            self._failed = True
            raise ArtifactManifestError("injected failure after manifest replacement")
        return changed

    def replace_entries_if_matches_atomically(self, *, expected, replacements) -> bool:
        changed = self._delegate.replace_entries_if_matches_atomically(
            expected=expected,
            replacements=replacements,
        )
        if not self._failed:
            self._failed = True
            raise ArtifactManifestError("injected failure after manifest replacement")
        return changed


class _ConcurrentItemClaimAdapter(_FailingManifestAdapter):
    def __init__(self, project_dir: Path):
        super().__init__(project_dir)
        self._manifest = project_dir / MANIFEST_FILENAME
        self._injected = False

    def inspect_artifact(self, artifact_path: str) -> ArtifactObservation:
        if not self._injected:
            self._injected = True
            claim = _item_claims("E1S02")[ArtifactKey.episode_audio(1, "E1S02")]
            with TemporaryDirectory() as scratch:
                outside_manifest = Path(scratch) / MANIFEST_FILENAME
                if self._manifest.exists():
                    outside_manifest.write_bytes(self._manifest.read_bytes())
                ProjectArtifactManifestAdapter(Path(scratch)).put_entry(ArtifactKey.episode_audio(1, "E1S02"), claim)
                self._manifest.write_bytes(outside_manifest.read_bytes())
        return self._delegate.inspect_artifact(artifact_path)

    def replace_entries_if_matches_atomically(self, *, expected, replacements) -> bool:
        return self._delegate.replace_entries_if_matches_atomically(
            expected=expected,
            replacements=replacements,
        )


def test_manifest_write_failure_restores_script_and_project_bytes(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, _service, project_dir = editor
    service = ScriptBatchEditor(pm, manifest_adapter_factory=_FailingManifestAdapter)
    script_path = project_dir / "scripts" / "episode_1.json"
    project_path = project_dir / "project.json"
    before_script = script_path.read_bytes()
    before_project = project_path.read_bytes()
    store = RevisionStore(project_dir, "script", "1")
    history = store.history()

    result = service.execute(
        "demo",
        _command(pm, [{"op": "update", "id": "E1S01", "fields": {"note": "must roll back"}}]),
    )

    assert result.success is False
    assert result.problems[0].code == "commit_failed"
    assert script_path.read_bytes() == before_script
    assert project_path.read_bytes() == before_project
    assert store.history() == history
    assert not (project_dir / ".arcreel_artifacts.json").exists()


def test_manifest_post_replace_failure_restores_all_three_stores(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, _service, project_dir = editor
    service = ScriptBatchEditor(pm, manifest_adapter_factory=_WriteThenFailManifestAdapter)
    script_path = project_dir / "scripts" / "episode_1.json"
    project_path = project_dir / "project.json"
    before_script = script_path.read_bytes()
    before_project = project_path.read_bytes()

    result = service.execute(
        "demo",
        _command(pm, [{"op": "update", "id": "E1S01", "fields": {"note": "must roll back"}}]),
    )

    assert result.success is False
    assert result.problems[0].code == "commit_failed"
    assert script_path.read_bytes() == before_script
    assert project_path.read_bytes() == before_project
    assert not (project_dir / ".arcreel_artifacts.json").exists()


def test_removed_claim_batch_post_replace_failure_restores_all_three_stores(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, _service, project_dir = editor
    adapter = ProjectArtifactManifestAdapter(project_dir)
    for key, entry in _item_claims("E1S02").items():
        adapter.put_entry(key, entry)
    service = ScriptBatchEditor(pm, manifest_adapter_factory=_WriteThenFailManifestAdapter)
    script_path = project_dir / "scripts" / "episode_1.json"
    project_path = project_dir / "project.json"
    manifest_path = project_dir / ".arcreel_artifacts.json"
    before = {
        "script": script_path.read_bytes(),
        "project": project_path.read_bytes(),
        "manifest": manifest_path.read_bytes(),
    }

    result = service.execute("demo", _command(pm, [{"op": "remove", "id": "E1S02"}]))

    assert result.success is False
    assert result.problems[0].code == "commit_failed"
    assert script_path.read_bytes() == before["script"]
    assert project_path.read_bytes() == before["project"]
    assert manifest_path.read_bytes() == before["manifest"]


def test_concurrent_item_claim_aborts_remove_without_overwriting_the_claim(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, _service, project_dir = editor
    service = ScriptBatchEditor(pm, manifest_adapter_factory=_ConcurrentItemClaimAdapter)
    script_path = project_dir / "scripts" / "episode_1.json"
    project_path = project_dir / "project.json"
    before_script = script_path.read_bytes()
    before_project = project_path.read_bytes()
    key = ArtifactKey.episode_audio(1, "E1S02")

    result = service.execute("demo", _command(pm, [{"op": "remove", "id": "E1S02"}]))

    assert result.success is False
    assert result.problems[0].code == "commit_failed"
    assert script_path.read_bytes() == before_script
    assert project_path.read_bytes() == before_project
    assert ProjectArtifactManifestAdapter(project_dir).get_entry(key) == _item_claims("E1S02")[key]


def test_corrupt_manifest_is_rejected_during_preflight_without_writes(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, service, project_dir = editor
    script_path = project_dir / "scripts" / "episode_1.json"
    project_path = project_dir / "project.json"
    before_script = script_path.read_bytes()
    before_project = project_path.read_bytes()
    (project_dir / ".arcreel_artifacts.json").write_text("{broken", encoding="utf-8")

    result = service.execute(
        "demo",
        _command(pm, [{"op": "update", "id": "E1S01", "fields": {"note": "rejected"}}]),
    )

    assert result.success is False
    assert result.problems[0].code == "manifest_invalid"
    assert script_path.read_bytes() == before_script
    assert project_path.read_bytes() == before_project
    assert (project_dir / ".arcreel_artifacts.json").read_text(encoding="utf-8") == "{broken"


def test_split_preserves_anchor_media(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, service, project_dir = editor
    adapter = ProjectArtifactManifestAdapter(project_dir)
    anchor_claims = _item_claims("E1S01")
    for key, entry in anchor_claims.items():
        adapter.put_entry(key, entry)
    with pm.locked_script("demo", "episode_1.json", validate=False) as script:
        script["segments"][0]["generated_assets"] = {
            "video_clip": "videos/E1S01.mp4",
            "status": "completed",
        }
        script["segments"][0]["end_frame_image"] = "end_frames/E1S01.png"
    replacement = _segment("E1S01", text="拆分后的锚点")

    result = service.execute(
        "demo",
        _command(
            pm,
            [
                {"op": "split", "id": "E1S01", "parts": [replacement, _segment("new")]},
            ],
        ),
    )

    assert result.success is True
    anchor = pm.load_script("demo", "episode_1.json")["segments"][0]
    assert anchor["generated_assets"] == {
        "video_clip": "videos/E1S01.mp4",
        "status": "completed",
    }
    assert anchor["end_frame_image"] == "end_frames/E1S01.png"
    snapshot = adapter.snapshot_entries()
    assert {key: snapshot[key] for key in anchor_claims} == anchor_claims


def _reference_project(tmp_path: Path, *, sources: dict[str, str]) -> tuple[ProjectManager, ScriptBatchEditor]:
    pm = ProjectManager(str(tmp_path))
    pm.create_project("demo", content_mode="narration")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.update_project("demo", lambda project: project.update({"generation_mode": "reference_video"}))
    pm.save_script(
        "demo",
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "video_units": [
                {
                    "unit_id": "E1U1",
                    "text": "风吹过旷野。",
                    "duration_seconds": 8,
                    "source_text": "风吹过旷野。",
                    "generated_assets": {},
                }
            ],
        },
        "episode_1.json",
    )
    source_dir = pm.get_project_path("demo") / "source"
    for filename, text in sources.items():
        source_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / filename).write_text(text, encoding="utf-8")

    def _register(project: dict) -> None:
        project["whole_source_files"] = [
            {"source_file": f"source/{filename}"} for filename in sources if filename != "episode_1.txt"
        ]
        if "episode_1.txt" in sources:
            project["episodes"][0]["source_origin"] = "own"

    pm.update_project("demo", _register)
    return pm, ScriptBatchEditor(pm)


def test_save_links_repeated_reference_units_in_source_order(tmp_path: Path) -> None:
    pm, _ = _reference_project(tmp_path, sources={"episode_1.txt": "风吹过旷野。\n🌧\n风吹过旷野。"})
    script = pm.load_script("demo", "episode_1.json")
    script["video_units"].append({**script["video_units"][0], "unit_id": "E1U2"})
    pm.save_script("demo", script, "episode_1.json")
    units = pm.load_script("demo", "episode_1.json")["video_units"]
    assert [unit["source_anchor"] for unit in units] == [{"start": 0, "end": 6}, {"start": 9, "end": 15}]


def test_source_text_from_another_episode_stays_unlinked(tmp_path: Path) -> None:
    pm, service = _reference_project(
        tmp_path,
        sources={
            "novel.txt": "夜里，风吹过旷野。天亮后，他进了城。",
            "episode_1.txt": "夜里，风吹过旷野。",
            "episode_2.txt": "天亮后，他进了城。",
        },
    )

    result = service.execute(
        "demo",
        _command(pm, [{"op": "update", "id": "E1U1", "fields": {"source_text": "天亮后，他进了城。"}}]),
    )

    assert result.success
    assert "source_anchor" not in pm.load_script("demo", "episode_1.json")["video_units"][0]
    assert pm.load_script("demo", "episode_1.json")["video_units"][0]["source_text"] == "天亮后，他进了城。"


def test_fresh_insert_takes_a_number_after_every_number_the_episode_has_used(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, service, _project_dir = editor
    assert service.execute("demo", _command(pm, [{"op": "remove", "id": "E1S03"}])).success is True

    result = service.execute(
        "demo", _command(pm, [{"op": "insert_after", "after_id": "E1S02", "item": _segment("E1S03")}])
    )

    assert result.success is True, result.problems
    assert result.affected_ids == ("E1S04",)
    saved = pm.load_script("demo", "episode_1.json")["segments"]
    assert [segment["segment_id"] for segment in saved] == ["E1S01", "E1S02", "E1S04"]
    episode = next(entry for entry in pm.load_project("demo")["episodes"] if entry["episode"] == 1)
    assert episode["item_id_high_water"] == 4


def test_later_operations_in_the_batch_address_the_issued_id(
    editor: tuple[ProjectManager, ScriptBatchEditor, Path],
) -> None:
    pm, service, _project_dir = editor

    result = service.execute(
        "demo",
        _command(
            pm,
            [
                {"op": "insert_after", "after_id": "E1S01", "item": _segment("E1S99", text="第一条新分镜")},
                {"op": "insert_after", "after_id": "E1S99", "item": _segment("E1S98", text="第二条新分镜")},
                {"op": "update", "id": "E1S99", "fields": {"novel_text": "改过的第一条"}},
                {"op": "move_after", "id": "E1S98", "after_id": None},
            ],
        ),
    )

    assert result.success is True, result.problems
    assert result.affected_ids == ("E1S04", "E1S05")
    saved = pm.load_script("demo", "episode_1.json")["segments"]
    assert [(segment["segment_id"], segment["novel_text"]) for segment in saved] == [
        ("E1S05", "第二条新分镜"),
        ("E1S01", "风吹过旷野。"),
        ("E1S04", "改过的第一条"),
        ("E1S02", "风吹过旷野。"),
        ("E1S03", "风吹过旷野。"),
    ]


@pytest.mark.invariant
@io_property_settings()
@given(
    writes=st.lists(st.sampled_from(["E1S01", "E1S02", "E1S03"]), max_size=5),
    contested=st.sampled_from(["E1S01", "E1S03"]),
    revert=st.booleans(),
)
@example(writes=["E1S01"], contested="E1S01", revert=False)
@example(writes=[], contested="E1S03", revert=True)
def test_undo_keeps_interleaved_edits_and_rejects_conflicts(writes, contested, revert):
    with TemporaryDirectory() as directory:
        pm, service, path = _make_editor(Path(directory))
        store = RevisionStore(path, "script", "1")

        def update(item, text):
            return {"op": "update", "id": item, "fields": {"novel_text": text}}

        def edit(item, text):
            result = service.execute("demo", _command(pm, [update(item, text)]))
            assert result.success
            return result.revision

        manual = "手改"
        pending = _command(pm, [update("E1S02", manual)])
        first = edit("E1S01", "初稿")
        assert service.execute("demo", pending).success
        for i, item in enumerate(writes):
            if item == "E1S02":
                manual = f"手改 {i}"
                edit(item, manual)
            else:
                edit(item, f"续写 {i}")
        before = pm.load_script("demo", "episode_1.json")["segments"]
        last = edit("E1S03", "结尾")
        store.pin(first, "render")
        undone = service.execute("demo", _command(pm, [{"op": "undo", "revision": last}]))
        assert undone.success
        assert undone.revision > last
        saved = pm.load_script("demo", "episode_1.json")
        assert [s["novel_text"] for s in saved["segments"]] == [s["novel_text"] for s in before]
        assert store.read(first).task_ids == {"render"}
        store.release(first, "render")

        latest = edit(contested, "重试")
        stale = _command(pm, [update("E1S02", "不可落盘"), update(contested, "过期")])
        current = edit(contested, "已改")
        if revert:
            current = edit(contested, "开始" if contested == "E1S01" else "结束")
        before = pm.load_script("demo", "episode_1.json")
        undo = _command(pm, [{"op": "undo", "revision": latest}])
        for command in (stale, undo):
            rejected = service.execute("demo", command)
            assert rejected.problems[0].code == "revision_conflict"
            assert rejected.revision == store.history()[-1].number == current
            assert pm.load_script("demo", "episode_1.json") == before


@pytest.mark.parametrize("op", ["undo", "restore"])
def test_revision_brings_back_deleted_shot_media(tmp_path: Path, op: str, monkeypatch) -> None:
    from collections import deque

    from lib.project.project_change_hints import project_change_source
    from lib.telemetry.client import telemetry

    pm, service, path = _make_editor(tmp_path, media=True)
    pm.update_project("demo", lambda p: p.update(is_onboarding_sample=True))
    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    versions = VersionManager(path)
    original = versions.get_versions("storyboards", "E1S02")
    key = ArtifactKey.episode_storyboard(1, "E1S02")
    manifest = ProjectArtifactManifestAdapter(path)
    manifest.put_entry(key, _item_claims("E1S02")[key])
    end_frame = "end_frames/scene_E1S02.png"
    locator = commit_unversioned_media_bytes(path, end_frame, b"end frame")
    with pm.locked_script("demo", "episode_1.json") as script:
        script["segments"][1]["end_frame_image"] = end_frame
    image = path / "storyboards/scene_E1S02.png"
    removed = service.execute("demo", _command(pm, [{"op": "remove", "id": "E1S02"}]))
    assert removed.success
    assert not image.exists()
    assert get_unversioned_media_locator(path, end_frame) is None
    target = removed.before_revision if op == "restore" else removed.revision
    with project_change_source("webui"):
        result = service.execute("demo", _command(pm, [{"op": op, "revision": target}]))
    assert result.success, result.problems
    if op == "restore":
        [event] = telemetry._queue
        assert event["event"] == "rework_performed"
        props = event["properties"]
        assert (props["action"], props["source"], props["is_sample"]) == ("script_restore", "webui", True)
    shot = pm.load_script("demo", "episode_1.json")["segments"][1]
    assert shot["segment_id"] == "E1S02"
    assert (path / shot["generated_assets"]["storyboard_image"]).read_bytes() == b"original"
    assert versions.get_versions("storyboards", "E1S02") == original
    assert (path / original["versions"][0]["file"]).read_bytes() == b"original"
    assert not project_trash.list_records(path)
    assert (path / shot["end_frame_image"]).read_bytes() == b"end frame"
    assert get_unversioned_media_locator(path, end_frame) == locator
    claim = manifest.get_entry(key)
    assert claim is not None
    assert claim.basis_digest == _item_claims("E1S02")[key].basis_digest


@pytest.mark.invariant
@io_property_settings()
@given(
    failure=st.sampled_from(["purged", "occupied", "commit"]),
    legacy=st.booleans(),
)
@example(failure="commit", legacy=True)
@example(failure="commit", legacy=False)
def test_failed_revision_does_not_partially_recover_a_batch(failure: str, legacy: bool) -> None:
    with TemporaryDirectory() as directory:
        pm, service, path = _make_editor(Path(directory), media=True)
        if legacy:
            export_exchange_history(path)
        key = ArtifactKey.episode_storyboard(1, "E1S02")
        ProjectArtifactManifestAdapter(path).put_entry(key, _item_claims("E1S02")[key])
        removed = service.execute("demo", _command(pm, [{"op": "remove", "id": uid} for uid in ("E1S01", "E1S02")]))
        assert removed.success
        image = path / "storyboards/scene_E1S02.png"
        command = _command(pm, [{"op": "restore", "revision": removed.before_revision}])
        retry = service
        if failure == "purged":
            project_trash.purge(path, next(r.id for r in project_trash.list_records(path) if r.object["id"] == "E1S02"))
        elif failure == "occupied":
            image.write_bytes(b"other")
        else:
            service = ScriptBatchEditor(pm, manifest_adapter_factory=_WriteThenFailManifestAdapter)
        records = project_trash.list_records(path)
        store = RevisionStore(path, "script", "1")
        history = store.history()
        before = pm.load_script("demo", "episode_1.json")
        result = service.execute("demo", command)
        assert not result.success
        assert pm.load_script("demo", "episode_1.json") == before
        assert store.history() == history
        assert project_trash.list_records(path) == records
        assert not VersionManager(path).has_versions("storyboards", "E1S02")
        if failure == "occupied":
            assert image.read_bytes() == b"other"
        else:
            assert not image.exists()
        if failure == "commit":
            assert retry.execute("demo", command).success
            assert image.read_bytes() == b"original"
            assert not project_trash.list_records(path)


def test_restored_revision_recovers_media_after_the_deleting_revision_expires(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(revision_store, "RECENT_LIMIT", 2)
    pm, service, path = _make_editor(tmp_path, media=True)

    def edit(op: dict):
        result = service.execute("demo", _command(pm, [op]))
        assert result.success, result.problems
        return result.revision

    remove = {"op": "remove", "id": "E1S02"}
    restore = {"op": "restore", "revision": 1}
    edit(remove)
    edit(restore)
    # 旧版只回填脚本时会遗留同镜号的删除记录。两次删除均已裁剪时不能凭时间猜。
    saved = pm.load_script("demo", "episode_1.json")
    edit(remove)
    [older] = project_trash.list_records(path)
    pm.save_script("demo", saved, "episode_1.json")
    image = path / "storyboards/scene_E1S02.png"
    image.write_bytes(b"new")
    deletion = edit(remove)
    for note in ("第一次", "第二次"):
        edit({"op": "update", "id": "E1S01", "fields": {"note": note}})
    assert [r.number for r in RevisionStore(path, "script", "1").history()] == [1, 7, 8]
    rejected = service.execute("demo", _command(pm, [{"op": "undo", "revision": deletion}]))
    assert rejected.problems[0].code == "revision_conflict"
    ambiguous = service.execute("demo", _command(pm, [restore]))
    assert ambiguous.problems[0].code == "revision_conflict"
    assert len(project_trash.list_records(path)) == 2
    project_trash.purge(path, older.id)
    assert edit(restore) == 9
    assert image.read_bytes() == b"new"
    assert not project_trash.list_records(path)


def test_legacy_revision_extras_do_not_change_undo_or_survive_next_write(editor):
    pm, service, root = editor
    edited = service.execute("demo", _command(pm, [{"op": "update", "id": "E1S01", "fields": {"note": "later"}}]))
    assert edited.success
    index = root / "revisions/script/1/index.json"
    rows = json.loads(index.read_text())
    rows[-1]["legacy_group"] = "draft"
    index.write_text(json.dumps(rows))
    undone = service.execute("demo", _command(pm, [{"op": "undo", "revision": edited.revision}]))
    assert undone.success
    assert pm.load_script("demo", "episode_1.json")["segments"][0].get("note") != "later"
    assert "legacy_group" not in index.read_text()


def test_missing_history_snapshot_is_a_revision_conflict(editor):
    pm, service, root = editor
    changed = service.execute("demo", _command(pm, [{"op": "update", "id": "E1S01", "fields": {"novel_text": "new"}}]))
    store = RevisionStore(root, "script", "1")
    (store.directory / f"{changed.before_revision}.json").unlink()
    result = service.execute("demo", _command(pm, [{"op": "undo", "revision": changed.revision}]))
    assert result.problems[0].code == "revision_conflict"
    assert pm.load_script("demo", "episode_1.json")["segments"][0]["novel_text"] == "new"


def test_invalid_move_anchor_leaves_script_unchanged():
    from lib.script.script_editor import ScriptEditError, move_segment

    script = _script()
    with pytest.raises(ScriptEditError):
        move_segment(script, "E1S01", "missing")
    assert script == _script()


def test_update_replacements_apply_exact_once_and_track_regeneration(editor):
    pm, service, _root = editor
    result = service.execute(
        "demo",
        _command(
            pm,
            [
                {
                    "op": "update",
                    "id": "E1S01",
                    "fields": {"duration_seconds": 6},
                    "replacements": {
                        "novel_text": [{"old_text": "旷野", "new_text": "荒原"}],
                        "video_prompt": [{"old_text": "转身", "new_text": "缓步转身望向远山"}],
                    },
                }
            ],
        ),
    )
    assert result.success is True
    assert result.regeneration_required_ids == ("E1S01",)
    saved = pm.load_script("demo", "episode_1.json")["segments"][0]
    assert saved["duration_seconds"] == 6
    assert saved["novel_text"] == "风吹过荒原。"
    assert saved["video_prompt"] == "缓步转身望向远山"


@pytest.mark.parametrize(
    ("initial_text", "old_text"),
    [
        ("风吹过旷野。", "不存在的片段"),
        ("风吹过旷野，又吹过旷野。", "旷野"),
    ],
)
def test_update_replacements_reject_missing_or_ambiguous_match_atomically(editor, initial_text: str, old_text: str):
    pm, service, root = editor
    seeded = service.execute(
        "demo",
        _command(pm, [{"op": "update", "id": "E1S01", "fields": {"novel_text": initial_text}}]),
    )
    assert seeded.success is True
    script_path = root / "scripts" / "episode_1.json"
    before = script_path.read_bytes()

    rejected = service.execute(
        "demo",
        _command(
            pm,
            [
                {"op": "update", "id": "E1S02", "fields": {"note": "不应落盘"}},
                {
                    "op": "update",
                    "id": "E1S01",
                    "replacements": {"novel_text": [{"old_text": old_text, "new_text": "荒原"}]},
                },
            ],
        ),
    )
    assert rejected.success is False
    assert rejected.problems[0].code == "operation_invalid"
    assert rejected.problems[0].operation_index == 1
    assert rejected.problems[0].unit_id == "E1S01"
    assert rejected.problems[0].locations[0].path == ("operations", 1, "replacements", "novel_text", 0)
    assert script_path.read_bytes() == before


def test_reference_unit_say_voiceover_and_fail_loud_write_boundary(tmp_path: Path):
    from lib.speech.narration_delivery import canonical_narration_text
    from lib.speech.speech_composition import SpeechMode, admit_script_unit

    pm = ProjectManager(str(tmp_path))
    pm.create_project("ref-demo", content_mode="drama")
    pm.create_project_metadata("ref-demo", "RefDemo", "Anime", "drama", extras={"generation_mode": "reference_video"})
    pm.add_character("ref-demo", "林晓", "女主")
    pm.add_scenes_batch("ref-demo", {"站台": {"description": "夜晚车站站台"}})
    pm.save_script(
        "ref-demo",
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "drama",
            "video_units": [
                {
                    "unit_id": "E1U1",
                    "text": '@[站台] 远景，@[林晓] 回头，<say who="林晓">车来了！</say>',
                    "voiceover": "",
                    "duration_seconds": 5,
                    "generated_assets": {},
                }
            ],
        },
        "episode_1.json",
    )
    service = ScriptBatchEditor(pm)

    def run(ops: list[dict[str, Any]]):
        current = pm.load_script("ref-demo", "episode_1.json")
        cmd = ScriptBatchEditCommand.model_validate(
            {"script": "episode_1.json", "expected_revision": script_revision(current), "operations": ops}
        )
        return service.execute("ref-demo", cmd)

    narration_only = run(
        [
            {
                "op": "append",
                "items": [
                    {
                        "text": "@[站台] 空镜，雨水打湿长椅。",
                        "voiceover": "那趟末班车终究没有停下。",
                        "duration_seconds": 4,
                    }
                ],
            }
        ]
    )
    assert narration_only.success is True, narration_only.problems
    saved_units = pm.load_script("ref-demo", "episode_1.json")["video_units"]
    admission = admit_script_unit("video_units", saved_units[1])
    assert admission.allowed is True
    assert admission.mode is SpeechMode.NARRATOR_VOICEOVER
    assert canonical_narration_text(admission.preparation) == "那趟末班车终究没有停下。"

    for bad_fields, expected_code in [
        ({"text": '@[站台] 中景，<say who="林晓">未闭合'}, "parse_failed"),
        ({"text": "@[站台] 中景，@[未闭合角色"}, "parse_failed"),
        ({"text": '@[站台] 中景，<say who="">谁在说话</say>'}, "empty_speaker"),
        ({"text": '@[站台] 中景，<say who="路人甲">你好</say>'}, "references_invalid"),
        (
            {
                "text": '@[站台] 中景，<say who="林晓">车来了！</say>',
                "voiceover": "与此同时旁白响起。",
            },
            "mixed_speech",
        ),
    ]:
        before_bytes = (pm.get_project_path("ref-demo") / "scripts" / "episode_1.json").read_bytes()
        failed = run([{"op": "update", "id": "E1U1", "fields": bad_fields}])
        assert failed.success is False, (bad_fields, failed)
        assert failed.problems[0].code == expected_code
        assert failed.problems[0].unit_id == "E1U1"
        assert (pm.get_project_path("ref-demo") / "scripts" / "episode_1.json").read_bytes() == before_bytes


def test_drama_scene_inline_say_and_voiceover_fail_loud_write_boundary(tmp_path: Path):
    from lib.speech.narration_delivery import canonical_narration_text
    from lib.speech.speech_composition import SpeechMode, admit_script_unit

    pm = ProjectManager(str(tmp_path))
    pm.create_project("drama-demo", content_mode="drama")
    pm.create_project_metadata("drama-demo", "DramaDemo", "Anime", "drama", extras={"generation_mode": "storyboard"})
    pm.add_character("drama-demo", "沈青", "女主")
    pm.save_script(
        "drama-demo",
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "drama",
            "scenes": [
                {
                    "scene_id": "E1S01",
                    "duration_seconds": 6,
                    "characters_in_scene": ["沈青"],
                    "scenes": [],
                    "props": [],
                    "image_prompt": "@[沈青] 站在走廊窗前",
                    "video_prompt": '镜头推近，沈青侧身，<say who="沈青">别回头。</say>',
                    "voiceover": "",
                    "generated_assets": {},
                }
            ],
        },
        "episode_1.json",
    )
    service = ScriptBatchEditor(pm)

    def run(ops: list[dict[str, Any]]):
        current = pm.load_script("drama-demo", "episode_1.json")
        cmd = ScriptBatchEditCommand.model_validate(
            {"script": "episode_1.json", "expected_revision": script_revision(current), "operations": ops}
        )
        return service.execute("drama-demo", cmd)

    added = run(
        [
            {
                "op": "append",
                "items": [
                    {
                        "characters_in_scene": [],
                        "image_prompt": "走廊尽头的空窗",
                        "video_prompt": "窗帘随风轻摆",
                        "voiceover": "那一夜谁也没有再开口。",
                        "duration_seconds": 5,
                    }
                ],
            }
        ]
    )
    assert added.success is True, added.problems
    scenes = pm.load_script("drama-demo", "episode_1.json")["scenes"]
    char_adm = admit_script_unit("scenes", scenes[0])
    assert char_adm.mode is SpeechMode.CHARACTER_SPEECH
    assert [(u.speaker, u.text) for u in char_adm.preparation.utterances] == [("沈青", "别回头。")]
    vo_adm = admit_script_unit("scenes", scenes[1])
    assert vo_adm.mode is SpeechMode.NARRATOR_VOICEOVER
    assert canonical_narration_text(vo_adm.preparation) == "那一夜谁也没有再开口。"

    for bad_fields, expected_code in [
        ({"video_prompt": '镜头推近，<say who="沈青">未闭合'}, "parse_failed"),
        ({"video_prompt": '镜头推近，<say who="">空说话人</say>'}, "empty_speaker"),
        ({"video_prompt": '镜头推近，<say who="未知角色">你好</say>'}, "references_invalid"),
        ({"voiceover": "与沈青台词冲突的旁白"}, "mixed_speech"),
    ]:
        failed = run([{"op": "update", "id": "E1S01", "fields": bad_fields}])
        assert failed.success is False, (bad_fields, failed)
        assert failed.problems[0].code == expected_code

    bom_vo = run([{"op": "update", "id": "E1S01", "fields": {"voiceover": "\ufeff\x00"}}])
    assert bom_vo.success is True, bom_vo.problems
    assert admit_script_unit("scenes", pm.load_script("drama-demo", "episode_1.json")["scenes"][0]).mode is (
        SpeechMode.CHARACTER_SPEECH
    )

    seeded = pm.load_script("drama-demo", "episode_1.json")
    seeded["scenes"][0]["voiceover"] = "升级遗留旁白"
    seeded["scenes"][0]["needs_replan"] = True
    pm.save_script("drama-demo", seeded, "episode_1.json")

    split_res = run(
        [
            {
                "op": "split",
                "id": "E1S01",
                "parts": [
                    {
                        "characters_in_scene": ["沈青"],
                        "image_prompt": "@[沈青] 站在走廊窗前",
                        "video_prompt": '镜头推近，沈青侧身，<say who="沈青">别回头。</say>',
                        "voiceover": "",
                        "needs_replan": True,
                        "duration_seconds": 3,
                    },
                    {
                        "characters_in_scene": ["沈青"],
                        "image_prompt": "@[沈青] 站在走廊窗前",
                        "video_prompt": "镜头推近，沈青侧身，",
                        "voiceover": "升级遗留旁白",
                        "needs_replan": True,
                        "duration_seconds": 3,
                    },
                ],
            }
        ]
    )
    assert split_res.success is True, split_res.problems
    split_scenes = pm.load_script("drama-demo", "episode_1.json")["scenes"]
    assert admit_script_unit("scenes", split_scenes[0]).allowed is True
    assert admit_script_unit("scenes", split_scenes[1]).allowed is True
