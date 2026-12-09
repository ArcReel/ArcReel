"""Tests for execute_reference_video_task."""

import asyncio
import json
import threading
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar

import pytest

from arcreel_market_core.video_backend_contract import VideoCapabilities, VideoGenerationResult
from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import PaidVersionCommit, VersionManager
from lib.asset_library.generation_inputs import ProviderAssetLinkUnavailableError, ReferenceAssetChoice
from lib.backends.provider_assets import InputImageRejectionCode, ProviderInputImageRejectedError
from lib.config.resolver import ProviderModel
from lib.db.models.asset_library import ProviderAssetLink
from lib.generation.generation_queue import DispatchProviderChanged
from lib.generation.media_generator import MediaGenerator
from lib.generation.task_failure import render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.generation.video_request_facts import VideoRequestFactsFailure
from lib.i18n import _
from lib.infra.api_errors import ConflictError
from lib.project.project_migration_failure import ProjectMigrationError
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.script.reference_video.execution_checkpoint import ReferenceSubmissionCheckpoint
from lib.script.reference_video.request_projection import (
    ReferenceProjectionBlockedError,
    clamp_reference_assets,
    resolve_reference_assets,
)
from server.services.tasks import reference_video_tasks as rvt
from server.services.tasks.generation_context import GenerationContext, VideoLaneResult
from tests.factories import make_display_names, make_video_request_facts, wav_bytes
from tests.fakes import (
    FakeConfigResolver,
    use_generation_context,
    use_project_manager,
    use_video_thumbnail_extractor,
    write_backend_output,
)
from tests.integration.server.services.tasks.generation_tasks_support import (
    async_return,
    mutate_project_json,
    mutate_script_json,
)
from tests.integration.server.services.tasks.reference_video_tasks_support import (
    _TINY_PNG,
    register_asset_sheet,
    seed_real_ref_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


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


class _RefVideoGenerator:
    """Thin external-provider boundary stub for reference video task execution tests."""

    def __init__(self, proj_dir: Path, *, on_generate=None, on_choose_assets=None) -> None:
        self._proj_dir = proj_dir
        self._on_generate = on_generate
        self._on_choose_assets = on_choose_assets
        self.calls: list[dict[str, Any]] = []
        self.versions = self

    async def generate_video_async(self, **kwargs):
        self.calls.append(kwargs)
        if self._on_generate is not None:
            return await self._on_generate(**kwargs)
        if kwargs.get("before_submit") is not None:
            await kwargs["before_submit"]()
        out = self._proj_dir / "reference_videos" / "E1U1.mp4"
        await write_backend_output(out, b"\x00\x00\x00 ftypmp42")
        return out, 1, None, None

    async def choose_reference_image_assets(self, sources):
        if self._on_choose_assets is not None:
            return await self._on_choose_assets(sources)
        return (None,) * len(sources)

    def get_current_version(self, resource_type: str, resource_id: str) -> int:
        return 0

    def get_versions(self, resource_type: str, resource_id: str) -> dict[str, Any]:
        return {"versions": [{"version": 1, "created_at": "2026-04-17T10:00:00Z"}]}


def _wire_context(
    monkeypatch: pytest.MonkeyPatch,
    generator,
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

    async def _fake_resolve(*args, **kwargs):
        if seen_lane_requests is not None:
            seen_lane_requests.append(
                {
                    "payload": args[1] if len(args) > 1 else None,
                    "image": kwargs.get("image"),
                    "video": kwargs.get("video"),
                    "audio": kwargs.get("audio"),
                }
            )
        return GenerationContext(generator=generator, video_lane=_lane(kwargs["video"]))

    use_generation_context(monkeypatch, _fake_resolve)


def _setup_real_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, register_script: bool = True, thumb=True):
    pm, proj_dir = seed_real_ref_project(tmp_path, register_script=register_script)
    use_project_manager(monkeypatch, pm)
    use_video_thumbnail_extractor(monkeypatch, async_return(thumb))
    return pm, proj_dir


def _seed_voice_characters(proj_dir: Path, *, include_lisi: bool = True) -> None:
    def _add_voices(project: dict) -> None:
        project["characters"]["张三"]["voice_style"] = "低沉沙哑的男声"
        project["characters"]["张三"]["reference_audio"] = "characters/refs_audio/张三.wav"
        if include_lisi:
            project["characters"]["李四"] = {
                "description": "x",
                "character_sheet": "characters/李四.png",
                "voice_style": "清亮少女音",
                "reference_audio": "characters/refs_audio/李四.mp3",
            }

    mutate_project_json(proj_dir, _add_voices)
    if include_lisi:
        register_asset_sheet(proj_dir, "character", "李四", "characters/李四.png")
    refs_audio = proj_dir / "characters" / "refs_audio"
    refs_audio.mkdir(parents=True, exist_ok=True)
    (refs_audio / "张三.wav").write_bytes(b"RIFF")
    if include_lisi:
        (refs_audio / "李四.mp3").write_bytes(b"ID3")


@pytest.mark.parametrize("task_id", ["task-real-e2e", None], ids=["queued", "direct"])
async def test_execute_reference_video_task_uses_real_media_generator_and_committer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, task_id: str | None
):
    """端到端真实路径（覆盖队列执行与无 task_id 直接执行）：真实 ProjectManager + MediaGenerator +
    VideoArtifactCommitter + VersionManager + ArtifactManifest + SQLite checkpoint；只替换最外层 VideoBackend.generate。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    if task_id is not None:
        await _seed_running_ref_tasks(task_id)
    captured_requests: list = []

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

    result = await rvt.execute_reference_video_task(
        "demo",
        "E1U1",
        {"script_file": "scripts/episode_1.json"},
        user_id="u1",
        task_id=task_id,
    )

    assert len(captured_requests) == 1
    if task_id is not None:
        assert captured_requests[0].output_path.name.endswith(".task-output.mp4")
        assert not captured_requests[0].output_path.exists()
    else:
        assert captured_requests[0].output_path == proj_dir / "reference_videos" / "E1U1.mp4"
    assert not list((proj_dir / "reference_videos").glob("*.task-output.mp4"))
    assert (proj_dir / "reference_videos" / "E1U1.mp4").exists()
    version_info = real_gen.versions.get_versions("reference_videos", "E1U1")
    assert version_info["current_version"] == 1
    assert len(version_info["versions"]) == 1
    assert (proj_dir / version_info["versions"][0]["file"]).exists()
    assert result["resource_type"] == "reference_videos"
    assert result["resource_id"] == "E1U1"
    assert result["file_path"] == "reference_videos/E1U1.mp4"
    assert result["video_uri"] == "uri-x"
    assert VersionManager(proj_dir).get_current_version("reference_videos", "E1U1") == 1
    if task_id is not None:
        manifest_entry = ProjectArtifactManifestAdapter(proj_dir).get_entry(ArtifactKey.episode_video(1, "E1U1"))
        assert manifest_entry is not None
        assert manifest_entry.artifact_path == "reference_videos/E1U1.mp4"
        raw_checkpoint, provider_id = await _load_ref_checkpoint(task_id)
        assert raw_checkpoint is not None
        assert provider_id == "ark"
        checkpoint = ReferenceSubmissionCheckpoint.from_json(raw_checkpoint)
        assert checkpoint.duration_seconds == 3
        assert not (proj_dir / ".arcreel" / "tasks" / task_id / "provider_media").exists()


async def test_execute_reference_video_task_passes_planned_duration_when_endpoint_fixed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """时长由端点固定的模型在执行期放行，规划秒数原样透传并写入 checkpoint。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    generator = _RefVideoGenerator(proj_dir)
    _wire_context(monkeypatch, generator, supported_durations=(), duration_endpoint_fixed=True)
    await _seed_running_ref_tasks("task-endpoint-fixed")

    result = await rvt.execute_reference_video_task(
        "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1", task_id="task-endpoint-fixed"
    )

    assert result["resource_id"] == "E1U1"
    assert generator.calls[0]["duration_seconds"] == 3
    raw, _provider_id = await _load_ref_checkpoint("task-endpoint-fixed")
    assert raw is not None
    checkpoint = ReferenceSubmissionCheckpoint.from_json(raw)
    assert checkpoint.duration_seconds == 3
    assert checkpoint.artifact_duration_tiers == (3,)


@pytest.mark.parametrize(("strip_mentions", "expected_generation_type"), [(False, "r2v"), (True, "i2v")])
async def test_execute_reference_video_task_bucket_follows_resolved_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strip_mentions: bool, expected_generation_type: str
):
    """执行侧按解析后的实际参考图分流定桶：有参考图 → r2v，无参考图 → i2v，并剥离旧 payload 供应商覆盖。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    if strip_mentions:
        mutate_script_json(proj_dir, lambda s: s["video_units"][0].__setitem__("text", "空镜头，推门而入"))
    generator = _RefVideoGenerator(proj_dir)
    seen_lanes: list[dict[str, Any]] = []
    _wire_context(monkeypatch, generator, seen_lane_requests=seen_lanes)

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

    assert seen_lanes[0]["video"].generation_type == expected_generation_type
    assert "video_provider_i2v" not in seen_lanes[0]["payload"]
    assert "video_provider_r2v" not in seen_lanes[0]["payload"]


async def test_execute_reference_video_task_sends_reference_audio_in_prompt_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A 类：reference_audio_files 顺序与 @音频N 一致，且暂存字节与冻结的语音事实同路径。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    _seed_voice_characters(proj_dir)
    mutate_script_json(
        proj_dir,
        lambda s: s["video_units"][0].__setitem__(
            "text", "@[张三] 推门而入。\n@[李四]：{你终于来了。}\n@[张三]：{今晚的酒，我请。}"
        ),
    )
    generator = _RefVideoGenerator(proj_dir)
    _wire_context(monkeypatch, generator, voice_consistency="native", max_reference_audio_count=3)

    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")

    call = generator.calls[0]
    prompt = call["prompt"]
    assert "<李四>的台词音色参考 @音频1，只取音色、语速与情绪，台词以正文为准，声音特征：清亮少女音。" in prompt
    assert "<张三>的台词音色参考 @音频2，只取音色、语速与情绪，台词以正文为准，声音特征：低沉沙哑的男声。" in prompt
    assert [p.name for p in call["reference_audio_files"]] == ["李四.mp3", "张三.wav"]
    assert "<张三>@图片1。" in prompt
    assert "<李四>@图片" not in prompt

    frozen_speech_paths: dict[str, Path] = {}
    submitted_audio_paths: list[Path] = []
    real_freeze_speech = rvt.freeze_video_speech_facts

    def _capture_frozen_speech(*args, **kwargs):
        frozen_speech_paths.update(kwargs.get("reference_audio_paths") or {})
        return real_freeze_speech(*args, **kwargs)

    async def _stop_after_currency_freeze(**kwargs):
        submitted_audio_paths.extend(kwargs["reference_audio_files"] or [])
        raise RuntimeError("stop after frozen speech evidence")

    monkeypatch.setattr(rvt, "freeze_video_speech_facts", _capture_frozen_speech)
    generator._on_generate = _stop_after_currency_freeze
    with pytest.raises(RuntimeError, match="stop after frozen speech evidence"):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {"script_file": "episode_1.json"}, user_id="u1", task_id="task-audio-evidence"
        )

    assert list(frozen_speech_paths.values()) == submitted_audio_paths
    assert all(
        ".arcreel/tasks/task-audio-evidence/provider_media/" in path.as_posix() for path in submitted_audio_paths
    )


async def test_execute_reference_video_task_aligns_reference_audio_targets_for_per_image_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """逐图挂音频的 backend（如 wan2.7-r2v）按名字对齐参考图下标，纯画外角色不绑定。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    _seed_voice_characters(proj_dir)
    mutate_script_json(
        proj_dir,
        lambda s: s["video_units"][0].__setitem__(
            "text", "@[酒馆] 内景。@[张三] 推门而入。\n@[李四]：{你终于来了。}\n@[张三]：{今晚的酒，我请。}"
        ),
    )
    generator = _RefVideoGenerator(proj_dir)
    _wire_context(
        monkeypatch,
        generator,
        backend_name="dashscope",
        backend_model="wan2.7-r2v",
        voice_consistency="native",
        max_reference_audio_count=5,
        reference_audio_per_image=True,
    )

    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")

    assert [p.name for p in generator.calls[0]["reference_audio_files"]] == ["张三.wav"]
    assert generator.calls[0]["reference_audio_targets"] == [1]


@pytest.mark.parametrize(
    ("voice_consistency", "requested_audio", "expect_voice_style", "expect_silent_warn"),
    [
        pytest.param("native", False, False, True, id="silent-episode-omits-audio"),
        pytest.param("soft", True, True, False, id="soft-tier-uses-voice-style"),
    ],
)
async def test_execute_reference_video_task_audio_tier_and_silent_episode_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    voice_consistency: str,
    requested_audio: bool,
    expect_voice_style: bool,
    expect_silent_warn: bool,
):
    """无声剧集与 B 类模型均不发参考音频；无声剧集带无声提示，B 类带声音特征声明。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    _seed_voice_characters(proj_dir, include_lisi=False)
    mutate_script_json(
        proj_dir,
        lambda s: s["video_units"][0].__setitem__("text", "@[张三] 推门而入。\n@[张三]：{今晚的酒，我请。}"),
    )
    generator = _RefVideoGenerator(proj_dir)
    _wire_context(
        monkeypatch,
        generator,
        backend_model="doubao-seedance-2-0-260128" if voice_consistency == "native" else "doubao-seedance-1-5",
        voice_consistency=voice_consistency,
        max_reference_audio_count=3 if voice_consistency == "native" else 0,
        requested_generate_audio=requested_audio,
    )

    result = await rvt.execute_reference_video_task(
        "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1"
    )

    call = generator.calls[0]
    assert call["reference_audio_files"] is None
    assert "@音频" not in call["prompt"]
    assert "<张三>说 {今晚的酒，我请。}" in call["prompt"]
    if expect_voice_style:
        assert "<张三>的声音特征：低沉沙哑的男声。" in call["prompt"]
    if expect_silent_warn:
        assert "<张三>@图片1。" in call["prompt"]
        assert call["reference_audio_targets"] is None
        assert {"key": "ref_warn_silent_episode", "params": {}} in result["warnings"]


async def test_execute_reference_video_task_surfaces_backend_and_render_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """backend 提示与渲染期超上限截断降级提示共用 result.warnings 通道。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    _seed_voice_characters(proj_dir)
    mutate_script_json(
        proj_dir,
        lambda s: s["video_units"][0].__setitem__("text", "@[张三] 推门。\n@[张三]：{我回来了。}\n@[李四]：{你好。}"),
    )
    backend_warning = {"key": "comfyui_multiple_outputs", "params": {"count": 2, "filename": "final.mp4"}}

    async def _gen_with_warning(**kwargs):
        kwargs["warnings"].append(backend_warning)
        out = proj_dir / "reference_videos" / "E1U1.mp4"
        await write_backend_output(out, b"\x00\x00\x00 ftypmp42")
        return out, 1, None, None

    generator = _RefVideoGenerator(proj_dir, on_generate=_gen_with_warning)
    _wire_context(monkeypatch, generator, voice_consistency="native", max_reference_audio_count=1)

    result = await rvt.execute_reference_video_task(
        "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1"
    )
    assert backend_warning in result["warnings"]
    assert {"key": "ref_warn_reference_audio_overflow", "params": {"limit": 1, "name": "李四"}} in result["warnings"]


async def test_execute_reference_video_task_clears_stale_video_uri_and_thumbnail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """重跑时新结果无 video_uri 且缩略图提取失败 → 清空旧 video_uri / video_thumbnail。"""
    pm, proj_dir = _setup_real_project(tmp_path, monkeypatch, thumb=False)

    def _seed_stale_assets(script: dict) -> None:
        ga = script["video_units"][0]["generated_assets"]
        ga["video_uri"] = "https://old/expired.mp4"
        ga["video_thumbnail"] = "reference_videos/thumbnails/E1U1.jpg"

    mutate_script_json(proj_dir, _seed_stale_assets)
    generator = _RefVideoGenerator(proj_dir)
    _wire_context(monkeypatch, generator)

    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")

    ga_after = pm.load_script("demo", "episode_1.json")["video_units"][0]["generated_assets"]
    assert "video_uri" not in ga_after
    assert "video_thumbnail" not in ga_after
    assert ga_after["video_clip"] == "reference_videos/E1U1.mp4"
    assert ga_after["status"] == "completed"


@pytest.mark.parametrize("resolution", ["720p", None])
async def test_execute_reference_video_task_sends_resolution_and_narrowed_duration_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resolution: str | None
):
    """下发请求事实分辨率（None 不补兜底），且取档按收窄后的 allowed_durations。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    generator = _RefVideoGenerator(proj_dir)
    _wire_context(
        monkeypatch,
        generator,
        backend_name="ark-agent-plan",
        registry_provider_id="gemini-aistudio",
        backend_model="veo-3.1-generate-preview",
        resolution=resolution,
        supported_durations=(4, 6, 8),
        allowed_durations=(8,),
    )

    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")

    assert "resolution" in generator.calls[0]
    assert generator.calls[0]["resolution"] == resolution
    assert generator.calls[0]["duration_seconds"] == 8


async def test_execute_reference_video_task_passes_source_refs_on_direct_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """无 task_id 直接执行把源 sheet 路径直接交给 generate_video_async（单次调用）。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    generator = _RefVideoGenerator(proj_dir)
    _wire_context(monkeypatch, generator, backend_name="grok", backend_model="grok-imagine-video")

    result = await rvt.execute_reference_video_task(
        "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1"
    )
    assert len(generator.calls) == 1
    assert result["resource_id"] == "E1U1"
    refs = [Path(p).resolve() for p in generator.calls[0]["reference_images"]]  # noqa: ASYNC240 -- 测试内本地小文件断言
    assert refs == [
        (proj_dir / "characters" / "张三.png").resolve(),
        (proj_dir / "scenes" / "酒馆.png").resolve(),
    ]


async def test_execute_reference_video_task_prompt_matches_full_and_deduped_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """prompt 里的 @图片N 索引与实发 reference_images 一一对应（含视觉 basis 摘要与 NFC/NFD 去重）。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    (proj_dir / "props").mkdir(exist_ok=True)
    (proj_dir / "props" / "瓶子.png").write_bytes(_TINY_PNG)
    mutate_project_json(
        proj_dir, lambda p: p.__setitem__("props", {"瓶子": {"description": "x", "prop_sheet": "props/瓶子.png"}})
    )
    register_asset_sheet(proj_dir, "prop", "瓶子", "props/瓶子.png")
    mutate_script_json(
        proj_dir,
        lambda s: s["video_units"][0].update(text="Shot 1 (4s): @张三 在 @酒馆 拿起 @瓶子", duration_seconds=4),
    )

    generator = _RefVideoGenerator(proj_dir)
    _wire_context(
        monkeypatch,
        generator,
        backend_name="openai",
        backend_model="sora-2",
        max_refs=3,
        supported_durations=(4, 8, 12),
    )

    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")

    call = generator.calls[0]
    assert len(call["reference_images"]) == 3
    for expected_token in ("@图片1", "@图片2", "@图片3", "<酒馆>@图片", "<瓶子>@图片"):
        assert expected_token in call["prompt"]

    project = json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))
    script = json.loads((proj_dir / "scripts" / "episode_1.json").read_text(encoding="utf-8"))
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
    assert call["visual_basis_digest"] == expected_digest

    # NFC/NFD repeated mention dedupes to 2 images (@图片1, @图片2, no @图片3).
    name_nfc = unicodedata.normalize("NFC", "Hiếu")
    name_nfd = unicodedata.normalize("NFD", "Hiếu")
    assert name_nfc != name_nfd
    mutate_project_json(
        proj_dir,
        lambda p: p["characters"].__setitem__(name_nfc, {"description": "x", "character_sheet": "characters/hieu.png"}),
    )
    register_asset_sheet(proj_dir, "character", name_nfc, "characters/hieu.png")
    mutate_script_json(
        proj_dir,
        lambda s: s["video_units"][0].__setitem__("text", f"Shot 1 (4s): @[{name_nfc}] 与 @[{name_nfd}] 在 @酒馆"),
    )
    await rvt.execute_reference_video_task("demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1")
    dedup_call = generator.calls[1]
    assert len(dedup_call["reference_images"]) == 2
    assert "@图片1" in dedup_call["prompt"]
    assert "@图片2" in dedup_call["prompt"]
    assert "@图片3" not in dedup_call["prompt"]


@pytest.mark.parametrize(
    ("case", "expected_exc", "expected_code_or_match"),
    [
        pytest.param("changed_provider", DispatchProviderChanged, ("ark", "minimax"), id="changed-claim-provider"),
        pytest.param("dirty_text", ValueError, "needs replanning", id="dirty-non-str-text"),
        pytest.param("empty_text", ValueError, "empty", id="empty-whitespace-text"),
        pytest.param("missing_t2v", ReferenceProjectionBlockedError, "video_capability_missing_t2v", id="missing-t2v"),
        pytest.param(
            "facts_failure",
            ReferenceProjectionBlockedError,
            "reference_supported_durations_incompatible",
            id="facts-fail",
        ),
        pytest.param("audio_switch", ValueError, "video_audio_switch_not_supported", id="audio-switch-unsupported"),
        pytest.param(
            "max_refs", ReferenceProjectionBlockedError, "video_reference_images_exceeded", id="refs-exceeded"
        ),
        pytest.param(
            "missing_sheet_file", ReferenceProjectionBlockedError, "reference_asset_missing", id="missing-file"
        ),
        pytest.param(
            "unclaimed_sheet", ReferenceProjectionBlockedError, "reference_asset_missing", id="unclaimed-sheet"
        ),
        pytest.param("unclaimed_script", ValueError, "episode script is not registered", id="unclaimed-script"),
        pytest.param(
            "unmigrated_project",
            ProjectMigrationError,
            f"did not reach v{CURRENT_PROJECT_SCHEMA_VERSION}",
            id="unmigrated",
        ),
        pytest.param("unbound_script", ValueError, "is not bound to episode", id="unbound-script"),
        pytest.param("duration_above_max", ReferenceProjectionBlockedError, "needs_replan", id="duration-above-max"),
    ],
)
async def test_execute_reference_video_task_pre_submission_rejections_leave_no_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, expected_exc, expected_code_or_match
):
    """提交前各类拦截均不触达供应商、且在 DB 中不留下任何 checkpoint。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch, register_script=(case != "unclaimed_script"))
    task_id = f"task-reject-{case}"
    await _seed_running_ref_tasks(task_id)
    generator = _RefVideoGenerator(proj_dir)
    ctx_kwargs: dict[str, Any] = {}
    payload: dict[str, Any] = {"script_file": "scripts/episode_1.json"}
    claimed_provider_id: str | None = None

    if case == "changed_provider":
        ctx_kwargs.update(backend_name="minimax", backend_model="S2V-01")
        claimed_provider_id = "ark"
    elif case == "dirty_text":
        mutate_script_json(proj_dir, lambda s: s["video_units"][0].__setitem__("text", 42))
    elif case == "empty_text":
        mutate_script_json(proj_dir, lambda s: s["video_units"][0].__setitem__("text", "   \n  "))
    elif case == "missing_t2v":
        mutate_script_json(proj_dir, lambda s: s["video_units"][0].update(text="空镜头，推门而入", duration_seconds=6))
        ctx_kwargs.update(
            backend_name="minimax",
            backend_model="MiniMax-Hailuo-2.3-Fast",
            supported_durations=(6,),
            text_to_video=False,
        )
    elif case == "facts_failure":
        ctx_kwargs.update(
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
    elif case == "audio_switch":
        ctx_kwargs.update(
            backend_name="dashscope",
            backend_model="wan2.7-r2v",
            supported_durations=(3, 4, 5),
            voice_consistency="native",
            requested_generate_audio=False,
            generate_audio=True,
            has_audio_track=True,
            audio_switch_controllable=False,
        )
    elif case == "max_refs":
        ctx_kwargs.update(backend_name="custom-7", backend_model="shared-model", max_refs=1)
    elif case == "missing_sheet_file":
        (proj_dir / "characters" / "张三.png").unlink()
    elif case == "unclaimed_sheet":
        ProjectArtifactManifestAdapter(proj_dir).delete_entry(ArtifactKey.asset_sheet("character", "张三"))
    elif case == "unmigrated_project":
        mutate_project_json(proj_dir, lambda p: p.__setitem__("schema_version", 7))
    elif case == "unbound_script":
        (proj_dir / "scripts" / "unbound.json").write_text(
            (proj_dir / "scripts" / "episode_1.json").read_text(encoding="utf-8"), encoding="utf-8"
        )
        payload = {"script_file": "scripts/unbound.json"}
    elif case == "duration_above_max":
        mutate_script_json(proj_dir, lambda s: s["video_units"][0].__setitem__("duration_seconds", 15))
        ctx_kwargs.update(
            backend_name="custom-openai", backend_model="my-custom-video", max_refs=2, supported_durations=(2, 4, 6)
        )

    _wire_context(monkeypatch, generator, **ctx_kwargs)

    with pytest.raises(expected_exc) as exc_info:
        await rvt.execute_reference_video_task(
            "demo",
            "E1U1",
            payload,
            user_id="u1",
            task_id=task_id,
            claimed_provider_id=claimed_provider_id,
        )

    if case == "changed_provider":
        assert (exc_info.value.claimed_provider_id, exc_info.value.actual_provider_id) == expected_code_or_match
    elif expected_exc is ReferenceProjectionBlockedError:
        assert exc_info.value.code == expected_code_or_match
        if case == "max_refs":
            assert exc_info.value.params["limit"] == 1
            assert exc_info.value.params["count"] == 2
        elif case in {"missing_sheet_file", "unclaimed_sheet"}:
            assert exc_info.value.params["missing"] == (("character", "张三"),)
        elif case == "facts_failure":
            assert exc_info.value.params == {
                "provider": "gemini-aistudio",
                "model": "veo-3.1-generate-preview",
                "resolution": "1080p",
                "capability": "r2v",
            }
    else:
        assert expected_code_or_match in str(exc_info.value)

    assert generator.calls == []
    assert (await _load_ref_checkpoint(task_id))[0] is None


@pytest.mark.parametrize(
    ("mutation", "expected_match"),
    [
        pytest.param("delete_claim", "no longer registered", id="sheet-claim-deleted"),
        pytest.param("replace_bytes", "changed since it was selected", id="sheet-bytes-replaced"),
    ],
)
async def test_execute_reference_video_task_rechecks_sheet_right_before_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str, expected_match: str
):
    """Losing or mutating a selected sheet right before before_submit aborts without checkpoint or spend."""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    task_id = f"task-race-{mutation}"
    await _seed_running_ref_tasks(task_id)
    provider_submissions: list[str] = []

    async def _race_before_submit(**kwargs):
        if mutation == "delete_claim":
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

    generator = _RefVideoGenerator(proj_dir, on_generate=_race_before_submit)
    _wire_context(monkeypatch, generator)

    with pytest.raises(ValueError, match=expected_match):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {"script_file": "scripts/episode_1.json"}, user_id="u1", task_id=task_id
        )

    assert provider_submissions == []
    assert (await _load_ref_checkpoint(task_id))[0] is None


async def test_execute_reference_video_task_blocks_pending_authoring_before_resolving_lanes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """pending_authoring=True 必须在 resolve_generation_context 之前阻断（seen_lane_requests == []）。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    mutate_script_json(proj_dir, lambda s: s["video_units"][0].__setitem__("pending_authoring", True))
    await _seed_running_ref_tasks("task-pending")
    generator = _RefVideoGenerator(proj_dir)
    seen_lanes: list[dict[str, Any]] = []
    _wire_context(monkeypatch, generator, seen_lane_requests=seen_lanes)

    with pytest.raises(ConflictError) as excinfo:
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-pending"
        )

    assert excinfo.value.key == "script_prompt_pending"
    assert excinfo.value.params == {"segment_id": "E1U1"}
    assert encode_task_failure_message(excinfo.value) == '[script_prompt_pending] {"segment_id": "E1U1"}'
    assert seen_lanes == []
    assert generator.calls == []
    assert (await _load_ref_checkpoint("task-pending"))[0] is None


async def test_execute_reference_video_task_requests_planned_tier_regardless_of_current_tts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """use_tts 项目已有更长旁白配音时仍按剧本计划时长取档，只声明 video lane，不记录 narration 检查点。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    mutate_project_json(
        proj_dir,
        lambda p: p.update(
            narration_delivery="use_tts", audio_backend="dashscope/actual-tts", narration_voice="Cherry"
        ),
    )

    def _update_unit(script: dict) -> None:
        u = script["video_units"][0]
        u["text"] = "镜头1：海面\n{旁白正文。}"
        u["duration_seconds"] = 5
        u.setdefault("generated_assets", {})["narration_audio"] = "audio/segment_E1U1.wav"

    mutate_script_json(proj_dir, _update_unit)
    tts_audio = proj_dir / "audio" / "segment_E1U1.wav"
    tts_audio.parent.mkdir()
    tts_audio.write_bytes(wav_bytes(9.5))

    generator = _RefVideoGenerator(proj_dir)
    seen_lanes: list[dict[str, Any]] = []
    _wire_context(
        monkeypatch,
        generator,
        backend_name="openai",
        backend_model="sora-2",
        max_refs=9,
        supported_durations=(4, 8, 12),
        seen_lane_requests=seen_lanes,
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

    assert generator.calls[0]["duration_seconds"] == 8
    raw_checkpoint, _ = await _load_ref_checkpoint("task-planned-tier")
    assert raw_checkpoint is not None
    checkpoint = ReferenceSubmissionCheckpoint.from_dict(raw_checkpoint)
    assert checkpoint.duration_seconds == 8
    assert "narration" not in raw_checkpoint
    assert all(media.source_locator != "audio/segment_E1U1.wav" for media in checkpoint.media)
    assert [request["audio"] for request in seen_lanes] == [None]


@pytest.mark.parametrize(
    ("unit_duration", "supported_durations", "expected_duration", "registry_provider_id", "backend_model"),
    [
        pytest.param(5, (4, 8, 12), 8, "openai", "sora-2", id="rounded-duration"),
        pytest.param(3, (3, 8, 12), 3, "ark-agent-plan", "doubao-seedance-1-5-pro-251215", id="unchanged-with-alias"),
    ],
)
async def test_execute_reference_video_task_freezes_duration_and_identity_at_submit_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unit_duration: int,
    supported_durations: tuple[int, ...],
    expected_duration: int,
    registry_provider_id: str,
    backend_model: str,
):
    """checkpoint 在 before_submit 时原子冻结实际申请秒数与 registry/backend 身份，不修改入队 payload。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch)
    mutate_script_json(proj_dir, lambda s: s["video_units"][0].__setitem__("duration_seconds", unit_duration))
    task_id = f"task-freeze-{unit_duration}"
    await _seed_running_ref_tasks(task_id)
    events: list[str] = []

    async def _gen_checking_order(**kwargs):
        assert (await _load_ref_checkpoint(task_id))[0] is None
        await kwargs["before_submit"]()
        assert (await _load_ref_checkpoint(task_id))[0] is not None
        events.extend(["checkpoint", "provider_submit"])
        out = proj_dir / "reference_videos" / "E1U1.mp4"
        await write_backend_output(out, b"\x00")
        return out, 1, None, None

    generator = _RefVideoGenerator(proj_dir, on_generate=_gen_checking_order)
    _wire_context(
        monkeypatch,
        generator,
        backend_name="ark" if registry_provider_id == "ark-agent-plan" else "openai",
        registry_provider_id=registry_provider_id,
        backend_model=backend_model,
        max_refs=9,
        supported_durations=supported_durations,
    )

    payload = {"script_file": "scripts/episode_1.json"}
    await rvt.execute_reference_video_task("demo", "E1U1", payload, user_id="u1", task_id=task_id)

    raw, provider_id = await _load_ref_checkpoint(task_id)
    assert raw is not None
    checkpoint = ReferenceSubmissionCheckpoint.from_json(raw)
    assert provider_id == registry_provider_id
    assert checkpoint.provider_id == registry_provider_id
    assert checkpoint.provider_model_id == backend_model
    assert checkpoint.backend_model_id == backend_model
    assert checkpoint.generation_type == "r2v"
    assert checkpoint.duration_seconds == expected_duration
    assert payload == {"script_file": "scripts/episode_1.json"}
    assert events == ["checkpoint", "provider_submit"]


async def test_execute_reference_video_task_stages_actual_request_and_cleans_up_on_cancel_or_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """暂存按实发字节建检查点、忽略陈旧 payload（含 duration_seconds=999）、并在取消/检查点失败时回收暂存目录。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch, thumb=False)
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

    async def _gen_recording(**kwargs):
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

    generator = _RefVideoGenerator(proj_dir, on_generate=_gen_recording)
    _wire_context(monkeypatch, generator, supported_durations=(3, 8, 12))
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
            "prompt": "stale enqueue prompt",
            "duration_seconds": 999,
            "video_provider_r2v": "stale/model",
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
    assert checkpoint.duration_seconds == 3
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

    # Cancel after staging cleans up staged media.
    async def _cancel_after_staging(**_kwargs):
        assert await asyncio.to_thread((proj_dir / ".arcreel" / "tasks" / "task-cancel" / "provider_media").is_dir)
        raise asyncio.CancelledError

    generator._on_generate = _cancel_after_staging
    with pytest.raises(asyncio.CancelledError):
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-cancel"
        )
    assert not (proj_dir / ".arcreel" / "tasks" / "task-cancel" / "provider_media").exists()

    # Cancel mid-staging cleans up staged media.
    real_stage_provider_media = rvt.stage_provider_media
    staging_started = threading.Event()
    release_staging = threading.Event()
    staging_finished = threading.Event()

    def _delayed_stage(*args, **kwargs):
        try:
            staged = real_stage_provider_media(*args, **kwargs)
            staging_started.set()
            release_staging.wait(timeout=5)
            return staged
        finally:
            staging_finished.set()

    monkeypatch.setattr(rvt, "stage_provider_media", _delayed_stage)
    staging_task = asyncio.create_task(
        rvt.execute_reference_video_task(
            "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-cancel-during-staging"
        )
    )
    assert await asyncio.to_thread(staging_started.wait, 5)
    staging_task.cancel()
    release_staging.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(staging_task, timeout=5)
    assert await asyncio.to_thread(staging_finished.wait, 5)
    assert not (proj_dir / ".arcreel" / "tasks" / "task-cancel-during-staging" / "provider_media").exists()
    monkeypatch.setattr(rvt, "stage_provider_media", real_stage_provider_media)

    # Checkpoint construction failure aborts before provider submit and cleans up staged media.
    async def _invoke_rejected_checkpoint(**kwargs):
        assert await asyncio.to_thread(
            (proj_dir / ".arcreel" / "tasks" / "task-checkpoint-failure" / "provider_media").is_dir
        )
        await kwargs["before_submit"]()
        raise AssertionError("provider submit must not run after checkpoint construction fails")

    generator._on_generate = _invoke_rejected_checkpoint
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


async def test_selected_provider_assets_reach_request_and_checkpoint_without_changing_the_artifact_basis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """可用关联以素材引用发出：与实发参考图同序，记进检查点与版本元数据；产物时效依据不变。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch, thumb=False)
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

    async def _gen_capture(**kwargs):
        submitted[kwargs["task_id"]] = {**kwargs, "metadata": await kwargs["before_submit"]()}
        out = proj_dir / "reference_videos" / "E1U1.mp4"
        await write_backend_output(out, b"paid-video")
        return out, 1, None, None

    generator = _RefVideoGenerator(proj_dir, on_generate=_gen_capture, on_choose_assets=_choose)
    _wire_context(monkeypatch, generator)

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
    raw_plain, _ = await _load_ref_checkpoint("task-plain")
    raw_asset, _ = await _load_ref_checkpoint("task-asset")
    assert raw_plain is not None
    assert raw_asset is not None
    plain = ReferenceSubmissionCheckpoint.from_json(raw_plain)
    asset = ReferenceSubmissionCheckpoint.from_json(raw_asset)
    assert [s.sha256 for s in seen_sources[-1]] == [m.sha256 for m in asset.media if m.role == "reference_image"]
    assert submitted["task-plain"]["reference_image_asset_uris"] is None
    assert submitted["task-asset"]["reference_image_asset_uris"] == ["asset://asset-zhang-1", None]
    assert len(submitted["task-asset"]["reference_images"]) == 2
    assert [ref.to_dict() for ref in asset.provider_asset_references] == [
        {"media_index": 0, "content_version_id": "cv-zhang-1", "asset_uri": "asset://asset-zhang-1"}
    ]
    assert submitted["task-asset"]["metadata"]["execution_provider_asset_references"] == [
        {"media_index": 0, "content_version_id": "cv-zhang-1", "asset_uri": "asset://asset-zhang-1"}
    ]
    assert plain.provider_asset_references == ()
    assert asset.request_digest != plain.request_digest
    assert asset.artifact_currency is not None
    assert plain.artifact_currency is not None
    assert asset.artifact_currency.video_basis == plain.artifact_currency.video_basis
    assert asset.visual_basis_digest == plain.visual_basis_digest


@pytest.mark.parametrize("unusable_from_call", [1, 2], ids=["at-projection", "after-staging"])
async def test_unusable_provider_asset_link_fails_before_submission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unusable_from_call: int
):
    """适用关联尚在入库：投影或暂存复核任一处拦截均不提交、不留暂存与检查点，并给出中文提示。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch, thumb=False)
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

    generator = _RefVideoGenerator(proj_dir, on_choose_assets=_choose)
    _wire_context(monkeypatch, generator)

    with pytest.raises(expected_error) as excinfo:
        await rvt.execute_reference_video_task(
            "demo", "E1U1", {}, script_file="scripts/episode_1.json", user_id="u1", task_id="task-wait"
        )

    assert calls == unusable_from_call
    assert excinfo.value.code == "provider_asset_link_processing"
    assert generator.calls == []
    assert (await _load_ref_checkpoint("task-wait"))[0] is None
    assert not (proj_dir / ".arcreel" / "tasks" / "task-wait" / "provider_media").exists()
    rendered = render_failure(encode_task_failure_message(excinfo.value), _, make_display_names())
    assert rendered is not None
    assert "图片1（张三）" in rendered
    assert "解除关联" in rendered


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
    """普通图片被拒时点名资产图并提示上传到素材库；以素材发出的被拒不提示上传；不能确定时不点名。"""
    _pm, proj_dir = _setup_real_project(tmp_path, monkeypatch, thumb=False)
    await _seed_running_ref_tasks("task-rejected")

    async def _rejected(**kwargs):
        await kwargs["before_submit"]()
        raise ProviderInputImageRejectedError(
            provider_code="InputImageSensitiveContentDetected.PrivacyInformation",
            provider_reason="input image may contain a real person",
            reference_index=reference_index,
            code=InputImageRejectionCode[code_name],
        )

    generator = _RefVideoGenerator(proj_dir, on_generate=_rejected)
    _wire_context(monkeypatch, generator)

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
