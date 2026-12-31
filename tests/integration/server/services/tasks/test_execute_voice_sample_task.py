"""execute_character_voice_sample_task 执行链测试：文本/音色显式必填、
生成产物落盘 + 与上传同口径的时长/大小校验、resource_id 隔离命名空间、公共派发。"""

from pathlib import Path

import pytest

from lib.backends.audio_backends.base import AudioSynthesisResult
from lib.backends.audio_backends.minimax import MiniMaxAudioBackend
from lib.config.resolver import ProviderModel
from lib.config.service import ConfigService
from lib.generation.generation_queue import ActiveTaskRequestConflict, DispatchProviderChanged, GenerationQueue
from lib.project.resource_paths import resource_relative_path
from server.services.tasks import generation_context, generation_tasks
from server.services.tasks.generation_context import AudioLaneResult, GenerationContext
from tests.fakes import use_generation_context, use_generation_queue, use_project_manager, write_backend_output
from tests.integration.server.services.tasks.generation_tasks_support import (
    async_return,
    mutate_project_json,
    seed_real_task_project,
)


def _audio_ctx(generator):
    ctx = GenerationContext(
        generator=generator,
        audio_lane=AudioLaneResult(
            provider_model=ProviderModel("dashscope", "qwen3-tts-flash"),
            backend_name="dashscope",
            backend_model="qwen3-tts-flash",
            voices=(),
        ),
    )

    async def _resolve(*args, **kwargs):
        assert kwargs.get("audio") is not None
        return ctx

    return _resolve


class _FakeAudioGenerator:
    def __init__(self, project_path: Path, content: bytes = b"fake-wav-bytes"):
        self._project_path = project_path
        self._content = content
        self.audio_calls: list[dict] = []
        self.versions = self

    async def generate_audio_async(
        self, *, text, resource_id, voice_source, speed, direction=None, task_id=None, target_resource=None
    ):
        self.target_resource = target_resource
        self.audio_calls.append(
            {
                "text": text,
                "resource_id": resource_id,
                "voice": voice_source.voice_id,
                "speed": speed,
                "task_id": task_id,
            }
        )
        path = self._project_path / resource_relative_path("audio", resource_id)
        await write_backend_output(path, self._content)
        return path, 1

    def get_versions(self, resource_type, resource_id):
        return {"versions": [{"created_at": "2026-06-01T00:00:00Z"}]}


@pytest.fixture
def voice_sample_env(monkeypatch, tmp_path):
    pm, project_path = seed_real_task_project(
        tmp_path,
        project_overrides={"characters": {"艾莉": {}, "E1S01": {}}},
        seed_files=False,
    )
    gen = _FakeAudioGenerator(project_path)
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, _audio_ctx(gen))

    async def _always_valid_duration(content, suffix):
        return 5.0

    monkeypatch.setattr(generation_tasks, "probe_audio_duration_seconds", _always_valid_duration)
    return pm, project_path, gen


class TestExecuteCharacterVoiceSampleTask:
    async def test_success_via_public_task_dispatch(self, voice_sample_env):
        _pm, _project_path, gen = voice_sample_env
        result = await generation_tasks.execute_generation_task(
            {
                "task_id": "task-1",
                "task_type": "voice_sample",
                "project_name": "demo",
                "resource_id": "艾莉",
                "payload": {"prompt": "你好，这是一段声音示例。", "voice": "Cherry"},
            }
        )

        assert gen.audio_calls == [
            {
                "text": "你好，这是一段声音示例。",
                "resource_id": "voice_sample__艾莉__task-1",
                "voice": "Cherry",
                "speed": None,
                "task_id": "task-1",
            }
        ]
        assert gen.target_resource == ("characters", "艾莉")
        assert result["resource_type"] == "audio"
        assert result["resource_id"] == "voice_sample__艾莉__task-1"
        assert result["character_name"] == "艾莉"
        assert result["voice"] == "Cherry"
        assert result["duration_seconds"] == 5.0
        assert result["file_path"] == resource_relative_path("audio", "voice_sample__艾莉__task-1")

    async def test_provider_changed_since_claim_is_raised_before_synthesis(self, voice_sample_env):
        """执行入口解析出的音频供应商与认领槽不一致：不合成，交给 worker 改记录并回队。"""
        _pm, _project_path, gen = voice_sample_env
        with pytest.raises(DispatchProviderChanged) as caught:
            await generation_tasks.execute_character_voice_sample_task(
                "demo",
                "艾莉",
                {"prompt": "你好，这是一段声音示例。", "voice": "Cherry"},
                task_id="task-1",
                claimed_provider_id="openai",
            )

        assert (caught.value.claimed_provider_id, caught.value.actual_provider_id) == ("openai", "dashscope")
        assert gen.audio_calls == []

    async def test_duration_out_of_range_and_unavailable_handling(self, voice_sample_env, monkeypatch):
        async def _too_long(content, suffix):
            return 20.0

        monkeypatch.setattr(generation_tasks, "probe_audio_duration_seconds", _too_long)
        with pytest.raises(ValueError, match="时长"):
            await generation_tasks.execute_character_voice_sample_task(
                "demo", "艾莉", {"prompt": "你好", "voice": "Cherry"}, task_id="task-1"
            )

        async def _unavailable(content, suffix):
            return None

        monkeypatch.setattr(generation_tasks, "probe_audio_duration_seconds", _unavailable)
        result = await generation_tasks.execute_character_voice_sample_task(
            "demo", "艾莉", {"prompt": "你好", "voice": "Cherry"}, task_id="task-1"
        )
        assert result["duration_seconds"] is None

    async def test_oversized_file_raises(self, voice_sample_env, monkeypatch):
        monkeypatch.setattr(generation_tasks, "AUDIO_REFERENCE_MAX_BYTES", 4)
        with pytest.raises(ValueError, match="MB"):
            await generation_tasks.execute_character_voice_sample_task(
                "demo", "艾莉", {"prompt": "你好", "voice": "Cherry"}, task_id="task-1"
            )

    async def test_character_deleted_after_enqueue_raises(self, voice_sample_env):
        _pm, project_path, gen = voice_sample_env
        mutate_project_json(project_path, lambda p: p["characters"].pop("艾莉"))
        with pytest.raises(ValueError, match="character not found"):
            await generation_tasks.execute_character_voice_sample_task(
                "demo", "艾莉", {"prompt": "你好", "voice": "Cherry"}, task_id="task-1"
            )
        assert gen.audio_calls == []


async def test_running_sample_reuses_only_the_executing_model(tmp_path, bound_db_factory, monkeypatch):
    pm, path = seed_real_task_project(
        tmp_path,
        project_overrides={"characters": {"艾莉": {}}, "audio_backend": "minimax/speech-2.8-hd"},
        seed_files=False,
    )
    use_project_manager(monkeypatch, pm)
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    use_generation_queue(monkeypatch, queue)

    async def submit(voice="male-qn-qingse"):
        return await queue.enqueue_task(
            project_name="demo",
            task_type="voice_sample",
            media_type="audio",
            resource_id="艾莉",
            provider_id="minimax",
            payload={"prompt": "你好", "voice": voice},
        )

    async with bound_db_factory() as session:
        await ConfigService(session).set_provider_config("minimax", "api_key", "local")
        await session.commit()
    first = await submit()
    mutate_project_json(path, lambda p: p.update(audio_backend="minimax/speech-2.8-turbo"))
    task = await queue.claim_next_task("audio")

    async def synthesize(backend, request):
        assert backend.model == "speech-2.8-turbo"
        repeated = await submit()
        assert repeated["deduped"]
        assert repeated["task_id"] == first["task_id"]
        with pytest.raises(ActiveTaskRequestConflict):
            await submit("female-shaonv")
        await write_backend_output(request.output_path, b"sample-audio")
        return AudioSynthesisResult(backend.name, backend.model, request.text, request.output_path)

    monkeypatch.setattr(MiniMaxAudioBackend, "synthesize", synthesize)
    monkeypatch.setattr(generation_tasks, "probe_audio_duration_seconds", async_return(5.0))
    with generation_context.bind_backend_cache():
        await generation_tasks.execute_generation_task(task, claimed_provider_id="minimax")

    mutate_project_json(path, lambda p: p.update(audio_backend="minimax/speech-2.8-hd"))
    with pytest.raises(ActiveTaskRequestConflict):
        await submit()
