"""Integration tests for formal_image_commit against real ProjectManager & VersionManager."""

import asyncio
import json
import threading
from typing import cast

import pytest

from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactKey, ProjectArtifactManifestAdapter
from lib.artifacts.generation_input import FrozenGenerationInput
from lib.artifacts.version_manager import VersionManager
from lib.generation.media_generator import task_image_staging_path
from lib.infra.api_errors import BadRequestError
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.services.tasks import formal_image_commit, generation_tasks
from tests.fakes import hook_claim_recheck, stage_and_commit, use_generation_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    fake_resolve_ctx,
    mutate_project_json,
    mutate_script_json,
    register_stale_visual_claim,
    seed_real_task_project,
    skip_artifact_registration,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestFormalImageCommit:
    async def test_storyboard_manifest_registration_succeeds_and_skips_on_version_lookup_error(
        self, tmp_path, monkeypatch
    ):
        """Manifest registration runs after successful formal commit, and is skipped if version lookup fails."""
        pm, project_path = seed_real_task_project(tmp_path / "ok")
        registered: list[tuple[tuple[object, ...], dict[str, object]]] = []
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(FakeGenerator()))
        monkeypatch.setattr(
            formal_image_commit,
            "register_current_resource_artifact",
            lambda *args, **kwargs: registered.append((args, kwargs)),
        )

        await generation_tasks.execute_storyboard_task(
            "demo", "E1S01", {"script_file": "episode_1.json", "prompt": "direct prompt"}
        )
        assert len(registered) == 1
        args, kwargs = registered[0]
        assert args == (project_path,)
        assert kwargs["resource_type"] == "storyboards"
        assert kwargs["resource_id"] == "E1S01"
        assert kwargs["script_file"] == "episode_1.json"
        assert kwargs["artifact_path"] == "storyboards/scene_E1S01.png"
        assert isinstance(kwargs["basis"], ArtifactBasis)

        registered.clear()

        class _BrokenVersionLookup(FakeGenerator):
            def get_versions(self, resource_type, resource_id):
                raise RuntimeError("injected version lookup failure")

        use_generation_context(monkeypatch, fake_resolve_ctx(_BrokenVersionLookup()))
        with pytest.raises(RuntimeError, match="injected version lookup failure"):
            await generation_tasks.execute_storyboard_task(
                "demo", "E1S01", {"script_file": "episode_1.json", "prompt": "direct prompt"}
            )
        assert registered == []

    async def test_schema8_admission_refuses_unclaimed_sheets_and_scripts_before_provider(self, tmp_path, monkeypatch):
        """Unclaimed asset sheets or bound script block storyboard/video generation before any provider call."""
        # Unclaimed asset sheets reported together; unclaimed previous storyboard omitted
        pm1, p1 = seed_real_task_project(tmp_path / "sheets")
        mutate_script_json(
            p1, lambda s: s["segments"][0].update(generated_assets={"storyboard_image": "storyboards/scene_E1S01.png"})
        )
        gen = FakeGenerator()
        use_project_manager(monkeypatch, pm1)
        use_generation_context(monkeypatch, fake_resolve_ctx(gen))

        with pytest.raises(BadRequestError) as refused:
            await generation_tasks.execute_storyboard_task(
                "demo", "E1S02", {"script_file": "episode_1.json", "prompt": "p"}
            )
        assert refused.value.key == "reference_asset_missing"
        assert refused.value.params["missing_text"] == "character: Alice, scene: 祠堂, prop: 玉佩"
        assert refused.value.params["gaps"] == [
            {"code": "reference_asset_missing", "asset_type": "character", "name": "Alice"},
            {"code": "reference_asset_missing", "asset_type": "scene", "name": "祠堂"},
            {"code": "reference_asset_missing", "asset_type": "prop", "name": "玉佩"},
        ]

        # Unclaimed bound script blocks both storyboard and video tasks
        pm2, p2 = seed_real_task_project(tmp_path / "script", register_script=False)
        mutate_script_json(
            p2, lambda s: s["segments"][0].update(generated_assets={"storyboard_image": "storyboards/scene_E1S01.png"})
        )
        register_stale_visual_claim(p2, ArtifactKey.episode_storyboard(1, "E1S01"), "storyboards/scene_E1S01.png")
        use_project_manager(monkeypatch, pm2)

        with pytest.raises(ValueError, match="episode script is not registered"):
            await generation_tasks.execute_storyboard_task(
                "demo", "E1S01", {"script_file": "episode_1.json", "prompt": "p"}
            )
        with pytest.raises(ValueError, match="episode script is not registered"):
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {
                    "script_file": "episode_1.json",
                    "prompt": {"action": "跑", "camera_motion": "Static", "dialogue": []},
                },
            )
        assert gen.image_calls == []
        assert gen.video_calls == []

    def test_grid_completion_serializes_manifest_registration_with_schema_activation(self, tmp_path):
        from lib.artifacts.artifact_activation import activate_artifact_target_state
        from lib.artifacts.formal_write import project_metadata_lock
        from lib.script.grid.grid_manager import GridManager
        from lib.script.grid.models import GridGeneration

        _, project_path = seed_real_task_project(
            tmp_path, project_overrides={"schema_version": CURRENT_PROJECT_SCHEMA_VERSION - 1}
        )
        grid = GridGeneration.create(
            episode=1,
            script_file="episode_1.json",
            scene_ids=["E1S01"],
            rows=1,
            cols=1,
            grid_size="grid_1",
            provider="test",
            model="test",
            video_aspect_ratio="9:16",
        )
        grid.status = "generating"
        manager = GridManager(project_path)
        manager.save(grid)
        staged = project_path / "grids" / f".{grid.id}.staged.png"
        staged.write_bytes(b"paid-grid")
        current = manager.image_path(grid.id)
        basis = ArtifactBasis.build("test/grid", kind_version=1, inputs={"grid": grid.id})
        commit = formal_image_commit.grid_formal_image_callback(
            project_path=project_path,
            grid_manager=manager,
            grid=grid,
            resource_id=grid.id,
            prompt="grid",
            versions=VersionManager(project_path),
            task_id=None,
            basis=basis,
            outcome_box=[],
        )

        failures: list[BaseException] = []
        for target_fn in (
            lambda: activate_artifact_target_state(
                project_path, bump_schema=True, target_schema_version=CURRENT_PROJECT_SCHEMA_VERSION
            ),
            lambda: commit(staged, current, {}),
        ):
            started, done = threading.Event(), threading.Event()

            def _run(fn=target_fn, s=started, d=done):
                s.set()
                try:
                    fn()
                except Exception as exc:
                    failures.append(exc)
                finally:
                    d.set()

            thread = threading.Thread(target=_run)
            with project_metadata_lock(project_path):
                thread.start()
                assert started.wait(timeout=5)
                assert not done.wait(timeout=0.2)
            thread.join(timeout=5)
            assert not thread.is_alive()

        assert failures == []
        assert (
            json.loads((project_path / "project.json").read_text(encoding="utf-8"))["schema_version"]
            == CURRENT_PROJECT_SCHEMA_VERSION
        )
        entry = ProjectArtifactManifestAdapter(project_path).get_entry(ArtifactKey.episode_grid(1, grid.id))
        assert entry is not None
        assert entry.basis_digest == basis.digest

    @pytest.mark.parametrize(
        ("mode", "expected_match"),
        [
            ("delete_claim", "no longer registered"),
            ("replace_before_recheck", "changed since it was selected"),
            ("replace_after_freeze", "changed since it was selected"),
        ],
    )
    async def test_storyboard_rechecks_claims_and_bytes_before_provider(
        self, tmp_path, monkeypatch, mode, expected_match
    ):
        """Dropping a claim or mutating sheet bytes before submit aborts before spending provider quota."""
        pm, project_path = seed_real_task_project(tmp_path, register_sheets=(mode == "replace_after_freeze"))
        key = ArtifactKey.asset_sheet("character", "Alice")
        character_path = project_path / "characters" / "Alice.png"
        if mode != "replace_after_freeze":
            mutate_script_json(project_path, lambda s: s["segments"][2].update(scenes=[], props=[]))
            register_stale_visual_claim(project_path, key, "characters/Alice.png")

        provider_submissions: list[str] = []

        class _SubmittingGenerator(FakeGenerator):
            async def generate_image_async(self, **kwargs):
                await kwargs["before_submit"]()
                provider_submissions.append("submitted")
                return await super().generate_image_async(**kwargs)

        gen = _SubmittingGenerator(project_path)
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(gen))
        if mode == "delete_claim":
            hook_claim_recheck(
                monkeypatch, before=lambda: ProjectArtifactManifestAdapter(project_path).delete_entry(key)
            )
        elif mode == "replace_before_recheck":
            hook_claim_recheck(monkeypatch, before=lambda: character_path.write_bytes(b"replacement"))
        else:
            hook_claim_recheck(monkeypatch, after_first_pass=lambda: character_path.write_bytes(b"replacement"))

        target_id = "E1S02" if mode == "replace_after_freeze" else "E1S03"
        with pytest.raises(ValueError, match=expected_match):
            await generation_tasks.execute_storyboard_task(
                "demo", target_id, {"script_file": "episode_1.json", "prompt": "p"}
            )
        assert provider_submissions == []
        assert gen.image_calls == []

    async def test_storyboard_provider_reads_the_same_reference_bytes_as_its_basis(self, tmp_path, monkeypatch):
        from lib.artifacts.visual_artifact_provenance import VisualReference, build_storyboard_image_visual_basis

        pm, project_path = seed_real_task_project(tmp_path)
        script = mutate_script_json(
            project_path,
            lambda s: (
                s["segments"][0].update(generated_assets={"storyboard_image": "storyboards/scene_E1S01.png"}),
                s["segments"][1].update(scenes=[], props=[]),
            ),
        )
        character_path = project_path / "characters" / "Alice.png"
        previous_path = project_path / "storyboards" / "scene_E1S01.png"
        character_path.write_bytes(b"selected-character")
        previous_path.write_bytes(b"selected-previous")
        register_stale_visual_claim(project_path, ArtifactKey.asset_sheet("character", "Alice"), "characters/Alice.png")
        register_stale_visual_claim(
            project_path, ArtifactKey.episode_storyboard(1, "E1S01"), "storyboards/scene_E1S01.png"
        )
        expected_basis = build_storyboard_image_visual_basis(
            resource_id="E1S02",
            image_prompt=script["segments"][1]["image_prompt"],
            style="Anime",
            style_description="cinematic",
            aspect_ratio="9:16",
            references=(
                VisualReference(
                    path=character_path, role="asset_sheet", logical_type="character", logical_id="Alice", kind="sheet"
                ),
                VisualReference(
                    path=previous_path, role="previous_storyboard", logical_type="storyboard", logical_id="E1S01"
                ),
            ),
        )
        captured_basis: list[ArtifactBasis] = []

        class _RacingGenerator(FakeGenerator):
            def __init__(self):
                super().__init__()
                self.reference_bytes: list[bytes] = []

            async def generate_image_async(self, **kwargs):
                refs = kwargs["reference_images"]

                def _race_then_read() -> list[bytes]:
                    character_path.write_bytes(b"changed-character")
                    previous_path.write_bytes(b"changed-previous")
                    return [(ref["image"] if isinstance(ref, dict) else ref).read_bytes() for ref in refs]

                self.reference_bytes = await asyncio.to_thread(_race_then_read)
                return await super().generate_image_async(**kwargs)

        gen = _RacingGenerator()
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(gen))
        monkeypatch.setattr(
            formal_image_commit,
            "register_current_resource_artifact",
            lambda *_a, **kw: captured_basis.append(kw["basis"]) or True,
        )

        await generation_tasks.execute_storyboard_task(
            "demo", "E1S02", {"script_file": "episode_1.json", "prompt": "p"}
        )
        assert gen.reference_bytes == [b"selected-character", b"selected-previous"]
        assert captured_basis == [expected_basis]

    async def test_formal_image_commit_requires_exact_selected_version_and_preserves_frozen_basis_on_inflight_edits(
        self, tmp_path, monkeypatch
    ):
        from lib.artifacts.visual_artifact_provenance import (
            VisualReference,
            build_asset_sheet_visual_basis,
            build_storyboard_image_visual_basis,
        )

        # 1. Missing exact version creation timestamp fails hard
        pm_v, p_v = seed_real_task_project(tmp_path / "ver")
        current = p_v / "characters" / "Alice.png"
        staged = p_v / "characters" / ".Alice.stage.png"

        class _IncompleteVersions:
            def __init__(self):
                self.versions = self

            async def generate_image_async(self, **kwargs):
                return current, await stage_and_commit(kwargs["commit_formal_output"], staged, current, b"gen", {})

            def commit_staged_version(self, **kwargs):
                kwargs["current_file"].write_bytes(kwargs["staged_file"].read_bytes())
                kwargs["on_commit"]()
                return 2

            def get_current_version(self, resource_type, resource_id):
                return 2

            def get_versions(self, resource_type, resource_id):
                return {"versions": [{"version": 1, "created_at": "2026-01-01T00:00:00Z"}]}

        use_project_manager(monkeypatch, pm_v)
        use_generation_context(monkeypatch, fake_resolve_ctx(_IncompleteVersions()))
        skip_artifact_registration(monkeypatch)
        with pytest.raises(RuntimeError, match="creation timestamp"):
            await generation_tasks.execute_character_task("demo", "Alice", {})

        # 2. Storyboard & asset sheet register generation-frozen basis even when disk files mutate mid-flight
        pm_sb, p_sb = seed_real_task_project(tmp_path / "sb-flight")
        gen_sb = FakeGenerator()
        orig_sb = gen_sb.generate_image_async

        async def _mutate_script_midflight(**kwargs):
            res = await orig_sb(**kwargs)
            await asyncio.to_thread(
                mutate_script_json, p_sb, lambda s: s["segments"][0].update(image_prompt="latest persisted prompt")
            )
            return res

        gen_sb.generate_image_async = _mutate_script_midflight
        captured: list[ArtifactBasis] = []
        use_project_manager(monkeypatch, pm_sb)
        use_generation_context(monkeypatch, fake_resolve_ctx(gen_sb))
        monkeypatch.setattr(
            formal_image_commit,
            "register_task_current_resource_artifact",
            lambda *_a, **kw: captured.append(kw["basis"]) or True,
        )

        await generation_tasks.execute_storyboard_task(
            "demo", "E1S01", {"script_file": "episode_1.json", "prompt": "queued"}, task_id="sb-task"
        )
        expected_sb = build_storyboard_image_visual_basis(
            resource_id="E1S01",
            image_prompt="首镜头",
            style="Anime",
            style_description="cinematic",
            aspect_ratio="9:16",
            references=(),
        )
        assert captured == [expected_sb]
        assert gen_sb.image_calls[0]["prompt"].startswith("Style: Anime\nVisual style: cinematic")
        assert "首镜头" in gen_sb.image_calls[0]["prompt"]
        assert "queued" not in gen_sb.image_calls[0]["prompt"]

        captured.clear()
        pm_ch, p_ch = seed_real_task_project(tmp_path / "ch-flight")
        gen_ch = FakeGenerator()
        orig_ch = gen_ch.generate_image_async

        async def _mutate_proj_midflight(**kwargs):
            res = await orig_ch(**kwargs)
            await asyncio.to_thread(
                mutate_project_json, p_ch, lambda p: p["characters"]["Alice"].update(description="latest definition")
            )
            return res

        gen_ch.generate_image_async = _mutate_proj_midflight
        use_project_manager(monkeypatch, pm_ch)
        use_generation_context(monkeypatch, fake_resolve_ctx(gen_ch))

        await generation_tasks.execute_character_task("demo", "Alice", {}, task_id="ch-task")
        expected_ch = build_asset_sheet_visual_basis(
            asset_type="character",
            asset_id="Alice",
            description="hero",
            style="Anime",
            style_description="cinematic",
            aspect_ratio="16:9",
            references=(
                VisualReference(
                    path=p_ch / "characters" / "refs" / "Alice-ref.png",
                    role="source",
                    logical_type="character",
                    logical_id="Alice",
                    kind="original",
                ),
            ),
        )
        assert captured == [expected_ch]

    async def test_formal_image_version_records_evidence_and_rolls_back_on_registration_failure(
        self, tmp_path, monkeypatch
    ):
        """Real VersionManager records complete frozen basis evidence, and rolls back file/version/project on manifest failure."""
        from lib.artifacts.visual_artifact_provenance import build_asset_sheet_visual_basis

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        pm.add_character("demo", "Alice", "queued definition")
        project_path = pm.get_project_path("demo")
        current = project_path / "characters" / "Alice.png"
        current.parent.mkdir(parents=True, exist_ok=True)
        versions = VersionManager(project_path)

        class _Gen:
            def __init__(self, payload_bytes: bytes):
                self.versions = versions
                self._bytes = payload_bytes

            async def generate_image_async(self, **kwargs):
                assert kwargs["formal_output"] is True
                staged = task_image_staging_path(current, kwargs["task_id"] or "inline-test")
                version = await stage_and_commit(
                    kwargs["commit_formal_output"], staged, current, self._bytes, {"aspect_ratio": "16:9"}
                )
                return current, version

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(_Gen(b"generated-sheet")))
        skip_artifact_registration(monkeypatch)

        result = await generation_tasks.execute_character_task("demo", "Alice", {})
        record = next(
            item
            for item in versions.get_versions("characters", "Alice")["versions"]
            if item["version"] == result["version"]
        )
        project = pm.load_project("demo")
        expected = build_asset_sheet_visual_basis(
            asset_type="character",
            asset_id="Alice",
            description="queued definition",
            style=str(project.get("style") or ""),
            style_description=str(project.get("style_description") or ""),
            aspect_ratio="16:9",
        )
        assert ArtifactBasis.from_evidence_dict(record["artifact_image_basis"]) == expected
        old_version = result["version"]

        # Rollback when manifest registration fails on a subsequent generation
        pm.update_project("demo", lambda p: p["characters"]["Alice"].update(character_sheet=""))
        use_generation_context(monkeypatch, fake_resolve_ctx(_Gen(b"new-sheet")))
        monkeypatch.setattr(
            formal_image_commit,
            "register_task_current_resource_artifact",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("manifest commit failed")),
        )
        with pytest.raises(RuntimeError, match="manifest commit failed"):
            await generation_tasks.execute_character_task("demo", "Alice", {}, task_id="character-task")

        assert current.read_bytes() == b"generated-sheet"
        assert versions.get_current_version("characters", "Alice") == old_version
        assert pm.load_project("demo")["characters"]["Alice"].get("character_sheet") == ""


async def test_frozen_generation_input_cleans_snapshots_when_cancelled_during_freeze():
    """Cancellation during thread-pool freeze still cleans up reference snapshots and skips body."""
    freezing, release = threading.Event(), threading.Event()
    cleaned, entered = [], []

    class _References:
        async def acleanup(self) -> None:
            cleaned.append(True)

    class _Frozen:
        references = _References()

    def _freeze() -> FrozenGenerationInput:
        freezing.set()
        release.wait(5)
        return cast(FrozenGenerationInput, _Frozen())

    async def _use() -> None:
        async with formal_image_commit.frozen_generation_input(_freeze):
            entered.append(True)

    task = asyncio.create_task(_use())
    await asyncio.to_thread(freezing.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned == [True]
    assert entered == []
