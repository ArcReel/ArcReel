"""角色 TTS 参考音频试听样本端点测试：音色列表 / 生成入队 / confirm 落资产。"""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import lib.project.project_manager as project_manager_module
from lib.backends.audio_backends.base import VoiceOption
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import NoAvailableProviderError, ProviderModel
from lib.generation.generation_queue import GenerationQueue
from lib.i18n.zh import errors as zh_errors
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.resource_paths import resource_relative_path
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import generate
from server.services.tasks.generation_context import AudioLaneResult, GenerationContext
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import use_audio_read_identity, use_generation_queue, use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _seed_voice_project(tmp_path: Path, *, reference_audio: str | None = None) -> tuple[ProjectManager, Path]:
    project_path = tmp_path / "projects" / "demo"
    project_path.mkdir(parents=True, exist_ok=True)
    character: dict[str, Any] = {"description": "x"}
    if reference_audio is not None:
        character["reference_audio"] = reference_audio
    (project_path / "project.json").write_text(
        json.dumps(
            {
                "name": "demo",
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "characters": {"艾莉": character},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return ProjectManager(tmp_path), project_path


def _queued(queue: GenerationQueue) -> list[dict[str, Any]]:
    return asyncio.run(queue.list_tasks(project_name="demo"))["items"]


def _seed_voice_sample_task(
    queue: GenerationQueue,
    *,
    resource_id: str = "艾莉",
    status: str = "succeeded",
    result: dict[str, Any] | None = None,
) -> str:
    async def _create() -> str:
        enqueued = await queue.enqueue_task(
            project_name="demo",
            task_type="voice_sample",
            media_type="audio",
            resource_id=resource_id,
            payload={"prompt": "示例", "voice": "Cherry"},
            provider_id="dashscope",
        )
        task_id = str(enqueued["task_id"])
        claimed = await queue.claim_next_task("audio")
        assert claimed is not None
        assert claimed["task_id"] == task_id
        if status == "succeeded":
            await queue.mark_task_succeeded(task_id, result if result is not None else {})
        return task_id

    return asyncio.run(_create())


def _setup_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_factory,
    *,
    pm: ProjectManager | None = None,
    reference_audio: str | None = None,
    audio_provider_ready: bool = True,
    resolve_error: Exception | None = None,
) -> tuple[TestClient, GenerationQueue, ProjectManager, Path]:
    if pm is None:
        pm, project_path = _seed_voice_project(tmp_path, reference_audio=reference_audio)
    else:
        project_path = pm.get_project_path("demo")
    queue = GenerationQueue(session_factory=db_factory)
    use_project_manager(monkeypatch, pm)
    use_generation_queue(monkeypatch, queue)

    async def _resolve(self, project, payload=None):
        if resolve_error is not None:
            raise resolve_error
        if not audio_provider_ready:
            raise ValueError("未找到可用的 audio 供应商")
        return ProviderModel("dashscope", "qwen3-tts-flash")

    use_audio_read_identity(monkeypatch, _resolve)

    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(generate.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app, raise_server_exceptions=False), queue, pm, project_path


class TestAudioBackendVoices:
    def test_not_configured_returns_empty(self, tmp_path, monkeypatch, db_factory):
        client, _queue, _pm, _project_path = _setup_client(
            tmp_path, monkeypatch, db_factory, audio_provider_ready=False
        )

        with client:
            res = client.get("/api/v1/projects/demo/audio-backend/voices")

        assert res.status_code == 200
        body = res.json()
        assert body == {"configured": False, "provider_id": None, "model": None, "voices": []}

    def _voices_ctx(self):
        return GenerationContext(
            generator=object(),
            audio_lane=AudioLaneResult(
                provider_model=ProviderModel("dashscope", "qwen3-tts-flash"),
                backend_name="dashscope",
                backend_model="qwen3-tts-flash",
                voices=(VoiceOption(id="Cherry", label="voice_label_dashscope_cherry"),),
            ),
        )

    def test_configured_returns_backend_catalog(self, tmp_path, monkeypatch, db_factory):
        client, _queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)
        ctx = self._voices_ctx()

        async def _resolve_ctx(*args, **kwargs):
            return ctx

        monkeypatch.setattr(generate, "resolve_generation_context", _resolve_ctx)

        with client:
            res = client.get("/api/v1/projects/demo/audio-backend/voices")

        assert res.status_code == 200
        body = res.json()
        assert body["configured"] is True
        assert body["provider_id"] == "dashscope"
        assert body["model"] == "qwen3-tts-flash"
        assert body["voices"] == [{"id": "Cherry", "label": "芊悦 · 阳光正向的自然年轻女声"}]

    def test_configured_localizes_label_by_accept_language(self, tmp_path, monkeypatch, db_factory):
        client, _queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)
        ctx = self._voices_ctx()

        async def _resolve_ctx(*args, **kwargs):
            return ctx

        monkeypatch.setattr(generate, "resolve_generation_context", _resolve_ctx)

        with client:
            res = client.get(
                "/api/v1/projects/demo/audio-backend/voices",
                headers={"Accept-Language": "en"},
            )

        assert res.status_code == 200
        body = res.json()
        assert body["voices"] == [{"id": "Cherry", "label": "Cherry — Warm, upbeat natural young female voice"}]


class TestGenerateCharacterVoiceSample:
    def test_enqueue_success(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "你好，这是一段声音示例。", "voice": "Cherry"},
            )

        assert res.status_code == 200
        body = res.json()
        assert body["success"] is True
        tasks = _queued(queue)
        assert len(tasks) == 1
        task = tasks[0]
        assert body["task_id"] == task["task_id"]
        assert task["task_type"] == "voice_sample"
        assert task["media_type"] == "audio"
        assert task["resource_id"] == "艾莉"
        assert task["payload"]["prompt"] == "你好，这是一段声音示例。"
        assert task["payload"]["voice"] == "Cherry"

    def test_character_not_found(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/不存在/voice-sample",
                json={"text": "你好", "voice": "Cherry"},
            )

        assert res.status_code == 404
        assert _queued(queue) == []

    def test_invalid_character_name_400_not_500(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/a%3Ab/voice-sample",
                json={"text": "你好", "voice": "Cherry"},
            )

        assert res.status_code == 400
        assert _queued(queue) == []

    def test_audio_provider_not_configured(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory, audio_provider_ready=False)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "你好", "voice": "Cherry"},
            )

        assert res.status_code == 400
        assert _queued(queue) == []

    def test_missing_default_audio_model_points_to_the_default_model_settings(self, tmp_path, monkeypatch, db_factory):
        """没有旁白配音的默认模型：指引到默认模型设置，不说成「未配置音频供应商」。"""
        error = NoAvailableProviderError("没有设置 audio 默认模型", media_type="audio")
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory, resolve_error=error)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "你好", "voice": "Cherry"},
            )

        assert res.status_code == 400
        assert res.json()["detail"] == zh_errors.MESSAGES["audio_default_model_not_set"]
        assert _queued(queue) == []

    def test_provider_without_audio_model_asks_to_reselect(self, tmp_path, monkeypatch, db_factory):
        """项目裸写的内置供应商没有语音模型：报该供应商不支持语音生成，不说成「未配置 audio 供应商」。"""
        error = ModelNotInCatalogError(provider_id="kling", model_id="", media_type="audio")
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory, resolve_error=error)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "你好", "voice": "Cherry"},
                headers={"Accept-Language": "en"},
            )

        assert res.status_code == 400
        assert "does not support audio generation" in res.json()["detail"]
        assert _queued(queue) == []

    def test_empty_text_rejected(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "   ", "voice": "Cherry"},
            )

        assert res.status_code == 400
        assert _queued(queue) == []

    def test_overlong_text_rejected(self, tmp_path, monkeypatch, db_factory):
        """整段粘贴的长文案在入队前就被挡住，不产生「先计费合成、再因超时长落 failed」。"""
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "长" * (generate.VOICE_SAMPLE_TEXT_MAX_LENGTH + 1), "voice": "Cherry"},
            )

        assert res.status_code == 400
        assert _queued(queue) == []

    def test_empty_voice_rejected(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "你好", "voice": "  "},
            )

        assert res.status_code == 400
        assert _queued(queue) == []


class TestConfirmCharacterVoiceSample:
    def _write_sample(self, project_path: Path, char_name: str, content: bytes = b"fake-wav") -> str:
        rel = resource_relative_path("audio", f"voice_sample__{char_name}")
        abs_path = project_path / rel
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_bytes(content)
        return rel

    def test_confirm_success_writes_reference_audio(self, tmp_path, monkeypatch, db_factory):
        client, queue, pm, project_path = _setup_client(tmp_path, monkeypatch, db_factory)
        rel = self._write_sample(project_path, "艾莉")
        task_id = _seed_voice_sample_task(queue, resource_id="艾莉", status="succeeded", result={"file_path": rel})

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": task_id},
            )

        assert res.status_code == 200
        body = res.json()
        assert body["success"] is True
        assert body["path"] == "characters/refs_audio/艾莉.wav"
        assert pm.load_project("demo")["characters"]["艾莉"]["reference_audio"] == "characters/refs_audio/艾莉.wav"
        assert (project_path / "characters" / "refs_audio" / "艾莉.wav").read_bytes() == b"fake-wav"

    def test_confirm_waits_for_video_selection_before_replacing_reference_audio(
        self, tmp_path, monkeypatch, db_factory
    ):
        pm = project_manager_module.ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        pm.add_character("demo", "艾莉", "desc")
        project_path = pm.get_project_path("demo")
        script_file = project_path / "scripts" / "episode_1.json"
        script_file.write_text(
            '{"episode": 1, "content_mode": "narration", "segments": []}',
            encoding="utf-8",
        )
        target = project_path / "characters" / "refs_audio" / "艾莉.wav"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"old-reference-audio")
        pm.update_character_reference_audio("demo", "艾莉", "characters/refs_audio/艾莉.wav")
        sample_rel = self._write_sample(project_path, "艾莉", b"new-reference-audio")
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory, pm=pm)
        task_id = _seed_voice_sample_task(
            queue, resource_id="艾莉", status="succeeded", result={"file_path": sample_rel}
        )

        sample = project_path / sample_rel
        sample_read = Event()
        continue_confirm = Event()
        target_install_started = Event()
        original_read_bytes = Path.read_bytes
        original_replace = project_manager_module.os.replace

        def _paused_sample_read(path: Path) -> bytes:
            content = original_read_bytes(path)
            if path == sample:
                sample_read.set()
                assert continue_confirm.wait(timeout=2)
            return content

        def _observe_target_install(source, destination) -> None:
            if Path(destination) == target:
                target_install_started.set()
            original_replace(source, destination)

        monkeypatch.setattr(Path, "read_bytes", _paused_sample_read)
        monkeypatch.setattr(project_manager_module.os, "replace", _observe_target_install)

        with client, ThreadPoolExecutor(max_workers=1) as executor:
            request = executor.submit(
                client.post,
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": task_id},
            )
            assert sample_read.wait(timeout=2)
            with pm.locked_project_script_snapshot("demo", "episode_1.json"):
                continue_confirm.set()
                assert not target_install_started.wait(timeout=0.5)
                assert original_read_bytes(target) == b"old-reference-audio"

            response = request.result(timeout=2)

        assert response.status_code == 200
        assert target_install_started.is_set()
        assert original_read_bytes(target) == b"new-reference-audio"

    def test_confirm_invalid_character_name_400_not_500(self, tmp_path, monkeypatch, db_factory):
        client, _queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/a%3Ab/voice-sample/confirm",
                json={"task_id": "task-1"},
            )

        assert res.status_code == 400

    def test_confirm_unknown_task_404(self, tmp_path, monkeypatch, db_factory):
        client, _queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": "missing"},
            )

        assert res.status_code == 404

    def test_confirm_task_for_different_character_404(self, tmp_path, monkeypatch, db_factory):
        client, queue, pm, project_path = _setup_client(tmp_path, monkeypatch, db_factory)
        pm.add_character("demo", "另一个", "other")
        rel = self._write_sample(project_path, "另一个")
        task_id = _seed_voice_sample_task(queue, resource_id="另一个", status="succeeded", result={"file_path": rel})

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": task_id},
            )

        assert res.status_code == 404

    def test_confirm_not_succeeded_400(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)
        task_id = _seed_voice_sample_task(queue, resource_id="艾莉", status="running")

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": task_id},
            )

        assert res.status_code == 400

    def test_confirm_missing_result_file_path_400(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)
        task_id = _seed_voice_sample_task(queue, resource_id="艾莉", status="succeeded", result={})

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": task_id},
            )

        assert res.status_code == 400

    def test_confirm_missing_sample_file_404(self, tmp_path, monkeypatch, db_factory):
        """任务已 succeeded 且 result.file_path 非空，但样本文件在磁盘上不存在。"""
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)
        task_id = _seed_voice_sample_task(
            queue,
            resource_id="艾莉",
            status="succeeded",
            result={"file_path": "audio/voice_sample__艾莉__task-1.wav"},
        )

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": task_id},
            )

        assert res.status_code == 404

    def test_confirm_replaces_stale_reference_audio_with_different_extension(self, tmp_path, monkeypatch, db_factory):
        """角色已有 reference_audio 指向不同扩展名的旧文件：确认后新文件写入且旧文件被清理。"""
        client, queue, pm, project_path = _setup_client(
            tmp_path, monkeypatch, db_factory, reference_audio="characters/refs_audio/艾莉.mp3"
        )
        old_audio_path = project_path / "characters" / "refs_audio" / "艾莉.mp3"
        old_audio_path.parent.mkdir(parents=True, exist_ok=True)
        old_audio_path.write_bytes(b"old-mp3-bytes")

        rel = self._write_sample(project_path, "艾莉")
        task_id = _seed_voice_sample_task(queue, resource_id="艾莉", status="succeeded", result={"file_path": rel})

        with client:
            res = client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": task_id},
            )

        assert res.status_code == 200
        assert (project_path / "characters" / "refs_audio" / "艾莉.wav").exists()
        assert not old_audio_path.exists()
        assert pm.load_project("demo")["characters"]["艾莉"]["reference_audio"] == "characters/refs_audio/艾莉.wav"
