"""Tests for formal_image_commit."""

import asyncio
import json
import threading
from typing import cast

import pytest

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.generation_input import FrozenGenerationInput
from lib.infra.api_errors import BadRequestError
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.services.tasks import formal_image_commit, generation_tasks
from tests.fakes import hook_claim_recheck, stage_and_commit, use_generation_context, use_project_manager
from tests.integration.server.services.grid.test_grid_split_service import grid_with_image as grid_with_image
from tests.integration.server.services.grid.test_grid_split_service import project_with_script as project_with_script
from tests.integration.server.services.grid.test_grid_split_service import split_storyboards as split_storyboards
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


class TestGenerationTasks:
    @pytest.mark.parametrize("edit_prompt", [False, True], ids=["sibling-writeback", "authored-edit"])
    async def test_storyboard_waiting_for_submission_during_sibling_commit(self, tmp_path, monkeypatch, edit_prompt):
        pm, project_path = seed_real_task_project(tmp_path, register_sheets=True)
        payload = {"script_file": "episode_1.json", "prompt": "queued prompt"}

        class _BatchGenerator(FakeGenerator):
            async def generate_image_async(self, **kwargs):
                # Task 2 has frozen its inputs. Finish task 1 before its final admission check.
                if kwargs["resource_id"] == "E1S02":
                    await generation_tasks.execute_storyboard_task("demo", "E1S01", payload)
                    if edit_prompt:
                        await asyncio.to_thread(
                            mutate_script_json,
                            project_path,
                            lambda s: s["segments"][1].update(image_prompt="新镜头"),
                        )
                await kwargs["before_submit"]()
                return await super().generate_image_async(**kwargs)

        generator = _BatchGenerator(project_path)
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(generator))
        manifest = ProjectArtifactManifestAdapter(project_path)
        second = generation_tasks.execute_storyboard_task("demo", "E1S02", payload)
        if edit_prompt:
            with pytest.raises(ValueError, match="formal artifact input changed since it was selected: scripts/"):
                await second
            assert [call["resource_id"] for call in generator.image_calls] == ["E1S01"]
            assert manifest.get_entry(ArtifactKey.episode_storyboard(1, "E1S02")) is None
        else:
            await second
            script = pm.load_script("demo", "episode_1.json")
            for item in script["segments"][:2]:
                resource_id = item["segment_id"]
                entry = manifest.get_entry(ArtifactKey.episode_storyboard(1, resource_id))
                assert entry is not None
                assert item["generated_assets"]["storyboard_image"] == entry.artifact_path

    async def test_storyboard_skips_manifest_registration_when_version_lookup_fails(self, tmp_path, monkeypatch):
        pm, project_path = seed_real_task_project(tmp_path)
        registered: list[tuple[tuple[object, ...], dict[str, object]]] = []

        class _BrokenVersionLookup(FakeGenerator):
            def get_versions(self, resource_type, resource_id):
                raise RuntimeError("injected version lookup failure")

        fake_generator = _BrokenVersionLookup(project_path)
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        monkeypatch.setattr(
            formal_image_commit,
            "register_current_resource_artifact",
            lambda *args, **kwargs: registered.append((args, kwargs)),
        )

        with pytest.raises(RuntimeError, match="injected version lookup failure"):
            await generation_tasks.execute_storyboard_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json", "prompt": "direct prompt"},
            )

        assert registered == []

    async def test_storyboard_registers_manifest_after_successful_formal_commit(self, tmp_path, monkeypatch):
        pm, project_path = seed_real_task_project(tmp_path)
        fake_generator = FakeGenerator(project_path)
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        await generation_tasks.execute_storyboard_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json", "prompt": "direct prompt"},
        )

        entry = ProjectArtifactManifestAdapter(project_path).get_entry(ArtifactKey.episode_storyboard(1, "E1S01"))
        assert entry is not None
        assert entry.artifact_path == "storyboards/scene_E1S01.png"

    async def test_unselected_storyboard_candidate_preserves_grid_cell(self, split_storyboards):
        from lib.artifacts.version_manager import VersionManager
        from lib.generation.generation_queue import claimed_media_task

        root, grid = split_storyboards
        versions = VersionManager(root)
        versions.restore_version("storyboards", "E1S01", 1, root / "storyboards/scene_E1S01.png")
        queued_before_manual_selection = "2020-01-01T00:00:00"
        payload = {"script_file": grid.script_file, "prompt": "scene 1"}
        with claimed_media_task.set(
            {
                "project_name": "test-project",
                "task_type": "storyboard",
                "script_file": grid.script_file,
                "payload": payload,
                "candidate_group_id": "group",
                "candidate_index": 1,
                "batch_id": "batch",
                "queued_at": queued_before_manual_selection,
            }
        ):
            result = await generation_tasks.execute_storyboard_task("test-project", "E1S01", payload)

        assert result["version"] == 2
        assert versions.get_current_version("storyboards", "E1S01") == 1
        resolver = ArtifactCurrencyResolver(root)
        key = ArtifactKey.episode_storyboard(1, "E1S01")
        basis = resolver.resolve_basis(key)
        assert basis is not None
        assert basis.kind == "artifact-visual/grid-member"
        assert resolver.compare(key, artifact_path="storyboards/scene_E1S01.png").status is ArtifactStatus.CURRENT

    async def test_schema8_storyboard_refuses_unclaimed_asset_sheets_before_provider(self, tmp_path, monkeypatch):
        """资产图文件在但清单未登记即不可用：生成在解析供应商之前被拒，一次报全。"""
        pm, project_path = seed_real_task_project(tmp_path)
        mutate_script_json(
            project_path,
            lambda s: s["segments"][0].__setitem__(
                "generated_assets", {"storyboard_image": "storyboards/scene_E1S01.png"}
            ),
        )
        fake_generator = FakeGenerator(project_path)

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        with pytest.raises(BadRequestError) as refused:
            await generation_tasks.execute_storyboard_task(
                "demo",
                "E1S02",
                {"script_file": "episode_1.json", "prompt": "direct prompt"},
            )

        assert refused.value.key == "reference_asset_missing"
        assert refused.value.params["missing_text"] == "character: Alice, scene: 祠堂, prop: 玉佩"
        assert refused.value.params["gaps"] == [
            {"code": "reference_asset_missing", "asset_type": "character", "name": "Alice"},
            {"code": "reference_asset_missing", "asset_type": "scene", "name": "祠堂"},
            {"code": "reference_asset_missing", "asset_type": "prop", "name": "玉佩"},
        ]
        assert fake_generator.image_calls == []

    @pytest.mark.parametrize("kind", ["storyboard", "video"])
    async def test_schema8_task_rejects_unclaimed_bound_script_before_provider(self, tmp_path, monkeypatch, kind):
        pm, project_path = seed_real_task_project(tmp_path, register_script=False)
        fake_generator = FakeGenerator(project_path)
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        if kind == "storyboard":
            with pytest.raises(ValueError, match="episode script is not registered"):
                await generation_tasks.execute_storyboard_task(
                    "demo", "E1S01", {"script_file": "episode_1.json", "prompt": "direct prompt"}
                )
            assert fake_generator.image_calls == []
        else:
            mutate_script_json(
                project_path,
                lambda s: s["segments"][0].__setitem__(
                    "generated_assets", {"storyboard_image": "storyboards/scene_E1S01.png"}
                ),
            )
            register_stale_visual_claim(
                project_path, ArtifactKey.episode_storyboard(1, "E1S01"), "storyboards/scene_E1S01.png"
            )
            with pytest.raises(ValueError, match="episode script is not registered"):
                await generation_tasks.execute_video_task(
                    "demo",
                    "E1S01",
                    {
                        "script_file": "episode_1.json",
                        "prompt": "跑",
                    },
                )
            assert fake_generator.video_calls == []

    def test_grid_completion_serializes_manifest_registration_with_schema_activation(self, tmp_path):
        from lib.artifacts.artifact_activation import activate_artifact_target_state
        from lib.artifacts.formal_write import project_metadata_lock
        from lib.artifacts.version_manager import VersionManager
        from lib.script.grid.grid_manager import GridManager
        from lib.script.grid.models import GridGeneration

        _pm, project_path = seed_real_task_project(
            tmp_path,
            project_overrides={"schema_version": CURRENT_PROJECT_SCHEMA_VERSION - 1},
            register_script=False,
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
        outcomes = []
        commit = formal_image_commit.grid_formal_image_callback(
            project_path=project_path,
            grid_manager=manager,
            grid=grid,
            resource_id=grid.id,
            prompt="grid",
            versions=VersionManager(project_path),
            task_id=None,
            basis=basis,
            outcome_box=outcomes,
        )

        activation_started = threading.Event()
        activation_done = threading.Event()
        writer_started = threading.Event()
        writer_done = threading.Event()
        failures: list[BaseException] = []

        def _activate() -> None:
            activation_started.set()
            try:
                activate_artifact_target_state(
                    project_path,
                    bump_schema=True,
                    target_schema_version=CURRENT_PROJECT_SCHEMA_VERSION,
                )
            except Exception as exc:
                failures.append(exc)
            finally:
                activation_done.set()

        def _complete_grid() -> None:
            writer_started.set()
            try:
                commit(staged, current, {})
            except Exception as exc:
                failures.append(exc)
            finally:
                writer_done.set()

        activation_thread = threading.Thread(target=_activate)
        with project_metadata_lock(project_path):
            activation_thread.start()
            assert activation_started.wait(timeout=5)
            assert not activation_done.wait(timeout=0.2), "清单激活没有在项目元数据锁上排队"
        activation_thread.join(timeout=5)

        writer_thread = threading.Thread(target=_complete_grid)
        with project_metadata_lock(project_path):
            writer_thread.start()
            assert writer_started.wait(timeout=5)
            assert not writer_done.wait(timeout=0.2), "形式产物提交没有在项目元数据锁上排队"
        writer_thread.join(timeout=5)

        assert not activation_thread.is_alive()
        assert not writer_thread.is_alive()
        assert failures == []
        assert (
            json.loads((project_path / "project.json").read_text(encoding="utf-8"))["schema_version"]
            == CURRENT_PROJECT_SCHEMA_VERSION
        )
        entry = ProjectArtifactManifestAdapter(project_path).get_entry(ArtifactKey.episode_grid(1, grid.id))
        assert entry is not None
        assert entry.basis_digest == basis.digest

    @pytest.mark.parametrize(
        ("mutation", "match"),
        [
            pytest.param("delete", "no longer registered", id="claim-deleted"),
            pytest.param("replace", "changed since it was selected", id="bytes-replaced"),
        ],
    )
    async def test_storyboard_rechecks_selected_manifest_claims_before_provider(
        self, tmp_path, monkeypatch, mutation, match
    ):
        pm, project_path = seed_real_task_project(tmp_path)

        def _clear_scene_prop(script: dict) -> None:
            script["segments"][2]["scenes"] = []
            script["segments"][2]["props"] = []

        mutate_script_json(project_path, _clear_scene_prop)
        key = ArtifactKey.asset_sheet("character", "Alice")
        artifact_path = "characters/Alice.png"
        register_stale_visual_claim(project_path, key, artifact_path)
        fake_generator = FakeGenerator(project_path)

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        if mutation == "delete":
            hook_claim_recheck(
                monkeypatch, before=lambda: ProjectArtifactManifestAdapter(project_path).delete_entry(key)
            )
        else:
            hook_claim_recheck(monkeypatch, before=lambda: (project_path / artifact_path).write_bytes(b"replacement"))

        with pytest.raises(ValueError, match=match):
            await generation_tasks.execute_storyboard_task(
                "demo",
                "E1S03",
                {"script_file": "episode_1.json", "prompt": "direct prompt"},
            )

        assert fake_generator.image_calls == []

    async def test_legacy_storyboard_rejects_sheet_replaced_after_reference_freeze(self, tmp_path, monkeypatch):
        pm, project_path = seed_real_task_project(tmp_path, register_sheets=True)
        provider_submissions: list[str] = []

        class _SubmittingGenerator(FakeGenerator):
            async def generate_image_async(self, **kwargs):
                await kwargs["before_submit"]()
                provider_submissions.append("submitted")
                return await super().generate_image_async(**kwargs)

        fake_generator = _SubmittingGenerator(project_path)
        character_path = project_path / "characters" / "Alice.png"

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        hook_claim_recheck(monkeypatch, after_first_pass=lambda: character_path.write_bytes(b"replacement"))

        with pytest.raises(ValueError, match="changed since it was selected"):
            await generation_tasks.execute_storyboard_task(
                "demo",
                "E1S02",
                {"script_file": "episode_1.json", "prompt": "direct prompt"},
            )

        assert provider_submissions == []
        assert fake_generator.image_calls == []

    async def test_storyboard_provider_reads_the_same_reference_bytes_as_its_basis(self, tmp_path, monkeypatch):
        from lib.artifacts.visual_artifact_provenance import VisualReference, build_storyboard_image_visual_basis

        pm, project_path = seed_real_task_project(tmp_path)

        def _prepare_script(script: dict) -> None:
            script["segments"][0]["generated_assets"] = {"storyboard_image": "storyboards/scene_E1S01.png"}
            script["segments"][1]["scenes"] = []
            script["segments"][1]["props"] = []

        script = mutate_script_json(project_path, _prepare_script)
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
                    path=character_path,
                    role="asset_sheet",
                    logical_type="character",
                    logical_id="Alice",
                    kind="sheet",
                ),
            ),
        )
        captured_basis: list[ArtifactBasis] = []

        class _RacingGenerator(FakeGenerator):
            def __init__(self):
                super().__init__(project_path)
                self.reference_bytes: list[bytes] = []

            async def generate_image_async(self, **kwargs):
                refs = kwargs["reference_images"]

                def _race_then_read() -> list[bytes]:
                    character_path.write_bytes(b"changed-character")
                    previous_path.write_bytes(b"changed-previous")
                    return [(ref["image"] if isinstance(ref, dict) else ref).read_bytes() for ref in refs]

                self.reference_bytes = await asyncio.to_thread(_race_then_read)
                return await super().generate_image_async(**kwargs)

        fake_generator = _RacingGenerator()
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        def _register(*_args, **kwargs):
            captured_basis.append(kwargs["basis"])
            return True

        monkeypatch.setattr(formal_image_commit, "register_current_resource_artifact", _register)

        await generation_tasks.execute_storyboard_task(
            "demo",
            "E1S02",
            {"script_file": "episode_1.json", "prompt": "direct prompt"},
        )

        assert fake_generator.reference_bytes == [b"selected-character"]
        assert captured_basis == [expected_basis]

    async def test_formal_image_commit_requires_the_exact_selected_version_record(self, tmp_path, monkeypatch):
        pm, project_path = seed_real_task_project(tmp_path)
        current = project_path / "characters" / "Alice.png"
        staged = project_path / "characters" / ".Alice.stage.png"

        class _IncompleteVersions:
            def __init__(self):
                self.versions = self

            async def generate_image_async(self, **kwargs):
                version = await stage_and_commit(kwargs["commit_formal_output"], staged, current, b"generated", {})
                return current, version

            def commit_staged_version(self, **kwargs):
                kwargs["current_file"].write_bytes(kwargs["staged_file"].read_bytes())
                kwargs["on_commit"]()
                return 2

            def get_current_version(self, resource_type, resource_id):
                return 2

            def get_versions(self, resource_type, resource_id):
                return {"versions": [{"version": 1, "created_at": "2026-01-01T00:00:00Z"}]}

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(_IncompleteVersions()))
        skip_artifact_registration(monkeypatch)

        with pytest.raises(RuntimeError, match="creation timestamp"):
            await generation_tasks.execute_asset_sheet_task("character", "demo", "Alice", {})

    async def test_storyboard_registers_generation_frozen_basis_when_script_changes_in_flight(
        self, tmp_path, monkeypatch
    ):
        from lib.artifacts.visual_artifact_provenance import build_storyboard_image_visual_basis

        pm, project_path = seed_real_task_project(tmp_path)
        fake_generator = FakeGenerator(project_path)
        captured: list[ArtifactBasis] = []
        original_generate = fake_generator.generate_image_async

        async def _generate(**kwargs):
            # Mutate disk AFTER prompt freeze and BEFORE commit_formal_output runs.
            await asyncio.to_thread(
                mutate_script_json,
                project_path,
                lambda s: s["segments"][0].__setitem__("image_prompt", "latest persisted prompt"),
            )
            return await original_generate(**kwargs)

        fake_generator.generate_image_async = _generate
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        def _register(*_args, **kwargs):
            captured.append(kwargs["basis"])
            return True

        monkeypatch.setattr(formal_image_commit, "register_task_current_resource_artifact", _register)

        await generation_tasks.execute_storyboard_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json", "prompt": "queued prompt"},
            task_id="storyboard-task",
        )

        expected = build_storyboard_image_visual_basis(
            resource_id="E1S01",
            image_prompt="首镜头",
            style="Anime",
            style_description="cinematic",
            aspect_ratio="9:16",
            references=(),
        )
        latest = build_storyboard_image_visual_basis(
            resource_id="E1S01",
            image_prompt="latest persisted prompt",
            style="Anime",
            style_description="cinematic",
            aspect_ratio="9:16",
            references=(),
        )
        assert captured == [expected]
        assert captured[0].digest != latest.digest
        assert fake_generator.image_calls[0]["prompt"].startswith("Style: Anime\nVisual style: cinematic")
        assert "首镜头" in fake_generator.image_calls[0]["prompt"]
        assert "queued prompt" not in fake_generator.image_calls[0]["prompt"]

    async def test_asset_sheet_registers_generation_frozen_basis_when_definition_changes_in_flight(
        self, tmp_path, monkeypatch
    ):
        from lib.artifacts.visual_artifact_provenance import VisualReference, build_asset_sheet_visual_basis

        pm, project_path = seed_real_task_project(tmp_path)
        fake_generator = FakeGenerator(project_path)
        captured: list[ArtifactBasis] = []
        original_generate = fake_generator.generate_image_async

        async def _generate(**kwargs):
            # Mutate disk AFTER prompt freeze and BEFORE commit_formal_output runs.
            await asyncio.to_thread(
                mutate_project_json,
                project_path,
                lambda p: p["characters"]["Alice"].__setitem__("description", "latest definition"),
            )
            return await original_generate(**kwargs)

        fake_generator.generate_image_async = _generate
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        def _register(*_args, **kwargs):
            captured.append(kwargs["basis"])
            return True

        monkeypatch.setattr(formal_image_commit, "register_task_current_resource_artifact", _register)

        await generation_tasks.execute_asset_sheet_task("character", "demo", "Alice", {}, task_id="character-task")

        references = (
            VisualReference(
                path=project_path / "characters" / "refs" / "Alice-ref.png",
                role="source",
                logical_type="character",
                logical_id="Alice",
                kind="original",
            ),
        )
        expected = build_asset_sheet_visual_basis(
            asset_type="character",
            asset_id="Alice",
            description="hero",
            style="Anime",
            style_description="cinematic",
            aspect_ratio="16:9",
            references=references,
        )
        latest = build_asset_sheet_visual_basis(
            asset_type="character",
            asset_id="Alice",
            description="latest definition",
            style="Anime",
            style_description="cinematic",
            aspect_ratio="16:9",
            references=references,
        )
        assert captured == [expected]
        assert captured[0].digest != latest.digest

    async def test_formal_image_version_records_complete_frozen_basis_evidence(self, tmp_path, monkeypatch):
        from lib.artifacts.version_manager import VersionManager
        from lib.artifacts.visual_artifact_provenance import build_asset_sheet_visual_basis
        from lib.generation.media_generator import task_image_staging_path
        from lib.project.project_manager import ProjectManager

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        pm.add_character("demo", "Alice", "queued definition")
        project_path = pm.get_project_path("demo")
        current = project_path / "characters" / "Alice.png"
        current.parent.mkdir(parents=True, exist_ok=True)
        version_manager = VersionManager(project_path)

        class _Generator:
            versions = version_manager

            async def generate_image_async(self, **kwargs):
                staged = task_image_staging_path(current, kwargs["task_id"] or "inline-test")
                version = await stage_and_commit(
                    kwargs["commit_formal_output"], staged, current, b"generated-sheet", {"aspect_ratio": "16:9"}
                )
                return current, version

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(_Generator()))
        skip_artifact_registration(monkeypatch)

        result = await generation_tasks.execute_asset_sheet_task("character", "demo", "Alice", {})

        record = next(
            item
            for item in version_manager.get_versions("characters", "Alice")["versions"]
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

    async def test_asset_generation_registration_failure_never_exposes_uncommitted_image(self, tmp_path, monkeypatch):
        from lib.artifacts.version_manager import VersionManager
        from lib.generation.media_generator import task_image_staging_path
        from lib.project.project_manager import ProjectManager

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        pm.add_character("demo", "Alice", "queued definition")
        project_path = pm.get_project_path("demo")
        current = project_path / "characters" / "Alice.png"
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_bytes(b"old-sheet")
        versions = VersionManager(project_path)
        old_version = versions.add_version("characters", "Alice", "old", source_file=current)

        class _Generator:
            def __init__(self):
                self.versions = versions

            async def generate_image_async(self, **kwargs):
                assert kwargs["formal_output"] is True
                staged = task_image_staging_path(current, kwargs["task_id"])
                version = await stage_and_commit(
                    kwargs["commit_formal_output"], staged, current, b"new-sheet", {"aspect_ratio": "16:9"}
                )
                return current, version

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(_Generator()))
        monkeypatch.setattr(
            formal_image_commit,
            "register_task_current_resource_artifact",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("manifest commit failed")),
        )

        with pytest.raises(RuntimeError, match="manifest commit failed"):
            await generation_tasks.execute_asset_sheet_task("character", "demo", "Alice", {}, task_id="character-task")

        assert current.read_bytes() == b"old-sheet"
        assert versions.get_current_version("characters", "Alice") == old_version
        assert pm.load_project("demo")["characters"]["Alice"].get("character_sheet") == ""


async def test_frozen_generation_input_cleans_snapshots_when_cancelled_during_freeze():
    """取消落在线程里冻结的那一程：冻结完成后照样回收参考图快照，不进入正文。"""
    freezing = threading.Event()
    release = threading.Event()
    cleaned: list[bool] = []
    entered: list[bool] = []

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
