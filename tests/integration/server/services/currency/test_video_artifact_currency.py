import asyncio
import threading
from contextlib import asynccontextmanager, contextmanager, suppress
from copy import deepcopy
from pathlib import Path

import pytest

from lib.artifacts.artifact_manifest import (
    ArtifactBasisDescriptor,
    ArtifactKey,
    ArtifactManifest,
    ArtifactManifestEntry,
    ProjectArtifactManifestAdapter,
    compose_video_artifact_basis,
)
from lib.artifacts.version_manager import PaidVersionCommit, VersionManager
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.artifacts.visual_artifact_provenance import (
    build_reference_video_artifact_visual_basis,
    build_storyboard_video_artifact_visual_basis,
)
from lib.project.project_manager import ProjectManager
from lib.script.reference_video.request_projection import (
    FilesystemReferenceAssets,
    clamp_reference_assets,
    hydrate_reference_assets,
    resolve_reference_assets,
    unit_reference_declarations,
)
from lib.speech.narration_delivery import build_narration_audio_basis
from lib.speech.speech_artifact_provenance import (
    build_video_duration_basis,
    build_video_speech_basis,
    project_character_voice_evidence,
)
from lib.speech.speech_composition import admit_script_unit
from server.services.currency import video_artifact_currency
from server.services.currency.video_artifact_currency import (
    VideoArtifactCommitter,
    build_current_video_artifact_basis,
    complete_video_artifact_commit,
    finalize_selected_video_result,
)
from tests.factories import make_video_artifact_currency_facts as _currency


class _StubCommitter:
    def __init__(self, outcome: PaidVersionCommit, *, compensate_result: bool = True) -> None:
        self.outcome = outcome
        self._compensate_result = compensate_result
        self.released = 0
        self.compensated = 0

    async def release_admission_guard(self) -> None:
        self.released += 1

    def compensate_selection(self) -> bool:
        self.compensated += 1
        return self._compensate_result


def _nonselected_video(tmp_path: Path) -> tuple[VersionManager, int, _StubCommitter]:
    project_path = tmp_path / "demo"
    paid = project_path / "paid.mp4"
    paid.parent.mkdir(parents=True)
    paid.write_bytes(b"paid")
    versions = VersionManager(project_path)
    version = versions.add_version("videos", "E1S01", "p", source_file=paid)
    committer = _StubCommitter(PaidVersionCommit(version=version, selected=False))
    return versions, version, committer


async def test_shared_video_completion_returns_nonselected_paid_history_without_finalizing(tmp_path: Path) -> None:
    versions, version, committer = _nonselected_video(tmp_path)
    finalize_called = False
    completed_count = 0

    async def _finalize() -> dict[str, object]:
        nonlocal finalize_called
        finalize_called = True
        return {}

    def _completed() -> None:
        nonlocal completed_count
        completed_count += 1

    result = await complete_video_artifact_commit(
        committer=committer,
        versions=versions,
        resource_type="videos",
        resource_id="E1S01",
        version=version,
        video_uri="provider://paid",
        finalize=_finalize,
        on_completed=_completed,
    )

    assert result["selected_current"] is False
    assert (versions.project_path / str(result["file_path"])).read_bytes() == b"paid"
    assert "warnings" not in result
    assert finalize_called is False
    assert completed_count == 1
    assert committer.released == 1


async def test_a_storyboard_video_kept_only_in_history_still_carries_its_warnings(tmp_path: Path) -> None:
    """这一格是「付费成片进了历史但没被选中」，提示照样要跟着走，否则只有被选中的那一次说得出。"""
    versions, version, committer = _nonselected_video(tmp_path)
    warning = {"key": "comfyui_multiple_outputs", "params": {"count": 2, "filename": "final.mp4"}}

    async def _noop_finalize() -> dict[str, object]:
        return {}

    result = await complete_video_artifact_commit(
        committer=committer,
        versions=versions,
        resource_type="videos",
        resource_id="E1S01",
        version=version,
        video_uri="provider://paid",
        finalize=_noop_finalize,
        warnings=[warning],
    )

    assert result["warnings"] == [warning]


def _staged_video(tmp_path: Path) -> tuple[VersionManager, VideoArtifactCommitter, Path]:
    pm = ProjectManager(tmp_path)
    project_path = pm.projects_dir / "demo"
    project_path.mkdir(parents=True)
    versions = VersionManager(project_path)
    committer = VideoArtifactCommitter(
        project_manager=pm,
        project_name="demo",
        project_path=project_path,
        versions=versions,
        resource_type="videos",
        resource_id="E1S01",
        prompt="p",
    )
    staged = project_path / "staged.mp4"
    staged.write_bytes(b"paid-video")
    return versions, committer, staged


async def test_video_admission_guard_spans_selection_and_finalize(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard_active = False
    guard_calls: list[dict[str, str]] = []

    @asynccontextmanager
    async def _guard(**identity: str):
        nonlocal guard_active
        guard_calls.append(identity)
        guard_active = True
        try:
            yield
        finally:
            guard_active = False

    monkeypatch.setattr(video_artifact_currency, "generation_admission_lock", _guard)
    versions, committer, staged = _staged_video(tmp_path)
    await committer.prepare_selection(
        staged,
        8,
        {
            "execution_script_file": "episode_1.json",
        },
    )
    assert guard_active
    committer.outcome = PaidVersionCommit(version=1, selected=True)

    async def _finalize() -> dict[str, object]:
        assert guard_active
        return {"version": 1, "selected_current": True}

    result = await complete_video_artifact_commit(
        committer=committer,
        versions=versions,
        resource_type="videos",
        resource_id="E1S01",
        version=1,
        video_uri="provider://video",
        finalize=_finalize,
    )

    assert result["selected_current"] is True
    assert guard_calls == [{"project_name": "demo", "resource_id": "E1S01"}]
    assert not guard_active


async def test_paid_video_guard_acquisition_defers_cancellation_until_the_guard_is_held(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    acquire_started = asyncio.Event()
    allow_acquire = asyncio.Event()
    guard_active = False

    @asynccontextmanager
    async def _guard(**_identity: str):
        nonlocal guard_active
        acquire_started.set()
        await allow_acquire.wait()
        guard_active = True
        try:
            yield
        finally:
            guard_active = False

    monkeypatch.setattr(video_artifact_currency, "generation_admission_lock", _guard)
    _, committer, staged = _staged_video(tmp_path)
    prepare = asyncio.create_task(
        committer.prepare_selection(
            staged,
            8,
            {
                "execution_script_file": "episode_1.json",
            },
        )
    )

    await acquire_started.wait()
    prepare.cancel()
    await asyncio.sleep(0)
    cancelled_before_guard = prepare.done()
    allow_acquire.set()
    with suppress(asyncio.CancelledError):
        await prepare

    assert not cancelled_before_guard
    assert guard_active
    await committer.release_admission_guard()
    assert not guard_active


def _select_video_for_compensation(
    project_path: Path, project: dict, script: dict, monkeypatch: pytest.MonkeyPatch
) -> tuple[VideoArtifactCommitter, int, ArtifactManifestEntry]:
    current = project_path / "videos" / "scene_E1S01.mp4"
    current.parent.mkdir(parents=True)
    current.write_bytes(b"old-current")
    thumbnail = project_path / "thumbnails" / "scene_E1S01.jpg"
    thumbnail.parent.mkdir(parents=True)
    thumbnail.write_bytes(b"old-thumbnail")
    staged = current.with_name(".new-paid.mp4")
    staged.write_bytes(b"new-paid")
    versions = VersionManager(project_path)
    old_version = versions.add_version("videos", "E1S01", "old", source_file=current)
    old_basis = ArtifactBasisDescriptor.from_basis(
        compose_video_artifact_basis(
            visual=build_video_duration_basis(1),
            speech=build_video_duration_basis(2),
            duration=build_video_duration_basis(4),
        )
    )
    new_currency = _currency("new", parent_version=old_version)
    new_basis = new_currency.video_descriptor
    adapter = ProjectArtifactManifestAdapter(project_path)
    ArtifactManifest(adapter).register_descriptor(
        ArtifactKey.episode_video(1, "E1S01"),
        artifact_path="videos/scene_E1S01.mp4",
        basis=old_basis,
    )
    old_entry = adapter.get_entry(ArtifactKey.episode_video(1, "E1S01"))
    assert old_entry is not None
    assert old_entry.content is not None
    assert old_entry.basis_digest == old_basis.digest

    class _PM:
        @contextmanager
        def locked_project_script_snapshot(self, *_args):
            yield project, script

        @contextmanager
        def locked_episode_script(self, _name, resolve_script_file, **kwargs):
            resolve_script_file(project)
            yield script
            if callback := kwargs.get("on_commit"):
                callback(project_path / "scripts" / "episode_1.json")

        @staticmethod
        def update_scene_status(item):
            item["generated_assets"]["status"] = "completed"

    monkeypatch.setattr(video_artifact_currency, "build_current_video_artifact_basis", lambda **_kwargs: new_basis)
    committer = VideoArtifactCommitter(
        project_manager=_PM(),
        project_name="demo",
        project_path=project_path,
        versions=versions,
        resource_type="videos",
        resource_id="E1S01",
        prompt="new",
    )
    metadata = {
        "artifact_video_currency": new_currency.to_dict(),
        "execution_script_file": "episode_1.json",
    }

    assert committer(staged, current, 8, metadata).selected is True
    thumbnail.write_bytes(b"new-thumbnail")
    return committer, old_version, old_entry


@pytest.mark.parametrize("script_change", ["none", "rebound", "removed", "legacy", "rollback-failure"])
def test_selected_video_compensation_preserves_state_and_reports_rollback_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script_change: str,
) -> None:
    compensation_guard_entries = 0

    @contextmanager
    def _compensation_guard(**identity: str):
        nonlocal compensation_guard_entries
        assert identity == {
            "project_name": "demo",
            "resource_id": "E1S01",
        }
        compensation_guard_entries += 1
        yield

    monkeypatch.setattr(
        video_artifact_currency,
        "generation_admission_lock_sync",
        _compensation_guard,
        raising=False,
    )
    project_path = tmp_path / "demo"
    script = {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": "E1S01",
                "novel_text": "n",
                "generated_assets": {
                    "video_clip": "videos/old.mp4",
                    "video_uri": "provider://old",
                    "video_thumbnail": "thumbnails/scene_E1S01.jpg",
                    "status": "completed",
                    "unrelated": "keep",
                },
            }
        ],
    }
    project = (
        {} if script_change == "legacy" else {"episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}]}
    )

    committer, old_version, old_entry = _select_video_for_compensation(project_path, project, script, monkeypatch)
    assets = script["segments"][0]["generated_assets"]
    assets.update(
        {
            "video_clip": "videos/scene_E1S01.mp4",
            "video_uri": "provider://new",
            "video_thumbnail": "thumbnails/scene_E1S01.jpg",
            "unrelated": "concurrent",
        }
    )
    if script_change == "rebound":
        project["episodes"][0]["script_file"] = "scripts/rebound_episode_1.json"
    elif script_change == "removed":
        script["segments"].clear()

    if script_change == "rollback-failure":
        original_failure = OSError("restore prior thumbnail failed")
        rollback_failure = OSError("restore selected thumbnail failed")
        failures = iter((original_failure, rollback_failure))

        def _fail_thumbnail_write(*_args, **_kwargs):
            raise next(failures)

        monkeypatch.setattr(video_artifact_currency, "atomic_write_bytes", _fail_thumbnail_write)

        with pytest.raises(RuntimeError, match="rollback was incomplete") as caught:
            committer.compensate_selection()

        assert caught.value.__cause__ is rollback_failure
        assert rollback_failure.__cause__ is original_failure
        return

    assert committer.compensate_selection() is True
    assert compensation_guard_entries == 1

    versions = VersionManager(project_path)
    adapter = ProjectArtifactManifestAdapter(project_path)
    assert (project_path / "videos/scene_E1S01.mp4").read_bytes() == b"old-current"
    assert versions.get_current_version("videos", "E1S01") == old_version
    manifest_entry = adapter.get_entry(ArtifactKey.episode_video(1, "E1S01"))
    assert manifest_entry is not None
    assert manifest_entry == old_entry
    assert manifest_entry.content == old_entry.content
    assert (project_path / "thumbnails/scene_E1S01.jpg").read_bytes() == b"old-thumbnail"
    if script_change in {"none", "legacy"}:
        assert assets == {
            "video_clip": "videos/old.mp4",
            "video_uri": "provider://old",
            "video_thumbnail": "thumbnails/scene_E1S01.jpg",
            "status": "completed",
            "unrelated": "concurrent",
        }
    elif script_change == "removed":
        assert script["segments"] == []


async def test_selected_video_finalize_failure_is_compensated_before_reraising() -> None:
    failure = RuntimeError("finalize failed")
    committer = _StubCommitter(PaidVersionCommit(version=2, selected=True))

    async def _finalize() -> dict[str, object]:
        raise failure

    with pytest.raises(RuntimeError, match="finalize failed") as caught:
        await finalize_selected_video_result(committer=committer, finalize=_finalize)

    assert caught.value is failure
    assert committer.compensated == 1


async def test_cancellation_during_the_completion_callback_keeps_the_finalized_selection(tmp_path: Path) -> None:
    """完成回调在线程里发事件时到达的取消不打断它：回调结算后照常返回，不补偿已定型的选中。"""
    committer = _StubCommitter(PaidVersionCommit(version=2, selected=True))
    notifying = threading.Event()
    release = threading.Event()

    def _on_completed() -> None:
        notifying.set()
        release.wait(5)

    async def _finalize() -> dict[str, object]:
        return {"version": 2, "selected_current": True}

    task = asyncio.create_task(
        complete_video_artifact_commit(
            committer=committer,
            versions=VersionManager(tmp_path / "demo"),
            resource_type="videos",
            resource_id="E1S01",
            version=2,
            video_uri=None,
            finalize=_finalize,
            on_completed=_on_completed,
        )
    )
    try:
        assert await asyncio.to_thread(notifying.wait, 5)
        assert not task.done()
        assert task.cancel()
        await asyncio.sleep(0)
    finally:
        release.set()

    assert await task == {"version": 2, "selected_current": True}
    assert committer.compensated == 0
    assert committer.released == 1


def _storyboard_state(tmp_path: Path) -> tuple[Path, dict, dict, dict[str, object], ArtifactBasisDescriptor]:
    project_path = tmp_path / "demo"
    storyboard = project_path / "storyboards" / "scene_E1S01.png"
    storyboard.parent.mkdir(parents=True)
    storyboard.write_bytes(b"storyboard")
    project = {
        "content_mode": "drama",
        "aspect_ratio": {"videos": "16:9"},
        "characters": {"阿离": {"voice_style": "清亮"}},
    }
    script = {
        "content_mode": "drama",
        "episode": 1,
        "scenes": [
            {
                "scene_id": "E1S01",
                "duration_seconds": 4,
                "video_prompt": '她冲出门 <say who="阿离">快走。</say>',
                "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
            }
        ],
    }
    preparation = admit_script_unit("scenes", script["scenes"][0]).preparation
    visual = build_storyboard_video_artifact_visual_basis(
        resource_id="E1S01",
        visual_prompt=script["scenes"][0]["video_prompt"],
        storyboard_image=storyboard,
        end_frame_image=None,
        aspect_ratio="16:9",
    )
    speech = build_video_speech_basis(
        preparation,
        voices=project_character_voice_evidence(
            preparation,
            characters=project["characters"],
            voice_style_speakers=("阿离",),
        ),
    )
    duration = build_video_duration_basis(4)
    currency = VideoArtifactCurrencyFacts(
        episode=1,
        request_duration_seconds=4,
        visual_basis=visual,
        speech_basis=speech,
        duration_basis=duration,
        video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
        voice_style_speakers=("阿离",),
        duration_tiers=(4, 8),
        reference_image_limit=None,
        parent_version=0,
    )
    metadata: dict[str, object] = {
        "artifact_video_currency": currency.to_dict(),
        "execution_script_file": "episode_1.json",
        "execution_provider_media": [],
    }
    return project_path, project, script, metadata, currency.video_descriptor


def test_storyboard_current_basis_tracks_speech_and_ignores_provider_metadata(tmp_path: Path) -> None:
    project_path, project, script, metadata, expected = _storyboard_state(tmp_path)

    assert (
        build_current_video_artifact_basis(
            project_path=project_path,
            project=project,
            script=script,
            resource_type="videos",
            resource_id="E1S01",
            version_metadata={**metadata, "execution_provider_id": "changed-provider"},
        )
        == expected
    )

    changed_project = deepcopy(project)
    changed_project["characters"]["阿离"]["voice_style"] = "低沉"
    assert (
        build_current_video_artifact_basis(
            project_path=project_path,
            project=changed_project,
            script=script,
            resource_type="videos",
            resource_id="E1S01",
            version_metadata=metadata,
        )
        != expected
    )


def test_current_video_basis_rejects_an_episode_rebound_to_another_script(tmp_path: Path) -> None:
    project_path, project, script, metadata, _ = _storyboard_state(tmp_path)
    project["episodes"] = [{"episode": 1, "script_file": "scripts/rebound_episode_1.json"}]

    assert (
        build_current_video_artifact_basis(
            project_path=project_path,
            project=project,
            script=script,
            resource_type="videos",
            resource_id="E1S01",
            version_metadata=metadata,
        )
        is None
    )


def test_video_currency_duration_tracks_only_the_planned_tier(tmp_path: Path) -> None:
    """时长档位基准只取剧本计划时长：项目的旁白交付方式与已有旁白配音都不改变视频时效。"""
    project_path, project, _script, metadata, _ = _storyboard_state(tmp_path)
    project["content_mode"] = "narration"
    project["characters"] = {}
    script = {
        "content_mode": "narration",
        "episode": 1,
        "segments": [
            {
                "segment_id": "E1S01",
                "duration_seconds": 4,
                "novel_text": "风吹过旷野。",
                "video_prompt": "荒野长风",
                "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
            }
        ],
    }
    metadata["artifact_video_currency"] = _currency("narration", request_duration=8, duration_tiers=(4, 8)).to_dict()

    def _basis(current_project: dict, current_script: dict) -> ArtifactBasisDescriptor | None:
        return build_current_video_artifact_basis(
            project_path=project_path,
            project=current_project,
            script=current_script,
            resource_type="videos",
            resource_id="E1S01",
            version_metadata=metadata,
        )

    post_production = {**project, "narration_delivery": "post_production"}
    use_tts = {**project, "narration_delivery": "use_tts"}
    without_tts = _basis(post_production, script)

    audio = project_path / "audio" / "segment_E1S01.wav"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"audio")
    preparation = admit_script_unit("segments", script["segments"][0]).preparation
    descriptor = ArtifactBasisDescriptor.from_basis(build_narration_audio_basis(preparation))
    VersionManager(project_path).add_version(
        "audio",
        "E1S01",
        "wind",
        source_file=audio,
        artifact_audio_basis=descriptor.to_dict(),
        tts_actual_duration_seconds=7.0,
    )
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register_descriptor(
        ArtifactKey.episode_audio(1, "E1S01"),
        artifact_path="audio/segment_E1S01.wav",
        basis=descriptor,
    )
    longer_plan = deepcopy(script)
    longer_plan["segments"][0]["duration_seconds"] = 8
    beyond_tiers = deepcopy(script)
    beyond_tiers["segments"][0]["duration_seconds"] = 12

    assert without_tts is not None
    assert _basis(use_tts, script) == without_tts
    assert _basis(post_production, script) == without_tts
    longer_basis = _basis(use_tts, longer_plan)
    assert longer_basis is not None
    assert longer_basis != without_tts
    assert _basis(use_tts, beyond_tiers) is None


def _reference_video_state(tmp_path: Path) -> tuple[Path, dict, dict, dict[str, object], ArtifactBasisDescriptor]:
    """一个已用参考音频生成过的参考生视频片段，连同它冻结下来的执行事实。"""

    project_path = tmp_path / "demo"
    sheet = project_path / "characters" / "阿离.png"
    sheet.parent.mkdir(parents=True)
    sheet.write_bytes(b"sheet")
    audio = project_path / "characters" / "refs_audio" / "阿离.wav"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"RIFF")
    project = {
        "content_mode": "drama",
        "generation_mode": "reference_video",
        "aspect_ratio": {"videos": "9:16"},
        "character_voice_binding": "reference_audio",
        "characters": {
            "阿离": {
                "voice_style": "清亮",
                "character_sheet": "characters/阿离.png",
                "reference_audio": "characters/refs_audio/阿离.wav",
            }
        },
    }
    unit = {
        "unit_id": "E1U1",
        "duration_seconds": 4,
        "text": '@[阿离] 冲出门。\n<say who="阿离">快走。</say>',
        "generated_assets": {"video_clip": "reference_videos/E1U1.mp4", "status": "completed"},
    }
    script = {"content_mode": "drama", "episode": 1, "video_units": [unit]}

    preparation = admit_script_unit("video_units", unit).preparation
    declared = unit_reference_declarations(project, unit)
    hydration = hydrate_reference_assets(
        declared, resolve_reference_assets(project, project_path, unit), FilesystemReferenceAssets(project_path)
    )
    visual = build_reference_video_artifact_visual_basis(
        unit=unit,
        request_assets=clamp_reference_assets(hydration.available, None),
        style=None,
        aspect_ratio="9:16",
    )
    speech = build_video_speech_basis(
        preparation,
        voices=project_character_voice_evidence(
            preparation,
            characters=project["characters"],
            voice_style_speakers=("阿离",),
            reference_audio_paths={"阿离": audio},
        ),
    )
    duration = build_video_duration_basis(4)
    currency = VideoArtifactCurrencyFacts(
        episode=1,
        request_duration_seconds=4,
        visual_basis=visual,
        speech_basis=speech,
        duration_basis=duration,
        video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
        voice_style_speakers=("阿离",),
        duration_tiers=(4, 8),
        reference_image_limit=None,
        parent_version=0,
    )
    metadata: dict[str, object] = {
        "artifact_video_currency": currency.to_dict(),
        "execution_script_file": "episode_1.json",
        "execution_provider_media": [
            {
                "role": "reference_audio",
                "logical_type": "speaker",
                "logical_name": "阿离",
                "staged_locator": "characters/refs_audio/阿离.wav",
            }
        ],
    }
    return project_path, project, script, metadata, currency.video_descriptor


def _reference_video_basis(project_path: Path, project: dict, script: dict, metadata: dict[str, object]):
    return build_current_video_artifact_basis(
        project_path=project_path,
        project=project,
        script=script,
        resource_type="reference_videos",
        resource_id="E1U1",
        version_metadata=metadata,
    )


def test_switching_to_prompt_voice_binding_makes_a_reference_video_stale(tmp_path: Path) -> None:
    """声音绑定方式属于交付内容：切回提示词软约束后，挂过参考音频的成片不再对得上当前设置。"""
    project_path, project, script, metadata, expected = _reference_video_state(tmp_path)
    before = _reference_video_basis(project_path, project, script, metadata)
    assert before == expected
    assert _reference_video_basis(project_path, deepcopy(project), script, metadata) == expected

    switched = deepcopy(project)
    switched["character_voice_binding"] = "prompt"
    assert _reference_video_basis(project_path, switched, script, metadata) != before

    absent = deepcopy(project)
    del absent["character_voice_binding"]
    assert _reference_video_basis(project_path, absent, script, metadata) != before


def test_reference_video_planner_and_currency_cache_reuses_resolver_and_matches_uncached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Planner 与 shot_currency 复用 ReferenceExpansionCache 与 MemoizedReferenceAssets，且与无缓存逐条计算完全一致。"""
    import json

    from lib.artifacts.artifact_activation import (
        ArtifactCurrencyResolver,
        TargetStatePlanner,
        activate_artifact_target_state,
    )
    from lib.artifacts.media_artifact_currency import (
        VideoExecutionShape,
        project_video_basis_components,
    )
    from lib.project.asset_views import AssetViewTarget
    from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
    from lib.project.resource_paths import resource_relative_path
    from lib.references import reference_catalog as ref_cat_mod
    from lib.script.reference_video import reference_assets as ref_assets_mod
    from lib.script.reference_video.artifact_selection import CurrentReferenceAssets
    from lib.script.reference_video.execution_checkpoint import CURRENCY_CHECKPOINT_SCHEMA_VERSIONS
    from lib.script.reference_video.reference_assets import (
        MemoizedReferenceAssets,
        ReferenceExpansionCache,
    )
    from server.services.currency.shot_currency import episode_shot_status

    pm = ProjectManager(tmp_path / "projects")
    pdir = pm.create_project("demo")
    characters: dict[str, dict[str, object]] = {}
    for idx in range(15):
        cname = f"Char{idx:02d}"
        sheet_rel = resource_relative_path("characters", cname)
        sheet_path = pdir / sheet_rel
        sheet_path.parent.mkdir(parents=True, exist_ok=True)
        sheet_path.write_bytes(f"sheet-{cname}".encode())
        entry: dict[str, object] = {"description": f"Character {cname}", "character_sheet": sheet_rel}
        if idx < 8:
            side_rel = AssetViewTarget("character", cname, None, "side").path
            side_path = pdir / side_rel
            side_path.parent.mkdir(parents=True, exist_ok=True)
            side_path.write_bytes(f"side-{cname}".encode())
            entry["views"] = {"side": side_rel}
        characters[cname] = entry

    project = pm.load_project("demo")
    project.update(
        {
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "generation_mode": "reference_video",
            "content_mode": "narration",
            "style": "cinematic",
            "default_duration": 5,
            "characters": characters,
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "scripts/episode_1.json"}],
        }
    )
    (pdir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    # Register sheets and views for Char00..Char07 first; then add an unregistered view on Char08.
    activate_artifact_target_state(pdir, bump_schema=False)
    unreg_rel = AssetViewTarget("character", "Char08", None, "side").path
    unreg_path = pdir / unreg_rel
    unreg_path.parent.mkdir(parents=True, exist_ok=True)
    unreg_path.write_bytes(b"unregistered-side-view")
    project["characters"]["Char08"]["views"] = {"side": unreg_rel}
    (pdir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    units: list[dict[str, object]] = []
    for i in range(1, 26):
        uid = f"E1U{i:03d}"
        if i == 1:
            # Explicit unregistered view: CurrentReferenceAssets must fall back to Char08's front sheet.
            text = "@[Char08] turns around"
            ref_views: dict[str, list[str]] = {"Char08": ["side"]}
        elif i <= 15:
            cname = f"Char{(i - 2) % 8:02d}"
            text = f"@[{cname}] steps forward in {uid}"
            ref_views = {cname: ["side"]}
        else:
            cname = f"Char{9 + (i % 6):02d}"
            text = f"@[{cname}] observes in {uid}"
            ref_views = {}
        units.append(
            {
                "unit_id": uid,
                "text": text,
                "narration_text": f"Narration {uid}",
                "duration_seconds": 5,
                "reference_views": ref_views,
                "generated_assets": {"video_clip": f"reference_videos/{uid}.mp4", "status": "done"},
            }
        )
    script = {"episode": 1, "title": "Ep1", "content_mode": "narration", "video_units": units}
    scripts_dir = pdir / "scripts"
    scripts_dir.mkdir(exist_ok=True)
    (scripts_dir / "episode_1.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    shape = VideoExecutionShape(
        voice_style_speakers=(),
        reference_audio_speakers=(),
        reference_image_limit=None,
        duration_tiers=(5,),
    )
    versions = VersionManager(pdir)
    shared_expansion = ReferenceExpansionCache(project, pdir)
    shared_resolver = ArtifactCurrencyResolver(pdir)
    shared_current = MemoizedReferenceAssets(CurrentReferenceAssets(pdir, project, resolver=shared_resolver))
    shared_fs = MemoizedReferenceAssets(FilesystemReferenceAssets(pdir))

    with shared_resolver.batch_inspect():
        for unit in units:
            uid = str(unit["unit_id"])
            vid_path = pdir / "reference_videos" / f"{uid}.mp4"
            vid_path.parent.mkdir(parents=True, exist_ok=True)
            vid_path.write_bytes(f"video-{uid}".encode())

            uncached = project_video_basis_components(
                project_path=pdir,
                project=project,
                item=unit,
                skeleton_kind="video_units",
                resource_type="reference_videos",
                resource_id=uid,
                shape=shape,
                record_gaps=True,
            )
            has_views = bool(unit.get("reference_views"))
            cached = project_video_basis_components(
                project_path=pdir,
                project=project,
                item=unit,
                skeleton_kind="video_units",
                resource_type="reference_videos",
                resource_id=uid,
                shape=shape,
                record_gaps=True,
                expansion=shared_expansion,
                availability=shared_current if has_views else shared_fs,
            )
            assert cached.compose().digest == uncached.compose().digest
            assert cached.visual.digest == uncached.visual.digest

            facts = VideoArtifactCurrencyFacts(
                episode=1,
                request_duration_seconds=5,
                visual_basis=uncached.visual,
                speech_basis=uncached.speech,
                duration_basis=uncached.duration,
                video_basis=uncached.compose(),
                voice_style_speakers=(),
                duration_tiers=(5,),
                reference_image_limit=None,
                parent_version=0,
            )
            versions.add_version(
                "reference_videos",
                uid,
                str(unit["text"]),
                source_file=vid_path,
                execution_checkpoint_schema_version=max(CURRENCY_CHECKPOINT_SCHEMA_VERSIONS),
                execution_duration_seconds=5,
                execution_request_digest="b" * 64,
                execution_script_file="scripts/episode_1.json",
                execution_provider_media=[],
                artifact_video_currency=facts.to_dict(),
            )

    activate_artifact_target_state(pdir, bump_schema=False)

    counts = {"resolver": 0, "catalog": 0}
    orig_resolver_init = ArtifactCurrencyResolver.__init__
    orig_build_catalog = ref_cat_mod.build_reference_catalog

    def _count_resolver(self: object, *a: object, **kw: object) -> None:
        counts["resolver"] += 1
        orig_resolver_init(self, *a, **kw)  # type: ignore[arg-type]

    def _count_catalog(*a: object, **kw: object) -> object:
        counts["catalog"] += 1
        return orig_build_catalog(*a, **kw)

    monkeypatch.setattr(ArtifactCurrencyResolver, "__init__", _count_resolver)
    monkeypatch.setattr(ref_cat_mod, "build_reference_catalog", _count_catalog)
    monkeypatch.setattr(ref_assets_mod, "build_reference_catalog", _count_catalog)

    # 1. TargetStatePlanner.plan() reuses 1 resolver + 1 catalog build across all 25 units.
    plan = TargetStatePlanner(pdir).plan()
    assert len(plan.entries) >= 25
    assert counts["resolver"] == 1
    assert counts["catalog"] == 1

    # 2. episode_shot_status() reuses 1 resolver + 1 catalog build across all 25 units.
    from lib.artifacts.artifact_manifest import ArtifactStatus

    counts["resolver"] = 0
    counts["catalog"] = 0
    statuses = episode_shot_status(pm, "demo", 1)
    assert statuses is not None
    shots = statuses["shots"]
    assert len(shots) == 25
    # E1U001 was built before Char08/side was registered in the manifest (fell back to front sheet),
    # so once activate_artifact_target_state registers Char08/side, E1U001 becomes STALE while E1U002..E1U025 are CURRENT.
    assert shots["E1U001"]["video_status"] == ArtifactStatus.STALE
    assert all(shots[f"E1U{i:03d}"]["video_status"] == ArtifactStatus.CURRENT for i in range(2, 26))
    assert counts["resolver"] == 1
    assert counts["catalog"] == 1
