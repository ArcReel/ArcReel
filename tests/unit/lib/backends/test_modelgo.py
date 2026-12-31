"""ModelGo 赞助商预设：模型发现给出的调用端点与路径覆盖，落成普通自定义供应商后发出的真实请求。

预设下线后（``SPONSOR_PRESETS`` 清空），按发现结果保存的供应商与模型行照常发出同样的请求。
"""

from functools import partial
from pathlib import Path

import httpx2
import pytest

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.audio_backends.base import AudioSynthesisRequest
from lib.backends.gemini_shared import create_gemini_client
from lib.backends.image_backends.base import ImageGenerationRequest, ReferenceImage
from lib.backends.text_backends.base import TextGenerationRequest
from lib.backends.voice_sources import PresetVoice
from lib.config import sponsors
from lib.custom_provider.discovery import discover_models
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from tests.custom_backend_support import create_custom_backend
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request

ROOT = "https://api.modelgo.ai"
SEEDREAM_PATHS = {"generate": "/v1/images/generations"}
MINIMAX_H3_PATHS = {"submit": "/minimax/v2/video_generation", "poll": "/minimax/v2/video_generation/{{ task_id }}"}

# 模型 ID → 发现给出的（调用端点, 路径覆盖）。末两项是 GPT 的 Chat 专属变体，不改走 Responses。
DISCOVERED = {
    "MiniMax-H3": ("minimax-h3", MINIMAX_H3_PATHS),
    "claude-sonnet-5.5": ("anthropic-messages", None),
    "doubao-seedance-2.0-mini": ("ark-seedance-2", None),
    "doubao-seedance-2.5": ("ark-seedance-2-5", None),
    "doubao-seedream-4.0": ("ark-seedream-4", SEEDREAM_PATHS),
    "doubao-seedream-5.0-flash": ("ark-seedream-4", SEEDREAM_PATHS),
    "gemini-3-pro-image": ("gemini-image", None),
    "gemini-3.1-flash-image": ("gemini-image", None),
    "gemini-3.5-flash": ("openai-chat", None),
    "glm-5.3": ("openai-chat", None),
    "gpt-5.4": ("openai-responses", None),
    "gpt-image-2": ("openai-images", None),
    "kimi-k3": ("openai-chat", None),
    "speech-2.8-hd": ("minimax-tts", None),
    "speech-2.8-turbo": ("minimax-tts", None),
    "gpt-4o-audio-preview": ("openai-chat", None),
    "gpt-realtime": ("openai-chat", None),
}


async def _discover(model_ids) -> list[dict]:
    with capture_http() as router:
        route = router.get(f"{ROOT}/v1/models").respond(json={"data": [{"id": mid} for mid in model_ids]})
        models = await discover_models(discovery_format="openai", base_url=ROOT, api_key="test-key")
        assert only_request(route).headers["authorization"] == "Bearer test-key"
    return models


async def test_discovery_assigns_modelgo_endpoints_and_path_overrides():
    models = {m["model_id"]: m for m in await _discover(DISCOVERED)}

    assert {mid: (m["endpoint"], m["path_overrides"]) for mid, m in models.items()} == DISCOVERED
    by_endpoint = {"ark-seedream-3": SEEDREAM_PATHS, "ark-seedream-4": SEEDREAM_PATHS, "minimax-h3": MINIMAX_H3_PATHS}
    assert all(m["path_overrides_by_endpoint"] == by_endpoint for m in models.values())
    # 改为对应其他媒体类型时同样按预设：Gemini 文本走 Chat、Claude 走 Messages，Gemini 图片不变。
    assert models["gemini-3.1-flash-image"]["endpoint_by_media_type"]["text"] == "openai-chat"
    assert models["claude-sonnet-5.5"]["endpoint_by_media_type"]["text"] == "anthropic-messages"
    assert models["gemini-3.5-flash"]["endpoint_by_media_type"]["image"] == "gemini-image"


async def test_discovery_on_other_hosts_keeps_name_inference():
    with capture_http() as router:
        router.get("https://relay.example.com/v1/models").respond(
            json={"data": [{"id": "gemini-3.5-flash"}, {"id": "MiniMax-H3"}]}
        )
        models = await discover_models(discovery_format="openai", base_url="https://relay.example.com", api_key="k")

    assert [(m["endpoint"], m["path_overrides"], m["path_overrides_by_endpoint"]) for m in models] == [
        ("minimax-h3", None, {}),
        ("gemini-generate", None, {}),
    ]


class RequestCaptured(BaseException):
    """Stop at the transport without depending on SDK-specific response parsing."""


@pytest.mark.parametrize("sunset", [False, True], ids=["sponsored", "sunset"])
@pytest.mark.parametrize(
    ("media", "model", "path", "auth"),
    [
        ("text", "glm-5.3", "/v1/chat/completions", "authorization"),
        ("text", "gemini-3.5-flash", "/v1/chat/completions", "authorization"),
        ("text", "gpt-5.4", "/v1/responses", "authorization"),
        ("text", "claude-sonnet-5.5", "/v1/messages", "x-api-key"),
        ("image", "gpt-image-2", "/v1/images/generations", "authorization"),
        ("image", "gpt-image-2", "/v1/images/edits", "authorization"),
        ("image", "doubao-seedream-5.0-flash", "/v1/images/generations", "authorization"),
        ("image", "gemini-3.1-flash-image", "/v1beta/models/gemini-3.1-flash-image:generateContent", "x-goog-api-key"),
        ("audio", "speech-2.8-hd", "/v1/t2a_v2", "authorization"),
        ("video", "doubao-seedance-2.0-mini", "/api/v3/contents/generations/tasks", "authorization"),
        ("video", "doubao-seedance-2.5", "/api/v3/contents/generations/tasks", "authorization"),
        ("video", "MiniMax-H3", "/minimax/v2/video_generation", "authorization"),
    ],
)
async def test_saved_modelgo_models_send_modelgo_requests(
    monkeypatch, tmp_path: Path, media: str, model: str, path: str, auth: str, sunset: bool
):
    (item,) = await _discover([model])
    provider = CustomProvider(
        id=1, display_name="ModelGo", discovery_format="openai", base_url=ROOT, api_key="test-key"
    )
    row = CustomProviderModel(
        model_id=item["model_id"],
        display_name=item["display_name"],
        endpoint=item["endpoint"],
        path_overrides=item["path_overrides"],
    )
    if sunset:
        monkeypatch.setattr(sponsors, "SPONSOR_PRESETS", {})
    # Use the SDK's httpx2 transport for Gemini too, so capture_http sees the final wire request.
    client = None
    if row.endpoint == "gemini-image":
        client = httpx2.AsyncClient()
        monkeypatch.setattr(
            "lib.backends.image_backends.gemini.create_gemini_client",
            partial(create_gemini_client, httpx_async_client=client),
        )
    backend = create_custom_backend(
        provider=provider, model_id=row.model_id, endpoint=row.endpoint, path_overrides=row.path_overrides
    )
    output = tmp_path / "out"
    refs = []
    if path.endswith("/edits"):
        ref = tmp_path / "ref.png"
        ref.write_bytes(image_bytes(3))
        refs.append(ReferenceImage(path=str(ref)))

    with capture_http() as router, bounded_poll_clock():
        if media == "video":
            data = {"task_id": "job"} if model == "MiniMax-H3" else {"id": "job"}
            router.post(ROOT + path).respond(json=data)
            router.get(ROOT + path + "/job").mock(side_effect=RequestCaptured())
        else:
            router.post(ROOT + path).mock(side_effect=RequestCaptured())
        if media == "text":
            call = backend.generate(TextGenerationRequest(prompt="test"))
        elif media == "audio":
            call = backend.synthesize(
                AudioSynthesisRequest(text="test", voice_source=PresetVoice("male-qn-qingse"), output_path=output)
            )
        elif media == "image":
            call = backend.generate(ImageGenerationRequest(prompt="test", output_path=output, reference_images=refs))
        else:
            call = backend.generate(VideoGenerationRequest(prompt="test", duration_seconds=5, output_path=output))
        with pytest.raises(RequestCaptured):
            await call

    if client is not None:
        await client.aclose()
    expected = [("POST", ROOT + path)]
    if media == "video":
        expected.append(("GET", ROOT + path + "/job"))
    assert [(req.method, str(req.url)) for (req,) in router.calls] == expected
    for (request,) in router.calls:
        assert request.headers[auth] == ("Bearer test-key" if auth == "authorization" else "test-key")
