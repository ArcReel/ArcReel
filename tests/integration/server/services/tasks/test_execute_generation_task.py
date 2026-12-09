"""Tests for execute_generation_task."""

import asyncio

import pytest

from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.generation.generation_queue import DispatchProviderChanged
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.infra.api_errors import BadRequestError, ConflictError
from lib.script.storyboard_sequence import StoryboardImageBindingRequired
from server.services.tasks import generation_tasks
from tests.fakes import use_generation_context, use_project_manager, use_video_thumbnail_extractor
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    async_return,
    fake_resolve_ctx,
    mutate_project_json,
    mutate_script_json,
    seed_real_task_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestGenerationTasks:
    async def test_execute_task_dispatch(self, tmp_path, monkeypatch):
        pm, project_path = seed_real_task_project(tmp_path, register_sheets=True, register_storyboard="E1S01")
        fake_generator = FakeGenerator(project_path)
        emitted_batches = []

        resolve_ctx = fake_resolve_ctx(fake_generator)
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, resolve_ctx)
        monkeypatch.setattr(
            generation_tasks,
            "emit_project_change_batch",
            lambda project_name, changes: emitted_batches.append(
                {
                    "project_name": project_name,
                    "changes": list(changes),
                }
            ),
        )

        storyboard_result = await generation_tasks.execute_storyboard_task(
            "demo",
            "E1S02",
            {
                "script_file": "episode_1.json",
                "prompt": "direct prompt",
            },
        )
        assert storyboard_result["resource_type"] == "storyboards"
        storyboard_refs = fake_generator.image_calls[0]["reference_images"]
        assert [sorted(ref) for ref in storyboard_refs] == [["image"]] * 4
        assert all(not ref["image"].is_relative_to(project_path) for ref in storyboard_refs)
        assert fake_generator.image_reference_bytes[0] == [b"png"] * 4
        assert fake_generator.image_calls[0]["prompt"] == (
            "Style: Anime\n"
            "Visual style: cinematic\n"
            "Reference_Images: 图1为角色参考图；图2为场景参考图；图3为道具参考图；"
            "图4为上一分镜图，只参考构图与色调。\n"
            "Scene: 在雨夜街道\n"
            "Composition:\n  shot_type: Medium Shot\n  lighting: 暖光\n  ambiance: 薄雾\n"
            "Avoid: 水印、多余文字、Logo"
        )

        await generation_tasks.execute_storyboard_task(
            "demo",
            "E1S03",
            {"script_file": "episode_1.json", "prompt": "direct prompt"},
        )
        assert [ref["image"].name for ref in fake_generator.image_calls[1]["reference_images"]] == [
            "0000-Alice.png",
            "0001-祠堂.png",
            "0002-玉佩.png",
        ]
        assert fake_generator.image_reference_bytes[1] == [b"png"] * 3
        assert (
            "Reference_Images: 图1为角色参考图；图2为场景参考图；图3为道具参考图。\n"
            in (fake_generator.image_calls[1]["prompt"])
        )

        video_result = await generation_tasks.execute_video_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json", "prompt": {"action": "跑", "camera_motion": "Static", "dialogue": []}},
        )
        assert video_result["resource_type"] == "videos"
        assert video_result["video_uri"] == "uri"

        character_result = await generation_tasks.execute_character_task(
            "demo",
            "Alice",
            {},
        )
        assert character_result["resource_type"] == "characters"
        assert pm.load_project("demo")["characters"]["Alice"]["character_sheet"] == "characters/Alice.png"

        scene_result = await generation_tasks.execute_scene_task(
            "demo",
            "祠堂",
            {},
        )
        assert scene_result["resource_type"] == "scenes"

        prop_result = await generation_tasks.execute_prop_task(
            "demo",
            "玉佩",
            {},
        )
        assert prop_result["resource_type"] == "props"

        dispatch = await generation_tasks.execute_generation_task(
            {
                "task_type": "storyboard",
                "project_name": "demo",
                "resource_id": "E1S02",
                "payload": {"script_file": "episode_1.json", "prompt": "text"},
            }
        )
        assert dispatch["resource_type"] == "storyboards"
        assert len(emitted_batches) == 1
        emitted_change = emitted_batches[0]["changes"][0]
        assert emitted_change["entity_type"] == "segment"
        assert emitted_change["action"] == "storyboard_ready"
        assert emitted_change["entity_id"] == "E1S02"
        assert "asset_fingerprints" in emitted_change

        with pytest.raises(ValueError, match=r"unsupported task_type: unknown"):
            await generation_tasks.execute_generation_task(
                {"task_type": "unknown", "project_name": "demo", "resource_id": "x", "payload": {}}
            )

    @pytest.mark.parametrize(
        ("task_type", "resource_id", "payload"),
        [
            pytest.param("storyboard", "E1S02", {"script_file": "episode_1.json", "prompt": "画面"}, id="storyboard"),
            pytest.param("character", "Alice", {}, id="character"),
            pytest.param("scene", "祠堂", {}, id="scene"),
            pytest.param("prop", "玉佩", {}, id="prop"),
        ],
    )
    @pytest.mark.parametrize(("claimed", "drifted"), [("gemini-aistudio", True), ("openai", False)])
    async def test_image_provider_changed_since_claim_is_raised_before_the_provider_call(
        self, tmp_path, monkeypatch, task_type, resource_id, payload, claimed, drifted
    ):
        """执行入口解析出的图片供应商与认领槽不一致时，在出图之前抛出，交给 worker 改记录并回队。"""
        pm, project_path = seed_real_task_project(tmp_path, register_sheets=True, register_storyboard="E1S01")
        fake_generator = FakeGenerator(project_path)
        resolve_ctx = fake_resolve_ctx(fake_generator, image_provider=("openai", "gpt-image-2"))
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, resolve_ctx)
        task = {
            "task_id": "task-image",
            "task_type": task_type,
            "project_name": "demo",
            "resource_id": resource_id,
            "payload": payload,
        }

        if drifted:
            with pytest.raises(DispatchProviderChanged) as caught:
                await generation_tasks.execute_generation_task(task, claimed_provider_id=claimed)
            assert (caught.value.claimed_provider_id, caught.value.actual_provider_id) == (claimed, "openai")
            assert fake_generator.image_calls == []
        else:
            await generation_tasks.execute_generation_task(task, claimed_provider_id=claimed)
            assert len(fake_generator.image_calls) == 1

    async def test_reused_video_result_emits_the_normal_generation_success_event(self, tmp_path, monkeypatch):
        reused = {
            "version": 3,
            "file_path": "videos/scene_E1S01.mp4",
            "resource_type": "videos",
            "resource_id": "E1S01",
            "reused_existing": True,
        }

        async def _executor(*_args, **_kwargs):
            return reused

        emitted: list[dict] = []
        pm, _project_path = seed_real_task_project(tmp_path)
        use_project_manager(monkeypatch, pm)
        monkeypatch.setitem(generation_tasks._TASK_EXECUTORS, "video", _executor)
        monkeypatch.setattr(
            generation_tasks,
            "emit_project_change_batch",
            lambda project_name, changes: emitted.append({"project_name": project_name, "changes": list(changes)}),
        )

        result = await generation_tasks.execute_generation_task(
            {
                "task_id": "task-reuse",
                "task_type": "video",
                "project_name": "demo",
                "resource_id": "E1S01",
                "payload": {"script_file": "episode_1.json"},
            }
        )

        assert result is reused
        assert len(emitted) == 1
        assert emitted[0]["project_name"] == "demo"
        change = emitted[0]["changes"][0]
        assert change["entity_type"] == "segment"
        assert change["action"] == "video_ready"
        assert change["entity_id"] == "E1S01"
        assert change["script_file"] == "episode_1.json"

    @pytest.mark.parametrize("failure", [RuntimeError("event emission failed"), asyncio.CancelledError()])
    async def test_generation_event_failure_keeps_committed_media(self, tmp_path, monkeypatch, failure):
        """成功事件发出失败不回撤已写入的产物：普通异常在通知边界内记录后任务照常返回，
        BaseException 穿透通知边界照常上抛；两种情况下产物、版本与清单登记都保持有效。"""
        pm, project_path = seed_real_task_project(tmp_path)
        fake_generator = FakeGenerator(project_path)
        emit_attempts: list[str] = []

        def _fail_emit(project_name, _changes):
            emit_attempts.append(project_name)
            raise failure

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        monkeypatch.setattr(generation_tasks, "emit_project_change_batch", _fail_emit)
        task = {
            "task_id": "storyboard-task",
            "task_type": "storyboard",
            "project_name": "demo",
            "resource_id": "E1S01",
            "payload": {"script_file": "episode_1.json", "prompt": "direct prompt"},
        }

        if isinstance(failure, Exception):
            result = await generation_tasks.execute_generation_task(task)
            assert result["resource_type"] == "storyboards"
            assert result["resource_id"] == "E1S01"
        else:
            with pytest.raises(type(failure)):
                await generation_tasks.execute_generation_task(task)

        assert emit_attempts == ["demo"]
        assert (project_path / "storyboards" / "scene_E1S01.png").read_bytes() == b"png"
        assert fake_generator.get_current_version("storyboards", "E1S01") == 1
        assert (
            pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]["storyboard_image"]
            == "storyboards/scene_E1S01.png"
        )
        entry = ProjectArtifactManifestAdapter(project_path).get_entry(ArtifactKey.episode_storyboard(1, "E1S01"))
        assert entry is not None
        assert entry.artifact_path == "storyboards/scene_E1S01.png"

    async def test_execute_task_validation_errors(self, tmp_path, monkeypatch):
        pm, project_path = seed_real_task_project(tmp_path)
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(FakeGenerator()))

        with pytest.raises(ValueError, match=r"script_file is required for storyboard task"):
            await generation_tasks.execute_storyboard_task("demo", "E1S01", {"prompt": "x"})

        with pytest.raises(ValueError, match=r"current script unit is missing video_prompt"):
            await generation_tasks.execute_video_task("demo", "E1S01", {"script_file": "episode_1.json"})

        (project_path / "storyboards" / "scene_E1S01.png").unlink()
        with pytest.raises(StoryboardImageBindingRequired, match=r"storyboard binding missing"):
            await generation_tasks.execute_video_task("demo", "E1S01", {"script_file": "episode_1.json", "prompt": "x"})

        def _blank_descriptions(project: dict) -> None:
            for bucket, name in (("characters", "Alice"), ("scenes", "祠堂"), ("props", "玉佩")):
                project[bucket][name]["description"] = "  "

        mutate_project_json(project_path, _blank_descriptions)
        for execute, name in (
            (generation_tasks.execute_character_task, "Alice"),
            (generation_tasks.execute_scene_task, "祠堂"),
            (generation_tasks.execute_prop_task, "玉佩"),
        ):
            with pytest.raises(BadRequestError) as excinfo:
                await execute("demo", name, {})
            assert excinfo.value.key == "asset_description_required"
            assert excinfo.value.params["name"] == name

    async def test_tasks_declare_only_needed_lanes(self, monkeypatch, tmp_path):
        """任务只声明自己用到的 lane：图片类任务不声明 video/audio（只配置图片供应商的项目
        不因视频供应商缺配置失败，未声明 lane 不解析见 tests/server/test_generation_context.py），
        视频任务只声明 video；带参考图时 image lane 请求 i2i 能力。"""
        pm, project_path = seed_real_task_project(tmp_path, register_sheets=True, register_storyboard="E1S01")
        fake_generator = FakeGenerator(project_path)
        seen: list[dict] = []

        use_project_manager(monkeypatch, pm)
        resolve_ctx = fake_resolve_ctx(fake_generator, seen_lane_requests=seen)
        use_generation_context(monkeypatch, resolve_ctx)
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        await generation_tasks.execute_storyboard_task(
            "demo", "E1S02", {"script_file": "episode_1.json", "prompt": "画面"}
        )
        await generation_tasks.execute_character_task("demo", "Alice", {})
        await generation_tasks.execute_scene_task("demo", "祠堂", {})
        for req in seen:
            assert req["image"] is not None
            assert req["video"] is None
            assert req["audio"] is None
        assert seen[0]["image"].generation_type == "i2i"

        seen.clear()
        await generation_tasks.execute_video_task(
            "demo",
            "E1S01",
            {
                "script_file": "episode_1.json",
                "prompt": {"action": "跑", "camera_motion": "Static", "dialogue": []},
                "duration_seconds": 8,
            },
        )
        assert len(seen) == 1
        assert seen[0]["video"] is not None
        assert seen[0]["image"] is None
        assert seen[0]["audio"] is None

    async def test_execute_video_task_blocks_pending_authoring_before_provider_call(self, tmp_path, monkeypatch):
        """已入队的分镜图生视频任务若当前分镜标记 pending_authoring=True，即使 video_prompt 非空也在执行期阻断。"""
        pm, project_path = seed_real_task_project(tmp_path)

        def _mark_pending(script: dict) -> None:
            script["segments"][0]["video_prompt"] = {"action": "跑", "camera_motion": "Static"}
            script["segments"][0]["pending_authoring"] = True

        mutate_script_json(project_path, _mark_pending)
        fake_generator = FakeGenerator(project_path)
        seen: list[dict] = []

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, seen_lane_requests=seen))

        with pytest.raises(ConflictError) as excinfo:
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
                task_id="task-pending",
            )

        assert excinfo.value.key == "script_prompt_pending"
        assert excinfo.value.params == {"segment_id": "E1S01"}
        assert encode_task_failure_message(excinfo.value) == '[script_prompt_pending] {"segment_id": "E1S01"}'
        assert seen == []
