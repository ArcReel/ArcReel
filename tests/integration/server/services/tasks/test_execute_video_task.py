"""Integration tests for execute_video_task against real ProjectManager & SQLite."""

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
from lib.infra.json_io import atomic_write_json
from lib.speech.narration_delivery import POST_PRODUCTION, USE_TTS, build_narration_audio_basis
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
    seed_real_task_project,
)

BASE_PAYLOAD = {"script_file": "episode_1.json", "prompt": {"action": "跑", "camera_motion": "Static", "dialogue": []}}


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


def _drama_script(
    *, include_utterances: bool = True, include_voiceover: bool = False, include_mode: bool = True
) -> dict:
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
        utterances = [{"kind": "dialogue", "speaker": "王", "text": "你来了。"}]
        if include_voiceover:
            utterances.insert(0, {"kind": "voiceover", "speaker": None, "text": "那是命运的开端。"})
        scene["utterances"] = utterances
    script: dict = {"episode": 1, "scenes": [scene]}
    if include_mode:
        script["content_mode"] = "drama"
    return script


class TestExecuteVideoTask:
    async def test_thumbnail_and_backend_warnings_and_disk_persistence(self, monkeypatch, tmp_path):
        """Successful execution extracts thumbnail, persists assets to script on disk, and returns backend warnings."""
        pm, project_path = seed_real_task_project(tmp_path, register_storyboard="E1S01")
        warning = {"key": "comfyui_multiple_outputs", "params": {"count": 2, "filename": "final.mp4"}}

        class _WarningGenerator(FakeGenerator):
            async def generate_video_async(self, **kwargs):
                kwargs["warnings"].append(warning)
                return await super().generate_video_async(**kwargs)

        async def fake_extract(_video_path, out_path):
            await write_backend_output(out_path, b"thumb")
            return out_path

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(_WarningGenerator()))
        use_video_thumbnail_extractor(monkeypatch, fake_extract)

        result = await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

        assert result["resource_type"] == "videos"
        assert result["warnings"] == [warning]
        assert (project_path / "thumbnails" / "scene_E1S01.jpg").exists()
        saved = pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]
        assert saved["video_thumbnail"] == "thumbnails/scene_E1S01.jpg"
        assert saved["video_clip"] == "videos/scene_E1S01.mp4"

    async def test_finalize_video_completes_when_cancelled_during_script_write(self, monkeypatch, tmp_path):
        """Cancellation during script write still completes finalization and persists video_clip & video_uri."""
        writing, release = threading.Event(), threading.Event()
        blocked_once = False

        def _blocking_script_writer(path: Path, data: dict) -> None:
            nonlocal blocked_once
            if not blocked_once and data.get("segments", [{}])[0].get("generated_assets", {}).get("video_clip"):
                blocked_once = True
                writing.set()
                release.wait(5)
            atomic_write_json(path, data)

        pm, project_path = seed_real_task_project(tmp_path, script_writer=_blocking_script_writer)
        use_project_manager(monkeypatch, pm)
        use_video_thumbnail_extractor(monkeypatch, AsyncMock(return_value=False))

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
        try:
            assert await asyncio.to_thread(writing.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
        finally:
            release.set()

        result = await task
        assert result["version"] == 2
        saved = pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]
        assert saved["video_clip"] == "videos/scene_E1S01.mp4"
        assert saved["video_uri"] == "uri"

    async def test_storyboard_worker_materializes_current_request_and_checkpoints_staged_frames(
        self, monkeypatch, tmp_path, bound_db_factory
    ):
        from lib.artifacts.version_manager import PaidVersionCommit
        from lib.script.reference_video.execution_checkpoint import StoryboardSubmissionCheckpoint

        pm, project_path = seed_real_task_project(tmp_path, register_storyboard="E1S01")
        mutate_script_json(
            project_path,
            lambda s: s["segments"][0].update(
                novel_text="旁白正文",
                video_prompt={"action": "current action", "camera_motion": "Static", "dialogue": []},
                duration_seconds=8,
            ),
        )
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
                submitted["metadata"] = await kwargs["before_submit"]()
                kwargs["commit_formal_output"].outcome = PaidVersionCommit(version=2, selected=True)
                return project_path / "videos" / "scene_E1S01.mp4", 2, "ref", "uri"

        gen = _CheckpointingGenerator()
        await _seed_running_video_task(bound_db_factory, "task-storyboard")
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(gen, supported_durations=(4, 8, 12)))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        await generation_tasks.execute_video_task(
            "demo",
            "E1S01",
            {
                "script_file": "stale.json",
                "prompt": {"action": "stale"},
                "duration_seconds": 4,
                "video_provider_i2v": "stale/m",
            },
            script_file="episode_1.json",
            task_id="task-storyboard",
        )

        raw, _ = await _load_video_checkpoint(bound_db_factory, "task-storyboard")
        checkpoint = StoryboardSubmissionCheckpoint.from_json(raw)
        call = gen.video_calls[0]
        assert checkpoint.script_file == "episode_1.json"
        assert checkpoint.prompt == call["prompt"]
        assert "current action" in checkpoint.prompt
        assert "stale" not in checkpoint.prompt
        assert checkpoint.duration_seconds == 8
        assert checkpoint.provider_id == "ark"
        assert [media.role for media in checkpoint.media] == ["start_image"]
        source = call["reference_sources"][str(call["start_image"])]
        assert source == project_path / checkpoint.media[0].source_locator
        assert source.is_file()
        assert checkpoint.artifact_visual_basis.kind == "artifact-visual/video-storyboard"
        assert submitted["metadata"]["artifact_video_currency"] == checkpoint.artifact_currency.to_dict()
        assert submitted["metadata"]["execution_request_digest"] == checkpoint.request_digest
        assert call["formal_output"] is True
        assert manifest.read_bytes() == manifest_before
        assert not (project_path / ".arcreel" / "tasks" / "task-storyboard" / "provider_media").exists()

    async def test_lane_bucket_duration_caps_and_narration_delivery(self, monkeypatch, tmp_path):
        """Bucket follows project route, duration checks enforce caps/resolution, and TTS never alters planned duration."""
        pm, project_path = seed_real_task_project(tmp_path, register_storyboard="E1S01")
        gen = FakeGenerator()
        seen_lanes: list[dict] = []
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(gen, seen_lane_requests=seen_lanes))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        # Route -> bucket
        for mode, expected in (("storyboard", "i2v"), ("reference_video", "r2v")):
            mutate_project_json(project_path, lambda p, m=mode: p.update(generation_mode=m))
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
            assert seen_lanes[-1]["video"].generation_type == expected
        mutate_project_json(project_path, lambda p: p.update(generation_mode="storyboard"))

        # Supported vs unsupported vs resolution-excluded duration
        gen.video_calls.clear()
        await generation_tasks.execute_video_task("demo", "E1S01", {**BASE_PAYLOAD, "duration_seconds": 8})
        assert gen.video_calls[-1]["duration_seconds"] == 8

        with pytest.raises(VideoCapabilityError) as exc:
            await generation_tasks.execute_video_task("demo", "E1S01", {**BASE_PAYLOAD, "duration_seconds": 5})
        assert exc.value.code == "video_duration_not_supported"

        facts_res = make_video_request_facts(
            resolution="1080p",
            supported_durations=(4, 6, 8),
            allowed_durations=(8,),
            excluded_durations=((6, "resolution"),),
        )
        use_generation_context(monkeypatch, fake_resolve_ctx(gen, video_request_facts=facts_res))
        with pytest.raises(VideoCapabilityError) as exc:
            await generation_tasks.execute_video_task("demo", "E1S01", {**BASE_PAYLOAD, "duration_seconds": 6})
        assert exc.value.code == "video_duration_not_supported"

        # Default duration: caps[0], endpoint-fixed, resolution-constrained
        use_generation_context(monkeypatch, fake_resolve_ctx(gen, supported_durations=(6, 10)))
        await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
        assert gen.video_calls[-1]["duration_seconds"] == 6

        use_generation_context(monkeypatch, fake_resolve_ctx(gen, supported_durations=(), duration_endpoint_fixed=True))
        await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
        assert gen.video_calls[-1]["duration_seconds"] == DEFAULT_PLANNED_DURATION_SECONDS

        veo_facts = make_video_request_facts(
            provider_id="gemini-aistudio", model_id="veo-3.1-generate-preview", resolution="4k", allowed_durations=(8,)
        )
        use_generation_context(
            monkeypatch,
            fake_resolve_ctx(
                gen,
                video_provider=("gemini-aistudio", "veo-3.1-generate-preview"),
                video_resolution="4k",
                supported_durations=(4, 6, 8),
                video_request_facts=veo_facts,
            ),
        )
        await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
        assert gen.video_calls[-1]["duration_seconds"] == 8

        # Existing longer TTS audio & narration_delivery never override planned duration or declare audio lane
        audio = project_path / "audio" / "segment_E1S01.wav"
        audio.parent.mkdir()
        audio.write_bytes(wav_bytes(7.5))
        script = mutate_script_json(
            project_path,
            lambda s: (
                s["segments"][0].update(duration_seconds=4, novel_text="旁白。", video_prompt={}),
                s["segments"][0].setdefault("generated_assets", {}).update(narration_audio="audio/segment_E1S01.wav"),
            ),
        )
        ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
            ArtifactKey.episode_audio(1, "E1S01"),
            artifact_path="audio/segment_E1S01.wav",
            basis=build_narration_audio_basis(admit_script_unit("segments", script["segments"][0]).preparation),
        )
        for delivery in (USE_TTS, POST_PRODUCTION):
            mutate_project_json(project_path, lambda p, d=delivery: p.update(narration_delivery=d))
            seen_lanes.clear()
            use_generation_context(
                monkeypatch, fake_resolve_ctx(gen, supported_durations=(4, 8, 12), seen_lane_requests=seen_lanes)
            )
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
            assert gen.video_calls[-1]["duration_seconds"] == 4
            assert [r["audio"] for r in seen_lanes] == [None]

    async def test_pre_submission_guards_and_claim_races(self, monkeypatch, tmp_path, bound_db_factory):
        """Audio switch, request facts failure, provider mismatch, resolve failure, unbound script, and claim/bytes races block before submit."""
        pm, project_path = seed_real_task_project(tmp_path / "g1", register_storyboard="E1S01")
        gen = FakeGenerator()
        use_project_manager(monkeypatch, pm)

        # Audio switch uncontrollable
        facts_audio = make_video_request_facts(
            provider_id="dashscope",
            model_id="wan2.7-i2v",
            requested_generate_audio=False,
            generate_audio=False,
            has_audio_track=True,
            audio_switch_controllable=False,
        )
        use_generation_context(monkeypatch, fake_resolve_ctx(gen, video_request_facts=facts_audio))
        with pytest.raises(ValueError, match="video_audio_switch_not_supported") as exc:
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
        assert exc.value.code == "video_audio_switch_not_supported"

        # Unresolvable facts + DispatchProviderChanged
        failure = VideoRequestFactsFailure(
            "video_supported_durations_incompatible",
            (("provider", "ark"), ("model", "seedance"), ("resolution", "1080p"), ("capability", "i2v")),
        )
        use_generation_context(monkeypatch, fake_resolve_ctx(gen, video_request_facts=failure))
        with pytest.raises(DispatchProviderChanged):
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD), claimed_provider_id="other")
        with pytest.raises(VideoRequestFactsError) as exc:
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
        assert exc.value.code == "video_supported_durations_incompatible"

        # Resolve failure propagates without fallback
        async def _boom(*_a, **_kw):
            raise RuntimeError("video provider unconfigured")

        use_generation_context(monkeypatch, _boom)
        with pytest.raises(RuntimeError, match="video provider unconfigured"):
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

        # Unbound script refused
        (project_path / "scripts" / "unbound_script.json").write_text(
            (project_path / "scripts" / "episode_1.json").read_text(encoding="utf-8"), encoding="utf-8"
        )
        use_generation_context(monkeypatch, fake_resolve_ctx(gen))
        with pytest.raises(ValueError, match="is not bound to episode"):
            await generation_tasks.execute_video_task(
                "demo", "E1S01", {**BASE_PAYLOAD, "script_file": "unbound_script.json"}
            )
        assert gen.video_calls == []

        # Schema 8 requires registered storyboard
        pm2, project_path2 = seed_real_task_project(tmp_path / "g2")
        mutate_script_json(
            project_path2,
            lambda s: s["segments"][0].update(generated_assets={"storyboard_image": "storyboards/scene_E1S01.png"}),
        )
        use_project_manager(monkeypatch, pm2)
        with pytest.raises(ValueError, match="storyboard is not registered"):
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

        # Claim-drop race and bytes-replace race after staging before provider submit
        for idx, (task_id, mutate_after_stage, expected_match) in enumerate(
            [
                (
                    "task-claim-race",
                    lambda p: ProjectArtifactManifestAdapter(p).delete_entry(
                        ArtifactKey.episode_storyboard(1, "E1S01")
                    ),
                    "no longer registered",
                ),
                (
                    "task-bytes-race",
                    lambda p: (
                        (p / "storyboards" / "scene_E1S01.png").write_bytes(b"replacement"),
                        register_stale_visual_claim(
                            p, ArtifactKey.episode_storyboard(1, "E1S01"), "storyboards/scene_E1S01.png"
                        ),
                    ),
                    "changed while it was selected",
                ),
            ]
        ):
            pm_r, p_r = seed_real_task_project(tmp_path / f"race-{idx}", register_storyboard="E1S01")
            mutate_script_json(
                p_r,
                lambda s: s["segments"][0].update(
                    novel_text="旁白", video_prompt={"action": "跑", "camera_motion": "Static", "dialogue": []}
                ),
            )
            submissions: list[str] = []

            class _SubGen(FakeGenerator):
                async def generate_video_async(self, _subs=submissions, **kwargs):
                    await kwargs["before_submit"]()
                    _subs.append("submitted")
                    raise AssertionError("unreachable")

            use_project_manager(monkeypatch, pm_r)
            use_generation_context(monkeypatch, fake_resolve_ctx(_SubGen()))
            orig_stage = generation_tasks.stage_provider_media_for_task

            async def _race_stage(project_dir, tid, inputs, _orig=orig_stage, _mut=mutate_after_stage, _p=p_r):
                staged = await _orig(project_dir, tid, inputs)
                await asyncio.to_thread(_mut, _p)
                return staged

            monkeypatch.setattr(generation_tasks, "stage_provider_media_for_task", _race_stage)
            await _seed_running_video_task(bound_db_factory, task_id, resource_id=f"E1S01-{idx}")
            with pytest.raises(ValueError, match=expected_match):
                await generation_tasks.execute_video_task(
                    "demo", "E1S01", {"script_file": "episode_1.json"}, task_id=task_id
                )
            assert submissions == []
            assert (await _load_video_checkpoint(bound_db_factory, task_id))[0] is None
            assert not (p_r / ".arcreel" / "tasks" / task_id / "provider_media").exists()
            monkeypatch.setattr(generation_tasks, "stage_provider_media_for_task", orig_stage)

    async def test_storyboard_and_end_frame_path_security_and_resolution(self, monkeypatch, tmp_path):
        """Storyboard & end-frame path validation rejects traversal/absolute/symlink/junction/missing and resolves valid paths."""
        from lib.script.storyboard_sequence import StoryboardImageBindingRequired

        # Grid storyboard filename resolves
        pm, project_path = seed_real_task_project(tmp_path / "grid")
        (project_path / "storyboards" / "scene_E1S01_first.png").write_bytes(b"png")
        mutate_script_json(
            project_path,
            lambda s: s["segments"][0].update(
                generated_assets={"storyboard_image": "storyboards/scene_E1S01_first.png"}
            ),
        )
        register_stale_visual_claim(
            project_path, ArtifactKey.episode_storyboard(1, "E1S01"), "storyboards/scene_E1S01_first.png"
        )
        gen = FakeGenerator()
        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(gen))
        use_video_thumbnail_extractor(monkeypatch, async_return(None))
        await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
        assert gen.video_calls[-1]["start_image"] == project_path / "storyboards" / "scene_E1S01_first.png"

        # Non-dict generated_assets refused
        mutate_script_json(project_path, lambda s: s["segments"][0].update(generated_assets=["bad"]))
        with pytest.raises(StoryboardImageBindingRequired, match="storyboard binding missing"):
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

        # Invalid storyboard paths (missing, dir, absolute, rooted-no-drive, traversal, wrong dir, bad types)
        (tmp_path / "outside.png").write_bytes(b"png")
        (project_path / "storyboards" / "subdir").mkdir()
        (project_path / "end_frames").mkdir()
        (project_path / "end_frames" / "scene_E1S01.png").write_bytes(b"png")
        invalid_sb = [
            ("storyboards/scene_missing.png", "storyboard not found"),
            ("storyboards/subdir", "storyboard not found"),
            ("/etc/passwd", "invalid storyboard image path"),
            ("../../outside.png", "invalid storyboard image path"),
            (str(project_path / "storyboards" / "scene_E1S01.png"), "invalid storyboard image path"),
            ("\\Users\\Alice\\scene.png", "invalid storyboard image path"),
            (123, "invalid storyboard image path"),
            (False, "invalid storyboard image path"),
            ("storyboards/../end_frames/scene_E1S01.png", "must stay under storyboards/"),
            ("end_frames/scene_E1S01.png", "must stay under storyboards/"),
        ]
        for val, msg in invalid_sb:
            mutate_script_json(
                project_path, lambda s, v=val: s["segments"][0].update(generated_assets={"storyboard_image": v})
            )
            with pytest.raises(ValueError, match=re.escape(msg)):
                await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

        # Valid end-frame resolution: explicit path, bare filename, absent/empty -> None, reused on regen, capability gate
        pm_ef, p_ef = seed_real_task_project(tmp_path / "ef", register_storyboard="E1S01")
        ef_dir = p_ef / "end_frames"
        ef_dir.mkdir()
        ef_file = ef_dir / "scene_E1S01.png"
        ef_file.write_bytes(b"png")
        use_project_manager(monkeypatch, pm_ef)
        gen_ef = FakeGenerator()
        use_generation_context(monkeypatch, fake_resolve_ctx(gen_ef))

        for val, expected in (
            ("end_frames/scene_E1S01.png", ef_file),
            ("scene_E1S01.png", ef_file),
            ("", None),
            (None, None),
        ):

            def _set_ef(s, v=val):
                if v is None:
                    s["segments"][0].pop("end_frame_image", None)
                else:
                    s["segments"][0]["end_frame_image"] = v

            mutate_script_json(p_ef, _set_ef)
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
            assert gen_ef.video_calls[-1]["end_image"] == expected

        # End-frame reused across regeneration + capability gate propagates VideoCapabilityError
        mutate_script_json(p_ef, lambda s: s["segments"][0].update(end_frame_image="end_frames/scene_E1S01.png"))
        gen_ef.video_calls.clear()
        for _ in range(2):
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
        assert [c["end_image"] for c in gen_ef.video_calls] == [ef_file, ef_file]

        async def _real_gate(**kwargs):
            gate_video_request(
                caps=VideoCapabilities(first_frame=True, last_frame=False),
                provider="ark",
                model="seedance",
                end_image=kwargs.get("end_image"),
            )
            raise AssertionError("unreachable")

        gen_ef.generate_video_async = _real_gate
        with pytest.raises(VideoCapabilityError) as exc:
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))
        assert exc.value.code == "video_last_frame_unsupported"

        # Invalid end-frame paths: missing, traversal, wrong shot, bad types, file symlink, dir symlink, junction
        use_generation_context(monkeypatch, fake_resolve_ctx(FakeGenerator()))
        ef_file.unlink()
        with pytest.raises(ValueError, match="end frame snapshot not found"):
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

        (ef_dir / "scene_E1S02.png").write_bytes(b"png")
        for bad_ef in (
            "/etc/passwd",
            "../../outside.png",
            "end_frames/../storyboards/scene_E1S01.png",
            "storyboards/scene_E1S01.png",
            123,
            False,
            "end_frames/scene_E1S02.png",
        ):
            mutate_script_json(p_ef, lambda s, v=bad_ef: s["segments"][0].update(end_frame_image=v))
            with pytest.raises(ValueError, match="invalid end frame snapshot path"):
                await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

        # File symlink
        ef_file.symlink_to(ef_dir / "scene_E1S02.png")
        mutate_script_json(p_ef, lambda s: s["segments"][0].update(end_frame_image="end_frames/scene_E1S01.png"))
        with pytest.raises(ValueError, match="invalid end frame snapshot path"):
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

        # Parent dir symlink
        pm_sym, p_sym = seed_real_task_project(tmp_path / "sym", register_storyboard="E1S01")
        real_dir = p_sym / "swap_dir"
        real_dir.mkdir()
        (real_dir / "scene_E1S01.png").write_bytes(b"png")
        (p_sym / "end_frames").symlink_to(real_dir)
        mutate_script_json(p_sym, lambda s: s["segments"][0].update(end_frame_image="end_frames/scene_E1S01.png"))
        use_project_manager(monkeypatch, pm_sym)
        with pytest.raises(ValueError, match="invalid end frame snapshot path"):
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

        # Parent dir junction
        pm_j, p_j = seed_real_task_project(tmp_path / "junc", register_storyboard="E1S01")
        j_dir = p_j / "end_frames"
        j_dir.mkdir()
        (j_dir / "scene_E1S01.png").write_bytes(b"png")
        mutate_script_json(p_j, lambda s: s["segments"][0].update(end_frame_image="end_frames/scene_E1S01.png"))
        use_project_manager(monkeypatch, pm_j)
        monkeypatch.setattr(Path, "is_junction", lambda self: self == j_dir)
        with pytest.raises(ValueError, match="invalid end frame snapshot path"):
            await generation_tasks.execute_video_task("demo", "E1S01", dict(BASE_PAYLOAD))

    async def test_drama_dialogue_and_voice_profile_gating(self, monkeypatch, tmp_path):
        """Drama utterances, Voice_Profiles audible/silent/legacy/fallback gating, and non-drama stripping."""
        drama_payload = {
            "script_file": "episode_1.json",
            "prompt": {"action": "起身", "camera_motion": "Static", "ambiance_audio": "风声"},
            "duration_seconds": 8,
        }
        legacy_payload = {
            "script_file": "episode_1.json",
            "prompt": {
                "action": "起身",
                "camera_motion": "Static",
                "ambiance_audio": "风声",
                "dialogue": [{"speaker": "王", "line": "你来了。"}],
            },
            "duration_seconds": 8,
        }
        use_video_thumbnail_extractor(monkeypatch, async_return(None))

        cases = [
            # (name, project_mode, script, payload, voice_tier, req_audio, expect_vp, expect_line)
            (
                "audible-utterances",
                "drama",
                _drama_script(include_voiceover=True),
                drama_payload,
                "soft",
                True,
                True,
                True,
            ),
            ("silent-model", "drama", _drama_script(), drama_payload, "none", True, False, True),
            ("episode-audio-off", "drama", _drama_script(), drama_payload, "soft", False, False, True),
            (
                "legacy-audible",
                "drama",
                _drama_script(include_utterances=False),
                legacy_payload,
                "soft",
                True,
                True,
                True,
            ),
            (
                "legacy-silent",
                "drama",
                _drama_script(include_utterances=False),
                legacy_payload,
                "soft",
                False,
                False,
                True,
            ),
            (
                "project-mode-fallback",
                "drama",
                _drama_script(include_mode=False),
                drama_payload,
                "soft",
                True,
                True,
                True,
            ),
        ]
        for name, mode, script, payload, tier, req_audio, expect_vp, expect_line in cases:
            pm, _project_path = seed_real_task_project(
                tmp_path / name,
                project_overrides={"content_mode": mode, "characters": {"王": {"voice_style": "低沉沙哑"}}},
                script_override=script,
                register_storyboard="E1S01",
            )
            gen = FakeGenerator()
            use_project_manager(monkeypatch, pm)
            use_generation_context(
                monkeypatch, fake_resolve_ctx(gen, voice_consistency=tier, requested_generate_audio=req_audio)
            )
            await generation_tasks.execute_video_task("demo", "E1S01", payload)
            prompt_yaml = gen.video_calls[0]["prompt"]
            assert ("Voice_Profiles" in prompt_yaml) is expect_vp
            assert ("低沉沙哑" in prompt_yaml) is expect_vp
            if expect_vp:
                assert prompt_yaml.index("Voice_Profiles") < prompt_yaml.index("Action")
            assert ("你来了。" in prompt_yaml) is expect_line
            assert "那是命运的开端。" not in prompt_yaml

        # Non-drama strips caller-supplied voice_profiles
        pm_nd, _ = seed_real_task_project(tmp_path / "non-drama", register_storyboard="E1S01")
        gen_nd = FakeGenerator()
        use_project_manager(monkeypatch, pm_nd)
        use_generation_context(monkeypatch, fake_resolve_ctx(gen_nd))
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
        assert "Voice_Profiles" not in gen_nd.video_calls[0]["prompt"]
        assert "越权" not in gen_nd.video_calls[0]["prompt"]
