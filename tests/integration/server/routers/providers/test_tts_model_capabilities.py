"""音色接口从静态声明读取自定义端点的能力和本地化音色。"""

import httpx2
import pytest
from fastapi import FastAPI

from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from server.http.error_handlers import register_error_handlers
from server.routers.system import system_config
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.fakes import bind_session_factory
from tests.http_capture import capture_http


@pytest.fixture
async def tts_config_client(db_factory, monkeypatch: pytest.MonkeyPatch):
    from tests.fakes import bind_session_factory

    bind_session_factory(monkeypatch, db_factory)
    app = FastAPI()
    register_error_handlers(app)

    async def get_session():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[system_config.get_async_session] = get_session
    override_auth(app)
    app.include_router(system_config.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as api:
        yield api


async def test_legacy_text_defaults_are_ignored_and_not_rewritten(db_factory, tts_config_client):
    from lib.config.service import ConfigService

    legacy = {"default_text_backend": "old", "text_backend_simple": "old/simple", "text_backend_complex": "old/complex"}
    async with db_factory() as session:
        config = ConfigService(session)
        for key, value in legacy.items():
            await config.set_setting(key, value)
        await session.commit()
    url = "/api/v1/system/config"
    assert legacy.keys().isdisjoint((await tts_config_client.get(url)).json()["settings"])
    assert (await tts_config_client.patch(url, json={"video_generate_audio": False})).status_code == 200
    async with db_factory() as session:
        assert legacy.items() <= (await ConfigService(session).get_all_settings()).items()


@pytest.mark.parametrize(
    ("endpoint", "model", "supports_speed", "first_voice"),
    [
        (
            "dashscope-tts",
            "qwen3-tts-flash",
            False,
            {"id": "Cherry", "label": "Cherry — Warm, upbeat natural young female voice"},
        ),
        (
            "dashscope-speech-synthesizer",
            "qwen-audio-3.1-tts-plus",
            True,
            {"id": "longanhuan_v3.1", "label": "Long Anhuan — Female voice"},
        ),
    ],
)
async def test_voices_follow_model_endpoint_and_request_locale(
    db_factory, tts_config_client, endpoint, model, supports_speed, first_voice
):
    async with db_factory() as session:
        provider = CustomProvider(
            display_name="TTS", discovery_format="openai", base_url="https://tts.test", api_key="test"
        )
        session.add(provider)
        await session.flush()
        session.add(
            CustomProviderModel(
                provider_id=provider.id, model_id=model, display_name=model, endpoint=endpoint, is_enabled=True
            )
        )
        await session.commit()
        backend = f"{provider.provider_id}/{model}"

    with capture_http():
        response = await tts_config_client.get(
            "/api/v1/system/tts-model-capabilities",
            params={"backend": backend},
            headers={"Accept-Language": "en"},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["supports_speed"] is supports_speed
    assert body["voices"][0] == first_voice


@pytest.mark.parametrize(
    ("endpoint", "known_model", "unknown_model", "known_voice"),
    [
        ("dashscope-speech-synthesizer", "qwen-audio-3.0-tts-plus", "qwen-audio-3.1-tts-next", "longanlingxin"),
        ("minimax-tts", "speech-2.8-hd", "speech-2.9-hd", "male-qn-qingse"),
    ],
)
async def test_same_endpoint_unknown_model_lists_no_voices(
    db_factory, tts_config_client, endpoint, known_model, unknown_model, known_voice
):
    async with db_factory() as session:
        provider = CustomProvider(
            display_name="TTS", discovery_format="openai", base_url="https://tts.test", api_key="test"
        )
        session.add(provider)
        await session.flush()
        for model in (known_model, unknown_model):
            session.add(
                CustomProviderModel(
                    provider_id=provider.id, model_id=model, display_name=model, endpoint=endpoint, is_enabled=True
                )
            )
        await session.commit()
        provider_id = provider.provider_id

    with capture_http():
        known, unknown = [
            await tts_config_client.get(
                "/api/v1/system/tts-model-capabilities", params={"backend": f"{provider_id}/{model}"}
            )
            for model in (known_model, unknown_model)
        ]
    assert known.status_code == unknown.status_code == 200
    assert known_voice in [v["id"] for v in known.json()["voices"]]
    assert unknown.json() == {**known.json(), "voices": []}


async def test_discovered_model_requires_voice_before_pinning_the_group(db_factory, tts_config_client, monkeypatch):
    from lib.config.recommended_models import FROZEN_SETTING_KEY
    from lib.config.service import ConfigService

    bind_session_factory(monkeypatch, db_factory)
    async with db_factory() as session:
        provider = CustomProvider(
            display_name="Relay", discovery_format="openai", base_url="https://relay.test", api_key=""
        )
        session.add(provider)
        await session.flush()
        session.add(
            CustomProviderModel(
                provider_id=provider.id,
                model_id="reader",
                display_name="Reader",
                endpoint="openai-tts",
                is_default=True,
                is_enabled=True,
            )
        )
        pair = f"{provider.provider_id}/reader"
        settings = ConfigService(session)
        await settings.set_setting(FROZEN_SETTING_KEY, "[]")
        await settings.set_setting("narration_voice", "orphan")
        await settings.set_setting("narration_speed", "1.2")
        await session.commit()
    auto = await tts_config_client.get("/api/v1/system/config/auto-backends")
    assert auto.json()["audio"] == pair
    initial = (await tts_config_client.get("/api/v1/system/config")).json()["settings"]
    assert (initial["default_audio_backend"], initial["narration_voice"], initial["narration_speed"]) == ("", "", None)
    saved = (
        await tts_config_client.patch(
            "/api/v1/system/config", json={"default_audio_backend": pair, "narration_voice": "reader-1"}
        )
    ).json()["settings"]
    assert (saved["default_audio_backend"], saved["narration_voice"], saved["narration_speed"]) == (
        pair,
        "reader-1",
        None,
    )


async def test_atomic_audio_group_transitions(tts_config_client):
    url = "/api/v1/system/config"

    async def patch(**fields):
        return await tts_config_client.patch(url, json=fields)

    assert (
        await patch(default_audio_backend="gemini-aistudio/gemini-3.8-flash-tts", narration_speed=1.4)
    ).status_code == 200
    for invalid in (
        {"narration_voice": "unknown"},
        {"default_audio_backend": "minimax/speech-2.8-hd", "narration_speed": 2.1},
        {"default_audio_backend": "custom-8/missing", "narration_voice": "alloy"},
        {"default_audio_backend": None, "narration_voice": "Zephyr"},
        {"narration_voice": ""},
    ):
        assert (await patch(**invalid)).status_code == 422
        settings = (await tts_config_client.get(url)).json()["settings"]
        assert (
            settings["default_audio_backend"],
            settings["narration_voice"],
            settings["narration_speed"],
        ) == ("gemini-aistudio/gemini-3.8-flash-tts", "Zephyr", 1.4)

    from lib.backends.audio_profiles import endpoint_profile
    from lib.i18n import DEFAULT_LOCALE, translate_or
    from lib.infra.api_errors import UnprocessableError

    for non_positive in (0, -1.0):
        bad_speed = await patch(default_audio_backend="minimax/speech-2.8-hd", narration_speed=non_positive)
        assert bad_speed.status_code == 422
        assert bad_speed.json()["detail"] == translate_or("narration_tts_speed_invalid", DEFAULT_LOCALE)
    for non_finite in (float("nan"), float("inf")):
        with pytest.raises(UnprocessableError, match="narration_tts_speed_invalid"):
            endpoint_profile("minimax-tts", "speech-2.8-hd").validate("male-qn-qingse", non_finite)

    switched = (await patch(default_audio_backend="dashscope/qwen3-tts-flash")).json()["settings"]
    assert (switched["narration_voice"], switched["narration_speed"]) == ("Cherry", None)
    assert (await patch(narration_voice="my-cloned-voice")).status_code == 200
    cleared = (await patch(default_audio_backend=None)).json()["settings"]
    assert (cleared["default_audio_backend"], cleared["narration_voice"], cleared["narration_speed"]) == ("", "", None)


async def test_audition_sends_unsaved_model_and_tags_without_pinning_settings(db_factory, tts_config_client):
    import io
    import wave

    from lib.db.repositories.custom_provider_repo import CustomProviderRepository
    from tests.http_capture import only_request, request_json

    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Audition",
            discovery_format="openai",
            base_url="https://tts.example.com/v1",
            api_key="test",
            models=[{"model_id": "reader/2", "display_name": "Reader", "endpoint": "openai-tts", "is_enabled": True}],
        )
        await session.commit()
        provider_id = provider.provider_id
    sample = io.BytesIO()
    with wave.open(sample, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        w.writeframes(bytes(3200))
    settings = "/api/v1/system/config"
    url = "/api/v1/system/tts-audition"
    before = (await tts_config_client.get(settings)).json()["settings"]
    draft = {
        "provider": provider_id,
        "model": "reader/2",
        "voice": " Ada ",
        "speed": 1.25,
        "text": "[叹气]你好 (laugh)",
    }
    with capture_http() as router:
        post = router.post("https://tts.example.com/v1/audio/speech").mock(
            return_value=httpx2.Response(200, content=sample.getvalue(), headers={"Content-Type": "audio/wav"})
        )
        for invalid in (
            {"voice": " "},
            {"speed": -1},
            {"direction": "calm"},
            {"text": "x" * 201},
            {"model": "missing"},
        ):
            rejected = await tts_config_client.post(url, json={**draft, **invalid})
            assert rejected.status_code == 422, rejected.text
        response = await tts_config_client.post(url, json=draft)
        assert response.status_code == 200, response.text
        assert request_json(only_request(post)) == {
            "model": "reader/2",
            "input": draft["text"],
            "voice": "Ada",
            "speed": 1.25,
            "response_format": "wav",
        }
    assert response.headers["content-type"] == "audio/wav"
    assert response.content == sample.getvalue()
    assert (await tts_config_client.get(settings)).json()["settings"] == before


async def test_dynamic_voices_refresh_and_audition_cleanup(db_factory, tts_config_client, monkeypatch):
    import asyncio

    from lib.backends.audio_backends import AudioCapabilities, AudioSynthesisResult, VoiceOption
    from lib.config import tts
    from lib.config.resolver import ConfigResolver
    from tests.fakes import write_backend_output

    caps = AudioCapabilities(supports_dynamic_voices=True, supports_direction=True, supports_paralinguistic_tags=True)
    requests = []

    class DynamicBackend:
        calls = 0

        def audio_capabilities(self):
            return caps

        async def list_voices(self):
            self.calls += 1
            if self.calls == 2:
                raise TimeoutError()
            return [VoiceOption(str(self.calls), "Personal")]

        async def synthesize(self, request):
            requests.append(request)
            await write_backend_output(request.output_path, b"ID3audio" if len(requests) == 1 else b"")
            return AudioSynthesisResult("custom-9", "reader", request.text, request.output_path)

    backend = DynamicBackend()

    async def resolve(provider, model):
        assert (provider, model) == ("custom-9", "reader")
        return backend

    async def model_profile(session, provider, model):
        return caps

    monkeypatch.setattr(system_config, "_resolve_settings_audio", resolve)
    monkeypatch.setattr(system_config, "model_profile", model_profile)
    monkeypatch.setattr(tts, "model_profile", model_profile)
    for count in (1, 2, 3):
        res = await tts_config_client.get(
            "/api/v1/system/tts-model-capabilities", params={"backend": "custom-9/reader"}
        )
        assert res.status_code == 200
        assert res.json()["supports_direction"]
        assert res.json()["supports_paralinguistic_tags"]
        assert res.json()["voices_unavailable"] is (count == 2)
        assert res.json()["voices"] == ([] if count == 2 else [{"id": str(count), "label": "Personal"}])
    for status in (200, 502):
        res = await tts_config_client.post(
            "/api/v1/system/tts-audition",
            json={
                "provider": "custom-9",
                "model": "reader",
                "voice": "3",
                "language_type": "English",
                "direction": " warmly ",
            },
        )
        assert res.status_code == status, res.text
        if status == 200:
            assert res.headers["content-type"] == "audio/mpeg"
        assert requests[-1].direction == "warmly"
        assert requests[-1].text.isascii()
        assert not await asyncio.to_thread(requests[-1].output_path.parent.exists)
    patch = {"default_audio_backend": "custom-9/reader", "narration_voice": "3", "narration_direction": " softly "}
    saved = await tts_config_client.patch("/api/v1/system/config", json=patch)
    assert saved.json()["settings"]["narration_direction"] == "softly"
    inherited = await ConfigResolver(db_factory).resolve_tts_synthesis_settings({"narration_delivery": "use_tts"})
    assert inherited.direction == "softly"
    cleared = await tts_config_client.patch("/api/v1/system/config", json={"default_audio_backend": None})
    assert cleared.json()["settings"]["narration_direction"] is None


@pytest.mark.parametrize("kind", ["prompt_only", "design"])
async def test_model_probe_without_a_preset(kind, db_factory, monkeypatch):
    from lib.backends.audio_backends import AudioCapabilities, AudioSynthesisResult, VoiceSourceKind
    from lib.config.resolver import ConfigResolver
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository
    from lib.video_runtime import model_test
    from tests.fakes import write_backend_output

    class Probe:
        model = "probe"

        def audio_capabilities(self):
            return AudioCapabilities(
                supported_voice_sources=frozenset({VoiceSourceKind(kind)}), supports_narration_tts=False
            )

        async def synthesize(self, request):
            assert request.voice_source.kind.value == kind
            await write_backend_output(request.output_path, b"audio")
            return AudioSynthesisResult("custom-1", self.model, request.text, request.output_path)

    async def assemble(spec):
        return Probe()

    monkeypatch.setattr(model_test, "assemble_audio", assemble)
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Test",
            discovery_format="openai",
            base_url="https://tts.example.com/v1",
            api_key="test",
            models=[{"model_id": "probe", "display_name": "Probe", "endpoint": "openai-tts", "is_enabled": True}],
        )
        await session.commit()
        result = await model_test.run_saved_model_test(
            provider.provider_id, "probe", session, ConfigResolver(db_factory), lambda key, **kwargs: key
        )
        assert result.success, result
