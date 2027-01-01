"""角色 TTS 参考音频试听样本端点集成测试（真实 ProjectManager + 真实 SQLite GenerationQueue）。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient

import lib.project.project_manager as project_manager_module
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import NoAvailableProviderError, ProviderModel
from lib.db.repositories.task_repo import TaskRepository
from lib.generation.generation_queue import GenerationQueue
from lib.i18n.zh import errors as zh_errors
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import resource_relative_path
from server.routers.generation import generate
from tests.factories import wav_bytes
from tests.fakes import use_audio_read_identity
from tests.integration.server.routers.generation.app_support import build_generation_app


def _seed_project(tmp_path: Path, *characters: str) -> tuple[ProjectManager, Path]:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo", content_mode="narration")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    for name in characters or ("艾莉",):
        pm.add_character("demo", name, "desc")
    return pm, pm.get_project_path("demo")


def _build_app(
    monkeypatch,
    pm: ProjectManager,
    session_factory,
    *,
    audio_provider_ready: bool = True,
    resolve_error: Exception | None = None,
) -> tuple[FastAPI, GenerationQueue]:
    async def _resolve(self, project, payload=None):
        if resolve_error is not None:
            raise resolve_error
        if not audio_provider_ready:
            raise ValueError("未找到可用的 audio 供应商")
        return ProviderModel("dashscope", "qwen3-tts-flash")

    use_audio_read_identity(monkeypatch, _resolve)

    return build_generation_app(monkeypatch, pm, session_factory)


def _write_sample(project_path: Path, char_name: str, content: bytes = b"fake-wav") -> str:
    rel = resource_relative_path("audio", f"voice_sample__{char_name}")
    abs_path = project_path / rel
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    abs_path.write_bytes(content)
    return rel


async def _seed_voice_sample_task(
    queue: GenerationQueue,
    *,
    resource_id: str,
    status: str = "succeeded",
    result: dict | None = None,
) -> str:
    async with queue.session_factory() as session:
        enq = await TaskRepository(session).enqueue(
            project_name="demo",
            task_type="voice_sample",
            media_type="audio",
            resource_id=resource_id,
        )
    tid = enq["task_id"]
    claimed = await queue.claim_next_task(media_type="audio")
    assert claimed is not None
    assert claimed["task_id"] == tid
    if status == "succeeded":
        await queue.mark_task_succeeded(tid, result=result if result is not None else {})
    return tid


class TestGenerateCharacterVoiceSample:
    async def test_enqueue_success(self, tmp_path, monkeypatch, db_factory):
        pm, _dir = _seed_project(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "你好，这是一段声音示例。", "voice": "Cherry"},
            )

        assert res.status_code == 200
        body = res.json()
        assert body["success"] is True
        assert body["deduped"] is False
        stored = await queue.get_task(body["task_id"])
        assert stored is not None
        assert (stored["task_type"], stored["media_type"], stored["resource_id"]) == ("voice_sample", "audio", "艾莉")
        assert stored["payload"]["prompt"] == "你好，这是一段声音示例。"
        assert stored["payload"]["voice"] == "Cherry"

    @pytest.mark.parametrize(
        ("char_path", "payload", "expected_status"),
        [
            ("不存在", {"text": "你好", "voice": "Cherry"}, 404),
            ("a%3Ab", {"text": "你好", "voice": "Cherry"}, 400),
            ("艾莉", {"text": "   ", "voice": "Cherry"}, 400),
            ("艾莉", {"text": "长" * (generate.VOICE_SAMPLE_TEXT_MAX_LENGTH + 1), "voice": "Cherry"}, 400),
            ("艾莉", {"text": "你好", "voice": "  "}, 400),
        ],
    )
    async def test_invalid_voice_sample_requests_enqueue_zero_tasks(
        self, tmp_path, monkeypatch, db_factory, char_path, payload, expected_status
    ):
        pm, _dir = _seed_project(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(f"/api/v1/projects/demo/characters/{char_path}/voice-sample", json=payload)

        assert res.status_code == expected_status
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_audio_provider_errors_enqueue_zero_tasks(self, tmp_path, monkeypatch, db_factory):
        pm, _dir = _seed_project(tmp_path)

        app_unconf, queue = _build_app(monkeypatch, pm, db_factory, audio_provider_ready=False)
        async with AsyncClient(transport=ASGITransport(app=app_unconf), base_url="http://test") as client:
            r1 = await client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "你好", "voice": "Cherry"},
            )
            assert r1.status_code == 400

        app_no_default, _q = _build_app(
            monkeypatch,
            pm,
            db_factory,
            resolve_error=NoAvailableProviderError("没有设置 audio 默认模型", media_type="audio"),
        )
        async with AsyncClient(transport=ASGITransport(app=app_no_default), base_url="http://test") as client:
            r2 = await client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "你好", "voice": "Cherry"},
            )
            assert r2.status_code == 400
            assert r2.json()["detail"] == zh_errors.MESSAGES["audio_default_model_not_set"]

        app_unsupported, _q = _build_app(
            monkeypatch,
            pm,
            db_factory,
            resolve_error=ModelNotInCatalogError(provider_id="kling", model_id="", media_type="audio"),
        )
        async with AsyncClient(transport=ASGITransport(app=app_unsupported), base_url="http://test") as client:
            r3 = await client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample",
                json={"text": "你好", "voice": "Cherry"},
                headers={"Accept-Language": "en"},
            )
            assert r3.status_code == 400
            assert "does not support audio generation" in r3.json()["detail"]

        assert (await queue.list_tasks(project_name="demo"))["items"] == []


class TestConfirmCharacterVoiceSample:
    async def test_confirm_writes_reference_audio_and_cleans_stale_extension(self, tmp_path, monkeypatch, db_factory):
        """确认试听样本写入 characters/refs_audio/艾莉.wav，替换并清理不同扩展名的旧文件。"""
        pm, project_path = _seed_project(tmp_path)
        old_audio_path = project_path / "characters" / "refs_audio" / "艾莉.mp3"
        old_audio_path.parent.mkdir(parents=True, exist_ok=True)
        old_audio_path.write_bytes(b"old-mp3-bytes")
        pm.update_character_reference_audio("demo", "艾莉", "characters/refs_audio/艾莉.mp3")

        rel = _write_sample(project_path, "艾莉")
        app, queue = _build_app(monkeypatch, pm, db_factory)
        tid = await _seed_voice_sample_task(queue, resource_id="艾莉", result={"file_path": rel})

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": tid},
            )

        assert res.status_code == 200
        assert res.json()["success"] is True
        assert res.json()["path"] == "characters/refs_audio/艾莉.wav"
        assert (project_path / "characters" / "refs_audio" / "艾莉.wav").read_bytes() == b"fake-wav"
        assert not old_audio_path.exists()
        assert pm.load_project("demo")["characters"]["艾莉"]["reference_audio"] == "characters/refs_audio/艾莉.wav"

    async def test_confirm_legacy_decomposed_character_key(self, tmp_path, monkeypatch, db_factory):
        pm, project_path = _seed_project(tmp_path, "Café")
        legacy = "Cafe\u0301"

        def use_legacy_key(project):
            characters = project["characters"]
            characters[legacy] = characters.pop("Café")

        pm.update_project("demo", use_legacy_key)
        app, queue = _build_app(monkeypatch, pm, db_factory)
        rel = _write_sample(project_path, legacy)
        tid = await _seed_voice_sample_task(queue, resource_id=legacy, result={"file_path": rel})
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/characters/Café/voice-sample/confirm", json={"task_id": tid}
            )

        assert response.status_code == 200, response.text
        characters = pm.load_project("demo")["characters"]
        assert characters.keys() == {legacy}
        assert (project_path / characters[legacy]["reference_audio"]).read_bytes() == b"fake-wav"

    async def test_confirm_waits_for_video_selection_before_replacing_reference_audio(
        self, tmp_path, monkeypatch, file_db_factory
    ):
        pm, project_path = _seed_project(tmp_path)
        (project_path / "scripts" / "episode_1.json").write_text(
            '{"episode": 1, "content_mode": "narration", "segments": []}',
            encoding="utf-8",
        )
        target = project_path / "characters" / "refs_audio" / "艾莉.wav"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"old-reference-audio")
        pm.update_character_reference_audio("demo", "艾莉", "characters/refs_audio/艾莉.wav")
        sample_rel = _write_sample(project_path, "艾莉", b"new-reference-audio")
        app, queue = _build_app(monkeypatch, pm, file_db_factory)
        tid = await _seed_voice_sample_task(queue, resource_id="艾莉", result={"file_path": sample_rel})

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

        with TestClient(app, raise_server_exceptions=False) as client, ThreadPoolExecutor(max_workers=1) as executor:
            request = executor.submit(
                client.post,
                "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                json={"task_id": tid},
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

    async def test_confirm_rejections_leave_project_and_audio_unchanged(self, tmp_path, monkeypatch, db_factory):
        pm, project_path = _seed_project(tmp_path, "艾莉", "另一个")
        other_rel = _write_sample(project_path, "另一个")
        app, queue = _build_app(monkeypatch, pm, db_factory)

        tid_other = await _seed_voice_sample_task(queue, resource_id="另一个", result={"file_path": other_rel})
        tid_running = await _seed_voice_sample_task(queue, resource_id="艾莉", status="running")
        before = pm.load_project("demo")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (
                await client.post(
                    "/api/v1/projects/demo/characters/a%3Ab/voice-sample/confirm",
                    json={"task_id": tid_other},
                )
            ).status_code == 400
            assert (
                await client.post(
                    "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                    json={"task_id": "missing"},
                )
            ).status_code == 404
            assert (
                await client.post(
                    "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                    json={"task_id": tid_other},
                )
            ).status_code == 404
            assert (
                await client.post(
                    "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                    json={"task_id": tid_running},
                )
            ).status_code == 400

            await queue.mark_task_succeeded(tid_running, result={})
            assert (
                await client.post(
                    "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                    json={"task_id": tid_running},
                )
            ).status_code == 400

            tid_missing_file = await _seed_voice_sample_task(
                queue, resource_id="艾莉", result={"file_path": "audio/voice_sample__艾莉__missing.wav"}
            )
            assert (
                await client.post(
                    "/api/v1/projects/demo/characters/艾莉/voice-sample/confirm",
                    json={"task_id": tid_missing_file},
                )
            ).status_code == 404

        assert pm.load_project("demo") == before
        refs_dir = project_path / "characters" / "refs_audio"
        assert not refs_dir.exists() or not any(refs_dir.iterdir())


@pytest.mark.parametrize("mode", ["design", "reference", "preset"])
async def test_breezeblue_character_sample_through_confirmation(mode, tmp_path, monkeypatch, db_factory):
    import base64

    from arcreel_catalog_core import parse_entry
    from lib.config.service import ConfigService
    from server.services.tasks import generation_context, generation_tasks
    from tests.catalog_support import catalog_of, install_catalog
    from tests.http_capture import capture_http, only_request, request_json
    from tests.integration.server.services.tasks.generation_tasks_support import mutate_project_json

    entry = parse_entry(
        {
            "maker": "breezeblue",
            "name": "breeze-tts-2",
            "display_name": "Breeze-TTS-2",
            "media_type": "audio",
            "facts": {},
        }
    )
    install_catalog(monkeypatch, catalog_of((entry,), {"breezeblue": (entry.key.ref,)}), app_version="1.3.0")
    pm, path = _seed_project(tmp_path)
    pm.add_character("demo", "小蓝", "desc", voice_style="温柔低沉")
    mutate_project_json(path, lambda p: p.update(audio_backend="breezeblue/breeze-tts-2"))
    app, queue = build_generation_app(monkeypatch, pm, db_factory)
    async with db_factory() as session:
        config = ConfigService(session)
        await config.set_provider_config("breezeblue", "api_key", "test")
        await config.set_provider_config("breezeblue", "base_url", "https://relay.example.com")
        await session.commit()
    sample = wav_bytes(4, sample_rate=16000)
    endpoint = "/api/v1/projects/demo/characters/小蓝/voice-sample"
    upstream = "https://relay.example.com/v1"
    with capture_http() as http, generation_context.bind_backend_cache():
        http.get(f"{upstream}/voices").respond(
            200, json={"voices": [{"voice_id": "blue", "name": "Blue", "voice_type": "personal"}]}
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            caps = (await client.get("/api/v1/projects/demo/audio-backend/voices?refresh=true")).json()
            assert caps["supported_voice_sources"] == ["design", "preset", "reference"]
            assert caps["voices"] == [{"id": "blue", "label": "Blue · personal"}]
            if mode == "reference":
                route = http.post(f"{upstream}/voice-previews/clone").respond(200, json={"generated_voice_id": "trial"})
                http.get(f"{upstream}/voice-previews/trial/stream").respond(200, content=sample)
                response = await client.post(
                    endpoint,
                    data={"voice_source_kind": mode},
                    files={"reference_audio": ("ref.wav", wav_bytes(3, sample_rate=16000), "audio/wav")},
                )
            elif mode == "design":
                route = http.post(f"{upstream}/voice-previews/design").respond(
                    200,
                    json={
                        "previews": [{"audio_base_64": base64.b64encode(sample).decode(), "media_type": "audio/wav"}]
                    },
                )
                response = await client.post(endpoint, json={"voice_source_kind": mode, "text": "试听"})
            else:
                route = http.post(f"{upstream}/text-to-speech/blue").respond(200, content=sample)
                response = await client.post(endpoint, json={"voice": "blue", "text": "试听", "direction": "温柔"})
            assert response.status_code == 200, response.text
            task = await queue.claim_next_task(media_type="audio")
            assert task is not None
            assert task["task_id"] == response.json()["task_id"]
            result = await generation_tasks.execute_generation_task(task, claimed_provider_id="breezeblue")
            await queue.mark_task_succeeded(task["task_id"], result=result)
            sent = only_request(route)
            if mode == "design":
                assert request_json(sent)["voice_description"] == "温柔低沉"
            elif mode == "reference":
                assert wav_bytes(3, sample_rate=16000) in sent.content
                assert not (path / task["payload"]["reference_audio_path"]).exists()
            else:
                assert request_json(sent)["instructions"] == "温柔"
            installed = path / "characters/refs_audio/小蓝.wav"
            assert not installed.exists()
            confirmed = await client.post(endpoint + "/confirm", json={"task_id": task["task_id"]})
            assert confirmed.status_code == 200
            assert installed.read_bytes() == sample


async def test_clone_rejects_short_upload_and_escaped_project_path(tmp_path, monkeypatch, db_factory):
    pm, path = _seed_project(tmp_path)
    app, queue = _build_app(monkeypatch, pm, db_factory)
    endpoint = "/api/v1/projects/demo/characters/艾莉/voice-sample"
    (path.parent / "secret.wav").write_bytes(wav_bytes(4, sample_rate=16000))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        short = await client.post(
            endpoint,
            data={"voice_source_kind": "reference"},
            files={"reference_audio": ("ref.wav", wav_bytes(2, sample_rate=16000), "audio/wav")},
        )
        escaped = await client.post(
            endpoint, json={"voice_source_kind": "reference", "reference_audio_path": "../secret.wav"}
        )
    assert short.status_code == escaped.status_code == 400
    assert (await queue.list_tasks(project_name="demo"))["items"] == []


async def test_mcp_clone_snapshots_project_file_and_releases_it_on_cancel(tmp_path, monkeypatch, db_factory):
    from lib.config.resolver import ConfigResolver
    from server.services.assets.voice_samples import (
        GenerateCharacterVoiceSampleRequest,
        generate_character_voice_sample,
    )
    from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest

    pm, directory = _seed_project(tmp_path)
    _, queue = _build_app(monkeypatch, pm, db_factory)
    original = directory / "voice.wav"
    original.write_bytes(wav_bytes(3, sample_rate=16000))
    outcome = await generate_character_voice_sample(
        ToolRequest(
            GenerateCharacterVoiceSampleRequest(
                character_name="艾莉", voice_source_kind="reference", reference_audio_path="voice.wav"
            )
        ),
        ProjectScope("demo", tmp_path),
        CallerContext("default", "mcp"),
        Services(pm, ConfigResolver(db_factory), queue, db_factory),
    )
    assert outcome.value is not None
    task = await queue.get_task(outcome.value.task_id)
    assert task is not None
    copy = directory / task["payload"]["reference_audio_path"]
    assert copy != original
    assert copy.read_bytes() == original.read_bytes()
    await queue.cancel_task(outcome.value.task_id)
    assert original.exists()
    assert not copy.exists()
