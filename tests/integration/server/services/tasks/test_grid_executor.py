"""Integration tests for execute_grid_task with real ProjectManager, VersionManager, and ArtifactManifest."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from lib.artifacts.artifact_activation import register_current_resource_artifact
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifest,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.visual_artifact_provenance import GridStoryboardVisual, build_grid_composite_visual_basis
from lib.backends.image_errors import ImageCapabilityError
from lib.config.resolver import ProviderModel
from lib.generation.generation_queue import DispatchProviderChanged
from lib.infra.api_errors import BadRequestError
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.layout import grid_aspect_ratio_for
from lib.script.grid.models import GridGeneration
from lib.script.grid.prompt_builder import build_grid_prompt
from server.services.tasks.generation_context import GenerationContext, ImageLaneResult
from server.services.tasks.generation_tasks import execute_grid_task
from tests.factories import activate_project_manifest
from tests.fakes import hook_claim_recheck, use_generation_context, use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class _StubImageGenerator:
    """Thin external image-generation stub that runs real VersionManager commit callbacks."""

    def __init__(
        self,
        project_path: Path,
        *,
        image_bytes_color: tuple[int, int, int] = (128, 200, 100),
        on_before_commit: Callable[[], None] | None = None,
    ) -> None:
        self.project_path = project_path
        self.versions = VersionManager(project_path)
        self.calls: list[dict[str, Any]] = []
        self._color = image_bytes_color
        self._on_before_commit = on_before_commit
        self.error: BaseException | None = None

    async def generate_image_async(self, **kwargs: Any) -> tuple[Path, int]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        if self._on_before_commit is not None:
            await asyncio.to_thread(self._on_before_commit)
        grid_id = kwargs["resource_id"]
        staged = self.project_path / "grids" / f".{grid_id}.staged.png"
        current = self.project_path / "grids" / f"{grid_id}.png"
        await asyncio.to_thread(lambda: Image.new("RGB", (400, 400), color=self._color).save(staged, format="PNG"))
        version = await asyncio.to_thread(kwargs["commit_formal_output"], staged, current, {})
        return current, version


def _ctx_resolver(
    generator: Any,
    *,
    provider: str = "openai",
    model: str = "gpt-image-2",
    backend_model: str | None = None,
    max_reference_images: int | None = None,
    slot_from_payload: bool = False,
):
    async def _resolve(_project_name: str, req_payload: dict[str, Any] | None = None, *, image: Any = None, **_kw: Any):
        resolved_provider, resolved_model = provider, model
        if slot_from_payload and req_payload is not None and image is not None:
            resolved_provider, resolved_model = req_payload[f"image_provider_{image.generation_type}"].split("/")
        return GenerationContext(
            generator=generator,
            image_lane=ImageLaneResult(
                provider_model=ProviderModel(resolved_provider, resolved_model),
                backend_name=resolved_provider,
                backend_model=backend_model if backend_model is not None else resolved_model,
                resolution="2K",
                max_reference_images=max_reference_images,
            ),
        )

    return _resolve


@pytest.fixture
def grid_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ProjectManager, Path, GridGeneration]:
    pm = ProjectManager(tmp_path)
    p = tmp_path / "projects" / "test-project"
    for d in ("storyboards", "grids", "scripts", "characters", "clues", "source", "drafts/episode_1"):
        (p / d).mkdir(parents=True)
    (p / "project.json").write_text(
        json.dumps(
            {
                "name": "test-project",
                "title": "Test",
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "content_mode": "narration",
                "style": "realistic",
                "style_description": "胶片颗粒，低饱和",
                "generation_mode": "storyboard",
                "grid_storyboard": True,
                "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
                "characters": {},
                "clues": {},
            },
            ensure_ascii=False,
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
                        "segment_break": i == 3,
                        "duration_seconds": 4,
                        "novel_text": "text",
                        "characters_in_segment": [],
                        "scenes": [],
                        "props": [],
                        "image_prompt": {
                            "scene": f"scene{i}",
                            "composition": {"shot_type": "medium", "lighting": "natural", "ambiance": "calm"},
                        },
                        "video_prompt": {
                            "action": f"action{i}",
                            "camera_motion": "static",
                            "ambiance_audio": "quiet",
                            "dialogue": [],
                        },
                        "generated_assets": {"storyboard_image": None, "video_clip": None, "status": "pending"},
                    }
                    for i in range(1, 7)
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (p / "source" / "episode_1.txt").write_text("原文", encoding="utf-8")
    (p / "drafts" / "episode_1" / "script_plan_segments.json").write_text(
        json.dumps({"episode": 1, "segments": []}), encoding="utf-8"
    )
    activate_project_manifest(p)
    grid = GridGeneration.create(
        episode=1,
        script_file="episode_1.json",
        scene_ids=["E1S01", "E1S02", "E1S03"],
        rows=2,
        cols=2,
        grid_size="2K",
        provider="",
        model="",
        video_aspect_ratio="9:16",
        prompt="test grid prompt",
    )
    GridManager(p).save(grid)
    use_project_manager(monkeypatch, pm)
    return pm, p, grid


def _seed_heroes(project_path: Path, grid: GridGeneration, count: int) -> None:
    project = json.loads((project_path / "project.json").read_text(encoding="utf-8"))
    script = json.loads((project_path / "scripts" / "episode_1.json").read_text(encoding="utf-8"))
    for idx in range(count):
        name = f"hero{idx + 1}"
        project["characters"][name] = {"description": name, "character_sheet": f"characters/{name}.png"}
        Image.new("RGB", (4, 4)).save(project_path / "characters" / f"{name}.png")
        seg = script["segments"][idx % len(grid.scene_ids)]
        seg["characters_in_segment"].append(name)
        seg["image_prompt"]["scene"] = f"@[{name}]站在门口"
    (project_path / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    (project_path / "scripts" / "episode_1.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    for idx in range(count):
        assert register_current_resource_artifact(
            project_path, resource_type="characters", resource_id=f"hero{idx + 1}"
        )


async def test_execute_grid_task_commits_version_and_does_not_touch_storyboards(grid_project, monkeypatch):
    _pm, project_path, grid = grid_project
    existing = project_path / "storyboards" / "scene_E1S01.png"
    existing.write_bytes(b"pre-existing")
    script_path = project_path / "scripts" / "episode_1.json"
    submitted_script = json.loads(script_path.read_text(encoding="utf-8"))
    submitted_scenes = submitted_script["segments"][:3]

    def _mutate_script_while_provider_pending() -> None:
        edited = json.loads(script_path.read_text(encoding="utf-8"))
        edited["segments"][0]["image_prompt"]["scene"] = "edited while provider pending"
        script_path.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")

    gen = _StubImageGenerator(project_path, on_before_commit=_mutate_script_while_provider_pending)
    use_generation_context(monkeypatch, _ctx_resolver(gen, slot_from_payload=True))

    result = await execute_grid_task(
        "test-project",
        grid.id,
        {
            "prompt": "stale",
            "script_file": "episode_1.json",
            "image_provider_t2i": "openai/gpt-image-t2i",
            "image_provider_i2i": "custom-1/gpt-image-i2i",
        },
        user_id="u1",
    )

    grid_ratio = grid_aspect_ratio_for(2, 2, "9:16")
    expected_prompt = build_grid_prompt(
        scenes=submitted_scenes,
        id_field="segment_id",
        rows=2,
        cols=2,
        style="realistic",
        style_description="胶片颗粒，低饱和",
        aspect_ratio="9:16",
        grid_aspect_ratio=grid_ratio,
        references=(),
    )
    assert len(gen.calls) == 1
    assert gen.calls[0]["prompt"] == expected_prompt
    assert "stale" not in gen.calls[0]["prompt"]
    assert "edited while provider pending" not in gen.calls[0]["prompt"]

    assert result["resource_type"] == "grids"
    assert result["resource_id"] == grid.id
    assert result["version"] == 1
    assert existing.read_bytes() == b"pre-existing"
    assert not (project_path / "storyboards" / "scene_E1S02.png").exists()
    stored = GridManager(project_path).get(grid.id)
    assert stored is not None
    assert stored.status == "completed"
    assert stored.grid_image_path == f"grids/{grid.id}.png"
    assert stored.prompt == expected_prompt
    assert stored.split_at is None
    assert (stored.provider, stored.model) == ("openai", "gpt-image-t2i")
    assert VersionManager(project_path).get_current_version("grids", grid.id) == 1

    submitted_basis = build_grid_composite_visual_basis(
        group_id=grid.id,
        members=tuple(
            GridStoryboardVisual(
                resource_id=seg["segment_id"],
                image_prompt=seg["image_prompt"],
                video_prompt=seg["video_prompt"],
            )
            for seg in submitted_scenes
        ),
        rows=2,
        columns=2,
        style="realistic",
        style_description="胶片颗粒，低饱和",
        grid_aspect_ratio=grid_ratio,
        references=(),
    )
    mutated_script = json.loads(script_path.read_text(encoding="utf-8"))
    mutated_basis = build_grid_composite_visual_basis(
        group_id=grid.id,
        members=tuple(
            GridStoryboardVisual(
                resource_id=seg["segment_id"],
                image_prompt=seg["image_prompt"],
                video_prompt=seg["video_prompt"],
            )
            for seg in mutated_script["segments"][:3]
        ),
        rows=2,
        columns=2,
        style="realistic",
        style_description="胶片颗粒，低饱和",
        grid_aspect_ratio=grid_ratio,
        references=(),
    )
    assert mutated_basis.digest != submitted_basis.digest

    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project_path))
    assert (
        manifest.compare(
            ArtifactKey.episode_grid(1, grid.id),
            artifact_path=f"grids/{grid.id}.png",
            basis=submitted_basis,
        ).status
        is ArtifactStatus.CURRENT
    )
    assert (
        manifest.compare(
            ArtifactKey.episode_grid(1, grid.id),
            artifact_path=f"grids/{grid.id}.png",
            basis=mutated_basis,
        ).status
        is ArtifactStatus.STALE
    )


async def test_duplicate_completed_grid_task_is_noop_and_unregistered_composite_fails(grid_project, monkeypatch):
    _pm, project_path, grid = grid_project
    grid.status = "completed"
    grid.grid_image_path = f"grids/{grid.id}.png"
    Image.new("RGB", (400, 400)).save(project_path / "grids" / f"{grid.id}.png")
    GridManager(project_path).save(grid)

    async def _forbid_resolve(*_a: Any, **_kw: Any):
        raise AssertionError("duplicate completed task must not resolve provider")

    use_generation_context(monkeypatch, _forbid_resolve)

    with pytest.raises(ValueError, match="not usable"):
        await execute_grid_task("test-project", grid.id, {"prompt": "p", "script_file": "episode_1.json"}, user_id="u1")

    assert register_current_resource_artifact(project_path, resource_type="grids", resource_id=grid.id)
    result = await execute_grid_task(
        "test-project", grid.id, {"prompt": "p", "script_file": "episode_1.json"}, user_id="u1"
    )
    assert result == {"file_path": f"grids/{grid.id}.png", "resource_type": "grids", "resource_id": grid.id}


@pytest.mark.parametrize(("initial_status", "initial_error"), [("pending", None), ("failed", "previous failure")])
async def test_provider_changed_since_claim_restores_grid_and_skips_generation(
    grid_project, monkeypatch, initial_status: str, initial_error: str | None
):
    _pm, project_path, grid = grid_project
    grid.status = initial_status
    grid.error_message = initial_error
    GridManager(project_path).save(grid)

    gen = _StubImageGenerator(project_path)
    use_generation_context(monkeypatch, _ctx_resolver(gen, provider="openai"))

    with pytest.raises(DispatchProviderChanged) as caught:
        await execute_grid_task(
            "test-project",
            grid.id,
            {"prompt": "p", "script_file": "episode_1.json"},
            user_id="u1",
            claimed_provider_id="gemini-aistudio",
        )

    assert (caught.value.claimed_provider_id, caught.value.actual_provider_id) == ("gemini-aistudio", "openai")
    assert gen.calls == []
    stored = GridManager(project_path).get(grid.id)
    assert stored is not None
    assert stored.status == initial_status
    assert stored.error_message == initial_error


async def test_reference_limit_and_gaps_and_claim_race_abort_before_generation(grid_project, monkeypatch):
    _pm, project_path, grid = grid_project
    _seed_heroes(project_path, grid, count=3)
    gen = _StubImageGenerator(project_path)
    use_generation_context(monkeypatch, _ctx_resolver(gen, max_reference_images=2))

    with pytest.raises(ImageCapabilityError) as limit_exc:
        await execute_grid_task("test-project", grid.id, {"prompt": "p", "script_file": "episode_1.json"}, user_id="u1")
    assert limit_exc.value.params == {"model": "gpt-image-2", "limit": 2, "count": 3, "names": "hero3"}
    assert gen.calls == []

    use_generation_context(monkeypatch, _ctx_resolver(gen, max_reference_images=3))
    hook_claim_recheck(
        monkeypatch,
        before=lambda: ProjectArtifactManifestAdapter(project_path).delete_entry(
            ArtifactKey.asset_sheet("character", "hero3")
        ),
    )
    with pytest.raises(ValueError, match="no longer registered"):
        await execute_grid_task("test-project", grid.id, {"prompt": "p", "script_file": "episode_1.json"}, user_id="u1")
    assert gen.calls == []

    # Missing reference sheet fails before resolving provider.
    assert ProjectArtifactManifestAdapter(project_path).delete_entry(ArtifactKey.asset_sheet("character", "hero1"))

    async def _forbid_resolve(*_a: Any, **_kw: Any):
        raise AssertionError("missing reference asset must abort before resolving provider")

    use_generation_context(monkeypatch, _forbid_resolve)
    with pytest.raises(BadRequestError) as gap_exc:
        await execute_grid_task("test-project", grid.id, {"prompt": "p", "script_file": "episode_1.json"}, user_id="u1")
    assert gap_exc.value.key == "reference_asset_missing"


async def test_unclaimed_script_and_manifest_commit_failure_rollback(grid_project, monkeypatch):
    _pm, project_path, grid = grid_project
    gen = _StubImageGenerator(project_path)
    use_generation_context(monkeypatch, _ctx_resolver(gen))

    def _fail_register(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("manifest commit failed")

    monkeypatch.setattr(  # audit-tests: io-fault-injection -- 注入 manifest 登记失败以验证宫格版本回滚
        ArtifactManifest, "register_descriptor", _fail_register
    )
    with pytest.raises(RuntimeError, match="manifest commit failed"):
        await execute_grid_task("test-project", grid.id, {"prompt": "p", "script_file": "episode_1.json"}, user_id="u1")

    assert VersionManager(project_path).get_current_version("grids", grid.id) in (0, None)
    stored = GridManager(project_path).get(grid.id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.grid_image_path is None

    monkeypatch.undo()
    use_project_manager(monkeypatch, _pm)
    use_generation_context(monkeypatch, _ctx_resolver(gen))
    assert ProjectArtifactManifestAdapter(project_path).delete_entry(ArtifactKey.episode_script(1))
    gen.calls.clear()
    with pytest.raises(ValueError, match="episode script is not registered"):
        await execute_grid_task("test-project", grid.id, {"prompt": "p", "script_file": "episode_1.json"}, user_id="u1")
    assert gen.calls == []


async def test_sanitized_error_and_t2i_vs_i2i_slot_selection(grid_project, monkeypatch):
    _pm, project_path, grid = grid_project
    gen = _StubImageGenerator(project_path)
    secret = "sk-grid-exec-secret-987654321"
    host_path = "/Users/alice/secret-host/backend.py"
    gen.error = RuntimeError(f"upstream rejected api_key={secret} at {host_path}")
    use_generation_context(monkeypatch, _ctx_resolver(gen))

    with pytest.raises(RuntimeError, match="upstream rejected"):
        await execute_grid_task("test-project", grid.id, {"prompt": "p", "script_file": "episode_1.json"}, user_id="u1")

    failed = GridManager(project_path).get(grid.id)
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error_message is not None
    assert secret not in failed.error_message
    assert host_path not in failed.error_message
    assert "••••" in failed.error_message

    # With reference sheets present, selects i2i slot and records actual backend model.
    gen.error = None
    _seed_heroes(project_path, grid, count=1)
    use_generation_context(monkeypatch, _ctx_resolver(gen, slot_from_payload=True, backend_model="m-live"))
    await execute_grid_task(
        "test-project",
        grid.id,
        {
            "prompt": "p",
            "script_file": "episode_1.json",
            "image_provider_t2i": "openai/gpt-image-t2i",
            "image_provider_i2i": "custom-1/m-dead",
        },
        user_id="u1",
    )
    updated = GridManager(project_path).get(grid.id)
    assert updated is not None
    assert (updated.provider, updated.model) == ("custom-1", "m-live")
