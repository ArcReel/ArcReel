import asyncio
import threading
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from arcreel_market_core.video_backend_contract import VideoCapabilities, VideoCapabilityError
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ProjectArtifactManifestAdapter,
)
from lib.backends.video_frame_slots import gate_video_request
from lib.generation.generation_queue import ActiveTaskRequestConflict, DispatchProviderChanged, GenerationQueue
from lib.generation.video_request_facts import (
    VideoRequestFactsError,
    VideoRequestFactsFailure,
)
from server.services.admission.prompt_preview import preview_item_prompts
from server.services.tasks import generation_tasks
from tests.fakes import use_generation_context, use_generation_queue, use_project_manager, use_video_thumbnail_extractor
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
    "prompt": "跑",
}


def _seed_active_ad_storyboard(tmp_path: Path):
    from lib.artifacts.artifact_activation import activate_artifact_target_state

    pm, project_path = seed_ad_task_project(tmp_path, with_sheet=False)
    mutate_project_json(project_path, lambda p: p.__setitem__("target_duration", 30))

    def _set_shot(script: dict) -> None:
        item = script["shots"][0]
        item["video_prompt"] = "跑"
        item["generated_assets"] = {"storyboard_image": "storyboards/scene_E1S01.png"}

    mutate_script_json(project_path, _set_shot)
    assert activate_artifact_target_state(project_path, bump_schema=False) is True
    return pm, project_path


def _replace_storyboard(project_path: Path) -> None:
    (project_path / "storyboards" / "scene_E1S01.png").write_bytes(b"replacement")
    register_stale_visual_claim(
        project_path,
        ArtifactKey.episode_storyboard(1, "E1S01"),
        "storyboards/scene_E1S01.png",
    )


class TestGenerationTasks:
    async def test_finalize_video_replaces_stale_uri_and_thumbnail(self, monkeypatch, tmp_path):
        pm, root = seed_real_task_project(tmp_path)
        thumbnail = root / "thumbnails/scene_E1S01.jpg"
        thumbnail.parent.mkdir(exist_ok=True)
        thumbnail.write_bytes(b"old")
        mutate_script_json(
            root,
            lambda s: s["segments"][0].update(
                generated_assets={"video_uri": "old-uri", "video_thumbnail": "thumbnails/scene_E1S01.jpg"}
            ),
        )
        use_project_manager(monkeypatch, pm)
        use_video_thumbnail_extractor(monkeypatch, AsyncMock(return_value=False))

        await generation_tasks.finalize_video_task(
            project_name="demo",
            script_file="episode_1.json",
            project_path=root,
            resource_id="E1S01",
            version=2,
            video_uri=None,
            generator=FakeGenerator(),
        )

        assets = pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]
        assert assets["video_clip"] == "videos/scene_E1S01.mp4"
        assert assets.get("video_uri") is None
        assert assets.get("video_thumbnail") is None
        assert not thumbnail.exists()

    async def test_finalize_video_completes_when_cancelled_during_script_write(self, monkeypatch, tmp_path):
        """取消落在视频落账段的剧本回写上：写完照常走完收尾并交回结果，取消不再传给选中补偿。"""
        pm, project_path = seed_real_task_project(tmp_path)
        use_project_manager(monkeypatch, pm)
        use_video_thumbnail_extractor(monkeypatch, AsyncMock(return_value=False))

        lock_held = threading.Event()
        entered_update = threading.Event()
        release_lock = threading.Event()
        orig_update_scene_asset = pm.batch_update_scene_assets

        def _signaling_update_scene_asset(*args, **kwargs):
            entered_update.set()
            return orig_update_scene_asset(*args, **kwargs)

        monkeypatch.setattr(pm, "batch_update_scene_assets", _signaling_update_scene_asset)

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

    async def test_video_worker_sends_requested_duration_to_provider(
        self, tmp_path, monkeypatch, bound_db_factory, http_mock
    ):
        from fastapi import FastAPI
        from httpx2 import ASGITransport, AsyncClient

        from lib.config.service import ConfigService
        from server.routers.generation import generate
        from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
        from tests.factories import image_bytes
        from tests.fakes import MP4_BYTES, ark_video_routes
        from tests.http_capture import only_request, request_json

        pm, project_path = seed_real_task_project(
            tmp_path, project_overrides={"video_provider_i2v": "ark/doubao-seedance-2-0-260128"}
        )
        mutate_script_json(
            project_path,
            lambda s: s["segments"][0].update(novel_text="他跑过旷野。", video_prompt="跑", duration_seconds=12),
        )
        (project_path / "storyboards/scene_E1S01.png").write_bytes(image_bytes())
        seed_current_storyboard(project_path)
        use_project_manager(monkeypatch, pm)
        queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
        use_generation_queue(monkeypatch, queue)
        async with bound_db_factory.begin() as session:
            await ConfigService(session).set_provider_config("ark", "api_key", "test")
        app = FastAPI()
        override_auth(app)
        app.include_router(generate.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01", json={**_BASE_PAYLOAD, "duration_seconds": 4}
            )
        assert response.status_code == 200, response.text
        task = await queue.claim_next_task("video")
        assert task is not None
        assert task["task_id"] == response.json()["task_id"]

        video_url = "https://ark-cdn.test/video.mp4"
        submit = ark_video_routes(http_mock, "job", video_url, tokens=40)
        http_mock.get(video_url).respond(200, content=MP4_BYTES)
        await generation_tasks.execute_generation_task(task, claimed_provider_id="ark")
        assert request_json(only_request(submit))["duration"] == 4

    @pytest.mark.parametrize("override", [False, True], ids=["comfyui", "exclusive-ark-override"])
    async def test_storyboard_character_voice_at_provider_boundary(
        self, tmp_path, monkeypatch, bound_db_factory, http_mock, override
    ):
        import hashlib

        import httpx2

        from lib.config.service import ConfigService
        from lib.script.reference_video.execution_checkpoint import StoryboardSubmissionCheckpoint
        from tests.factories import comfyui_storyboard_voice_definition, image_bytes, wav_bytes
        from tests.fakes import MP4_BYTES, ark_video_routes
        from tests.http_capture import only_request, request_json
        from tests.integration.server.services.tasks.video_recovery_support import seed_custom_video_rows

        rows = await seed_custom_video_rows(bound_db_factory, definition=comfyui_storyboard_voice_definition())
        provider = rows["provider_id"]
        scene = {
            "scene_id": "E1S01",
            "characters_in_scene": [],
            "image_prompt": "Harbor",
            "video_prompt": 'Lin turns. <say who="Lin">Wait here.</say>',
            "duration_seconds": 8,
        }
        if override:
            scene["video_model"] = "ark/doubao-seedance-2-0-260128"
            async with bound_db_factory.begin() as session:
                await ConfigService(session).set_provider_config("ark", "api_key", "test")
        sample = "characters/refs_audio/Lin.wav"
        pm, project_path = seed_real_task_project(
            tmp_path,
            project_overrides={
                "content_mode": "drama",
                "video_provider_i2v": f"{provider}/video-x",
                "video_generate_audio": True,
                "character_voice_binding": "reference_audio",
                "characters": {"Lin": {"description": "Lead", "voice_style": "低沉", "reference_audio": sample}},
            },
            script={"episode": 1, "title": "Harbor", "content_mode": "drama", "scenes": [scene]},
        )
        voice = wav_bytes(2, tone_hz=440)
        (project_path / sample).parent.mkdir(exist_ok=True, parents=True)
        (project_path / sample).write_bytes(voice)
        (project_path / "storyboards/scene_E1S01.png").write_bytes(image_bytes())
        seed_current_storyboard(project_path)
        use_project_manager(monkeypatch, pm)
        preview = await preview_item_prompts("demo", "episode_1.json", "E1S01", projects=pm)
        queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
        use_generation_queue(monkeypatch, queue)
        await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="E1S01",
            script_file="episode_1.json",
            payload={"script_file": "episode_1.json", "duration_seconds": 8},
        )
        task = await queue.claim_next_task("video")
        assert task is not None
        base = "https://relay.test"
        upload = None
        if override:
            url = "https://ark-cdn.test/video.mp4"
            submit = ark_video_routes(http_mock, "job", url, tokens=40)
            http_mock.get(url).respond(200, content=MP4_BYTES)
        else:
            upload = http_mock.post(f"{base}/upload/image").mock(
                side_effect=[httpx2.Response(200, json={"name": name}) for name in ("frame.png", "voice.wav")]
            )
            submit = http_mock.post(f"{base}/prompt").respond(200, json={"prompt_id": "job"})
            http_mock.get(f"{base}/history/job").respond(
                200,
                json={
                    "job": {
                        "status": {"completed": True, "status_str": "success"},
                        "outputs": {"14": {"images": [{"filename": "final.mp4", "subfolder": "", "type": "output"}]}},
                    }
                },
            )
            http_mock.get(f"{base}/view").respond(200, content=MP4_BYTES)
        await generation_tasks.execute_generation_task(task, claimed_provider_id="ark" if override else provider)
        raw, _ = await _load_video_checkpoint(bound_db_factory, task["task_id"])
        assert raw is not None
        checkpoint = StoryboardSubmissionCheckpoint.from_json(raw)
        assert preview.video.text == checkpoint.prompt
        assert checkpoint.artifact_currency is not None
        speech = checkpoint.artifact_currency.speech_basis.to_evidence_dict()["inputs"]
        assert isinstance(speech, dict)
        (profile,) = speech["voices"]
        sent = request_json(only_request(submit))
        if override:
            assert [item.role for item in checkpoint.media] == ["start_image"]
            assert profile["reference_audio_digest"] is None
            assert "Lin的声音特征：低沉" in str(sent)
            assert "@音频" not in str(sent)
            assert {part["type"] for part in sent["content"]} == {"text", "image_url"}
        else:
            assert [item.role for item in checkpoint.media] == ["start_image", "reference_audio"]
            assert profile["reference_audio_digest"] == "sha256-v1:" + hashlib.sha256(voice).hexdigest()
            assert upload is not None
            assert voice in upload.calls[1].request.content
            graph = sent["prompt"]
            assert graph["10"]["inputs"]["image"] == "frame.png"
            assert graph["11"]["inputs"]["audio"] == "voice.wav"
            assert "Lin的台词音色参考 @音频1" in graph["12"]["inputs"]["prompt"]

    @pytest.mark.parametrize("switch_model", [True, False], ids=["model-and-input", "input-only"])
    async def test_storyboard_worker_materializes_current_request_and_checkpoints_staged_frames(
        self,
        monkeypatch,
        tmp_path,
        bound_db_factory,
        switch_model,
    ):
        from lib.script.reference_video.execution_checkpoint import StoryboardSubmissionCheckpoint

        model = "doubao-seedance-2-0-260128"
        queued_model = "doubao-seedance-2-0-fast-260128" if switch_model else model
        stale_prompt = 'stale enqueue prompt <say who="Lin">Wait here</say>'
        current_prompt = 'current action <say who="Lin">Wait here</say>'
        pm, project_path = seed_real_task_project(
            tmp_path,
            project_overrides={
                "content_mode": "drama",
                "video_provider_i2v": f"ark/{queued_model}",
                "characters": {"Lin": {"description": "Lead"}},
            },
            script={
                "episode": 1,
                "title": "Harbor",
                "content_mode": "drama",
                "scenes": [
                    {
                        "scene_id": "E1S01",
                        "characters_in_scene": [],
                        "image_prompt": "Harbor",
                        "video_prompt": stale_prompt,
                        "duration_seconds": 8,
                    }
                ],
            },
        )
        seed_current_storyboard(project_path)
        manifest = project_path / ".arcreel_artifacts.json"
        manifest_before = manifest.read_bytes()
        submitted: dict[str, Mapping[str, object]] = {}

        class _CheckpointingGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                self.video_calls.append(kwargs)
                start_image = kwargs["start_image"]
                assert isinstance(start_image, Path)
                assert f".arcreel/tasks/{task_id}/provider_media/" in start_image.as_posix()
                assert await asyncio.to_thread(start_image.read_bytes) == b"png"
                metadata = await kwargs["before_submit"]()
                await queue.persist_provider_job_id(task_id, "accepted")
                assert metadata is not None
                submitted["metadata"] = metadata
                from lib.artifacts.version_manager import PaidVersionCommit

                kwargs["commit_formal_output"].outcome = PaidVersionCommit(version=2, selected=True)
                return project_path / "videos" / "scene_E1S01.mp4", 2, "ref", "uri"

        fake_generator = _CheckpointingGenerator()
        use_project_manager(monkeypatch, pm)
        queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
        use_generation_queue(monkeypatch, queue)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, video_provider=("ark", model)))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        def set_prompt(prompt):
            mutate_script_json(project_path, lambda s: s["scenes"][0].update(video_prompt=prompt))

        async def submit(prompt, seed=42, duration=8):
            return await queue.enqueue_task(
                project_name="demo",
                task_type="video",
                media_type="video",
                resource_id="E1S01",
                script_file="episode_1.json",
                payload={"script_file": "episode_1.json", "prompt": prompt, "seed": seed, "duration_seconds": duration},
            )

        task_id = (await submit(stale_prompt, duration=4))["task_id"]
        set_prompt(current_prompt)
        mutate_project_json(project_path, lambda p: p.update(video_provider_i2v=f"ark/{model}"))
        task = await queue.claim_next_task("video")
        await generation_tasks.execute_generation_task(task, claimed_provider_id="ark")

        raw, _provider_id = await _load_video_checkpoint(bound_db_factory, task_id)
        assert raw is not None
        checkpoint = StoryboardSubmissionCheckpoint.from_json(raw)
        call = fake_generator.video_calls[0]
        assert checkpoint.script_file == "episode_1.json"
        assert checkpoint.prompt == call["prompt"]
        assert "current action" in checkpoint.prompt
        assert checkpoint.prompt.count("Wait here") == 1
        assert "stale enqueue prompt" not in checkpoint.prompt
        assert checkpoint.duration_seconds == 8
        assert checkpoint.provider_id == "ark"
        assert checkpoint.provider_model_id == model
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
        assert not (project_path / ".arcreel" / "tasks" / task_id / "provider_media").exists()
        public = await queue.get_task(task_id)
        assert public is not None
        assert "_request_identity" not in public
        assert "_request_identity" not in public["payload"]
        repeated = await submit(current_prompt)
        assert repeated["deduped"]
        assert repeated["task_id"] == task_id
        with pytest.raises(ActiveTaskRequestConflict):
            await submit(current_prompt, seed=43)
        set_prompt(stale_prompt)
        with pytest.raises(ActiveTaskRequestConflict):
            await submit(stale_prompt, duration=4)
        if switch_model:
            set_prompt(current_prompt)
            mutate_project_json(project_path, lambda p: p.update(video_provider_i2v=f"ark/{queued_model}"))
            with pytest.raises(ActiveTaskRequestConflict):
                await submit(current_prompt)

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
                {"script_file": "episode_1.json", "prompt": "跑"},
                claimed_provider_id="other",
            )

        with pytest.raises(VideoRequestFactsError) as exc:
            await generation_tasks.execute_video_task("demo", "E1S01", _BASE_PAYLOAD)

        assert exc.value.code == "video_supported_durations_incompatible"
        assert exc.value.params["resolution"] == "1080p"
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
            item["video_prompt"] = "跑"

        mutate_script_json(project_path, _set_prompt)
        key = ArtifactKey.episode_storyboard(1, "E1S01")

        class _SubmittingGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                await asyncio.to_thread(lambda: ProjectArtifactManifestAdapter(project_path).delete_entry(key))
                await kwargs["before_submit"]()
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

        persisted, _ = await _load_video_checkpoint(bound_db_factory, "task-storyboard-claim-race")
        assert persisted is None
        assert not (project_path / ".arcreel" / "tasks" / "task-storyboard-claim-race" / "provider_media").exists()

    @pytest.mark.parametrize("replacement", ["bytes", "binding"])
    async def test_video_rejects_storyboard_replaced_right_before_submit(
        self,
        monkeypatch,
        tmp_path,
        bound_db_factory,
        replacement,
    ):
        pm, project_path = _seed_active_ad_storyboard(tmp_path)

        def _replace_and_reactivate() -> None:
            if replacement == "binding":
                # The old file and Manifest entry can both survive a script-only rebind.
                mutate_script_json(
                    project_path,
                    lambda s: s["shots"][0]["generated_assets"].update(storyboard_image="storyboards/other.png"),
                )
                return
            _replace_storyboard(project_path)

        class _SubmittingGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                await asyncio.to_thread(_replace_and_reactivate)
                await kwargs["before_submit"]()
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

        persisted, _ = await _load_video_checkpoint(bound_db_factory, "task-legacy-storyboard-race")
        assert persisted is None
        assert not (project_path / ".arcreel" / "tasks" / "task-legacy-storyboard-race" / "provider_media").exists()

    async def test_video_rejects_storyboard_replaced_between_staging_and_binding(
        self,
        monkeypatch,
        tmp_path,
        bound_db_factory,
    ):
        pm, project_path = _seed_active_ad_storyboard(tmp_path)

        original_stage = generation_tasks.stage_provider_media_for_task

        async def _stage_then_replace(project_dir, task_id, inputs):
            staged = await original_stage(project_dir, task_id, inputs)
            await asyncio.to_thread(_replace_storyboard, project_path)
            return staged

        class _SubmittingGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                await kwargs["before_submit"]()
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

        persisted, _ = await _load_video_checkpoint(bound_db_factory, "task-staging-binding-race")
        assert persisted is None
        assert not (project_path / ".arcreel" / "tasks" / "task-staging-binding-race" / "provider_media").exists()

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
