"""execute_tts_task 集成测试：使用真实 ProjectManager、VersionManager 与 ArtifactManifest，仅在合成边界打桩。"""

import asyncio
import copy
import json
import math
import re
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_activation import activate_artifact_target_state
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifest,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.version_manager import PaidVersionCommit, VersionManager
from lib.config.resolver import ProviderModel
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.generation.generation_queue import DispatchProviderChanged
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.script.script_editor import resolve_items
from lib.speech.narration_config import NarrationConfigError
from lib.speech.narration_delivery import (
    build_narration_audio_basis,
    register_narration_audio_transactionally,
)
from lib.speech.speech_composition import admit_script_unit
from server.services.tasks import generation_context, generation_tasks
from server.services.tasks.generation_context import AudioLaneResult, GenerationContext
from tests.fakes import (
    bind_session_factory,
    use_generation_context,
    use_project_manager,
    write_backend_output,
)
from tests.http_capture import capture_http


def _audio_ctx(
    generator,
    *,
    configured_model="qwen3-tts-flash",
    backend_model="qwen3-tts-flash",
):
    """把 audio lane 解析产物拼成 GenerationContext，替换 resolve_generation_context 单点。"""
    ctx = GenerationContext(
        generator=generator,
        audio_lane=AudioLaneResult(
            provider_model=ProviderModel("dashscope", configured_model),
            backend_name="dashscope",
            backend_model=backend_model,
            voices=(),
        ),
    )

    async def _resolve(*args, **kwargs):
        assert kwargs.get("audio") is not None
        assert kwargs.get("image") is None
        assert kwargs.get("video") is None
        return ctx

    return _resolve


class _StubAudioGenerator:
    """Thin synthesis stub that delegates all version history, selection, and rollback to real VersionManager."""

    def __init__(self, project_path: Path):
        self.project_path = project_path
        self.versions = VersionManager(project_path)
        self.audio_calls: list[dict[str, Any]] = []

    async def generate_audio_async(self, **kwargs: Any) -> tuple[Path, int]:
        if before_submit := kwargs.get("before_submit"):
            await before_submit()
        self.audio_calls.append(kwargs)
        output = self.project_path / "audio" / f"segment_{kwargs['resource_id']}.wav"
        await asyncio.to_thread(output.parent.mkdir, parents=True, exist_ok=True)
        staged = output.with_name(f".{output.stem}.staged{output.suffix}")
        await write_backend_output(staged, b"RIFF-current-audio")
        try:
            if before_commit := kwargs.get("before_commit"):
                await before_commit(staged)
            if commit_staged := kwargs.get("commit_staged"):
                committed = await asyncio.to_thread(commit_staged, staged, output)
                version = committed.version if isinstance(committed, PaidVersionCommit) else committed
            else:
                version = await asyncio.to_thread(
                    self.versions.commit_staged_version,
                    resource_type="audio",
                    resource_id=kwargs["resource_id"],
                    prompt=kwargs["text"],
                    staged_file=staged,
                    current_file=output,
                )
            return output, version
        finally:
            await asyncio.to_thread(staged.unlink, missing_ok=True)


def _read_project(project_path: Path) -> dict[str, Any]:
    return json.loads((project_path / "project.json").read_text(encoding="utf-8"))


def _write_project(project_path: Path, project: dict[str, Any]) -> None:
    (project_path / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")


def _update_project(project_path: Path, **patch: Any) -> dict[str, Any]:
    project = _read_project(project_path)
    project.update(patch)
    _write_project(project_path, project)
    return project


def _read_script(project_path: Path, script_file: str = "episode_1.json") -> dict[str, Any]:
    return json.loads((project_path / "scripts" / script_file).read_text(encoding="utf-8"))


def _write_script(project_path: Path, script: dict[str, Any], *, script_file: str = "episode_1.json") -> None:
    (project_path / "scripts" / script_file).write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")


def _seed_prior_audio_version(
    project_path: Path,
    *,
    resource_id: str = "E1S01",
    payload: bytes = b"paid-old-audio",
) -> tuple[Path, int]:
    """Write a formal audio file and record its real v1 in VersionManager."""
    formal = project_path / "audio" / f"segment_{resource_id}.wav"
    formal.parent.mkdir(parents=True, exist_ok=True)
    formal.write_bytes(payload)
    version = VersionManager(project_path).add_version("audio", resource_id, "prior narration", source_file=formal)
    assert version == 1
    return formal, version


@pytest.fixture
def tts_env(monkeypatch, tmp_path):
    pm = ProjectManager(tmp_path)
    project_path = tmp_path / "projects" / "demo"
    project_path.mkdir(parents=True)
    project = {
        "name": "demo",
        "content_mode": "narration",
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "generation_mode": "storyboard",
        "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        "narration_delivery": "use_tts",
        "audio_backend": "dashscope/qwen3-tts-flash",
        "narration_voice": "Cherry",
    }
    script = {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": "E1S01",
                "novel_text": "却说天下大势，分久必合，合久必分。",
                "video_prompt": {},
            },
            {"segment_id": "E1S02", "novel_text": "   ", "video_prompt": {}},
        ],
    }
    _write_project(project_path, project)
    (project_path / "scripts").mkdir()
    _write_script(project_path, script)
    (project_path / "source").mkdir()
    (project_path / "source" / "episode_1.txt").write_text("原文", encoding="utf-8")
    (project_path / "drafts" / "episode_1").mkdir(parents=True)
    (project_path / "drafts" / "episode_1" / "script_plan_segments.json").write_text(
        json.dumps({"episode": 1, "segments": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert activate_artifact_target_state(project_path, bump_schema=False) is True
    gen = _StubAudioGenerator(project_path)
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, _audio_ctx(gen))

    async def _duration(_path: Path) -> float:
        return 5.25

    monkeypatch.setattr(generation_tasks, "probe_existing_audio_duration_seconds", _duration)
    return pm, project_path, gen


def _forget_script_claim(project_path: Path) -> None:
    """撤掉剧本的清单认领——清单没有认领即没有可读的产物。"""
    adapter = ProjectArtifactManifestAdapter(project_path)
    assert ArtifactManifest(adapter).forget_entry_transactionally(ArtifactKey.episode_script(1))
    assert adapter.get_entry(ArtifactKey.episode_script(1)) is None


class TestExecuteTtsTask:
    async def test_script_without_a_manifest_claim_blocks_tts_before_provider(self, tts_env):
        _pm, project_path, gen = tts_env
        _forget_script_claim(project_path)

        with pytest.raises(ValueError, match="episode script is not registered"):
            await generation_tasks.execute_tts_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
            )

        assert gen.audio_calls == []

    async def test_script_claim_withdrawn_before_provider_call_blocks_tts(self, tts_env, monkeypatch):
        """认领在执行途中被撤掉：提交前那道复核挡住，不触达供应商。"""
        _pm, project_path, gen = tts_env
        original_generate = gen.generate_audio_async
        provider_submissions: list[str] = []

        async def _forget_before_submit(**kwargs):
            before_submit = kwargs["before_submit"]

            async def _forget_then_admit() -> None:
                await asyncio.to_thread(_forget_script_claim, project_path)
                await before_submit()
                provider_submissions.append("submitted")

            return await original_generate(**{**kwargs, "before_submit": _forget_then_admit})

        monkeypatch.setattr(gen, "generate_audio_async", _forget_before_submit)

        with pytest.raises(ValueError, match="no longer registered"):
            await generation_tasks.execute_tts_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
            )

        assert provider_submissions == []
        assert gen.audio_calls == []

    async def test_legacy_script_bytes_replaced_before_provider_are_rejected(self, tts_env, monkeypatch):
        _pm, project_path, gen = tts_env
        original_generate = gen.generate_audio_async
        provider_submissions: list[str] = []

        async def _replace_script_before_submit(**kwargs):
            before_submit = kwargs["before_submit"]

            def _mutate_script() -> None:
                replacement = _read_script(project_path)
                replacement["segments"][0]["novel_text"] = "并发保存后的另一版旁白。"
                _write_script(project_path, replacement)

            async def _replace_then_admit() -> None:
                await asyncio.to_thread(_mutate_script)
                await before_submit()
                provider_submissions.append("submitted")

            return await original_generate(**{**kwargs, "before_submit": _replace_then_admit})

        monkeypatch.setattr(gen, "generate_audio_async", _replace_script_before_submit)

        with pytest.raises(ValueError, match="changed since it was selected"):
            await generation_tasks.execute_tts_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
            )

        assert provider_submissions == []
        assert gen.audio_calls == []

    async def test_script_replaced_after_parse_before_claim_is_rejected(self, tts_env, monkeypatch):
        _pm, project_path, gen = tts_env
        original_resolve = generation_tasks.resolve_usable_episode_script_input

        def _replace_on_disk_then_resolve(**kwargs):
            replacement = copy.deepcopy(kwargs["script"])
            replacement["segments"][0]["novel_text"] = "正式剧本已被另一位写入者替换。"
            _write_script(project_path, replacement)
            return original_resolve(**kwargs)

        monkeypatch.setattr(generation_tasks, "resolve_usable_episode_script_input", _replace_on_disk_then_resolve)

        with pytest.raises(ValueError, match="changed while it was selected"):
            await generation_tasks.execute_tts_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
            )

        assert gen.audio_calls == []

    @pytest.mark.parametrize(("claimed", "drifted"), [("openai", True), ("dashscope", False)])
    async def test_provider_changed_since_claim_is_raised_before_synthesis(self, tts_env, claimed, drifted):
        """执行入口解析出的供应商与认领槽不一致时，在合成之前抛出，交给 worker 改记录并回队。"""
        _pm, _project_path, gen = tts_env
        task = {
            "task_id": "task-tts",
            "task_type": "tts",
            "project_name": "demo",
            "resource_id": "E1S01",
            "payload": {"text": "你好世界"},
        }
        if drifted:
            with pytest.raises(DispatchProviderChanged) as caught:
                await generation_tasks.execute_generation_task(task, claimed_provider_id=claimed)
            assert (caught.value.claimed_provider_id, caught.value.actual_provider_id) == (claimed, "dashscope")
            assert gen.audio_calls == []
        else:
            await generation_tasks.execute_generation_task(task, claimed_provider_id=claimed)
            assert len(gen.audio_calls) == 1

    async def test_explicit_payload_text(self, tts_env):
        pm, project_path, gen = tts_env
        result = await generation_tasks.execute_tts_task("demo", "E1S01", {"text": "你好世界"})
        assert result["version"] == 1
        assert result["file_path"].startswith("versions/audio/E1S01_v1_")
        assert isinstance(result["created_at"], str)
        assert result["created_at"]
        assert result["resource_type"] == "audio"
        assert result["resource_id"] == "E1S01"
        assert result["duration_seconds"] == 5.25
        assert result["tts_basis_digest"] is None
        assert result["selected_current"] is False

        call = gen.audio_calls[0]
        assert call["text"] == "你好世界"
        assert call["voice"] == "Cherry"
        assert call["resource_id"] == "E1S01"
        assert not (project_path / "audio" / "segment_E1S01.wav").exists()
        assert (project_path / result["file_path"]).read_bytes() == b"RIFF-current-audio"

        history = VersionManager(project_path).get_versions("audio", "E1S01")
        assert history["current_version"] == 0
        assert len(history["versions"]) == 1
        assert history["versions"][0]["is_current"] is False
        assert history["versions"][0]["tts_basis_digest"] is None
        assert "generated_assets" not in pm.load_script("demo", "episode_1.json")["segments"][0]

    async def test_text_from_script_segment_and_writeback(self, tts_env):
        pm, project_path, gen = tts_env
        result = await generation_tasks.execute_tts_task("demo", "E1S01", {"script_file": "episode_1.json"})
        assert gen.audio_calls[0]["text"] == "却说天下大势，分久必合，合久必分。"
        assert result["selected_current"] is True
        assert result["version"] == 1
        assert (project_path / "audio" / "segment_E1S01.wav").read_bytes() == b"RIFF-current-audio"

        updated_script = pm.load_script("demo", "episode_1.json")
        assert updated_script["segments"][0]["generated_assets"]["narration_audio"] == "audio/segment_E1S01.wav"

        history = VersionManager(project_path).get_versions("audio", "E1S01")
        assert history["current_version"] == 1
        record = history["versions"][-1]
        assert record["is_current"] is True
        assert record["artifact_episode"] == 1
        assert record["artifact_audio_basis"]["digest"] == result["tts_basis_digest"]
        assert record["tts_actual_duration_seconds"] == 5.25
        assert record["execution_script_file"] == "episode_1.json"

        items, _id_field, kind = resolve_items(updated_script)
        basis = build_narration_audio_basis(admit_script_unit(kind, items[0]).preparation)
        comparison = ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).compare(
            ArtifactKey.episode_audio(1, "E1S01"),
            artifact_path="audio/segment_E1S01.wav",
            basis=basis,
        )
        assert comparison.status is ArtifactStatus.CURRENT

    async def test_script_task_uses_latest_canonical_speech_instead_of_payload_snapshot(self, tts_env):
        _pm, _project_path, gen = tts_env

        await generation_tasks.execute_tts_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json", "prompt": "stale queued text"},
        )

        assert gen.audio_calls[0]["text"] == "却说天下大势，分久必合，合久必分。"

    async def test_script_rebind_before_commit_preserves_old_formal_audio(self, tts_env, monkeypatch):
        pm, project_path, gen = tts_env
        formal, prior_version = _seed_prior_audio_version(project_path)
        original_generate = gen.generate_audio_async

        async def _rebind_during_synthesis(**kwargs):
            await asyncio.to_thread(
                _update_project,
                project_path,
                episodes=[{"episode": 1, "script_file": "scripts/episode_1_rebound.json"}],
            )
            return await original_generate(**kwargs)

        monkeypatch.setattr(gen, "generate_audio_async", _rebind_during_synthesis)

        result = await generation_tasks.execute_tts_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json"},
            task_id="tts-task",
        )

        assert formal.read_bytes() == b"paid-old-audio"
        assert result["selected_current"] is False
        assert result["version"] == prior_version + 1
        assert (project_path / result["file_path"]).read_bytes() == b"RIFF-current-audio"
        assert "generated_assets" not in pm.load_script("demo", "episode_1.json")["segments"][0]

        history = VersionManager(project_path).get_versions("audio", "E1S01")
        assert history["current_version"] == prior_version
        assert [v["version"] for v in history["versions"]] == [1, 2]
        assert history["versions"][0]["is_current"] is True
        assert history["versions"][1]["is_current"] is False

    async def test_project_transaction_failure_still_archives_paid_audio(
        self,
        tts_env,
        monkeypatch: pytest.MonkeyPatch,
    ):
        _pm, project_path, gen = tts_env
        formal, prior_version = _seed_prior_audio_version(project_path)
        original_generate = gen.generate_audio_async

        async def _remove_project_json_during_synthesis(**kwargs):
            original_commit = kwargs["commit_staged"]

            def _unlink_then_commit(staged_path: Path, output_path: Path):
                # Trigger a real OSError inside real ProjectManager.locked_episode_script after synthesis.
                (project_path / "project.json").unlink()
                return original_commit(staged_path, output_path)

            return await original_generate(**{**kwargs, "commit_staged": _unlink_then_commit})

        monkeypatch.setattr(gen, "generate_audio_async", _remove_project_json_during_synthesis)

        with pytest.raises(FileNotFoundError):
            await generation_tasks.execute_tts_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
                task_id="tts-task",
            )

        assert formal.read_bytes() == b"paid-old-audio"
        history = VersionManager(project_path).get_versions("audio", "E1S01")
        assert history["current_version"] == prior_version
        assert [v["version"] for v in history["versions"]] == [1, 2]
        assert history["versions"][0]["is_current"] is True
        assert history["versions"][1]["is_current"] is False
        assert (project_path / history["versions"][1]["file"]).read_bytes() == b"RIFF-current-audio"

    async def test_narration_change_before_commit_keeps_paid_history_without_taking_current(
        self,
        tts_env,
        monkeypatch: pytest.MonkeyPatch,
    ):
        pm, project_path, gen = tts_env
        formal, prior_version = _seed_prior_audio_version(project_path)
        script = _read_script(project_path)
        script["segments"][0]["generated_assets"] = {
            "narration_audio": "audio/segment_E1S01.wav",
            "status": "pending",
        }
        pm.save_script("demo", script, "episode_1.json", validate=False)
        items, _id_field, kind = resolve_items(script)
        register_narration_audio_transactionally(
            project_path=project_path,
            episode=1,
            preparation=admit_script_unit(kind, items[0]).preparation,
        )
        adapter = ProjectArtifactManifestAdapter(project_path)
        prior_entry = adapter.get_entry(ArtifactKey.episode_audio(1, "E1S01"))
        original_generate = gen.generate_audio_async

        async def _edit_before_commit(**kwargs):
            original_commit = kwargs["commit_staged"]

            def _commit_after_edit(staged_path: Path, output_path: Path):
                edited = _read_script(project_path)
                edited["segments"][0]["novel_text"] = "合成期间并发改写的旁白。"
                _write_script(project_path, edited)
                return original_commit(staged_path, output_path)

            return await original_generate(**{**kwargs, "commit_staged": _commit_after_edit})

        monkeypatch.setattr(gen, "generate_audio_async", _edit_before_commit)

        result = await generation_tasks.execute_tts_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json"},
        )

        assert formal.read_bytes() == b"paid-old-audio"
        assert result["selected_current"] is False
        assert result["version"] == prior_version + 1
        assert result["file_path"].startswith("versions/audio/")
        assert (project_path / result["file_path"]).read_bytes() == b"RIFF-current-audio"
        persisted_script = pm.load_script("demo", "episode_1.json")
        assert persisted_script["segments"][0]["novel_text"] == "合成期间并发改写的旁白。"
        assert persisted_script["segments"][0]["generated_assets"] == {
            "narration_audio": "audio/segment_E1S01.wav",
            "status": "pending",
        }
        history = VersionManager(project_path).get_versions("audio", "E1S01")
        assert history["current_version"] == prior_version
        assert [v["version"] for v in history["versions"]] == [1, 2]
        assert history["versions"][1]["is_current"] is False
        assert adapter.get_entry(ArtifactKey.episode_audio(1, "E1S01")) == prior_entry

    @pytest.mark.parametrize(
        ("patch", "parent_changed", "selected"),
        [
            ({"narration_voice": "Ada"}, False, True),
            ({"narration_delivery": "post_production"}, False, False),
            ({}, True, False),
        ],
    )
    async def test_commit_rechecks_delivery_and_keeps_frozen_voice(
        self,
        patch,
        parent_changed,
        selected,
        tts_env,
        monkeypatch: pytest.MonkeyPatch,
    ):
        pm, project_path, gen = tts_env
        formal, prior_version = _seed_prior_audio_version(project_path)
        script = _read_script(project_path)
        script["segments"][0]["generated_assets"] = {
            "narration_audio": "audio/segment_E1S01.wav",
            "status": "pending",
        }
        pm.save_script("demo", script, "episode_1.json", validate=False)
        items, _id_field, kind = resolve_items(script)
        register_narration_audio_transactionally(
            project_path=project_path,
            episode=1,
            preparation=admit_script_unit(kind, items[0]).preparation,
        )
        adapter = ProjectArtifactManifestAdapter(project_path)
        prior_entry = adapter.get_entry(ArtifactKey.episode_audio(1, "E1S01"))
        synthesize = gen.generate_audio_async

        async def change_during_synthesis(**kwargs):
            if patch:
                await asyncio.to_thread(_update_project, project_path, **patch)
            if parent_changed:

                def _advance_competing_version() -> None:
                    formal.write_bytes(b"competing-audio")
                    VersionManager(project_path).add_version("audio", "E1S01", "competing", source_file=formal)

                await asyncio.to_thread(_advance_competing_version)
            return await synthesize(**kwargs)

        monkeypatch.setattr(gen, "generate_audio_async", change_during_synthesis)

        result = await generation_tasks.execute_tts_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json"},
        )

        assert result["selected_current"] is selected
        expected_formal = (
            b"RIFF-current-audio" if selected else (b"competing-audio" if parent_changed else b"paid-old-audio")
        )
        assert formal.read_bytes() == expected_formal
        assert (project_path / result["file_path"]).read_bytes() == b"RIFF-current-audio"

        history = VersionManager(project_path).get_versions("audio", "E1S01")
        expected_current = prior_version + 1 if (selected or parent_changed) else prior_version
        assert history["current_version"] == expected_current
        latest = history["versions"][-1]
        assert latest["version"] == result["version"]
        assert latest["is_current"] is selected
        assert latest["tts_voice"] == "Cherry"
        assert adapter.get_entry(ArtifactKey.episode_audio(1, "E1S01")) == prior_entry

    async def test_reference_video_unit_uses_its_own_narrator_text_and_manifest_key(self, tts_env):
        pm, project_path, gen = tts_env
        _update_project(project_path, content_mode="ad", generation_mode="reference_video", target_duration=30)
        pm.save_script(
            "demo",
            {
                "episode": 1,
                "content_mode": "ad",
                "shots": [
                    {
                        "shot_id": "E1S01",
                        "voiceover_text": "不属于视频单元的旧广告旁白。",
                    }
                ],
                "video_units": [
                    {
                        "unit_id": "E1U2",
                        "text": "镜头缓缓推进。\n{只属于第二单元的旁白。}",
                    }
                ],
            },
            "episode_1.json",
            validate=False,
        )

        result = await generation_tasks.execute_tts_task("demo", "E1U2", {"script_file": "episode_1.json"})

        assert gen.audio_calls[0]["text"] == "只属于第二单元的旁白。"
        assert result["file_path"] == "audio/segment_E1U2.wav"
        assert result["duration_seconds"] == 5.25
        assert isinstance(result["tts_basis_digest"], str)
        assert pm.load_script("demo", "episode_1.json")["video_units"][0]["generated_assets"]["narration_audio"] == (
            "audio/segment_E1U2.wav"
        )
        assert VersionManager(project_path).get_current_version("audio", "E1U2") == 1

    async def test_synthesis_uses_project_override_and_registers_text_basis(self, tts_env, monkeypatch):
        pm, project_path, gen = tts_env
        _update_project(project_path, audio_backend="dashscope/qwen-tts-latest", narration_voice="Ethan")
        use_generation_context(
            monkeypatch, _audio_ctx(gen, configured_model="qwen-tts-latest", backend_model="qwen-tts-latest")
        )

        await generation_tasks.execute_tts_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json"},
        )

        assert gen.audio_calls[0]["voice"] == "Ethan"
        assert gen.audio_calls[0]["tts_model_id"] == "qwen-tts-latest"
        items, _id_field, kind = resolve_items(pm.load_script("demo", "episode_1.json"))
        basis = build_narration_audio_basis(admit_script_unit(kind, items[0]).preparation)
        comparison = ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).compare(
            ArtifactKey.episode_audio(1, "E1S01"),
            artifact_path="audio/segment_E1S01.wav",
            basis=basis,
        )
        assert comparison.status is ArtifactStatus.CURRENT

    async def test_queued_audio_keeps_dispatched_model_voice_and_speed(self, tts_env):
        _pm, project_path, _generator = tts_env
        _update_project(project_path, audio_backend="openai/tts-1", narration_voice="alloy", narration_speed=1.5)
        result = await generation_tasks.execute_tts_task(
            "demo",
            "E1S01",
            {
                "script_file": "episode_1.json",
                "tts_settings": {
                    "audio_backend": "dashscope/qwen3-tts-flash",
                    "narration_voice": "Cherry",
                    "narration_speed": 0.8,
                },
            },
        )
        assert result["selected_current"]
        record = VersionManager(project_path).get_versions("audio", "E1S01")["versions"][-1]
        assert (record["tts_provider_id"], record["tts_model_id"], record["tts_voice"], record["tts_speed"]) == (
            "dashscope",
            "qwen3-tts-flash",
            "Cherry",
            0.8,
        )

    async def test_post_production_project_is_rejected_before_provider_call(self, tts_env):
        _pm, project_path, gen = tts_env
        _update_project(project_path, narration_delivery="post_production")

        with pytest.raises(NarrationConfigError) as caught:
            await generation_tasks.execute_tts_task("demo", "E1S01", {"text": "你好"})

        assert caught.value.code == "narration_delivery_post_production"
        assert gen.audio_calls == []

    @pytest.mark.parametrize("measured_duration", [None, 0.0, math.nan, math.inf])
    async def test_unmeasurable_staged_audio_keeps_old_formal_audio_script_and_basis(
        self,
        tts_env,
        monkeypatch,
        measured_duration: float | None,
    ):
        pm, project_path, _gen = tts_env
        formal, prior_version = _seed_prior_audio_version(project_path)
        script = _read_script(project_path)
        script["segments"][0].setdefault("generated_assets", {})["narration_audio"] = "audio/segment_E1S01.wav"
        _write_script(project_path, script)
        items, _id_field, kind = resolve_items(script)
        old_basis = register_narration_audio_transactionally(
            project_path=project_path,
            episode=1,
            preparation=admit_script_unit(kind, items[0]).preparation,
        )
        script["segments"][0]["novel_text"] = "这次后端写出了无法测量的音频。"
        pm.save_script("demo", script, "episode_1.json", validate=False)

        async def _unmeasurable(_path: Path) -> float | None:
            return measured_duration

        monkeypatch.setattr(generation_tasks, "probe_existing_audio_duration_seconds", _unmeasurable)

        with pytest.raises(RuntimeError, match="duration is unavailable"):
            await generation_tasks.execute_tts_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
            )

        assert formal.read_bytes() == b"paid-old-audio"
        assert pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]["narration_audio"] == (
            "audio/segment_E1S01.wav"
        )
        history = VersionManager(project_path).get_versions("audio", "E1S01")
        assert history["current_version"] == prior_version
        assert [v["version"] for v in history["versions"]] == [1, 2]
        assert history["versions"][0]["is_current"] is True
        assert history["versions"][1]["is_current"] is False
        assert (project_path / history["versions"][1]["file"]).read_bytes() == b"RIFF-current-audio"
        comparison = ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).compare(
            ArtifactKey.episode_audio(1, "E1S01"),
            artifact_path="audio/segment_E1S01.wav",
            basis=old_basis,
        )
        assert comparison.status is ArtifactStatus.CURRENT

    @pytest.mark.parametrize("failure", [RuntimeError("manifest failed"), asyncio.CancelledError()])
    async def test_finalize_failure_or_cancellation_keeps_old_formal_audio_script_and_basis(
        self,
        tts_env,
        monkeypatch,
        failure: BaseException,
    ):
        pm, project_path, _gen = tts_env
        formal, prior_version = _seed_prior_audio_version(project_path)
        script = _read_script(project_path)
        script["segments"][0].setdefault("generated_assets", {})["narration_audio"] = "audio/segment_E1S01.wav"
        _write_script(project_path, script)
        items, _id_field, kind = resolve_items(script)
        old_preparation = admit_script_unit(kind, items[0]).preparation
        old_basis = register_narration_audio_transactionally(
            project_path=project_path,
            episode=1,
            preparation=old_preparation,
        )
        script["segments"][0]["novel_text"] = "这是本次重生的新旁白。"
        pm.save_script("demo", script, "episode_1.json", validate=False)

        def _fail_registration(**_kwargs):
            raise failure

        monkeypatch.setattr(generation_tasks, "register_narration_audio_transactionally", _fail_registration)

        with pytest.raises(type(failure)):
            await generation_tasks.execute_tts_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
            )

        assert formal.read_bytes() == b"paid-old-audio"
        assert pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]["narration_audio"] == (
            "audio/segment_E1S01.wav"
        )
        history = VersionManager(project_path).get_versions("audio", "E1S01")
        assert history["current_version"] == prior_version
        assert [v["version"] for v in history["versions"]] == [1, 2]
        assert history["versions"][0]["is_current"] is True
        assert history["versions"][1]["is_current"] is False
        assert (project_path / history["versions"][1]["file"]).read_bytes() == b"RIFF-current-audio"
        comparison = ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).compare(
            ArtifactKey.episode_audio(1, "E1S01"),
            artifact_path="audio/segment_E1S01.wav",
            basis=old_basis,
        )
        assert comparison.status is ArtifactStatus.CURRENT

    async def test_inherited_project_synthesizes_with_global_group_and_reports_missing_voice(
        self, tts_env, db_factory, monkeypatch
    ):
        from lib.config.service import ConfigService

        bind_session_factory(monkeypatch, db_factory)
        _pm, project_path, gen = tts_env
        stripped = {
            k: v
            for k, v in _read_project(project_path).items()
            if k not in {"audio_backend", "narration_voice", "narration_speed"}
        }
        stripped["narration_delivery"] = "use_tts"
        _write_project(project_path, stripped)
        async with db_factory() as session:
            service = ConfigService(session)
            await service.set_setting("default_audio_backend", "dashscope/qwen3-tts-flash")
            await service.set_setting("narration_voice", "")
            await session.commit()
        with pytest.raises(NarrationConfigError, match="narration_tts_voice_required"):
            await generation_tasks.execute_tts_task("demo", "E1S01", {"script_file": "episode_1.json"})
        assert not gen.audio_calls
        async with db_factory() as session:
            await ConfigService(session).set_setting("narration_voice", "voice-clone")
            await session.commit()
        result = await generation_tasks.execute_tts_task("demo", "E1S01", {"script_file": "episode_1.json"})
        assert result["selected_current"]
        assert VersionManager(project_path).get_versions("audio", "E1S01")["versions"][-1]["tts_voice"] == "voice-clone"

    async def test_narration_speed_passed_to_generator(self, tts_env):
        _pm, project_path, gen = tts_env
        _update_project(project_path, narration_speed=1.5)
        await generation_tasks.execute_tts_task("demo", "E1S01", {"text": "你好"})
        assert gen.audio_calls[0]["speed"] == 1.5

    async def test_unset_narration_speed_passes_none(self, tts_env):
        _pm, _project_path, gen = tts_env
        await generation_tasks.execute_tts_task("demo", "E1S01", {"text": "你好"})
        assert gen.audio_calls[0]["speed"] is None

    async def test_no_text_no_script_file_raises(self, tts_env):
        with pytest.raises(ValueError, match=re.escape("payload.text 或 payload.script_file")):
            await generation_tasks.execute_tts_task("demo", "E1S01", {})

    async def test_segment_not_found_raises(self, tts_env):
        with pytest.raises(ValueError, match="segment not found"):
            await generation_tasks.execute_tts_task("demo", "NOPE", {"script_file": "episode_1.json"})

    async def test_blank_novel_text_raises(self, tts_env):
        with pytest.raises(ValueError, match="无可合成的旁白文本"):
            await generation_tasks.execute_tts_task("demo", "E1S02", {"script_file": "episode_1.json"})

    def test_tts_registered_as_a_skeleton_driven_task(self):
        assert generation_tasks._TASK_EXECUTORS["tts"] is generation_tasks.execute_tts_task
        assert generation_tasks._SKELETON_DRIVEN_TASK_ACTIONS["tts"] == "tts_ready"


class TestComputeAffectedFingerprintsTts:
    def test_tts_includes_audio_path(self, monkeypatch, tmp_path):
        pm = ProjectManager(tmp_path)
        project_path = tmp_path / "projects" / "demo"
        (project_path / "audio").mkdir(parents=True)
        (project_path / "audio" / "segment_E1S01.wav").write_bytes(b"RIFF")
        use_project_manager(monkeypatch, pm)

        fp = generation_tasks.compute_affected_fingerprints("demo", "tts", "E1S01")
        assert "audio/segment_E1S01.wav" in fp


async def test_disabled_snapshot_model_blocks_tts_before_paid_synthesis(db_factory, tmp_path, monkeypatch):
    async with db_factory() as session:
        provider = CustomProvider(
            display_name="TTS",
            discovery_format="openai",
            base_url="https://tts.example.com/v1",
            api_key="test",
        )
        session.add(provider)
        await session.flush()
        session.add_all(
            [
                CustomProviderModel(
                    provider_id=provider.id,
                    model_id="snapshot-tts",
                    display_name="Snapshot",
                    endpoint="openai-tts",
                    is_enabled=False,
                ),
                CustomProviderModel(
                    provider_id=provider.id,
                    model_id="default-tts",
                    display_name="Default",
                    endpoint="openai-tts",
                    is_default=True,
                ),
            ]
        )
        await session.commit()
        backend = f"{provider.provider_id}/snapshot-tts"

    manager = ProjectManager(tmp_path)
    manager.create_project("demo", publish=False)
    original = manager.create_project_metadata(
        "demo",
        narration={"narration_delivery": "use_tts", "audio_backend": backend, "narration_voice": "alloy"},
    )
    bind_session_factory(monkeypatch, db_factory)
    use_project_manager(monkeypatch, manager)
    generation_context.invalidate_backend_cache()
    try:
        with capture_http(), pytest.raises(NarrationConfigError) as caught:
            await generation_tasks.execute_tts_task("demo", "E1S01", {"text": "旁白"})
        assert caught.value.code == "narration_tts_model_invalid"
        assert manager.load_project("demo") == original
        assert not (manager.get_project_path("demo") / "audio" / "segment_E1S01.wav").exists()
    finally:
        generation_context.invalidate_backend_cache()
