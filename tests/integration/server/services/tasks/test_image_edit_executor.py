"""image_edit executor 的编辑独有语义：底图即当前图且是唯一参考图、prompt 即指令、
按资源类型写回、版本带编辑标记、失败不写回；image_size 解析迁移前后同源。"""

import asyncio
import tempfile
import threading
from pathlib import Path

import pytest

from lib.artifacts.artifact_activation import register_current_artifact_if_provable
from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactBlocker,
    ArtifactComparison,
    ArtifactKey,
    ArtifactManifest,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.version_manager import VersionManager
from lib.config.resolver import ProviderModel
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.resource_paths import resource_relative_path
from server.services.tasks import formal_image_commit, image_edit_tasks
from server.services.tasks.generation_context import (
    GenerationContext,
    ImageLaneResult,
)
from server.services.tasks.image_edit_tasks import (
    execute_image_edit_task,
)
from tests.fakes import (
    stage_and_commit,
    use_generation_context,
    use_project_manager,
)
from tests.integration.server.services.tasks.generation_tasks_support import (
    seed_real_task_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class _FakeGenerator:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.image_calls = []
        self.reference_bytes = []
        self.tracked = []
        self.versions = self
        self.project_path: Path | None = None

    async def generate_image_async(self, **kwargs):
        if self.fail:
            raise RuntimeError("backend boom")
        self.image_calls.append(kwargs)
        return await asyncio.to_thread(self._produce_and_commit, kwargs)

    def _produce_and_commit(self, kwargs) -> tuple[Path, int]:
        self.reference_bytes = [Path(reference).read_bytes() for reference in kwargs["reference_images"]]
        if self.project_path is not None:
            canonical = self.project_path / resource_relative_path(kwargs["resource_type"], kwargs["resource_id"])
            canonical.parent.mkdir(parents=True, exist_ok=True)
            canonical.write_bytes(b"edited")
        current = Path(tempfile.gettempdir()) / "image.png"
        version = kwargs["commit_formal_output"](current, current, {"source": kwargs["source"]})
        return current, version

    def commit_staged_version(self, resource_type, resource_id, prompt, *, on_commit=None, **_kwargs):
        if on_commit is not None:
            on_commit()
        return 2

    def get_current_version(self, resource_type, resource_id):
        return 2

    def ensure_current_tracked(self, resource_type, resource_id, current_file, prompt, **metadata):
        self.tracked.append({"resource_type": resource_type, "resource_id": resource_id, "prompt": prompt})
        return

    def get_versions(self, resource_type, resource_id):
        return {"versions": [{"version": 2, "created_at": "2026-01-01T00:00:00Z"}]}


def _seed_edit_project(
    tmp_path: Path,
    *,
    character_sheet: str = "characters/Alice.png",
    register_artifacts: bool = True,
) -> tuple[ProjectManager, Path]:
    script = {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": "E1S01",
                "image_prompt": {
                    "scene": "山道",
                    "composition": {"shot_type": "medium", "lighting": "natural", "ambiance": "calm"},
                },
                "generated_assets": {"storyboard_image": "storyboards/scene_E1S01_first.png"},
            },
            {"segment_id": "E1S02", "generated_assets": {}},
        ],
    }
    pm, project_path = seed_real_task_project(
        tmp_path,
        project_overrides={
            "image_provider_i2i": "gemini-aistudio/gemini-image",
            "characters": {
                "Alice": {
                    "character_sheet": character_sheet,
                    "description": "少女剑客",
                    "image_prompt": "原始角色 prompt",
                }
            },
            "scenes": {"祠堂": {"scene_sheet": "", "description": "祠堂"}},
            "props": {},
            "products": {},
        },
        script=script,
        seed_files=False,
    )
    char_file = project_path / character_sheet
    char_file.parent.mkdir(parents=True, exist_ok=True)
    char_file.write_bytes(b"png")
    sb_file = project_path / "storyboards" / "scene_E1S01_first.png"
    sb_file.parent.mkdir(parents=True, exist_ok=True)
    sb_file.write_bytes(b"png")
    if register_artifacts:
        register_current_artifact_if_provable(project_path, ArtifactKey.asset_sheet("character", "Alice"))
        register_current_artifact_if_provable(project_path, ArtifactKey.episode_storyboard(1, "E1S01"))
    return pm, project_path


def _patch_common(monkeypatch, pm: ProjectManager, fake_generator, *, resolution=None):
    """替换项目管理器与 generation context 解析缝：ctx.generator 即 fake_generator，
    image lane 携带指定 resolution。断言编辑恒声明 i2i 槽（generation_type == "i2i"）。"""
    if hasattr(fake_generator, "project_path") and fake_generator.project_path is None:
        fake_generator.project_path = pm.get_project_path("demo")
    use_project_manager(monkeypatch, pm)

    async def _fake_resolve(project_name, payload, *, project, image=None, **_kwargs):
        assert image is not None
        assert image.generation_type == "i2i"
        lane = ImageLaneResult(
            provider_model=ProviderModel("gemini-aistudio", "gemini-image"),
            backend_name="gemini-aistudio",
            backend_model="gemini-image",
            resolution=resolution,
            max_reference_images=None,
        )
        return GenerationContext(generator=fake_generator, image_lane=lane)

    use_generation_context(monkeypatch, _fake_resolve)


class TestExecuteImageEditTask:
    async def test_active_edit_rejects_same_claim_with_replaced_source_bytes_before_submit(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        pm.add_character("demo", "Alice", "hero")
        project_path = pm.get_project_path("demo")
        current = project_path / "characters" / "Alice.png"
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_bytes(b"selected-image")
        pm.update_project_character_sheet("demo", "Alice", "characters/Alice.png")
        pm.update_project(
            "demo",
            lambda project: project.update(
                {
                    "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                    "generation_mode": "storyboard",
                    "source_kind": "novel",
                    "source_language": "中文",
                    "aspect_ratio": "9:16",
                    "episodes": [],
                }
            ),
        )
        ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
            ArtifactKey.asset_sheet("character", "Alice"),
            artifact_path="characters/Alice.png",
            basis=ArtifactBasis.build("test/asset-sheet", kind_version=1, inputs={}),
        )
        provider_reached = False

        class _ReplacingGenerator(_FakeGenerator):
            async def generate_image_async(self, **kwargs):
                nonlocal provider_reached
                await asyncio.to_thread(current.write_bytes, b"same-basis-replacement")
                await kwargs["before_submit"]()
                provider_reached = True
                raise AssertionError("provider must not receive a replaced formal input")

        generator = _ReplacingGenerator()
        _patch_common(monkeypatch, pm, generator)

        with pytest.raises(ValueError, match="changed since it was selected"):
            await execute_image_edit_task("demo", "Alice", {"resource_type": "character", "prompt": "red hair"})

        assert provider_reached is False

    async def test_registration_failure_never_exposes_an_edited_image(self, tmp_path, monkeypatch):
        from lib.artifacts.artifact_activation import register_current_artifact
        from lib.generation.media_generator import task_image_staging_path

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        pm.add_character("demo", "Alice", "hero")
        project_path = pm.get_project_path("demo")
        current = project_path / "characters" / "Alice.png"
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_bytes(b"old-image")
        pm.update_project_character_sheet("demo", "Alice", "characters/Alice.png")
        register_current_artifact(project_path, ArtifactKey.asset_sheet("character", "Alice"))
        versions = VersionManager(project_path)

        class _Generator:
            def __init__(self):
                self.versions = versions

            async def generate_image_async(self, **kwargs):
                assert kwargs["formal_output"] is True
                staged = task_image_staging_path(current, kwargs["task_id"])
                version = await stage_and_commit(
                    kwargs["commit_formal_output"],
                    staged,
                    current,
                    b"edited-image",
                    {"aspect_ratio": "16:9", "source": kwargs["source"]},
                )
                return current, version

        _patch_common(monkeypatch, pm, _Generator())
        monkeypatch.setattr(
            formal_image_commit,
            "register_task_current_resource_artifact",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("manifest commit failed")),
        )

        with pytest.raises(RuntimeError, match="manifest commit failed"):
            await execute_image_edit_task(
                "demo",
                "Alice",
                {"resource_type": "character", "prompt": "red hair"},
                task_id="image-edit-task",
            )

        assert current.read_bytes() == b"old-image"
        assert versions.get_current_version("characters", "Alice") == 1
        assert pm.load_project("demo")["characters"]["Alice"]["character_sheet"] == "characters/Alice.png"

    @pytest.mark.parametrize("resource_type", ["character", "storyboard"])
    async def test_edit_persists_the_basis_and_source_bytes_used_by_the_provider(
        self,
        resource_type: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, register_current_artifact
        from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus, ProjectArtifactManifestAdapter
        from lib.artifacts.artifact_version_provenance import parse_image_version_basis
        from lib.artifacts.visual_artifact_provenance import (
            VisualReference,
            build_asset_sheet_visual_basis,
            build_storyboard_image_visual_basis,
        )
        from lib.generation.media_generator import task_image_staging_path
        from server.routers.projects import versions as versions_router

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata(
            "demo",
            "Demo",
            "Anime",
            "narration",
            extras={"generation_mode": "storyboard"},
        )
        if resource_type == "character":
            resource_id = "Alice"
            version_resource_type = "characters"
            current_rel = "characters/Alice.png"
            script_file = None
            pm.add_character("demo", resource_id, "hero")
            pm.update_project_character_sheet("demo", resource_id, current_rel)
        else:
            resource_id = "E1S01"
            version_resource_type = "storyboards"
            current_rel = "storyboards/scene_E1S01.png"
            script_file = "episode_1.json"
            pm.add_episode("demo", 1, "Episode 1", "scripts/episode_1.json")
            pm.save_script(
                "demo",
                {
                    "episode": 1,
                    "content_mode": "narration",
                    "segments": [
                        {
                            "segment_id": resource_id,
                            "novel_text": "雨夜",
                            "image_prompt": "old prompt",
                            "video_prompt": "镜头前推",
                            "characters_in_segment": [],
                            "scenes": [],
                            "props": [],
                            "generated_assets": {"storyboard_image": current_rel},
                        }
                    ],
                },
                script_file,
                validate=False,
            )

        project_path = pm.get_project_path("demo")
        current = project_path / current_rel
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_bytes(b"source-before-await")
        source_key = (
            ArtifactKey.episode_storyboard(1, resource_id)
            if resource_type == "storyboard"
            else ArtifactKey.asset_sheet(resource_type, resource_id)
        )
        register_current_artifact(project_path, source_key)
        instruction = "turn the coat red"
        reference = VisualReference(
            path=current,
            role="edit_source",
            logical_type=resource_type,
            logical_id=resource_id,
            kind="current",
        )
        expected_basis = (
            build_storyboard_image_visual_basis(
                resource_id=resource_id,
                image_prompt=instruction,
                style="",
                aspect_ratio="9:16",
                references=(reference,),
            )
            if resource_type == "storyboard"
            else build_asset_sheet_visual_basis(
                asset_type=resource_type,
                asset_id=resource_id,
                description=instruction,
                style="",
                style_description="",
                aspect_ratio="16:9",
                references=(reference,),
            )
        )
        manager = VersionManager(project_path)
        provider_references: list[Path] = []

        class _Generator:
            def __init__(self) -> None:
                self.versions = manager

            async def generate_image_async(self, **kwargs):
                provider_reference = Path(kwargs["reference_images"][0])
                provider_references.append(provider_reference)

                def _edit_concurrently() -> bytes:
                    current.write_bytes(b"source-changed-during-await")

                    def _mutate(project):
                        project["style"] = "style-changed-during-await"
                        if resource_type == "character":
                            project["characters"][resource_id]["description"] = "description changed"

                    pm.update_project("demo", _mutate)
                    if resource_type == "storyboard":
                        script = pm.load_script("demo", script_file)
                        script["segments"][0]["image_prompt"] = "prompt changed"
                        pm.save_script("demo", script, script_file, validate=False)
                    return provider_reference.read_bytes()

                assert await asyncio.to_thread(_edit_concurrently) == b"source-before-await"

                staged = task_image_staging_path(current, kwargs["task_id"] or "inline-test")
                version = await stage_and_commit(
                    kwargs["commit_formal_output"],
                    staged,
                    current,
                    b"edited-image",
                    {"aspect_ratio": kwargs["aspect_ratio"], "source": kwargs["source"]},
                )
                return current, version

        _patch_common(monkeypatch, pm, _Generator())
        result = await execute_image_edit_task(
            "demo",
            resource_id,
            {
                "resource_type": resource_type,
                "prompt": instruction,
                **({"script_file": script_file} if script_file is not None else {}),
            },
        )

        records = manager.get_versions(version_resource_type, resource_id)["versions"]
        edited_record = next(record for record in records if record["version"] == result["version"])
        assert parse_image_version_basis(version_resource_type, resource_id, edited_record) == expected_basis
        adapter = ProjectArtifactManifestAdapter(project_path)
        assert adapter.get_entry(source_key).basis_digest == expected_basis.digest
        assert (
            ArtifactCurrencyResolver(project_path).compare(source_key, artifact_path=current_rel).status
            is ArtifactStatus.STALE
        )
        assert current.read_bytes() == b"edited-image"
        assert len(provider_references) == 1
        assert not provider_references[0].exists()

        adapter.delete_entry(source_key)
        use_project_manager(monkeypatch, pm)
        await versions_router.restore_version("demo", version_resource_type, resource_id, result["version"])
        assert adapter.get_entry(source_key).basis_digest == expected_basis.digest

    @pytest.mark.parametrize("resource_type", ["character", "storyboard"])
    @pytest.mark.parametrize("successful_rechecks", [0, 1])
    @pytest.mark.parametrize(
        ("claim_status", "error_type", "error_match"),
        [
            (ArtifactStatus.MISSING, ValueError, "no longer registered"),
            (ArtifactStatus.BLOCKED, ArtifactManifestError, "source claim changed to blocked"),
        ],
    )
    async def test_active_edit_rechecks_the_selected_source_before_provider_submission(
        self,
        resource_type,
        successful_rechecks,
        claim_status,
        error_type,
        error_match,
        tmp_path,
        monkeypatch,
    ):
        pm, _project_path = _seed_edit_project(tmp_path)
        fake_generator = _FakeGenerator()
        _patch_common(monkeypatch, pm, fake_generator)
        resource_id = "Alice" if resource_type == "character" else "E1S01"
        expected_key = (
            ArtifactKey.asset_sheet("character", resource_id)
            if resource_type == "character"
            else ArtifactKey.episode_storyboard(1, resource_id)
        )
        statuses = [ArtifactStatus.CURRENT, *([ArtifactStatus.CURRENT] * successful_rechecks), claim_status]
        comparisons: list[tuple[ArtifactKey, str, ArtifactStatus]] = []

        class _Currency:
            def __init__(self, status):
                self.status = status

            def compare(self, key, *, artifact_path):
                comparisons.append((key, artifact_path, self.status))
                blocker = (
                    ArtifactBlocker(
                        code="manifest_unreadable",
                        path=artifact_path,
                        detail="source claim changed to blocked",
                    )
                    if self.status is ArtifactStatus.BLOCKED
                    else None
                )
                return ArtifactComparison(status=self.status, artifact_path=artifact_path, blocker=blocker)

            def resolve_usable_entry(self, key, *, artifact_path):
                comparison = self.compare(key, artifact_path=artifact_path)
                if comparison.status is ArtifactStatus.BLOCKED:
                    assert comparison.blocker is not None
                    raise ArtifactManifestError(comparison.blocker.detail)
                if comparison.status not in {ArtifactStatus.CURRENT, ArtifactStatus.STALE}:
                    return None
                return ArtifactManifestEntry(artifact_path=artifact_path, basis_digest="selected")

            def compare_frozen_entry(self, key, entry):
                return self.compare(key, artifact_path=entry.artifact_path)

            def artifact_content_digest(self, artifact_path):
                return "0" * 64

        def _resolver(*_args):
            return _Currency(statuses.pop(0))

        monkeypatch.setattr(image_edit_tasks, "active_artifact_currency_resolver", _resolver, raising=False)
        monkeypatch.setattr("lib.artifacts.artifact_input_claims.active_artifact_currency_resolver", _resolver)
        payload = {
            "resource_type": resource_type,
            "prompt": "局部调整",
            **({"script_file": "episode_1.json"} if resource_type == "storyboard" else {}),
        }

        with pytest.raises(error_type, match=error_match):
            await execute_image_edit_task("demo", resource_id, payload)

        assert [key for key, _path, _status in comparisons] == [expected_key] * (3 + successful_rechecks)
        assert statuses == []
        if successful_rechecks:
            assert fake_generator.tracked == [
                {
                    "resource_type": "characters" if resource_type == "character" else "storyboards",
                    "resource_id": resource_id,
                    "prompt": "",
                }
            ]
        else:
            assert fake_generator.tracked == []
        assert fake_generator.image_calls == []

    async def test_reference_snapshot_is_cleaned_when_cancelled_while_preparing(self, tmp_path, monkeypatch):
        """取消落在线程里准备底图快照的那一程：快照建好后照样回收，不调供应商。"""
        pm, _project_path = _seed_edit_project(tmp_path)
        fake_generator = _FakeGenerator()
        _patch_common(monkeypatch, pm, fake_generator)
        freezing = threading.Event()
        release = threading.Event()
        snapshots: list[Path] = []
        original_freeze = image_edit_tasks.freeze_image_references

        def _blocking_freeze(*args, **kwargs):
            freezing.set()
            release.wait(5)
            frozen = original_freeze(*args, **kwargs)
            snapshots.extend(Path(ref).parent for ref in frozen.reference_images or ())
            return frozen

        monkeypatch.setattr(image_edit_tasks, "freeze_image_references", _blocking_freeze)
        task = asyncio.create_task(
            execute_image_edit_task("demo", "Alice", {"resource_type": "character", "prompt": "把头发改成红色"})
        )
        try:
            assert await asyncio.to_thread(freezing.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert snapshots
        assert not any(path.exists() for path in snapshots)
        assert fake_generator.image_calls == []
