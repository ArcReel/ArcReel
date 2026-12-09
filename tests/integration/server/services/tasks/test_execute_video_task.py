"""Tests for execute_video_task."""

import asyncio
import re
import threading
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from arcreel_market_core.video_backend_contract import VideoCapabilities, VideoCapabilityError
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifest,
    ProjectArtifactManifestAdapter,
)
from lib.backends.video_frame_slots import gate_video_request
from lib.generation.generation_queue import DispatchProviderChanged
from lib.generation.video_request_facts import (
    DEFAULT_PLANNED_DURATION_SECONDS,
    VideoRequestFactsError,
    VideoRequestFactsFailure,
)
from lib.speech.narration_delivery import (
    POST_PRODUCTION,
    USE_TTS,
    build_narration_audio_basis,
)
from lib.speech.speech_composition import admit_script_unit
from server.services.tasks import generation_tasks
from tests.factories import make_video_request_facts, wav_bytes
from tests.fakes import use_generation_context, use_project_manager, use_video_thumbnail_extractor, write_backend_output
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    async_return,
    fake_resolve_ctx,
    mutate_project_json,
    mutate_script_json,
    register_stale_visual_claim,
    seed_ad_task_project,
    seed_current_storyboard,
    seed_real_task_project,
)


async def _seed_running_video_task(db_factory, task_id: str, *, resource_id: str = "E1S01") -> None:
    from lib.db.base import utc_now
    from lib.db.models.task import Task

    now = utc_now()
    async with db_factory() as session:
        session.add(
            Task(
                task_id=task_id,
                user_id="default",
                project_name="demo",
                task_type="video",
                media_type="video",
                resource_id=resource_id,
                status="running",
                source="webui",
                queued_at=now,
                updated_at=now,
            )
        )
        await session.commit()


async def _load_video_checkpoint(db_factory, task_id: str) -> tuple[object, str | None]:
    from sqlalchemy import select

    from lib.db.models.task import Task

    async with db_factory() as session:
        task = (await session.execute(select(Task).where(Task.task_id == task_id))).scalar_one()
        return task.execution_checkpoint_json, task.provider_id


_BASE_PAYLOAD = {
    "script_file": "episode_1.json",
    "prompt": {"action": "跑", "camera_motion": "Static", "dialogue": []},
}


def _drama_script(*, include_utterances: bool = True, include_content_mode: bool = True, voiceover: bool = False):
    utterances: list[dict] = []
    if voiceover:
        utterances.append({"kind": "voiceover", "speaker": None, "text": "那是命运的开端。"})
    utterances.append({"kind": "dialogue", "speaker": "王", "text": "你来了。"})
    scene: dict = {
        "scene_id": "E1S01",
        "duration_seconds": 8,
        "segment_break": False,
        "characters_in_scene": ["王"],
        "scenes": [],
        "props": [],
        "image_prompt": "首镜头",
        "video_prompt": {"action": "起身", "camera_motion": "Static", "ambiance_audio": "风声"},
    }
    if include_utterances:
        scene["utterances"] = utterances
    script: dict = {"episode": 1, "scenes": [scene]}
    if include_content_mode:
        script["content_mode"] = "drama"
    return script


class TestGenerationTasks:
    async def test_execute_video_task_rechecks_audio_switch_from_request_facts(self, monkeypatch, tmp_path):
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        fake_generator = FakeGenerator()
        facts = make_video_request_facts(
            provider_id="dashscope",
            model_id="wan2.7-i2v",
            requested_generate_audio=False,
            generate_audio=False,
            has_audio_track=True,
            audio_switch_controllable=False,
        )
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, video_request_facts=facts))

        with pytest.raises(ValueError, match="video_audio_switch_not_supported") as exc:
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json", "prompt": {"action": "跑", "camera_motion": "Static"}},
            )

        assert exc.value.code == "video_audio_switch_not_supported"
        assert exc.value.params == {"provider": "dashscope", "model": "wan2.7-i2v"}
        assert fake_generator.video_calls == []

    async def test_execute_video_task_generates_thumbnail_and_carries_warnings(self, monkeypatch, tmp_path):
        """视频生成后自动提取首帧缩略图并写回剧本，同时透传 backend 警告到任务结果。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        warning = {"key": "comfyui_multiple_outputs", "params": {"count": 2, "filename": "final.mp4"}}

        class _WarningGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                kwargs["warnings"].append(warning)
                return await super().generate_video_async(**kwargs)

        thumbnail_path = project_path / "thumbnails" / "scene_E1S01.jpg"

        async def fake_extract(video_path, out_path):
            await write_backend_output(out_path, b"thumb")
            return out_path

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(_WarningGenerator()))
        use_video_thumbnail_extractor(monkeypatch, fake_extract)

        result = await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)

        assert result["resource_type"] == "videos"
        assert result["warnings"] == [warning]
        assert thumbnail_path.exists()
        assets = pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]
        assert assets["video_thumbnail"] == "thumbnails/scene_E1S01.jpg"
        assert assets["video_clip"] == "videos/scene_E1S01.mp4"

    async def test_finalize_video_completes_when_cancelled_during_script_write(self, monkeypatch, tmp_path):
        """取消落在视频落账段的剧本回写上：写完照常走完收尾并交回结果，取消不再传给选中补偿。"""
        pm, project_path = seed_real_task_project(tmp_path)
        use_project_manager(monkeypatch, pm)
        use_video_thumbnail_extractor(monkeypatch, AsyncMock(return_value=False))

        lock_held = threading.Event()
        entered_update = threading.Event()
        release_lock = threading.Event()
        orig_update_scene_asset = pm.update_scene_asset

        def _signaling_update_scene_asset(*args, **kwargs):
            entered_update.set()
            return orig_update_scene_asset(*args, **kwargs)

        monkeypatch.setattr(pm, "update_scene_asset", _signaling_update_scene_asset)

        def _hold_script_lock() -> None:
            with pm.locked_script("demo", "episode_1.json", validate=False):
                lock_held.set()
                release_lock.wait(5)

        holder = threading.Thread(target=_hold_script_lock)
        holder.start()
        assert await asyncio.to_thread(lock_held.wait, 5)
        try:
            task = asyncio.create_task(
                generation_tasks.finalize_video_task(
                    project_name="demo",
                    script_file="episode_1.json",
                    project_path=project_path,
                    resource_id="E1S01",
                    version=2,
                    video_uri="uri",
                    generator=FakeGenerator(),
                )
            )
            assert await asyncio.to_thread(entered_update.wait, 5)
            assert task.cancel() is True
            await asyncio.sleep(0)
        finally:
            release_lock.set()
            await asyncio.to_thread(holder.join, 5)

        result = await task
        assert result["version"] == 2
        assets = pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]
        assert assets["video_clip"] == "videos/scene_E1S01.mp4"
        assert assets["video_uri"] == "uri"

    async def test_storyboard_worker_materializes_current_request_and_checkpoints_staged_frames(
        self,
        monkeypatch,
        tmp_path,
        bound_db_factory,
    ):
        from lib.script.reference_video.execution_checkpoint import StoryboardSubmissionCheckpoint

        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)

        def _prepare_segment(script: dict) -> None:
            item = script["segments"][0]
            item["novel_text"] = "旁白正文"
            item["video_prompt"] = {"action": "current action", "camera_motion": "Static", "dialogue": []}
            item["duration_seconds"] = 8

        mutate_script_json(project_path, _prepare_segment)
        manifest = project_path / ".arcreel_artifacts.json"
        manifest_before = manifest.read_bytes()
        submitted: dict[str, Mapping[str, object]] = {}

        class _CheckpointingGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                self.video_calls.append(kwargs)
                start_image = kwargs["start_image"]
                assert isinstance(start_image, Path)
                assert ".arcreel/tasks/task-storyboard/provider_media/" in start_image.as_posix()
                assert await asyncio.to_thread(start_image.read_bytes) == b"png"
                metadata = await kwargs["before_submit"]()
                assert metadata is not None
                submitted["metadata"] = metadata
                from lib.artifacts.version_manager import PaidVersionCommit

                kwargs["commit_formal_output"].outcome = PaidVersionCommit(version=2, selected=True)
                return project_path / "videos" / "scene_E1S01.mp4", 2, "ref", "uri"

        fake_generator = _CheckpointingGenerator()
        await _seed_running_video_task(bound_db_factory, "task-storyboard")
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, supported_durations=(4, 8, 12)))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        await generation_tasks.execute_video_task(
            "demo",
            "E1S01",
            {
                "script_file": "stale.json",
                "prompt": {"action": "stale enqueue prompt"},
                "duration_seconds": 4,
                "video_provider_i2v": "stale/model",
            },
            script_file="episode_1.json",
            task_id="task-storyboard",
        )

        raw, _provider_id = await _load_video_checkpoint(bound_db_factory, "task-storyboard")
        assert raw is not None
        checkpoint = StoryboardSubmissionCheckpoint.from_json(raw)
        call = fake_generator.video_calls[0]
        assert checkpoint.script_file == "episode_1.json"
        assert checkpoint.prompt == call["prompt"]
        assert "current action" in checkpoint.prompt
        assert "stale enqueue prompt" not in checkpoint.prompt
        assert checkpoint.duration_seconds == 8
        assert checkpoint.provider_id == "ark"
        assert [media.role for media in checkpoint.media] == ["start_image"]
        source = call["reference_sources"][str(call["start_image"])]
        assert source == project_path / checkpoint.media[0].source_locator
        assert await asyncio.to_thread(source.is_file)
        assert checkpoint.artifact_visual_basis is not None
        assert checkpoint.artifact_visual_basis.kind == "artifact-visual/video-storyboard"
        assert checkpoint.artifact_currency is not None
        assert submitted["metadata"]["artifact_video_currency"] == checkpoint.artifact_currency.to_dict()
        assert call["formal_output"] is True
        assert submitted["metadata"]["execution_request_digest"] == checkpoint.request_digest
        assert manifest.read_bytes() == manifest_before
        assert not (project_path / ".arcreel" / "tasks" / "task-storyboard" / "provider_media").exists()

    async def test_execute_video_task_lane_bucket_follows_project_route(self, monkeypatch, tmp_path):
        """lane 归桶按项目生成模式求值，与提交入口使用同一口径。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        fake_generator = FakeGenerator()
        seen_lanes: list[dict] = []

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, seen_lane_requests=seen_lanes))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)
        assert seen_lanes[-1]["video"].generation_type == "i2v"

        mutate_project_json(project_path, lambda p: p.__setitem__("generation_mode", "reference_video"))
        await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)
        assert seen_lanes[-1]["video"].generation_type == "r2v"

    @pytest.mark.parametrize(
        ("duration", "facts"),
        [
            pytest.param(5, None, id="outside-supported-durations"),
            pytest.param(
                6,
                make_video_request_facts(
                    resolution="1080p",
                    supported_durations=(4, 6, 8),
                    allowed_durations=(8,),
                    excluded_durations=((6, "resolution"),),
                ),
                id="removed-by-current-resolution",
            ),
        ],
    )
    async def test_execute_video_task_rejects_unsupported_duration(self, monkeypatch, tmp_path, duration, facts):
        """执行层对越界或被当前分辨率收窄掉的 duration 硬拒绝，不调用供应商。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, video_request_facts=facts))

        with pytest.raises(VideoCapabilityError) as exc:
            await generation_tasks.execute_video_task("demo", "E1S01", {**_BASE_PAYLOAD, "duration_seconds": duration})
        assert exc.value.code == "video_duration_not_supported"
        assert fake_generator.video_calls == []

    async def test_execute_video_task_supported_duration_passes(self, monkeypatch, tmp_path):
        """合法 duration 通过守卫，正常进入后端生成。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        result = await generation_tasks.execute_video_task("demo", "E1S01", {**_BASE_PAYLOAD, "duration_seconds": 8})
        assert result["resource_type"] == "videos"
        assert fake_generator.video_calls[0]["duration_seconds"] == 8

    async def test_execute_video_task_refuses_a_script_outside_the_episode_ledger(self, monkeypatch, tmp_path):
        """剧本身份只认 project.json 的 episodes 账本：未绑定的剧本文件一律拒绝，不猜集号。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        (project_path / "scripts" / "unbound_script.json").write_text(
            (project_path / "scripts" / "episode_1.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        with pytest.raises(ValueError, match="is not bound to episode"):
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {**_BASE_PAYLOAD, "script_file": "unbound_script.json", "duration_seconds": 8},
            )

        assert fake_generator.video_calls == []

    @pytest.mark.parametrize("narration_delivery", [USE_TTS, POST_PRODUCTION])
    async def test_execute_video_task_requests_planned_duration_regardless_of_narration_delivery(
        self, monkeypatch, tmp_path, bound_db_factory, narration_delivery
    ):
        """视频按剧本计划时长申请，只声明 video lane：项目的旁白交付方式与已有的不同时长旁白配音都不改变请求。"""
        pm, project_path = seed_real_task_project(
            tmp_path, project_overrides={"narration_delivery": narration_delivery}
        )
        seed_current_storyboard(project_path)

        def _configure_segment(script: dict) -> None:
            item = script["segments"][0]
            item["duration_seconds"] = 8
            item["novel_text"] = "旁白。"
            item["video_prompt"] = {"action": "跑", "camera_motion": "Static", "dialogue": []}
            item["generated_assets"]["narration_audio"] = "audio/segment_E1S01.wav"

        script = mutate_script_json(project_path, _configure_segment)
        audio = project_path / "audio" / "segment_E1S01.wav"
        audio.parent.mkdir()
        audio.write_bytes(wav_bytes(11.5))
        preparation = admit_script_unit("segments", script["segments"][0]).preparation
        ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
            ArtifactKey.episode_audio(1, "E1S01"),
            artifact_path="audio/segment_E1S01.wav",
            basis=build_narration_audio_basis(preparation),
        )
        task_id = f"task-narration-{narration_delivery}"
        await _seed_running_video_task(bound_db_factory, task_id)

        class _AcceptingGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                self.video_calls.append(kwargs)
                await kwargs["before_submit"]()
                from lib.artifacts.version_manager import PaidVersionCommit

                kwargs["commit_formal_output"].outcome = PaidVersionCommit(version=2, selected=True)
                return project_path / "videos" / "scene_E1S01.mp4", 2, "ref", "uri"

        fake_generator = _AcceptingGenerator()
        seen_lane_requests: list[dict] = []
        use_project_manager(monkeypatch, pm)
        use_generation_context(
            monkeypatch,
            fake_resolve_ctx(fake_generator, supported_durations=(4, 8, 12), seen_lane_requests=seen_lane_requests),
        )
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        await generation_tasks.execute_video_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json"},
            task_id=task_id,
        )

        assert fake_generator.video_calls[0]["duration_seconds"] == 8
        assert [request["audio"] for request in seen_lane_requests] == [None]

    async def test_execute_video_task_blocks_on_unresolvable_request_facts(self, monkeypatch, tmp_path):
        """排队期间配置变化让档位收成空集：提交供应商前以原问题码阻断，不回退到未收窄的全集。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        fake_generator = FakeGenerator()
        failure = VideoRequestFactsFailure(
            "video_supported_durations_incompatible",
            (("provider", "ark"), ("model", "seedance"), ("resolution", "1080p"), ("capability", "i2v")),
        )
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, video_request_facts=failure))

        with pytest.raises(DispatchProviderChanged):
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json", "prompt": {"action": "跑", "camera_motion": "Static"}},
                claimed_provider_id="other",
            )

        with pytest.raises(VideoRequestFactsError) as exc:
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)

        assert exc.value.code == "video_supported_durations_incompatible"
        assert exc.value.params["resolution"] == "1080p"
        assert fake_generator.video_calls == []

    async def test_execute_video_task_storyboard_image_grid_filename_resolves(self, monkeypatch, tmp_path):
        """宫格项目 storyboard_image 指向 scene_{id}_first.png（非 canonical 文件名），登记在清单内即可解析。"""
        pm, project_path = seed_real_task_project(tmp_path)
        (project_path / "storyboards" / "scene_E1S01_first.png").write_bytes(b"png")
        seed_current_storyboard(project_path, "E1S01", artifact_path="storyboards/scene_E1S01_first.png")
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)

        assert fake_generator.video_calls[0]["start_image"] == project_path / "storyboards" / "scene_E1S01_first.png"

    async def test_execute_video_task_schema8_requires_registered_storyboard(self, monkeypatch, tmp_path):
        """Schema 8 workers reject an existing storyboard whose Manifest claim is absent."""
        pm, project_path = seed_real_task_project(tmp_path)
        mutate_script_json(
            project_path,
            lambda s: s["segments"][0].__setitem__(
                "generated_assets", {"storyboard_image": "storyboards/scene_E1S01.png"}
            ),
        )
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        with pytest.raises(ValueError, match="storyboard is not registered"):
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)
        assert fake_generator.video_calls == []

    async def test_execute_video_task_rechecks_storyboard_claim_right_before_submit(
        self,
        monkeypatch,
        tmp_path,
        bound_db_factory,
    ):
        """A restore that drops the selected claim after staging cannot race a paid video submission."""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)

        def _set_prompt(script: dict) -> None:
            item = script["segments"][0]
            item["novel_text"] = "旁白正文"
            item["video_prompt"] = {"action": "跑", "camera_motion": "Static", "dialogue": []}

        mutate_script_json(project_path, _set_prompt)
        key = ArtifactKey.episode_storyboard(1, "E1S01")
        provider_submissions: list[str] = []

        class _SubmittingGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                # Mutate claim inside generator right BEFORE before_submit runs.
                await asyncio.to_thread(lambda: ProjectArtifactManifestAdapter(project_path).delete_entry(key))
                await kwargs["before_submit"]()
                provider_submissions.append("submitted")
                raise AssertionError("provider submission must remain unreachable")

        fake_generator = _SubmittingGenerator()
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        await _seed_running_video_task(bound_db_factory, "task-storyboard-claim-race")

        with pytest.raises(ValueError, match="no longer registered"):
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
                task_id="task-storyboard-claim-race",
            )

        assert provider_submissions == []
        persisted, _ = await _load_video_checkpoint(bound_db_factory, "task-storyboard-claim-race")
        assert persisted is None
        assert not (project_path / ".arcreel" / "tasks" / "task-storyboard-claim-race" / "provider_media").exists()

    async def test_video_rejects_storyboard_replaced_right_before_submit(
        self,
        monkeypatch,
        tmp_path,
        bound_db_factory,
    ):
        from lib.artifacts.artifact_activation import activate_artifact_target_state

        pm, project_path = seed_ad_task_project(tmp_path, with_sheet=False)
        mutate_project_json(project_path, lambda p: p.__setitem__("target_duration", 30))

        def _set_shot(script: dict) -> None:
            item = script["shots"][0]
            item["video_prompt"] = {"action": "跑", "camera_motion": "Static", "dialogue": []}
            item["generated_assets"] = {"storyboard_image": "storyboards/scene_E1S01.png"}

        mutate_script_json(project_path, _set_shot)
        assert activate_artifact_target_state(project_path, bump_schema=False) is True
        provider_submissions: list[str] = []

        def _replace_and_reactivate() -> None:
            (project_path / "storyboards" / "scene_E1S01.png").write_bytes(b"replacement")
            register_stale_visual_claim(
                project_path,
                ArtifactKey.episode_storyboard(1, "E1S01"),
                "storyboards/scene_E1S01.png",
            )

        class _SubmittingGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                # Mutate bytes inside generator right BEFORE before_submit runs.
                await asyncio.to_thread(_replace_and_reactivate)
                await kwargs["before_submit"]()
                provider_submissions.append("submitted")
                raise AssertionError("provider submission must remain unreachable")

        fake_generator = _SubmittingGenerator()
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        await _seed_running_video_task(bound_db_factory, "task-legacy-storyboard-race")

        with pytest.raises(ValueError, match="changed since it was selected"):
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
                task_id="task-legacy-storyboard-race",
            )

        assert provider_submissions == []
        persisted, _ = await _load_video_checkpoint(bound_db_factory, "task-legacy-storyboard-race")
        assert persisted is None
        assert not (project_path / ".arcreel" / "tasks" / "task-legacy-storyboard-race" / "provider_media").exists()

    async def test_video_rejects_storyboard_replaced_between_staging_and_binding(
        self,
        monkeypatch,
        tmp_path,
        bound_db_factory,
    ):
        from lib.artifacts.artifact_activation import activate_artifact_target_state

        pm, project_path = seed_ad_task_project(tmp_path, with_sheet=False)
        mutate_project_json(project_path, lambda p: p.__setitem__("target_duration", 30))

        def _set_shot(script: dict) -> None:
            item = script["shots"][0]
            item["video_prompt"] = {"action": "跑", "camera_motion": "Static", "dialogue": []}
            item["generated_assets"] = {"storyboard_image": "storyboards/scene_E1S01.png"}

        mutate_script_json(project_path, _set_shot)
        assert activate_artifact_target_state(project_path, bump_schema=False) is True
        provider_submissions: list[str] = []

        def _replace_and_reactivate() -> None:
            (project_path / "storyboards" / "scene_E1S01.png").write_bytes(b"replacement")
            register_stale_visual_claim(
                project_path,
                ArtifactKey.episode_storyboard(1, "E1S01"),
                "storyboards/scene_E1S01.png",
            )

        original_stage = generation_tasks.stage_provider_media_for_task

        async def _stage_then_replace(project_dir, task_id, inputs):
            staged = await original_stage(project_dir, task_id, inputs)
            await asyncio.to_thread(_replace_and_reactivate)
            return staged

        class _SubmittingGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                await kwargs["before_submit"]()
                provider_submissions.append("submitted")
                raise AssertionError("provider submission must remain unreachable")

        fake_generator = _SubmittingGenerator()
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        monkeypatch.setattr(generation_tasks, "stage_provider_media_for_task", _stage_then_replace)
        await _seed_running_video_task(bound_db_factory, "task-staging-binding-race")

        with pytest.raises(ValueError, match="changed while it was selected"):
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
                task_id="task-staging-binding-race",
            )

        assert provider_submissions == []
        persisted, _ = await _load_video_checkpoint(bound_db_factory, "task-staging-binding-race")
        assert persisted is None
        assert not (project_path / ".arcreel" / "tasks" / "task-staging-binding-race" / "provider_media").exists()

    async def test_execute_video_task_generated_assets_non_dict_is_refused(self, monkeypatch, tmp_path):
        """generated_assets 被损坏为非 dict 时按无登记指针拒绝。"""
        from lib.script.storyboard_sequence import StoryboardImageBindingRequired

        pm, project_path = seed_real_task_project(tmp_path)
        mutate_script_json(project_path, lambda s: s["segments"][0].__setitem__("generated_assets", ["bad"]))
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        with pytest.raises(StoryboardImageBindingRequired, match="storyboard binding missing"):
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)

        assert fake_generator.video_calls == []

    @pytest.mark.parametrize(
        ("storyboard_value", "expected_message"),
        [
            ("/etc/passwd", "invalid storyboard image path"),
            ("../../outside.png", "invalid storyboard image path"),
            ("\\Users\\Alice\\scene.png", "invalid storyboard image path"),
            ("__ABS_IN_PROJECT__", "invalid storyboard image path"),
            (123, "invalid storyboard image path"),
            (0, "invalid storyboard image path"),
            (False, "invalid storyboard image path"),
            ([], "invalid storyboard image path"),
            ({}, "invalid storyboard image path"),
            ("storyboards/../end_frames/scene_E1S01.png", "must stay under storyboards/"),
            ("end_frames/scene_E1S01.png", "must stay under storyboards/"),
            ("storyboards/scene_missing.png", "storyboard not found"),
            ("storyboards/subdir", "storyboard not found"),
        ],
    )
    async def test_execute_video_task_invalid_or_missing_storyboard_image_fails_hard(
        self, monkeypatch, tmp_path, storyboard_value, expected_message
    ):
        """storyboard_image 越界、绝对/根路径、脏类型、目录或缺失时一律硬失败，不调供应商。"""
        pm, project_path = seed_real_task_project(tmp_path)
        (tmp_path / "outside.png").write_bytes(b"png")
        (project_path / "storyboards" / "subdir").mkdir(parents=True)
        end_frame_dir = project_path / "end_frames"
        end_frame_dir.mkdir(parents=True, exist_ok=True)
        (end_frame_dir / "scene_E1S01.png").write_bytes(b"png")
        value = (
            str(project_path / "storyboards" / "scene_E1S01.png")
            if storyboard_value == "__ABS_IN_PROJECT__"
            else storyboard_value
        )
        mutate_script_json(
            project_path, lambda s: s["segments"][0].__setitem__("generated_assets", {"storyboard_image": value})
        )
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        with pytest.raises(ValueError, match=re.escape(expected_message)):
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)
        assert fake_generator.video_calls == []

    @pytest.mark.parametrize(
        ("field_value", "expect_present"),
        [
            pytest.param("end_frames/scene_E1S01.png", True, id="relative-path"),
            pytest.param("scene_E1S01.png", True, id="bare-filename"),
            pytest.param(None, False, id="field-absent"),
            pytest.param("", False, id="empty-string"),
        ],
    )
    async def test_execute_video_task_end_frame_image_resolution_and_regeneration(
        self, monkeypatch, tmp_path, field_value, expect_present
    ):
        """尾帧支持 canonical 相对路径与裸文件名，未设置/空串传 None，且重生成沿用持久字段。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        end_frame_dir = project_path / "end_frames"
        end_frame_dir.mkdir(parents=True, exist_ok=True)
        (end_frame_dir / "scene_E1S01.png").write_bytes(b"png")
        if field_value is not None:
            mutate_script_json(project_path, lambda s: s["segments"][0].__setitem__("end_frame_image", field_value))
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        runs = 2 if field_value == "end_frames/scene_E1S01.png" else 1
        for _ in range(runs):
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)

        expected = end_frame_dir / "scene_E1S01.png" if expect_present else None
        assert len(fake_generator.video_calls) == runs
        for call in fake_generator.video_calls:
            assert call["end_image"] == expected

    @pytest.mark.parametrize(
        ("end_frame_value", "expected_message"),
        [
            ("end_frames/scene_E1S01.png", "end frame snapshot not found"),
            ("/etc/passwd", "invalid end frame snapshot path"),
            ("../../outside.png", "invalid end frame snapshot path"),
            ("end_frames/../storyboards/scene_E1S01.png", "invalid end frame snapshot path"),
            ("storyboards/scene_E1S01.png", "invalid end frame snapshot path"),
            (123, "invalid end frame snapshot path"),
            (0, "invalid end frame snapshot path"),
            (False, "invalid end frame snapshot path"),
            ([], "invalid end frame snapshot path"),
            ({}, "invalid end frame snapshot path"),
            ("end_frames/scene_E1S02.png", "invalid end frame snapshot path"),
        ],
    )
    async def test_execute_video_task_invalid_or_missing_end_frame_fails_hard(
        self, monkeypatch, tmp_path, end_frame_value, expected_message
    ):
        """尾帧快照缺失、越界或非本镜头路径时硬失败，不调用后端生成。"""
        pm, project_path = seed_real_task_project(tmp_path)
        (tmp_path / "outside.png").write_bytes(b"png")
        end_frame_dir = project_path / "end_frames"
        end_frame_dir.mkdir(parents=True, exist_ok=True)
        (end_frame_dir / "scene_E1S02.png").write_bytes(b"png")
        seed_current_storyboard(project_path)
        mutate_script_json(project_path, lambda s: s["segments"][0].__setitem__("end_frame_image", end_frame_value))
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        with pytest.raises(ValueError, match=expected_message):
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)
        assert fake_generator.video_calls == []

    @pytest.mark.parametrize("kind", ["file-symlink", "parent-dir-symlink", "parent-dir-junction"])
    async def test_execute_video_task_end_frame_symlink_or_junction_fails_hard(self, monkeypatch, tmp_path, kind):
        """尾帧文件或 end_frames 父目录被符号链接/Windows junction 调包时硬失败。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        if kind == "file-symlink":
            end_frame_dir = project_path / "end_frames"
            end_frame_dir.mkdir(parents=True, exist_ok=True)
            (end_frame_dir / "scene_E1S02.png").write_bytes(b"png")
            (end_frame_dir / "scene_E1S01.png").symlink_to(end_frame_dir / "scene_E1S02.png")
        elif kind == "parent-dir-symlink":
            real_dir = project_path / "storyboards_end_frames_swap"
            real_dir.mkdir(parents=True, exist_ok=True)
            (real_dir / "scene_E1S01.png").write_bytes(b"png")
            (project_path / "end_frames").symlink_to(real_dir)
        else:
            end_frames_dir = project_path / "end_frames"
            end_frames_dir.mkdir(parents=True, exist_ok=True)
            (end_frames_dir / "scene_E1S01.png").write_bytes(b"png")
            monkeypatch.setattr(Path, "is_junction", lambda self: self == end_frames_dir)

        mutate_script_json(
            project_path, lambda s: s["segments"][0].__setitem__("end_frame_image", "end_frames/scene_E1S01.png")
        )
        fake_generator = FakeGenerator()
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        with pytest.raises(ValueError, match="invalid end frame snapshot path"):
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)
        assert fake_generator.video_calls == []

    async def test_execute_video_task_end_frame_capability_unsupported_propagates(self, monkeypatch, tmp_path):
        """后端不支持尾帧能力时硬失败，不降级为参考图、不静默丢帧。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        end_frame_dir = project_path / "end_frames"
        end_frame_dir.mkdir(parents=True, exist_ok=True)
        (end_frame_dir / "scene_E1S01.png").write_bytes(b"png")
        mutate_script_json(
            project_path, lambda s: s["segments"][0].__setitem__("end_frame_image", "end_frames/scene_E1S01.png")
        )
        fake_generator = FakeGenerator()

        async def _plan_with_real_gating(**kwargs):
            fake_generator.video_calls.append(kwargs)
            gate_video_request(
                caps=VideoCapabilities(first_frame=True, last_frame=False),
                provider="ark",
                model="seedance",
                end_image=kwargs.get("end_image"),
            )
            raise AssertionError("gate_video_request 应在 end_image 非空且 caps.last_frame 为假时硬失败")

        fake_generator.generate_video_async = _plan_with_real_gating
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        with pytest.raises(VideoCapabilityError) as exc:
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)
        assert exc.value.code == "video_last_frame_unsupported"

    @pytest.mark.parametrize(
        (
            "include_utterances",
            "include_content_mode",
            "voiceover",
            "voice_consistency",
            "requested_audio",
            "expect_profiles",
        ),
        [
            pytest.param(True, True, True, "soft", True, True, id="utterances-audible-excludes-voiceover"),
            pytest.param(True, True, False, "none", True, False, id="utterances-silent-model"),
            pytest.param(True, True, False, "soft", False, False, id="utterances-audio-disabled"),
            pytest.param(False, True, False, "soft", True, True, id="legacy-dialogue-audible"),
            pytest.param(False, True, False, "soft", False, False, id="legacy-dialogue-audio-disabled"),
            pytest.param(True, False, False, "soft", True, True, id="content-mode-fallback-to-project"),
        ],
    )
    async def test_execute_video_task_drama_dialogue_and_voice_profiles_gating(
        self,
        monkeypatch,
        tmp_path,
        include_utterances,
        include_content_mode,
        voiceover,
        voice_consistency,
        requested_audio,
        expect_profiles,
    ):
        """drama 口型台词从 utterances 或 legacy dialogue 取，并按有声/开关门控注入 Voice_Profiles。"""
        pm, project_path = seed_real_task_project(
            tmp_path,
            project_overrides={"content_mode": "drama"},
            script=_drama_script(
                include_utterances=include_utterances,
                include_content_mode=include_content_mode,
                voiceover=voiceover,
            ),
        )
        mutate_project_json(project_path, lambda p: p["characters"].__setitem__("王", {"voice_style": "低沉沙哑"}))
        seed_current_storyboard(project_path)
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(
            monkeypatch,
            fake_resolve_ctx(
                fake_generator, voice_consistency=voice_consistency, requested_generate_audio=requested_audio
            ),
        )
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        prompt_payload: dict = {"action": "起身", "camera_motion": "Static", "ambiance_audio": "风声"}
        if not include_utterances:
            prompt_payload["dialogue"] = [{"speaker": "王", "line": "你来了。"}]

        await generation_tasks.execute_video_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json", "prompt": prompt_payload, "duration_seconds": 8},
        )

        prompt_yaml = fake_generator.video_calls[0]["prompt"]
        assert "你来了。" in prompt_yaml
        if voiceover:
            assert "那是命运的开端。" not in prompt_yaml
        if expect_profiles:
            assert "Voice_Profiles" in prompt_yaml
            assert "低沉沙哑" in prompt_yaml
            assert prompt_yaml.index("Voice_Profiles") < prompt_yaml.index("Action")
        else:
            assert "Voice_Profiles" not in prompt_yaml
            assert "低沉沙哑" not in prompt_yaml

    async def test_execute_video_task_strips_caller_supplied_voice_profiles_for_non_drama(self, monkeypatch, tmp_path):
        """narration/ad 请求体自带 voice_profiles 时一律剥离。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        await generation_tasks.execute_video_task(
            "demo",
            "E1S01",
            {
                "script_file": "episode_1.json",
                "prompt": {
                    "action": "起身",
                    "camera_motion": "Static",
                    "ambiance_audio": "风声",
                    "voice_profiles": [{"Speaker": "赝品", "Voice_Style": "越权"}],
                },
            },
        )

        prompt_yaml = fake_generator.video_calls[0]["prompt"]
        assert "Voice_Profiles" not in prompt_yaml
        assert "越权" not in prompt_yaml

    @pytest.mark.parametrize(
        ("ctx_kwargs", "expected_duration"),
        [
            pytest.param({"supported_durations": (6, 10)}, 6, id="caps-first-supported"),
            pytest.param(
                {"supported_durations": (), "duration_endpoint_fixed": True},
                DEFAULT_PLANNED_DURATION_SECONDS,
                id="endpoint-fixed-planning-basis",
            ),
            pytest.param(
                {
                    "video_provider": ("gemini-aistudio", "veo-3.1-generate-preview"),
                    "video_resolution": "4k",
                    "supported_durations": (4, 6, 8),
                    "video_request_facts": make_video_request_facts(
                        provider_id="gemini-aistudio",
                        model_id="veo-3.1-generate-preview",
                        resolution="4k",
                        allowed_durations=(8,),
                    ),
                },
                8,
                id="resolution-constrained-veo-4k",
            ),
        ],
    )
    async def test_execute_video_task_default_duration_selection(
        self, monkeypatch, tmp_path, ctx_kwargs, expected_duration
    ):
        """无显式 duration 时按能力档位、固定端点规划基准与分辨率约束选择默认时长。"""
        pm, project_path = seed_real_task_project(tmp_path)
        seed_current_storyboard(project_path)
        fake_generator = FakeGenerator()

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, **ctx_kwargs))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        result = await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)
        assert result["resource_type"] == "videos"
        assert fake_generator.video_calls[0]["duration_seconds"] == expected_duration

    async def test_video_resolve_failure_fails_task_without_fallback(self, monkeypatch, tmp_path):
        """视频解析失败即任务失败：异常原样上抛留痕，无硬编码 provider/model 兜底，后端不被调用。"""
        pm, _project_path = seed_real_task_project(tmp_path)
        fake_generator = FakeGenerator()

        async def _boom(*args, **kwargs):
            raise RuntimeError("video provider unconfigured")

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, _boom)

        with pytest.raises(RuntimeError, match="video provider unconfigured"):
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)
        assert fake_generator.video_calls == []
