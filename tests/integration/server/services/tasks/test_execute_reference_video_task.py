"""Integration tests for execute_reference_video_task against real ProjectManager & SQLite."""

import asyncio
import json
import threading
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import AsyncMock, MagicMock

import pytest

from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.generation.video_request_facts import VideoRequestFactsFailure
from lib.i18n import _
from lib.project.project_manager import ProjectManager
from lib.script.reference_video.execution_checkpoint import ReferenceSubmissionCheckpoint
from lib.script.reference_video.request_projection import (
    ReferenceProjectionBlockedError,
    clamp_reference_assets,
    resolve_reference_assets,
)
from server.services.tasks import reference_video_tasks as rvt
from tests.factories import make_display_names, make_video_request_facts, wav_bytes
from tests.fakes import (
    FakeConfigResolver,
    use_generation_context,
    use_project_manager,
    use_video_thumbnail_extractor,
    write_backend_output,
)
from tests.integration.server.services.tasks.reference_video_tasks_support import (
    _TINY_PNG,
    register_asset_sheet,
    write_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _setup_real_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    register_script: bool = True,
    extract_thumb: bool = True,
) -> tuple[ProjectManager, Path]:
    proj_dir = write_project(tmp_path, register_script=register_script)
    pm = ProjectManager(tmp_path)
    use_project_manager(monkeypatch, pm)
    use_video_thumbnail_extractor(monkeypatch, AsyncMock(return_value=extract_thumb))
    return pm, proj_dir


def _mutate_project(proj_dir: Path, fn) -> dict[str, Any]:
    path = proj_dir / "project.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    fn(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def _mutate_script(proj_dir: Path, fn) -> dict[str, Any]:
    path = proj_dir / "scripts" / "episode_1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    fn(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


async def _seed_running_ref_tasks(*task_ids: str, resource_id: str = "E1U1") -> None:
    from lib.db import get_async_session_factory
    from lib.db.base import utc_now
    from lib.db.models.task import Task

    now = utc_now()
    async with get_async_session_factory()() as session:
        for idx, task_id in enumerate(task_ids):
            session.add(
                Task(
                    task_id=task_id,
                    user_id="u1",
                    project_name="demo",
                    task_type="reference_video",
                    media_type="video",
                    resource_id=resource_id if idx == 0 else f"{resource_id}#{idx}",
                    status="running",
                    source="webui",
                    queued_at=now,
                    updated_at=now,
                )
            )
        await session.commit()


async def _load_ref_checkpoint(task_id: str) -> tuple[Any, str | None]:
    from sqlalchemy import select

    from lib.db import get_async_session_factory
    from lib.db.models.task import Task

    async with get_async_session_factory()() as session:
        task = (await session.execute(select(Task).where(Task.task_id == task_id))).scalar_one()
        return task.execution_checkpoint_json, task.provider_id


def _make_stub_generator(proj_dir: Path, captured: dict[str, Any] | None = None, *, invoke_before_submit: bool = False):
    async def _generate(**kwargs):
        if captured is not None:
            captured.update(kwargs)
        if invoke_before_submit and kwargs.get("before_submit"):
            await kwargs["before_submit"]()
        out = proj_dir / "reference_videos" / "E1U1.mp4"
        await write_backend_output(out, b"\x00\x00\x00 ftypmp42")
        return out, 1, None, None

    gen = MagicMock()
    gen.generate_video_async = AsyncMock(side_effect=_generate)
    gen.versions.get_versions.return_value = {"versions": [{"created_at": "2026-04-17T10:00:00"}]}
    gen.versions.get_current_version.return_value = 0
    return gen


def _wire_context(
    monkeypatch: pytest.MonkeyPatch,
    fake_generator,
    *,
    backend_name: str = "ark",
    backend_model: str = "doubao-seedance-2-0-260128",
    registry_provider_id: str | None = None,
    resolution: str | None = None,
    max_refs: int | None = None,
    supported_durations: tuple[int, ...] = (3,),
    allowed_durations: tuple[int, ...] | None = None,
    duration_endpoint_fixed: bool = False,
    voice_consistency: str = "soft",
    max_reference_audio_count: int = 0,
    reference_audio_per_image: bool = False,
    requested_generate_audio: bool = True,
    generate_audio: bool = False,
    text_to_video: bool = True,
    has_audio_track: bool = True,
    audio_switch_controllable: bool = True,
    request_facts_failure: VideoRequestFactsFailure | None = None,
    seen_lane_requests: list[dict[str, Any]] | None = None,
    stub_committer: bool = True,
) -> None:
    from lib.artifacts.version_manager import PaidVersionCommit
    from lib.config.resolver import ProviderModel
    from server.services.tasks.generation_context import GenerationContext, VideoLaneResult

    if stub_committer:

        class _SelectedArtifactCommitter:
            def __init__(self, **_kwargs):
                self.outcome = PaidVersionCommit(version=1, selected=True)
                self.selection_error = None

            async def prepare_selection(self, *_args, **_kwargs):
                return None

            async def release_admission_guard(self):
                return None

            def __call__(self, *_args, **_kwargs):
                return self.outcome

        monkeypatch.setattr(rvt, "VideoArtifactCommitter", _SelectedArtifactCommitter)
    if isinstance(fake_generator.versions, MagicMock):
        fake_generator.versions.get_current_version.return_value = 0

    provider_id = registry_provider_id or backend_name

    def _lane(video_request) -> VideoLaneResult:
        request_facts = request_facts_failure or make_video_request_facts(
            route="reference_video",
            generation_type=video_request.generation_type,
            provider_id=provider_id,
            model_id=backend_model,
            resolution=resolution,
            supported_durations=supported_durations,
            allowed_durations=supported_durations if allowed_durations is None else allowed_durations,
            duration_endpoint_fixed=duration_endpoint_fixed,
            max_reference_images=max_refs,
            voice_consistency=voice_consistency,
            max_reference_audio_count=max_reference_audio_count,
            reference_audio_per_image=reference_audio_per_image,
            requested_generate_audio=requested_generate_audio,
            generate_audio=generate_audio,
            has_audio_track=has_audio_track,
            audio_switch_controllable=audio_switch_controllable,
            text_to_video=text_to_video,
        )
        return VideoLaneResult(
            provider_model=ProviderModel(provider_id=provider_id, model_id=backend_model),
            backend_name=backend_name,
            backend_model=backend_model,
            resolution=resolution,
            request_facts=request_facts,
        )

    async def _fake_resolve(*_args, **kwargs):
        if seen_lane_requests is not None:
            seen_lane_requests.append(
                {"image": kwargs.get("image"), "video": kwargs.get("video"), "audio": kwargs.get("audio")}
            )
        return GenerationContext(generator=fake_generator, video_lane=_lane(kwargs["video"]))

    use_generation_context(monkeypatch, _fake_resolve)


@pytest.mark.asyncio
async def test_execute_reference_video_task_uses_real_media_generator_and_persists_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Real ProjectManager + real MediaGenerator + real VersionManager produce and version the video."""
    from arcreel_market_core.video_backend_contract import VideoCapabilities, VideoGenerationResult
    from lib.artifacts.version_manager import VersionManager
    from lib.generation.media_generator import MediaGenerator

    pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    captured_requests: list[Any] = []

    class _FakeVideoBackend:
        name = "ark"
        model = "doubao-seedance-2-0-260128"
        capabilities: ClassVar[set] = set()

        @property
        def video_capabilities(self):
            return VideoCapabilities(max_reference_images=9)

        async def generate(self, request):
            captured_requests.append(request)
            await write_backend_output(request.output_path, b"\x00\x00\x00 ftypmp42")
            return VideoGenerationResult(
                video_path=request.output_path,
                provider=self.name,
                model=self.model,
                duration_seconds=request.duration_seconds,
                video_uri="uri-x",
                usage_tokens=0,
                generate_audio=False,
            )

    class _FakeLedger:
        @asynccontextmanager
        async def record(self, **_kwargs):
            class _Call:
                call_id = 1

                def success(self, _result, *, usage=None):
                    pass

            yield _Call()

    real_gen = MediaGenerator(proj_dir)
    real_gen.project_name = "demo"
    real_gen._rate_limiter = None
    real_gen._image_backend = None
    real_gen._video_backend = _FakeVideoBackend()
    real_gen._user_id = "u1"
    real_gen._config = FakeConfigResolver(requested_generate_audio=False)
    real_gen._image_provider_id = None
    real_gen._video_provider_id = None
    real_gen.versions = VersionManager(proj_dir)
    real_gen.ledger = _FakeLedger()

    _wire_context(monkeypatch, real_gen, stub_committer=False)
    await _seed_running_ref_tasks("task-real-1", resource_id="E1U1")

    result = await rvt.execute_reference_video_task(
        "demo",
        "E1U1",
        {"script_file": "scripts/episode_1.json"},
        user_id="u1",
        task_id="task-real-1",
    )

    from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.output_path.parent == (proj_dir / "reference_videos")
    assert req.output_path.name.endswith(".task-output.mp4")
    assert len(req.reference_images) == 2
    assert (proj_dir / "reference_videos" / "E1U1.mp4").read_bytes() == b"\x00\x00\x00 ftypmp42"
    assert not req.output_path.exists()
    assert result["resource_type"] == "reference_videos"
    assert result["resource_id"] == "E1U1"
    assert result["file_path"] == "reference_videos/E1U1.mp4"
    assert result["video_uri"] == "uri-x"
    assert VersionManager(proj_dir).get_current_version("reference_videos", "E1U1") == 1
    manifest_entry = ProjectArtifactManifestAdapter(proj_dir).get_entry(ArtifactKey.episode_video(1, "E1U1"))
    assert manifest_entry is not None
    assert manifest_entry.artifact_path == "reference_videos/E1U1.mp4"
    checkpoint, _provider = await _load_ref_checkpoint("task-real-1")
    assert isinstance(checkpoint, dict)
    assert checkpoint["kind"] == "reference_video_submit"
    assert checkpoint["task_id"] == "task-real-1"
    version_dir = proj_dir / "versions" / "reference_videos"
    assert any(p.suffix == ".mp4" for p in version_dir.iterdir())
    saved_unit = pm.load_script("demo", "scripts/episode_1.json")["video_units"][0]
    assert saved_unit["generated_assets"]["video_clip"] == "reference_videos/E1U1.mp4"
    assert saved_unit["generated_assets"]["status"] == "completed"


@pytest.mark.asyncio
async def test_execute_reference_video_task_clears_stale_video_uri_and_thumbnail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """When rerun returns no video_uri and thumbnail extraction fails, stale script fields are removed on disk."""
    pm, proj_dir = _setup_real_project(tmp_path, monkeypatch, extract_thumb=False)
    _mutate_script(
        proj_dir,
        lambda s: s["video_units"][0]["generated_assets"].update(
            {"video_uri": "https://old/expired.mp4", "video_thumbnail": "reference_videos/thumbnails/E1U1.jpg"}
        ),
    )
    _wire_context(monkeypatch, _make_stub_generator(proj_dir))

    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")

    ga_after = pm.load_script("demo", "scripts/episode_1.json")["video_units"][0]["generated_assets"]
    assert "video_uri" not in ga_after
    assert "video_thumbnail" not in ga_after
    assert ga_after["video_clip"] == "reference_videos/E1U1.mp4"
    assert ga_after["status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize(("strip_mentions", "expected_generation_type"), [(False, "r2v"), (True, "i2v")])
async def test_execute_reference_video_task_bucket_follows_resolved_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strip_mentions: bool, expected_generation_type: str
):
    """Resolved references select r2v vs i2v bucket and strip legacy video_provider_* keys."""
    _, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    if strip_mentions:
        _mutate_script(proj_dir, lambda s: s["video_units"][0].update(text="空镜头，推门而入"))

    _wire_context(monkeypatch, _make_stub_generator(proj_dir))
    captured: dict[str, Any] = {}
    inner = rvt.resolve_generation_context

    async def _capture(*args, **kwargs):
        captured["video"] = kwargs.get("video")
        captured["payload"] = args[1]
        return await inner(*args, **kwargs)

    use_generation_context(monkeypatch, _capture)

    await rvt.execute_reference_video_task(
        "demo",
        "E1U1",
        {
            "script_file": "scripts/episode_1.json",
            "video_provider_i2v": "legacy/i2v-model",
            "video_provider_r2v": "legacy/r2v-model",
        },
        user_id="u1",
    )

    assert captured["video"].generation_type == expected_generation_type
    assert "video_provider_i2v" not in captured["payload"]
    assert "video_provider_r2v" not in captured["payload"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("unit_duration", "supported_durations", "allowed_durations", "endpoint_fixed", "resolution", "expected_duration"),
    [
        (3, (), None, True, None, 3),
        (3, (4, 6, 8), (8,), False, "720p", 8),
        (5, (4, 8, 12), None, False, None, 8),
        (3, (3, 8, 12), None, False, "720p", 3),
    ],
    ids=["endpoint-fixed", "narrowed-tier", "rounded-tier", "unchanged-tier"],
)
async def test_execute_reference_video_task_duration_resolution_and_checkpoint_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unit_duration: int,
    supported_durations: tuple[int, ...],
    allowed_durations: tuple[int, ...] | None,
    endpoint_fixed: bool,
    resolution: str | None,
    expected_duration: int,
):
    """Execution forwards exact resolution & selected tier and checkpoints duration + execution identity before submit."""
    _, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    _mutate_script(proj_dir, lambda s: s["video_units"][0].update(duration_seconds=unit_duration))

    events: list[str] = []
    captured: dict[str, Any] = {}

    async def _generate(**kwargs):
        captured.update(kwargs)
        assert (await _load_ref_checkpoint("task-dur"))[0] is None
        await kwargs["before_submit"]()
        assert (await _load_ref_checkpoint("task-dur"))[0] is not None
        events.extend(["checkpoint", "provider_submit"])
        out = proj_dir / "reference_videos" / "E1U1.mp4"
        await write_backend_output(out, b"\x00")
        return out, 1, None, None

    gen = _make_stub_generator(proj_dir)
    gen.generate_video_async = AsyncMock(side_effect=_generate)
    _wire_context(
        monkeypatch,
        gen,
        backend_name="ark",
        backend_model="doubao-seedance-1-5-pro-251215",
        registry_provider_id="ark-agent-plan",
        resolution=resolution,
        supported_durations=supported_durations,
        allowed_durations=allowed_durations,
        duration_endpoint_fixed=endpoint_fixed,
    )
    await _seed_running_ref_tasks("task-dur")
    payload = {"script_file": "scripts/episode_1.json"}

    await rvt.execute_reference_video_task("demo", "E1U1", payload, user_id="u1", task_id="task-dur")

    assert captured["duration_seconds"] == expected_duration
    assert "resolution" in captured
    assert captured["resolution"] == resolution
    assert payload == {"script_file": "scripts/episode_1.json"}
    assert events == ["checkpoint", "provider_submit"]

    raw, provider_id = await _load_ref_checkpoint("task-dur")
    assert raw is not None
    checkpoint = ReferenceSubmissionCheckpoint.from_json(raw)
    assert provider_id == "ark-agent-plan"
    assert checkpoint.provider_id == "ark-agent-plan"
    assert checkpoint.provider_model_id == "doubao-seedance-1-5-pro-251215"
    assert checkpoint.backend_model_id == "doubao-seedance-1-5-pro-251215"
    assert checkpoint.generation_type == "r2v"
    assert checkpoint.duration_seconds == expected_duration
    if endpoint_fixed:
        assert checkpoint.artifact_duration_tiers == (3,)


@pytest.mark.asyncio
async def test_execute_reference_video_task_requests_planned_tier_regardless_of_current_tts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Existing longer TTS audio and legacy narration_delivery option never alter requested tier or audio lane."""
    _, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    _mutate_script(
        proj_dir,
        lambda s: (
            s["video_units"][0].update(text="镜头1：海面\n{旁白正文。}", duration_seconds=5),
            s["video_units"][0].setdefault("generated_assets", {}).update(narration_audio="audio/segment_E1U1.wav"),
        ),
    )
    tts_audio = proj_dir / "audio" / "segment_E1U1.wav"
    tts_audio.parent.mkdir()
    tts_audio.write_bytes(wav_bytes(9.5))

    captured: dict[str, Any] = {}
    seen_lane_requests: list[dict[str, Any]] = []
    _wire_context(
        monkeypatch,
        _make_stub_generator(proj_dir, captured, invoke_before_submit=True),
        backend_name="openai",
        backend_model="sora-2",
        max_refs=9,
        supported_durations=(4, 8, 12),
        seen_lane_requests=seen_lane_requests,
    )
    await _seed_running_ref_tasks("task-planned-tier")

    await rvt.execute_reference_video_task(
        "demo",
        "E1U1",
        {
            "script_file": "scripts/episode_1.json",
            "reference_request_options": {"narration_delivery": "use_tts", "confirmed_request_duration_seconds": 8},
        },
        user_id="u1",
        task_id="task-planned-tier",
    )

    assert captured["duration_seconds"] == 8
    raw_checkpoint, _ = await _load_ref_checkpoint("task-planned-tier")
    assert raw_checkpoint is not None
    checkpoint = ReferenceSubmissionCheckpoint.from_dict(raw_checkpoint)
    assert checkpoint.duration_seconds == 8
    assert "narration" not in raw_checkpoint
    assert all(media.source_locator != "audio/segment_E1U1.wav" for media in checkpoint.media)
    assert [request["audio"] for request in seen_lane_requests] == [None]


@pytest.mark.asyncio
async def test_execute_reference_video_task_pre_submission_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Every pre-submission guard blocks before spending provider quota or writing checkpoints."""
    from lib.generation.generation_queue import DispatchProviderChanged
    from lib.infra.api_errors import ConflictError
    from lib.project.project_migration_failure import ProjectMigrationError
    from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION

    # 1. Changed claim provider -> DispatchProviderChanged
    _, proj_dir = _setup_real_project(tmp_path / "c1", monkeypatch)
    gen = MagicMock(generate_video_async=AsyncMock())
    _wire_context(monkeypatch, gen, backend_name="minimax", backend_model="S2V-01")
    with pytest.raises(DispatchProviderChanged) as exc:
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1", claimed_provider_id="ark"
        )
    assert (exc.value.claimed_provider_id, exc.value.actual_provider_id) == ("ark", "minimax")
    gen.generate_video_async.assert_not_awaited()

    # 2. Dirty unit text -> ValueError("needs replanning")
    _, proj_dir = _setup_real_project(tmp_path / "c2", monkeypatch)
    _mutate_script(proj_dir, lambda s: s["video_units"][0].update(text=42))
    gen = MagicMock(generate_video_async=AsyncMock())
    _wire_context(monkeypatch, gen)
    with pytest.raises(ValueError, match="needs replanning"):
        await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    gen.generate_video_async.assert_not_awaited()

    # 3. Missing T2V capability on empty-ref unit
    _, proj_dir = _setup_real_project(tmp_path / "c3", monkeypatch)
    _mutate_script(proj_dir, lambda s: s["video_units"][0].update(text="空镜头，推门而入", duration_seconds=6))
    gen = MagicMock(generate_video_async=AsyncMock())
    _wire_context(
        monkeypatch,
        gen,
        backend_name="minimax",
        backend_model="MiniMax-Hailuo-2.3-Fast",
        supported_durations=(6,),
        text_to_video=False,
    )
    with pytest.raises(ReferenceProjectionBlockedError) as exc:
        await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert exc.value.code == "video_capability_missing_t2v"
    gen.generate_video_async.assert_not_awaited()

    # 4. Request facts failure carries code + params
    _, proj_dir = _setup_real_project(tmp_path / "c4", monkeypatch)
    gen = MagicMock(generate_video_async=AsyncMock())
    _wire_context(
        monkeypatch,
        gen,
        backend_name="gemini-aistudio",
        backend_model="veo-3.1-generate-preview",
        request_facts_failure=VideoRequestFactsFailure(
            "reference_supported_durations_incompatible",
            (
                ("provider", "gemini-aistudio"),
                ("model", "veo-3.1-generate-preview"),
                ("resolution", "1080p"),
                ("capability", "r2v"),
            ),
        ),
    )
    with pytest.raises(ReferenceProjectionBlockedError) as exc:
        await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert exc.value.code == "reference_supported_durations_incompatible"
    assert exc.value.params["resolution"] == "1080p"
    gen.generate_video_async.assert_not_awaited()

    # 5. Audio switch not controllable for silent request
    _, proj_dir = _setup_real_project(tmp_path / "c5", monkeypatch)
    gen = MagicMock(generate_video_async=AsyncMock())
    _wire_context(
        monkeypatch,
        gen,
        backend_name="dashscope",
        backend_model="wan2.7-r2v",
        supported_durations=(3, 4, 5),
        voice_consistency="native",
        requested_generate_audio=False,
        generate_audio=True,
        has_audio_track=True,
        audio_switch_controllable=False,
    )
    await _seed_running_ref_tasks("task-audio-switch", "task-unmigrated", "task-unbound")
    with pytest.raises(ValueError, match="video_audio_switch_not_supported"):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1", task_id="task-audio-switch"
        )
    gen.generate_video_async.assert_not_awaited()
    assert (await _load_ref_checkpoint("task-audio-switch"))[0] is None

    # 6. Reference image limit exceeded + duration above max
    _, proj_dir = _setup_real_project(tmp_path / "c6", monkeypatch)
    gen = MagicMock(generate_video_async=AsyncMock())
    _wire_context(monkeypatch, gen, backend_name="custom-7", backend_model="shared-model", max_refs=1)
    with pytest.raises(ReferenceProjectionBlockedError) as exc:
        await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert exc.value.code == "video_reference_images_exceeded"
    assert (exc.value.params["limit"], exc.value.params["count"]) == (1, 2)

    _mutate_script(proj_dir, lambda s: s["video_units"][0].update(duration_seconds=15))
    _wire_context(
        monkeypatch, gen, backend_name="custom-openai", backend_model="m", max_refs=2, supported_durations=(2, 4, 6)
    )
    with pytest.raises(ReferenceProjectionBlockedError) as exc:
        await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert exc.value.code == "needs_replan"
    gen.generate_video_async.assert_not_awaited()

    # 7. Missing reference file & unclaimed formal sheet
    _, proj_dir = _setup_real_project(tmp_path / "c7", monkeypatch)
    (proj_dir / "characters" / "张三.png").unlink()
    _wire_context(monkeypatch, gen)
    with pytest.raises(ReferenceProjectionBlockedError) as exc:
        await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert exc.value.code == "reference_asset_missing"
    assert exc.value.params["missing"] == (("character", "张三"),)

    _, proj_dir = _setup_real_project(tmp_path / "c8", monkeypatch)
    ProjectArtifactManifestAdapter(proj_dir).delete_entry(ArtifactKey.asset_sheet("character", "张三"))
    _wire_context(monkeypatch, gen)
    with pytest.raises(ReferenceProjectionBlockedError) as exc:
        await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert exc.value.code == "reference_asset_missing"
    assert exc.value.params["missing"] == (("character", "张三"),)

    # 8. Unclaimed bound script, unmigrated schema v7, unbound script, pending_authoring
    _, proj_dir = _setup_real_project(tmp_path / "c9", monkeypatch, register_script=False)
    _wire_context(monkeypatch, gen)
    with pytest.raises(ValueError, match="episode script is not registered"):
        await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")

    _pm, proj_dir = _setup_real_project(tmp_path / "c10", monkeypatch)
    _mutate_project(proj_dir, lambda p: p.update(schema_version=7))
    _wire_context(monkeypatch, gen)
    with pytest.raises(ProjectMigrationError, match=f"did not reach v{CURRENT_PROJECT_SCHEMA_VERSION}"):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1", task_id="task-unmigrated"
        )
    assert (await _load_ref_checkpoint("task-unmigrated"))[0] is None

    _pm, proj_dir = _setup_real_project(tmp_path / "c11", monkeypatch)
    (proj_dir / "scripts" / "unbound.json").write_text(
        (proj_dir / "scripts" / "episode_1.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    _wire_context(monkeypatch, gen)
    with pytest.raises(ValueError, match="is not bound to episode"):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {"script_file": "scripts/unbound.json"}, user_id="u1", task_id="task-unbound"
        )
    assert (await _load_ref_checkpoint("task-unbound"))[0] is None

    _pm, proj_dir = _setup_real_project(tmp_path / "c12", monkeypatch)
    _mutate_script(proj_dir, lambda s: s["video_units"][0].update(pending_authoring=True))
    _wire_context(monkeypatch, gen)
    with pytest.raises(ConflictError) as exc:
        await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert exc.value.key == "script_prompt_pending"
    assert exc.value.params == {"segment_id": "E1U1"}
    gen.generate_video_async.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("race", "expected_match"),
    [("delete_claim", "no longer registered"), ("replace_bytes", "changed since it was selected")],
)
async def test_execute_reference_video_task_rechecks_formal_sheet_before_provider_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, race: str, expected_match: str
):
    """Losing a manifest claim or mutating sheet bytes before submit aborts before spending quota."""
    _, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    provider_submissions: list[str] = []

    async def _race_generate(**kwargs):
        if race == "delete_claim":
            await asyncio.to_thread(
                lambda: ProjectArtifactManifestAdapter(proj_dir).delete_entry(
                    ArtifactKey.asset_sheet("character", "张三")
                )
            )
        else:
            await asyncio.to_thread((proj_dir / "characters" / "张三.png").write_bytes, b"replacement-sheet")
        await kwargs["before_submit"]()
        provider_submissions.append("submitted")
        raise AssertionError("provider submission must remain unreachable")

    gen = MagicMock(generate_video_async=AsyncMock(side_effect=_race_generate))
    _wire_context(monkeypatch, gen)
    await _seed_running_ref_tasks("task-race")

    with pytest.raises(ValueError, match=expected_match):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1", task_id="task-race"
        )

    assert provider_submissions == []
    assert (await _load_ref_checkpoint("task-race"))[0] is None


@pytest.mark.asyncio
async def test_execute_reference_video_task_reference_audio_modes_and_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify native prompt-ordered audio + frozen speech evidence, per-image alignment, silent & soft tiers, and warnings."""

    def _seed_audio_project(sub: str, text: str) -> Path:
        _, proj_dir = _setup_real_project(tmp_path / sub, monkeypatch)
        _mutate_project(
            proj_dir,
            lambda p: (
                p["characters"]["张三"].update(
                    voice_style="低沉沙哑的男声", reference_audio="characters/refs_audio/张三.wav"
                ),
                p["characters"].__setitem__(
                    "李四",
                    {
                        "description": "x",
                        "character_sheet": "characters/李四.png",
                        "voice_style": "清亮少女音",
                        "reference_audio": "characters/refs_audio/李四.mp3",
                    },
                ),
            ),
        )
        register_asset_sheet(proj_dir, "character", "李四", "characters/李四.png")
        refs_audio = proj_dir / "characters" / "refs_audio"
        refs_audio.mkdir(parents=True)
        (refs_audio / "张三.wav").write_bytes(b"RIFF")
        (refs_audio / "李四.mp3").write_bytes(b"ID3")
        _mutate_script(proj_dir, lambda s: s["video_units"][0].update(text=text))
        return proj_dir

    # A-tier native: prompt order + frozen speech evidence paths
    proj_a = _seed_audio_project("a", "@[张三] 推门而入。\n@[李四]：{你终于来了。}\n@[张三]：{今晚的酒，我请。}")
    captured: dict[str, Any] = {}
    gen = _make_stub_generator(proj_a, captured)
    _wire_context(monkeypatch, gen, voice_consistency="native", max_reference_audio_count=3)
    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")

    assert (
        "<李四>的台词音色参考 @音频1，只取音色、语速与情绪，台词以正文为准，声音特征：清亮少女音。"
        in captured["prompt"]
    )
    assert (
        "<张三>的台词音色参考 @音频2，只取音色、语速与情绪，台词以正文为准，声音特征：低沉沙哑的男声。"
        in captured["prompt"]
    )
    assert [p.name for p in captured["reference_audio_files"]] == ["李四.mp3", "张三.wav"]
    assert "<张三>@图片1。" in captured["prompt"]
    assert "<李四>@图片" not in captured["prompt"]

    frozen_speech_paths: dict[str, Path] = {}
    submitted_audio_paths: list[Path] = []
    real_freeze_speech = rvt.freeze_video_speech_facts
    monkeypatch.setattr(
        rvt,
        "freeze_video_speech_facts",
        lambda *a, **kw: (
            frozen_speech_paths.update(kw.get("reference_audio_paths") or {}),
            real_freeze_speech(*a, **kw),
        )[1],
    )

    async def _stop(**kwargs):
        submitted_audio_paths.extend(kwargs["reference_audio_files"] or [])
        raise RuntimeError("stop after frozen speech evidence")

    gen.generate_video_async = AsyncMock(side_effect=_stop)
    with pytest.raises(RuntimeError, match="stop after frozen speech evidence"):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {"script_file": "episode_1.json"}, user_id="u1", task_id="task-audio-evidence"
        )
    assert list(frozen_speech_paths.values()) == submitted_audio_paths
    assert all(".arcreel/tasks/task-audio-evidence/provider_media/" in p.as_posix() for p in submitted_audio_paths)
    monkeypatch.setattr(rvt, "freeze_video_speech_facts", real_freeze_speech)

    # Per-image alignment (wan2.7-r2v): off-screen speaker dropped, index aligned to image list
    proj_pi = _seed_audio_project(
        "pi", "@[酒馆] 内景。@[张三] 推门而入。\n@[李四]：{你终于来了。}\n@[张三]：{今晚的酒，我请。}"
    )
    captured.clear()
    _wire_context(
        monkeypatch,
        _make_stub_generator(proj_pi, captured),
        backend_name="dashscope",
        backend_model="wan2.7-r2v",
        voice_consistency="native",
        max_reference_audio_count=5,
        reference_audio_per_image=True,
    )
    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert [p.name for p in captured["reference_audio_files"]] == ["张三.wav"]
    assert captured["reference_audio_targets"] == [1]

    # Silent episode: no audio files, keeps dialogue text, emits ref_warn_silent_episode
    proj_silent = _seed_audio_project("silent", "@[张三] 推门而入。\n@[张三]：{今晚的酒，我请。}")
    captured.clear()
    _wire_context(
        monkeypatch,
        _make_stub_generator(proj_silent, captured),
        voice_consistency="native",
        max_reference_audio_count=3,
        requested_generate_audio=False,
    )
    res_silent = await rvt.execute_reference_video_task(
        "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1"
    )
    assert captured["reference_audio_files"] is None
    assert captured["reference_audio_targets"] is None
    assert "@音频" not in captured["prompt"]
    assert "<张三>说 {今晚的酒，我请。}" in captured["prompt"]
    assert {"key": "ref_warn_silent_episode", "params": {}} in res_silent["warnings"]

    # Soft tier: omits audio files while keeping voice_style text
    proj_soft = _seed_audio_project("soft", "@[张三] 推门。\n@[张三]：{我回来了。}")
    captured.clear()
    _wire_context(
        monkeypatch,
        _make_stub_generator(proj_soft, captured),
        backend_model="doubao-seedance-1-5",
        voice_consistency="soft",
    )
    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert captured["reference_audio_files"] is None
    assert "<张三>的声音特征：低沉沙哑的男声。" in captured["prompt"]
    assert "@音频" not in captured["prompt"]

    # Both render-side overflow warning and backend warning surface in result["warnings"]
    proj_warn = _seed_audio_project("warn", "@[张三] 推门。\n@[张三]：{我回来了。}\n@[李四]：{你好。}")
    backend_warning = {"key": "comfyui_multiple_outputs", "params": {"count": 2, "filename": "final.mp4"}}

    async def _gen_with_warn(**kwargs):
        kwargs["warnings"].append(backend_warning)
        out = proj_warn / "reference_videos" / "E1U1.mp4"
        await write_backend_output(out, b"\x00\x00\x00 ftypmp42")
        return out, 1, None, None

    gen_warn = _make_stub_generator(proj_warn)
    gen_warn.generate_video_async = AsyncMock(side_effect=_gen_with_warn)
    _wire_context(monkeypatch, gen_warn, voice_consistency="native", max_reference_audio_count=1)
    res_warn = await rvt.execute_reference_video_task(
        "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1"
    )
    assert backend_warning in res_warn["warnings"]
    assert {"key": "ref_warn_reference_audio_overflow", "params": {"limit": 1, "name": "李四"}} in res_warn["warnings"]


@pytest.mark.asyncio
async def test_execute_reference_video_task_prompt_matches_full_and_deduped_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Prompt @图片N indices align 1:1 with reference_images (full set + NFC/NFD dedup) and visual basis digest."""
    _, proj_dir = _setup_real_project(tmp_path / "full", monkeypatch)
    (proj_dir / "props").mkdir()
    (proj_dir / "props" / "瓶子.png").write_bytes(_TINY_PNG)
    project = _mutate_project(
        proj_dir, lambda p: p.update(props={"瓶子": {"description": "x", "prop_sheet": "props/瓶子.png"}})
    )
    register_asset_sheet(proj_dir, "prop", "瓶子", "props/瓶子.png")
    script = _mutate_script(
        proj_dir,
        lambda s: s["video_units"][0].update(text="Shot 1 (4s): @张三 在 @酒馆 拿起 @瓶子", duration_seconds=4),
    )

    captured: dict[str, Any] = {}
    _wire_context(
        monkeypatch,
        _make_stub_generator(proj_dir, captured),
        backend_name="openai",
        backend_model="sora-2",
        max_refs=3,
        supported_durations=(4, 8, 12),
    )
    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")

    assert len(captured["reference_images"]) == 3
    for token in ("@图片1", "@图片2", "@图片3", "<酒馆>@图片", "<瓶子>@图片"):
        assert token in captured["prompt"]
    expected_facts = make_video_request_facts(
        route="reference_video",
        generation_type="r2v",
        provider_id="openai",
        model_id="sora-2",
        resolution=None,
        supported_durations=(4, 8, 12),
        allowed_durations=(4, 8, 12),
        max_reference_images=3,
        generate_audio=False,
        requested_generate_audio=True,
        has_audio_track=True,
        audio_switch_controllable=True,
    )
    expected_digest = rvt.reference_video_visual_basis_digest(
        project=project,
        project_path=proj_dir,
        unit=script["video_units"][0],
        request_assets=clamp_reference_assets(resolve_reference_assets(project, proj_dir, script["video_units"][0]), 3),
        request_facts=expected_facts,
    )
    assert captured["visual_basis_digest"] == expected_digest

    # NFC/NFD deduplication keeps indices aligned
    _, proj_dedup = _setup_real_project(tmp_path / "dedup", monkeypatch)
    name_nfc = unicodedata.normalize("NFC", "Hiếu")
    name_nfd = unicodedata.normalize("NFD", "Hiếu")
    _mutate_project(
        proj_dedup,
        lambda p: p["characters"].__setitem__(name_nfc, {"description": "x", "character_sheet": "characters/hieu.png"}),
    )
    register_asset_sheet(proj_dedup, "character", name_nfc, "characters/hieu.png")
    _mutate_script(
        proj_dedup,
        lambda s: s["video_units"][0].update(
            text=f"Shot 1 (4s): @[{name_nfc}] 与 @[{name_nfd}] 在 @酒馆", duration_seconds=4
        ),
    )
    captured.clear()
    _wire_context(
        monkeypatch,
        _make_stub_generator(proj_dedup, captured),
        backend_name="grok",
        backend_model="grok-imagine-video",
        supported_durations=(4, 8, 12),
    )
    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    assert len(captured["reference_images"]) == 2
    assert "@图片1" in captured["prompt"]
    assert "@图片2" in captured["prompt"]
    assert "@图片3" not in captured["prompt"]


@pytest.mark.asyncio
async def test_execute_reference_video_task_stages_actual_request_and_checkpoints_at_submit_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Staging freezes actual provider bytes, checkpoints at submit boundary, and cleans up on cancel/error."""
    _, proj_dir = _setup_real_project(tmp_path, monkeypatch, extract_thumb=False)
    tts_audio = proj_dir / "audio" / "segment_E1U1.wav"
    tts_audio.parent.mkdir()
    tts_audio.write_bytes(b"narration-is-not-a-provider-input")

    events: list[str] = []
    submitted: dict[str, Any] = {}
    submitted_visual_bases: dict[str, str] = {}

    async def _edit_source_before_staging(project_path, task_id, inputs):
        if inputs:
            await asyncio.to_thread(inputs[0].path.write_bytes, b"edited-between-live-basis-and-staging")
        return await rvt.stage_provider_media_for_task(project_path, task_id, inputs, stage=rvt.stage_provider_media)

    async def _fake_generate_video_async(**kwargs):
        submitted.update(kwargs)
        assert kwargs["formal_output"] is True
        staged_task_ids = {
            Path(path).relative_to(proj_dir / ".arcreel" / "tasks").parts[0] for path in kwargs["reference_images"]
        }
        assert len(staged_task_ids) == 1
        assert all(Path(path).parent.name == "provider_media" for path in kwargs["reference_images"])
        submitted_visual_bases[staged_task_ids.pop()] = kwargs["visual_basis_digest"]
        submitted["checkpoint_metadata"] = await kwargs["before_submit"]()
        assert (await _load_ref_checkpoint(kwargs["task_id"]))[0] is not None
        events.extend(["checkpoint", "provider_submit"])
        out = proj_dir / "reference_videos" / "E1U1.mp4"
        await write_backend_output(out, b"paid-video")
        return out, 1, None, None

    gen = _make_stub_generator(proj_dir)
    gen.generate_video_async = AsyncMock(side_effect=_fake_generate_video_async)
    _wire_context(monkeypatch, gen, supported_durations=(3, 8, 12))
    await _seed_running_ref_tasks("task-baseline", "task-submit", "task-cancel")

    await rvt.execute_reference_video_task(
        "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-baseline"
    )
    events.clear()

    result = await rvt.execute_reference_video_task(
        "demo",
        "E1U1",
        {
            "script_file": "scripts/wrong.json",
            "prompt": "stale",
            "duration_seconds": 999,
            "video_provider_r2v": "stale/m",
        },
        script_file="scripts/episode_1.json",
        user_id="u1",
        task_id="task-submit",
        stage_media_for_task=_edit_source_before_staging,
    )

    assert events == ["checkpoint", "provider_submit"]
    assert result["resource_id"] == "E1U1"
    assert submitted_visual_bases["task-submit"] != submitted_visual_bases["task-baseline"]
    raw_submit, provider_submit = await _load_ref_checkpoint("task-submit")
    assert raw_submit is not None
    checkpoint = ReferenceSubmissionCheckpoint.from_json(raw_submit)
    assert provider_submit == "ark"
    assert checkpoint.script_file == "scripts/episode_1.json"
    assert checkpoint.prompt == submitted["prompt"]
    assert [media.role for media in checkpoint.media] == ["reference_image", "reference_image"]
    assert all(media.source_locator != "audio/segment_E1U1.wav" for media in checkpoint.media)
    sources = submitted["reference_sources"]
    assert [sources[str(path)] for path in submitted["reference_images"]] == [
        proj_dir / media.source_locator for media in checkpoint.media
    ]
    assert checkpoint.artifact_visual_basis is not None
    assert checkpoint.artifact_visual_basis.kind == "artifact-visual/video-reference"
    metadata = submitted["checkpoint_metadata"]
    assert metadata["execution_request_digest"] == checkpoint.request_digest
    assert metadata["execution_prompt_sha256"] == checkpoint.prompt_sha256
    assert metadata["execution_visual_basis_digest"] == checkpoint.visual_basis_digest
    assert checkpoint.artifact_currency is not None
    assert metadata["artifact_video_currency"] == checkpoint.artifact_currency.to_dict()
    assert ProjectArtifactManifestAdapter(proj_dir).get_entry(ArtifactKey.episode_video(1, "E1U1")) is None
    assert not (proj_dir / ".arcreel" / "tasks" / "task-submit" / "provider_media").exists()

    # Cancel after staging cleans staged dir
    async def _cancel_after_staging(**_kwargs):
        assert await asyncio.to_thread((proj_dir / ".arcreel" / "tasks" / "task-cancel" / "provider_media").is_dir)
        raise asyncio.CancelledError

    gen.generate_video_async = AsyncMock(side_effect=_cancel_after_staging)
    with pytest.raises(asyncio.CancelledError):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-cancel"
        )
    assert not (proj_dir / ".arcreel" / "tasks" / "task-cancel" / "provider_media").exists()

    # Cancel during staging cleans staged dir
    real_stage = rvt.stage_provider_media
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def _delayed_stage(*args, **kwargs):
        try:
            staged = real_stage(*args, **kwargs)
            started.set()
            release.wait(timeout=5)
            return staged
        finally:
            finished.set()

    monkeypatch.setattr(rvt, "stage_provider_media", _delayed_stage)
    staging_task = asyncio.create_task(
        rvt.execute_reference_video_task(
            "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-cancel-during-staging"
        )
    )
    assert await asyncio.to_thread(started.wait, 5)
    staging_task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(staging_task, timeout=5)
    assert await asyncio.to_thread(finished.wait, 5)
    assert not (proj_dir / ".arcreel" / "tasks" / "task-cancel-during-staging" / "provider_media").exists()
    monkeypatch.setattr(rvt, "stage_provider_media", real_stage)

    # Checkpoint construction failure aborts before provider submit & cleans staged dir
    async def _invoke_rejected_checkpoint(**kwargs):
        await kwargs["before_submit"]()
        raise AssertionError("provider submit must not run after checkpoint construction fails")

    gen.generate_video_async = AsyncMock(side_effect=_invoke_rejected_checkpoint)
    monkeypatch.setattr(
        rvt.ReferenceSubmissionCheckpoint,
        "create",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("checkpoint construction failed")),
    )
    with pytest.raises(RuntimeError, match="checkpoint construction failed"):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-checkpoint-failure"
        )
    assert not (proj_dir / ".arcreel" / "tasks" / "task-checkpoint-failure" / "provider_media").exists()


@pytest.mark.asyncio
async def test_selected_provider_assets_reach_request_and_checkpoint_without_changing_the_artifact_basis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Usable provider asset links travel with matching order in request/checkpoint without changing artifact basis."""
    from lib.asset_library.generation_inputs import ReferenceAssetChoice

    _, proj_dir = _setup_real_project(tmp_path, monkeypatch, extract_thumb=False)
    await _seed_running_ref_tasks("task-plain", "task-asset")
    submitted: dict[str, dict[str, Any]] = {}
    seen_sources: list[list[Any]] = []
    use_assets = False

    async def _choose(sources):
        seen_sources.append(list(sources))
        return tuple(
            ReferenceAssetChoice(asset_uri="asset://asset-zhang-1", content_version_id="cv-zhang-1", link_id=7)
            if use_assets and source.name == "张三"
            else None
            for source in sources
        )

    async def _fake_generate_video_async(**kwargs):
        submitted[kwargs["task_id"]] = {**kwargs, "metadata": await kwargs["before_submit"]()}
        out = proj_dir / "reference_videos" / "E1U1.mp4"
        await write_backend_output(out, b"paid-video")
        return out, 1, None, None

    gen = _make_stub_generator(proj_dir)
    gen.generate_video_async = AsyncMock(side_effect=_fake_generate_video_async)
    gen.choose_reference_image_assets = AsyncMock(side_effect=_choose)
    _wire_context(monkeypatch, gen)

    await rvt.execute_reference_video_task(
        "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-plain"
    )
    use_assets = True
    await rvt.execute_reference_video_task(
        "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-asset"
    )

    assert [(s.locator, s.name) for s in seen_sources[-1]] == [
        ("characters/张三.png", "张三"),
        ("scenes/酒馆.png", "酒馆"),
    ]
    plain = ReferenceSubmissionCheckpoint.from_json((await _load_ref_checkpoint("task-plain"))[0])
    asset = ReferenceSubmissionCheckpoint.from_json((await _load_ref_checkpoint("task-asset"))[0])
    assert [s.sha256 for s in seen_sources[-1]] == [m.sha256 for m in asset.media if m.role == "reference_image"]
    assert submitted["task-plain"]["reference_image_asset_uris"] is None
    assert submitted["task-asset"]["reference_image_asset_uris"] == ["asset://asset-zhang-1", None]
    assert [ref.to_dict() for ref in asset.provider_asset_references] == [
        {"media_index": 0, "content_version_id": "cv-zhang-1", "asset_uri": "asset://asset-zhang-1"}
    ]
    assert submitted["task-asset"]["metadata"]["execution_provider_asset_references"] == [
        {"media_index": 0, "content_version_id": "cv-zhang-1", "asset_uri": "asset://asset-zhang-1"}
    ]
    assert plain.provider_asset_references == ()
    assert asset.request_digest != plain.request_digest
    assert asset.artifact_currency.video_basis == plain.artifact_currency.video_basis
    assert asset.visual_basis_digest == plain.visual_basis_digest


@pytest.mark.asyncio
@pytest.mark.parametrize("unusable_from_call", [1, 2], ids=["at-projection", "after-staging"])
async def test_unusable_provider_asset_link_fails_before_submission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unusable_from_call: int
):
    """Processing provider asset link fails at projection or after staging without spending quota or leaving staging."""
    from lib.asset_library.generation_inputs import ProviderAssetLinkUnavailableError
    from lib.db.models.asset_library import ProviderAssetLink
    from lib.generation.task_failure import render_failure
    from lib.generation.task_failure_encoding import encode_task_failure_message

    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch, extract_thumb=False)
    await _seed_running_ref_tasks("task-wait")
    pending = ProviderAssetLink(id=7, state="processing", selected=True)
    expected_error = ReferenceProjectionBlockedError if unusable_from_call == 1 else ProviderAssetLinkUnavailableError
    calls = 0

    async def _choose(sources):
        nonlocal calls
        calls += 1
        if calls >= unusable_from_call:
            raise ProviderAssetLinkUnavailableError(pending, index=1, name="张三")
        return (None,) * len(sources)

    gen = MagicMock(generate_video_async=AsyncMock(), choose_reference_image_assets=AsyncMock(side_effect=_choose))
    _wire_context(monkeypatch, gen)

    with pytest.raises(expected_error) as excinfo:
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-wait"
        )

    assert calls == unusable_from_call
    assert excinfo.value.code == "provider_asset_link_processing"
    assert gen.generate_video_async.await_count == 0
    assert (await _load_ref_checkpoint("task-wait"))[0] is None
    assert not (proj_dir / ".arcreel" / "tasks" / "task-wait" / "provider_media").exists()
    rendered = render_failure(encode_task_failure_message(excinfo.value), _, make_display_names())
    assert rendered is not None
    assert "图片1（张三）" in rendered
    assert "解除关联" in rendered


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference_index", "code_name", "expected", "suggests_upload"),
    [
        (1, "REFERENCE", "图片2（酒馆）未通过供应商审核", True),
        (0, "ASSET", "已入库的图片1（张三）仍未通过供应商审核", False),
        (None, "REFERENCE", "参考图未通过供应商审核", True),
    ],
    ids=["plain-image", "asset", "unmapped"],
)
async def test_input_image_rejection_names_the_reference_image_and_points_to_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reference_index, code_name, expected, suggests_upload
):
    """Provider input image rejection names plain/asset/unmapped image and suggests asset-library upload appropriately."""
    from lib.backends.provider_assets import InputImageRejectionCode, ProviderInputImageRejectedError
    from lib.generation.task_failure import render_failure
    from lib.generation.task_failure_encoding import encode_task_failure_message

    _setup_real_project(tmp_path, monkeypatch, extract_thumb=False)
    await _seed_running_ref_tasks("task-rejected")

    async def _rejected(**kwargs):
        await kwargs["before_submit"]()
        raise ProviderInputImageRejectedError(
            provider_code="InputImageSensitiveContentDetected.PrivacyInformation",
            provider_reason="input image may contain a real person",
            reference_index=reference_index,
            code=InputImageRejectionCode[code_name],
        )

    gen = MagicMock(generate_video_async=AsyncMock(side_effect=_rejected))
    gen.versions.get_versions.return_value = {"versions": []}
    _wire_context(monkeypatch, gen)

    with pytest.raises(ProviderInputImageRejectedError) as excinfo:
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-rejected"
        )

    rendered = render_failure(encode_task_failure_message(excinfo.value), _, make_display_names())
    assert rendered is not None
    assert expected in rendered
    assert excinfo.value.params["error_code"] == "InputImageSensitiveContentDetected.PrivacyInformation"
    assert "InputImageSensitiveContentDetected" not in rendered
    assert ("上传到供应商素材库" in rendered) is suggests_upload
