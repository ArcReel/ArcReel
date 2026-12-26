"""Real-ProjectManager integration tests for apply_grid_split."""

import json
import logging
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from lib.artifacts.artifact_activation import (
    ArtifactCurrencyResolver,
    register_artifact_entries_atomically,
    register_current_artifact,
    register_current_resource_artifact,
)
from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.version_manager import VersionManager
from lib.project.project_change_hints import register_project_change_batch_listener
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.reference_index import FileOwner, ReferenceIndex
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration, ReferenceImage
from server.routers.episodes import shot_status
from server.routers.projects import versions as versions_router
from server.services.grid import grid_split as grid_split_module
from server.services.grid.grid_split import GridImageNotReadyError, apply_grid_split
from server.services.grid.grid_submission import commit_grid_submission, grid_submission_section, plan_grid_submission
from server.services.tasks.generation_tasks import execute_storyboard_task
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.fakes import bind_session_factory, stage_and_commit, use_generation_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import fake_resolve_ctx


@pytest.fixture
def project_with_script(tmp_path, db_factory, monkeypatch, request):
    bind_session_factory(monkeypatch, db_factory)
    p = tmp_path / "projects" / "test-project"
    for d in ("storyboards", "grids", "scripts"):
        (p / d).mkdir(parents=True)
    (p / "project.json").write_text(
        json.dumps(
            {
                "name": "test-project",
                "title": "Test",
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "style": "realistic",
                "content_mode": "narration",
                "aspect_ratio": "9:16",
                "generation_mode": "storyboard",
                "grid_storyboard": True,
                "episodes": [{"episode": 1, "script_file": "episode_1.json"}],
                "characters": {},
            }
        ),
        encoding="utf-8",
    )
    (p / "scripts" / "episode_1.json").write_text(
        json.dumps(
            {
                "episode": 1,
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": f"E1S0{i}",
                        "episode": 1,
                        "image_prompt": f"scene {i}",
                        "video_prompt": f"action {i}",
                        "generated_assets": {"storyboard_image": None, "video_clip": None, "status": "pending"},
                    }
                    for i in range(1, getattr(request, "param", 3) + 1)
                ],
            }
        ),
        encoding="utf-8",
    )
    use_project_manager(monkeypatch, ProjectManager.for_project_dir(p))
    return p


@pytest.fixture
def grid_with_image(project_with_script):
    grid = GridGeneration.create(
        episode=1,
        script_file="episode_1.json",
        scene_ids=[
            item["segment_id"]
            for item in json.loads((project_with_script / "scripts/episode_1.json").read_text())["segments"]
        ],
        rows=2,
        cols=2,
        grid_size="2K",
        provider="openai",
        model="gpt-image-2",
        video_aspect_ratio="9:16",
        prompt="p",
    )
    grid.status = "completed"
    grid.grid_image_path = f"grids/{grid.id}.png"
    Image.new("RGB", (400, 400), color=(30, 60, 90)).save(project_with_script / "grids" / f"{grid.id}.png")
    GridManager(project_with_script).save(grid)
    return grid


def _register_grid(project_path, grid):
    assert register_current_resource_artifact(project_path, resource_type="grids", resource_id=grid.id)


async def test_split_writes_cells_versions_script_manifest_and_supports_restore(project_with_script, grid_with_image):
    grid = grid_with_image
    storyboards = project_with_script / "storyboards"
    (storyboards / "scene_E1S01.png").write_bytes(b"old-bytes")
    _register_grid(project_with_script, grid)

    captured_batches: list[tuple[str, tuple[dict, ...]]] = []
    unregister = register_project_change_batch_listener(
        lambda project_name, _source, changes: captured_batches.append((project_name, tuple(changes)))
    )
    try:
        result = await apply_grid_split("test-project", grid)
    finally:
        unregister()

    assert result.updated_scene_ids == ["E1S01", "E1S02", "E1S03"]
    assert result.missing_scene_ids == []
    assert len(captured_batches) == 1
    event_project, event_changes = captured_batches[0]
    assert event_project == "test-project"
    assert len(event_changes) == 1
    split_event = event_changes[0]
    assert split_event["entity_type"] == "grid"
    assert split_event["action"] == "grid_split_done"
    assert split_event["entity_id"] == grid.id
    assert split_event["script_file"] == "episode_1.json"
    assert result.asset_fingerprints
    assert split_event["asset_fingerprints"] == result.asset_fingerprints
    assert f"grids/{grid.id}.png" in result.asset_fingerprints
    for sid in ("E1S01", "E1S02", "E1S03"):
        assert f"storyboards/scene_{sid}.png" in result.asset_fingerprints
    for sid in ("E1S01", "E1S02", "E1S03"):
        assert (storyboards / f"scene_{sid}.png").exists()
        assert not (storyboards / f"scene_{sid}_first.png").exists()

    versions = VersionManager(project_with_script)
    e1s01 = versions.get_versions("storyboards", "E1S01")
    assert len(e1s01["versions"]) >= 2

    script = json.loads((project_with_script / "scripts" / "episode_1.json").read_text(encoding="utf-8"))
    for idx, seg in enumerate(script["segments"]):
        assert seg["generated_assets"]["storyboard_image"] == f"storyboards/scene_{seg['segment_id']}.png"
        record = versions.get_current_record("storyboards", seg["segment_id"])
        assert record is not None
        assert record["source"] == "grid_split"
        basis = record["artifact_image_basis"]
        assert basis["kind"] == "artifact-visual/grid-member"
        assert basis["inputs"]["group_id"] == grid.id
        assert basis["inputs"]["cell"]["cell_index"] == idx

    saved = GridManager(project_with_script).get(grid.id)
    assert saved is not None
    assert saved.split_at is not None

    selected_v = versions.get_current_version("storyboards", "E1S01")
    assert selected_v is not None
    restored = await versions_router.restore_version("test-project", "storyboards", "E1S01", selected_v)
    assert restored["success"] is True

    resolver = ArtifactCurrencyResolver(project_with_script)
    for sid in ("E1S01", "E1S02", "E1S03"):
        assert (
            resolver.compare(
                ArtifactKey.episode_storyboard(1, sid), artifact_path=f"storyboards/scene_{sid}.png"
            ).status
            is ArtifactStatus.CURRENT
        )


@pytest.mark.parametrize("legacy", [False, True])
async def test_grid_currency_ignores_video_edits_but_tracks_image_edits(project_with_script, grid_with_image, legacy):
    root, grid = project_with_script, grid_with_image
    _register_grid(root, grid)
    await apply_grid_split("test-project", grid)
    keys = {
        ArtifactKey.episode_grid(1, grid.id): ("grids", grid.id, grid.grid_image_path),
        ArtifactKey.episode_storyboard(1, "E1S02"): ("storyboards", "E1S02", "storyboards/scene_E1S02.png"),
    }
    if legacy:
        resolver = ArtifactCurrencyResolver(root)
        versions = VersionManager(root)
        for key, (bucket, resource_id, path) in keys.items():
            basis = resolver.resolve_basis(key)
            assert basis is not None
            inputs = basis.to_evidence_dict()["inputs"]
            assert isinstance(inputs, dict)
            for cell in inputs["cells"] if "cells" in inputs else [inputs["cell"]]:
                index = cell["cell_index"]
                cell["transition"] = (
                    {"from_resource_id": grid.scene_ids[index - 1], "action": f"action {index}"} if index else None
                )
            old = ArtifactBasis.build(basis.kind, kind_version=1, inputs=inputs)
            versions.add_version(bucket, resource_id, "", root / path, artifact_image_basis=old.to_evidence_dict())
            register_artifact_entries_atomically(
                root, {key: ArtifactManifestEntry(artifact_path=path, basis_digest=old.digest)}
            )

    script_path = root / "scripts" / grid.script_file
    script = json.loads(script_path.read_text())
    for field, index, status in [
        ("video_prompt", 0, ArtifactStatus.CURRENT),
        ("image_prompt", 1, ArtifactStatus.STALE),
    ]:
        script["segments"][index][field] = "changed"
        script_path.write_text(json.dumps(script))
        resolver = ArtifactCurrencyResolver(root)
        for key, (_, _, path) in keys.items():
            assert resolver.compare(key, artifact_path=path).status is status


@pytest.fixture
async def split_storyboards(project_with_script, grid_with_image, monkeypatch):
    root = project_with_script
    register_current_artifact(root, ArtifactKey.episode_script(1))
    _register_grid(root, grid_with_image)
    await apply_grid_split("test-project", grid_with_image)

    class Generator:
        versions = VersionManager(root)

        async def generate_image_async(self, *, resource_id, commit_formal_output, **kwargs):
            current = root / f"storyboards/scene_{resource_id}.png"
            staged = current.with_name(".single.png")
            return current, await stage_and_commit(commit_formal_output, staged, current, b"single", {})

    use_generation_context(monkeypatch, fake_resolve_ctx(Generator()))
    return root, grid_with_image


@pytest.fixture
async def replaced_storyboard(split_storyboards):
    root, grid = split_storyboards
    result = await execute_storyboard_task(
        "test-project", "E1S01", {"script_file": grid.script_file, "prompt": "scene 1"}
    )
    assert result["version"] == 2
    app = FastAPI()
    override_auth(app)
    app.include_router(shot_status.router, dependencies=AUTH_DEPENDENCIES)
    app.include_router(versions_router.router, dependencies=AUTH_DEPENDENCIES)
    with TestClient(app, base_url="http://testserver/projects/test-project/") as client:
        yield root / "scripts" / grid.script_file, grid, client


def test_single_shot_replaces_only_its_grid_cell_and_allows_prompt_keep(replaced_storyboard):
    path, _, client = replaced_storyboard
    script = json.loads(path.read_text())
    shots = client.get("episodes/1/shot-status").json()["shots"]
    resolver = ArtifactCurrencyResolver(path.parents[1])
    for sid, kind in [("E1S01", "storyboard-image"), ("E1S02", "grid-member")]:
        basis = resolver.resolve_basis(ArtifactKey.episode_storyboard(1, sid))
        assert basis is not None
        assert basis.kind == f"artifact-visual/{kind}"
        assert shots[sid]["storyboard_status"] == "current"
    assert shots["E1S01"]["storyboard_stale_diff"] is None

    script["segments"][0]["image_prompt"] = "night scene"
    path.write_text(json.dumps(script))
    edited = client.get("episodes/1/shot-status").json()["shots"]["E1S01"]
    assert edited["storyboard_status"] == "stale"
    diff = edited["storyboard_stale_diff"]
    assert diff["prompt_changed"] is True
    assert diff["reasons"] == ["prompt_changed"]
    assert diff["keep_token"]
    keep = {"episode_id": 1, "unit_id": "E1S01", "keep_token": diff["keep_token"]}
    assert client.post("storyboards/keep", json=keep).is_success


def test_restore_switches_between_grid_cell_and_single_shot(replaced_storyboard):
    path, _, client = replaced_storyboard
    for version, kind in [(1, "grid-member"), (2, "storyboard-image")]:
        restored = client.post(f"versions/storyboards/E1S01/restore/{version}")
        assert restored.json()["current_version"] == version
        resolver = ArtifactCurrencyResolver(path.parents[1])
        basis = resolver.resolve_basis(ArtifactKey.episode_storyboard(1, "E1S01"))
        assert basis is not None
        assert basis.kind == f"artifact-visual/{kind}"
        shot = client.get("episodes/1/shot-status").json()["shots"]["E1S01"]
        assert shot["storyboard_status"] == "current"


def test_legacy_grid_fields_do_not_override_selected_storyboards(replaced_storyboard):
    path, grid, client = replaced_storyboard
    root = path.parents[1]
    record = VersionManager(root).get_current_record("storyboards", "E1S01")
    basis = record["artifact_image_basis"]
    assert basis["kind"] == "artifact-visual/storyboard-image"
    entry = ProjectArtifactManifestAdapter(root).get_entry(ArtifactKey.episode_storyboard(1, "E1S01"))
    assert entry.basis_digest == basis["digest"]

    script = json.loads(path.read_text())
    script["segments"][0]["generated_assets"].update(grid_id=grid.id, grid_cell_index=0)
    script["segments"][1]["generated_assets"].update(grid_id="wrong-grid", grid_cell_index=2)
    path.write_text(json.dumps(script))

    shots = client.get("episodes/1/shot-status").json()["shots"]
    for sid in ("E1S01", "E1S02"):
        assert shots[sid]["storyboard_status"] == "current", shots[sid]["storyboard_stale_diff"]


def test_grid_file_owner_comes_from_the_grid_record_without_a_manifest(project_with_script, grid_with_image):
    root = project_with_script
    project = json.loads((root / "project.json").read_text())
    project["episodes"][0]["script_file"] = "scripts/episode_1.json"
    (root / "project.json").write_text(json.dumps(project))
    script_path = root / "scripts/episode_1.json"
    script = json.loads(script_path.read_text())
    script["segments"][0]["generated_assets"].update(grid_id="grid_orphan", grid_cell_index=0)
    script_path.write_text(json.dumps(script))
    (root / "grids/grid_broken.json").write_text("{broken")

    index = ReferenceIndex.build(root)
    assert index.reference_of(grid_with_image.grid_image_path).owner == FileOwner(
        "grid", id=grid_with_image.id, episode=1
    )
    assert index.reference_of("grids/grid_broken.png").owner == FileOwner("grid", id="grid_broken")
    assert not index.contains_resource("grids", "grid_orphan")


async def test_split_skips_missing_scenes_and_requires_registered_grid_image(
    project_with_script, grid_with_image, caplog
):
    # Missing grid image raises GridImageNotReadyError
    grid_img = project_with_script / "grids" / f"{grid_with_image.id}.png"
    original_bytes = grid_img.read_bytes()
    grid_img.unlink()
    with pytest.raises(GridImageNotReadyError):
        await apply_grid_split("test-project", grid_with_image)
    grid_img.write_bytes(original_bytes)

    # Unregistered grid raises without touching storyboards or script
    script_file = project_with_script / "scripts" / "episode_1.json"
    script_before = script_file.read_bytes()
    with pytest.raises(GridImageNotReadyError, match="registered"):
        await apply_grid_split("test-project", grid_with_image)
    assert script_file.read_bytes() == script_before
    assert not list((project_with_script / "storyboards").iterdir())

    # Register grid while all 3 scenes exist, then delete scenes from script -> only surviving scene splits
    _register_grid(project_with_script, grid_with_image)
    script = json.loads(script_file.read_text(encoding="utf-8"))
    script["segments"] = [seg for seg in script["segments"] if seg["segment_id"] == "E1S01"]
    script_file.write_text(json.dumps(script), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="server.services.grid.grid_split"):
        result = await apply_grid_split("test-project", grid_with_image)

    assert result.missing_scene_ids == ["E1S02", "E1S03"]
    assert (project_with_script / "storyboards" / "scene_E1S01.png").exists()
    assert not (project_with_script / "storyboards" / "scene_E1S02.png").exists()
    assert any("E1S02" in r.getMessage() and "E1S03" in r.getMessage() for r in caplog.records)


async def test_split_cells_from_stale_grid_remain_stale(project_with_script, grid_with_image):
    _register_grid(project_with_script, grid_with_image)
    script_file = project_with_script / "scripts" / "episode_1.json"
    script = json.loads(script_file.read_text(encoding="utf-8"))
    script["segments"][0]["image_prompt"] = "changed after composite"
    script_file.write_text(json.dumps(script), encoding="utf-8")

    await apply_grid_split("test-project", grid_with_image)

    resolver = ArtifactCurrencyResolver(project_with_script)
    for sid in ("E1S01", "E1S02", "E1S03"):
        assert (
            resolver.compare(
                ArtifactKey.episode_storyboard(1, sid), artifact_path=f"storyboards/scene_{sid}.png"
            ).status
            is ArtifactStatus.STALE
        )


async def test_split_rolls_back_sidecars_on_manifest_failure_and_mid_flight_claim_loss(
    project_with_script, grid_with_image
):
    project_file = project_with_script / "project.json"
    script_file = project_with_script / "scripts" / "episode_1.json"
    grid_file = project_with_script / "grids" / f"{grid_with_image.id}.json"
    storyboards = project_with_script / "storyboards"
    for idx, sid in enumerate(("E1S01", "E1S02", "E1S03"), start=1):
        (storyboards / f"scene_{sid}.png").write_bytes(f"old-{idx}".encode())
    versions = VersionManager(project_with_script)
    versions.add_version("storyboards", "E1S01", "old", source_file=storyboards / "scene_E1S01.png")
    _register_grid(project_with_script, grid_with_image)

    snapshots = {
        "project": project_file.read_bytes(),
        "script": script_file.read_bytes(),
        "grid": grid_file.read_bytes(),
        "history": versions.get_versions("storyboards", "E1S01"),
        **{sid: (storyboards / f"scene_{sid}.png").read_bytes() for sid in ("E1S01", "E1S02", "E1S03")},
    }

    def _fail_register(*_args, **_kwargs):
        raise RuntimeError("manifest commit failed")

    with pytest.raises(RuntimeError, match="manifest commit failed"):
        await apply_grid_split("test-project", grid_with_image, register_entries=_fail_register)

    assert project_file.read_bytes() == snapshots["project"]
    assert script_file.read_bytes() == snapshots["script"]
    assert grid_file.read_bytes() == snapshots["grid"]
    assert versions.get_versions("storyboards", "E1S01") == snapshots["history"]
    for sid in ("E1S01", "E1S02", "E1S03"):
        assert (storyboards / f"scene_{sid}.png").read_bytes() == snapshots[sid]

    # Source claim deleted just before batch registration rolls back via ArtifactManifestError
    source_key = ArtifactKey.episode_grid(1, grid_with_image.id)
    from lib.artifacts.artifact_registration import register_artifact_entries_atomically

    def _revoke_then_register(project_path, *, entries, expected_entries):
        assert ProjectArtifactManifestAdapter(project_path).delete_entry(source_key)
        register_artifact_entries_atomically(project_path, entries=entries, expected_entries=expected_entries)

    with pytest.raises(ArtifactManifestError, match="changed during batch registration"):
        await apply_grid_split("test-project", grid_with_image, register_entries=_revoke_then_register)

    assert script_file.read_bytes() == snapshots["script"]
    assert grid_file.read_bytes() == snapshots["grid"]
    adapter = ProjectArtifactManifestAdapter(project_with_script)
    for sid in ("E1S01", "E1S02", "E1S03"):
        assert adapter.get_entry(ArtifactKey.episode_storyboard(1, sid)) is None


async def test_split_rolls_back_on_reference_or_composite_mutation_and_cleans_staged_files(
    project_with_script, grid_with_image
):
    project_file = project_with_script / "project.json"
    project = json.loads(project_file.read_text(encoding="utf-8"))
    project["characters"] = {"Alice": {"description": "hero", "character_sheet": "characters/Alice.png"}}
    project_file.write_text(json.dumps(project), encoding="utf-8")
    sheet = project_with_script / "characters" / "Alice.png"
    sheet.parent.mkdir()
    Image.new("RGB", (4, 4), color=(10, 20, 30)).save(sheet)
    grid_with_image.reference_images = [ReferenceImage(path="characters/Alice.png", name="Alice", ref_type="character")]
    GridManager(project_with_script).save(grid_with_image)
    _register_grid(project_with_script, grid_with_image)
    assert register_current_resource_artifact(project_with_script, resource_type="characters", resource_id="Alice")

    # Mutate reference while building cell basis -> rollback
    original_build = grid_split_module.build_grid_member_storyboard_visual_basis
    mutated = False

    def _mutate_ref_then_build(**kwargs):
        nonlocal mutated
        if not mutated:
            mutated = True
            Image.new("RGB", (4, 4), color=(90, 80, 70)).save(sheet)
        return original_build(**kwargs)

    with (
        patch.object(
            grid_split_module,
            "build_grid_member_storyboard_visual_basis",
            side_effect=_mutate_ref_then_build,
        ),
        pytest.raises(GridImageNotReadyError, match="changed while being split"),
    ):
        await apply_grid_split("test-project", grid_with_image)
    assert mutated is True
    assert not list((project_with_script / "storyboards").glob("scene_*.png"))

    # Stale grid whose composite image is replaced mid-split also rolls back completely.
    script_file = project_with_script / "scripts" / "episode_1.json"
    edited_script = json.loads(script_file.read_text(encoding="utf-8"))
    edited_script["segments"][0]["image_prompt"] = "stale prompt for composite swap"
    script_file.write_text(json.dumps(edited_script), encoding="utf-8")

    grid_image = project_with_script / "grids" / f"{grid_with_image.id}.png"
    original_grid_bytes = grid_image.read_bytes()
    original_stale_build = grid_split_module.build_stale_grid_member_storyboard_visual_basis
    composite_swapped = False

    def _swap_composite_then_build(**kwargs):
        nonlocal composite_swapped
        if not composite_swapped:
            composite_swapped = True
            Image.new("RGB", (400, 400), color=(200, 120, 40)).save(grid_image)
        return original_stale_build(**kwargs)

    with (
        patch.object(
            grid_split_module,
            "build_stale_grid_member_storyboard_visual_basis",
            side_effect=_swap_composite_then_build,
        ),
        pytest.raises(GridImageNotReadyError, match="changed while being split"),
    ):
        await apply_grid_split("test-project", grid_with_image)
    assert composite_swapped is True
    assert not list((project_with_script / "storyboards").glob("scene_*.png"))
    versions = VersionManager(project_with_script)
    adapter = ProjectArtifactManifestAdapter(project_with_script)
    for sid in ("E1S01", "E1S02", "E1S03"):
        assert versions.get_versions("storyboards", sid)["versions"] == []
        assert adapter.get_entry(ArtifactKey.episode_storyboard(1, sid)) is None
    saved_after_stale_swap = GridManager(project_with_script).get(grid_with_image.id)
    assert saved_after_stale_swap is not None
    assert saved_after_stale_swap.split_at is None
    grid_image.write_bytes(original_grid_bytes)

    # Partial cell save failure cleans staged temp files
    original_save = Image.Image.save

    def _fail_cell_save(image, target, *args, **kwargs):
        if ".grid-split" in str(target):
            target.write_bytes(b"partial-cell")
            raise RuntimeError("cell save failed")
        return original_save(image, target, *args, **kwargs)

    with (
        patch.object(Image.Image, "save", _fail_cell_save),
        pytest.raises(RuntimeError, match="cell save failed"),
    ):
        await apply_grid_split("test-project", grid_with_image)
    assert not list((project_with_script / "storyboards").glob(".*.grid-split.png"))
    assert not list((project_with_script / "grids").glob(f".{grid_with_image.id}.*.split-source.png"))


@pytest.mark.parametrize(("grid_ratio", "expect_landscape"), [("16:9", True), (None, False)])
async def test_split_uses_frozen_grid_ratio_and_falls_back_to_project_ratio(
    project_with_script, grid_with_image, grid_ratio, expect_landscape
):
    grid_with_image.video_aspect_ratio = grid_ratio
    GridManager(project_with_script).save(grid_with_image)
    _register_grid(project_with_script, grid_with_image)

    await apply_grid_split("test-project", grid_with_image)

    with Image.open(project_with_script / "storyboards" / "scene_E1S01.png") as cell:
        width, height = cell.size
    if expect_landscape:
        assert width > height
        assert abs(width / height - 16 / 9) < 0.05
    else:
        assert height > width
        assert abs(height / width - 16 / 9) < 0.05


@pytest.mark.parametrize("project_with_script", [4], indirect=True)
async def test_missing_split_storyboard_preserves_remaining_grid(project_with_script, grid_with_image):
    root, grid = project_with_script, grid_with_image
    _register_grid(root, grid)
    await apply_grid_split("test-project", grid, scene_ids=["E1S01"])
    (root / "storyboards/scene_E1S01.png").unlink()

    async with grid_submission_section("test-project") as section:
        plan = await plan_grid_submission(
            project=json.loads((root / "project.json").read_text()),
            project_path=root,
            script=json.loads((root / "scripts" / grid.script_file).read_text()),
            script_file=grid.script_file,
            episode=1,
            scene_ids=None,
            missing_only=True,
            section=section,
            active_grid_tasks=AsyncMock(return_value=set()),
        )
        assert plan.unsplit_grid_ids == [grid.id]
        tasks = commit_grid_submission(plan, root)
    assert [task.grid.scene_ids for task in tasks] == [["E1S01"]]
    remaining = GridManager(root).get(grid.id)
    assert remaining is not None
    result = await apply_grid_split("test-project", remaining, scene_ids=list(remaining.unsplit_scene_ids))
    assert result.updated_scene_ids == ["E1S02", "E1S03", "E1S04"]


@pytest.mark.parametrize("project_with_script", [4], indirect=True)
async def test_resume_partial_grid_preserves_replaced_storyboard(project_with_script, grid_with_image):
    grid = grid_with_image
    _register_grid(project_with_script, grid)
    await apply_grid_split("test-project", grid, scene_ids=["E1S01", "E1S02"])
    replacement = project_with_script / "storyboards/scene_E1S01.png"
    Image.new("RGB", (90, 160), "red").save(replacement)
    original = replacement.read_bytes()

    result = await apply_grid_split("test-project", grid)

    assert result.updated_scene_ids == ["E1S03", "E1S04"]
    assert replacement.read_bytes() == original
    for scene_id in result.updated_scene_ids:
        assert (project_with_script / f"storyboards/scene_{scene_id}.png").is_file()
