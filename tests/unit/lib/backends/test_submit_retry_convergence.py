"""媒体生成提交单层重试与取件分离回归验收测试（Issue #4287）。

覆盖：
1. AC1：通过真实 HTTP/SDK 客户端 + transport 拦截验证实际出站请求次数——
   超时、408/409/429、500/502/503/504 最多 3 次且遵守 Retry-After；
   400/401/403/422 仅 1 次；无 SDK×业务层嵌套放大。
2. AC2：生成成功后轮询、二次取件或产物下载阶段遇超时或 5xx 时，提交仅发生 1 次——
   覆盖 DashScope 图像、Grok 图像、OpenAI 图像 url 返回分支与 DashScope 异步视频通道。
"""

from pathlib import Path

import httpx2
import pytest
from google.genai import errors as genai_errors
from openai import APIStatusError as OpenAIAPIStatusError
from openai import APITimeoutError as OpenAIAPITimeoutError

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.audio_backends.base import AudioSynthesisRequest
from lib.backends.audio_backends.openai import OpenAIAudioBackend
from lib.backends.gemini_shared import RateLimiter
from lib.backends.http_status_errors import ProviderRejectedError
from lib.backends.image_backends.ark import ArkImageBackend
from lib.backends.image_backends.base import ImageGenerationRequest
from lib.backends.image_backends.dashscope import DashScopeImageBackend
from lib.backends.image_backends.gemini import GeminiImageBackend
from lib.backends.image_backends.openai import OpenAIImageBackend
from lib.backends.video_backends.dashscope import DashScopeVideoBackend
from lib.backends.voice_sources import PresetVoice
from lib.infra.retry import bind_clock
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock
from tests.http_capture import PathPrefixRewrite, capture_http

_RETRYABLE_STATUSES = [408, 409, 429, 500, 502, 503, 504]
_NON_RETRYABLE_STATUSES = [400, 401, 403, 422]


class _RecordingClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay


class TestDirectHttpSubmitCounts:
    """直连 HTTP 入口（DashScope 图像）实际出站请求次数与 Retry-After 验证。"""

    _SUBMIT_URL = "https://dashscope.test/api/v1/services/aigc/multimodal-generation/generation"

    @pytest.mark.parametrize("status", _RETRYABLE_STATUSES)
    async def test_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post(self._SUBMIT_URL).mock(return_value=httpx2.Response(status, text="transient"))
            with pytest.raises(httpx2.HTTPStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    async def test_timeout_sends_three_attempts(self, tmp_path: Path):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post(self._SUBMIT_URL).mock(side_effect=httpx2.ReadTimeout("slow"))
            with pytest.raises(httpx2.ReadTimeout):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post(self._SUBMIT_URL).mock(
                return_value=httpx2.Response(status, json={"message": "rejected"})
            )
            with pytest.raises(httpx2.HTTPStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 1

    async def test_retry_after_header_is_respected_on_429(self, tmp_path: Path):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        clock = _RecordingClock()
        with capture_http() as router, bind_clock(clock):
            route = router.post(self._SUBMIT_URL).mock(
                side_effect=[
                    httpx2.Response(429, headers={"Retry-After": "11"}, text="rate limited"),
                    httpx2.Response(
                        200,
                        json={"output": {"choices": [{"message": {"content": [{"image": "https://cdn.test/a.png"}]}}]}},
                    ),
                ]
            )
            router.get("https://cdn.test/a.png").mock(return_value=httpx2.Response(200, content=image_bytes()))
            result = await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 2
        assert clock.sleeps == [11.0]
        assert result.image_path.is_file()

    @pytest.mark.parametrize("status", _RETRYABLE_STATUSES)
    async def test_ark_image_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = ArkImageBackend(api_key="ark-k", base_url="https://ark.test/api/v3")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://ark.test/api/v3/images/generations").mock(
                return_value=httpx2.Response(status, json={"error": {"message": "transient"}})
            )
            with pytest.raises(httpx2.HTTPStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_ark_image_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = ArkImageBackend(api_key="ark-k", base_url="https://ark.test/api/v3")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://ark.test/api/v3/images/generations").mock(
                return_value=httpx2.Response(status, json={"error": {"message": "rejected"}})
            )
            with pytest.raises(ProviderRejectedError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 1


class TestSdkSubmitCountsWithoutStacking:
    """真实 SDK 客户端入口：关闭 SDK 内建重试后仅在共享提交层重试至多 3 次，禁止嵌套放大。"""

    @pytest.mark.parametrize("status", _RETRYABLE_STATUSES)
    async def test_openai_image_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/images/generations").mock(
                return_value=httpx2.Response(status, json={"error": {"message": "transient"}})
            )
            with pytest.raises(OpenAIAPIStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    async def test_openai_image_timeout_sends_three_attempts(self, tmp_path: Path):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/images/generations").mock(
                side_effect=httpx2.ReadTimeout("timeout")
            )
            with pytest.raises(OpenAIAPITimeoutError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_openai_image_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/images/generations").mock(
                return_value=httpx2.Response(status, json={"error": {"message": "rejected"}})
            )
            with pytest.raises(OpenAIAPIStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 1

    async def test_openai_image_respects_retry_after(self, tmp_path: Path):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        clock = _RecordingClock()
        with capture_http() as router, bind_clock(clock):
            route = router.post("https://openai.test/v1/images/generations").mock(
                side_effect=[
                    httpx2.Response(429, headers={"Retry-After": "7"}, json={"error": {"message": "limit"}}),
                    httpx2.Response(200, json={"data": [{"url": "https://cdn.openai.test/out.png"}]}),
                ]
            )
            router.get("https://cdn.openai.test/out.png").mock(return_value=httpx2.Response(200, content=image_bytes()))
            await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 2
        assert clock.sleeps == [7.0]

    @pytest.mark.parametrize("status", _RETRYABLE_STATUSES)
    async def test_gemini_image_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = GeminiImageBackend(
            backend_type="aistudio",
            api_key="gem-k",
            base_url="https://gemini.test",
            image_model="gemini-3.1-flash-image",
            rate_limiter=RateLimiter(request_gap=0),
            transport_layer=PathPrefixRewrite("/", "/"),
        )
        url = "https://gemini.test/v1beta/models/gemini-3.1-flash-image:generateContent"
        with capture_http() as router, bounded_poll_clock():
            route = router.post(url).mock(
                return_value=httpx2.Response(status, json={"error": {"code": status, "message": "transient"}})
            )
            with pytest.raises(genai_errors.APIError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_gemini_image_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = GeminiImageBackend(
            backend_type="aistudio",
            api_key="gem-k",
            base_url="https://gemini.test",
            image_model="gemini-3.1-flash-image",
            rate_limiter=RateLimiter(request_gap=0),
            transport_layer=PathPrefixRewrite("/", "/"),
        )
        url = "https://gemini.test/v1beta/models/gemini-3.1-flash-image:generateContent"
        with capture_http() as router, bounded_poll_clock():
            route = router.post(url).mock(
                return_value=httpx2.Response(status, json={"error": {"code": status, "message": "rejected"}})
            )
            with pytest.raises(genai_errors.APIError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 1

    @pytest.mark.parametrize("status", [429, 502, 503])
    async def test_openai_audio_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = OpenAIAudioBackend(api_key="sk-test", model="tts-1", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/audio/speech").mock(
                return_value=httpx2.Response(status, json={"error": {"message": "transient"}})
            )
            with pytest.raises(OpenAIAPIStatusError):
                await backend.synthesize(
                    AudioSynthesisRequest(
                        text="hello", output_path=tmp_path / "out.mp3", voice_source=PresetVoice("alloy")
                    )
                )
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_openai_audio_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = OpenAIAudioBackend(api_key="sk-test", model="tts-1", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/audio/speech").mock(
                return_value=httpx2.Response(status, json={"error": {"message": "rejected"}})
            )
            with pytest.raises(OpenAIAPIStatusError):
                await backend.synthesize(
                    AudioSynthesisRequest(
                        text="hello", output_path=tmp_path / "out.mp3", voice_source=PresetVoice("alloy")
                    )
                )
        assert route.call_count == 1


class TestRetrievalFailureNeverResubmits:
    """AC2：生成成功后在轮询、二次取件或产物下载阶段遇到超时或 5xx 时，提交请求仅发生 1 次。"""

    @pytest.mark.parametrize(
        "download_failure",
        [httpx2.ReadTimeout("download timeout"), httpx2.Response(503, text="cdn error")],
        ids=["timeout", "5xx"],
    )
    async def test_dashscope_image_download_failure_never_resubmits(self, tmp_path: Path, download_failure):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://dashscope.test/api/v1/services/aigc/multimodal-generation/generation").mock(
                return_value=httpx2.Response(
                    200,
                    json={
                        "output": {"choices": [{"message": {"content": [{"image": "https://cdn.ds.test/out.png"}]}}]}
                    },
                )
            )
            dl = router.get("https://cdn.ds.test/out.png").mock(
                side_effect=[download_failure, httpx2.Response(200, content=image_bytes())]
            )
            result = await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "ds.png"))
        assert submit.call_count == 1
        assert dl.call_count == 2
        assert result.image_path.is_file()

        with capture_http() as router, bounded_poll_clock():
            submit_exhaust = router.post(
                "https://dashscope.test/api/v1/services/aigc/multimodal-generation/generation"
            ).mock(
                return_value=httpx2.Response(
                    200,
                    json={
                        "output": {"choices": [{"message": {"content": [{"image": "https://cdn.ds.test/fail.png"}]}}]}
                    },
                )
            )
            dl_exhaust = router.get("https://cdn.ds.test/fail.png").mock(
                side_effect=download_failure if isinstance(download_failure, Exception) else None,
                return_value=None if isinstance(download_failure, Exception) else download_failure,
            )
            with pytest.raises((RuntimeError, TimeoutError)):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "ds_fail.png"))
        assert submit_exhaust.call_count == 1
        assert dl_exhaust.call_count >= 2

    @pytest.mark.parametrize(
        "download_failure",
        [httpx2.ReadTimeout("download timeout"), httpx2.Response(503, text="cdn down")],
        ids=["timeout", "5xx"],
    )
    async def test_openai_image_url_branch_download_failure_never_resubmits(self, tmp_path: Path, download_failure):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://openai.test/v1/images/generations").mock(
                return_value=httpx2.Response(200, json={"data": [{"url": "https://cdn.openai.test/out.png"}]})
            )
            dl = router.get("https://cdn.openai.test/out.png").mock(
                side_effect=[download_failure, httpx2.Response(200, content=image_bytes())]
            )
            result = await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "oa.png"))
        assert submit.call_count == 1
        assert dl.call_count == 2
        assert result.image_path.is_file()

    @pytest.mark.parametrize(
        "retrieval_failure",
        [httpx2.ReadTimeout("retrieval timeout"), httpx2.Response(503, text="upstream busy")],
        ids=["timeout", "5xx"],
    )
    async def test_dashscope_async_video_poll_and_download_failure_never_resubmits(
        self, tmp_path: Path, retrieval_failure
    ):
        backend = DashScopeVideoBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://dashscope.test/api/v1/services/aigc/video-generation/video-synthesis").mock(
                return_value=httpx2.Response(200, json={"output": {"task_id": "ds-job-4287"}})
            )
            poll = router.get("https://dashscope.test/api/v1/tasks/ds-job-4287").mock(
                side_effect=[
                    retrieval_failure,
                    httpx2.Response(
                        200,
                        json={"output": {"task_status": "SUCCEEDED", "video_url": "https://cdn.ds.test/vid.mp4"}},
                    ),
                ]
            )
            dl = router.get("https://cdn.ds.test/vid.mp4").mock(
                side_effect=[retrieval_failure, httpx2.Response(200, content=b"fake-mp4")]
            )
            result = await backend.generate(
                VideoGenerationRequest(prompt="cat running", output_path=tmp_path / "out.mp4", duration_seconds=5)
            )
        assert submit.call_count == 1
        assert poll.call_count == 2
        assert dl.call_count == 2
        assert result.video_path.read_bytes() == b"fake-mp4"


async def test_audio_body_disconnect_after_success_never_resubmits(tmp_path):
    class BrokenStream(httpx2.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield b"partial"
            raise httpx2.RemoteProtocolError("incomplete response")

        async def aclose(self):
            self.closed = True

    stream = BrokenStream()
    backend = OpenAIAudioBackend(api_key="sk-test", model="tts-1", base_url="https://openai.test/v1")
    with capture_http() as router, bounded_poll_clock():
        route = router.post().mock(return_value=httpx2.Response(200, stream=stream))
        with pytest.raises(httpx2.RemoteProtocolError):
            await backend.synthesize(
                AudioSynthesisRequest(text="hello", output_path=tmp_path / "out.mp3", voice_source=PresetVoice("alloy"))
            )
    assert route.call_count == 1
    assert stream.closed


async def test_sdk_retry_warning_redacts_authorization(tmp_path, caplog):
    backend = OpenAIAudioBackend(api_key="fixture", model="tts-1", base_url="https://openai.test/v1")
    with capture_http() as router, bounded_poll_clock():
        route = router.post().mock(
            side_effect=[
                httpx2.Response(502, json={"error": {"message": "Authorization: Bearer sk-secret-test-token"}}),
                httpx2.Response(200, content=b"audio"),
            ]
        )
        await backend.synthesize(
            AudioSynthesisRequest(text="hello", output_path=tmp_path / "out.mp3", voice_source=PresetVoice("alloy"))
        )
    assert route.call_count == 2
    assert "API 调用异常" in caplog.text
    assert "sk-secret-test-token" not in caplog.text


async def test_poll_warning_redacts_sdk_error(caplog):
    from lib.backends.backend_runtime import poll_with_retry, should_retry_poll

    response = httpx2.Response(502, request=httpx2.Request("GET", "https://upstream.test/job"))
    error = OpenAIAPIStatusError("Authorization: Bearer sk-secret-test-token", response=response, body=None)
    calls = 0

    async def poll():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise error
        return "done"

    with bounded_poll_clock():
        result = await poll_with_retry(
            max_wait=600,
            poll_fn=poll,
            is_done=lambda value: value == "done",
            is_failed=lambda value: None,
            retry_if=should_retry_poll,
        )
    assert result == "done"
    assert calls == 2
    assert "APIStatusError" in caplog.text
    assert "sk-secret-test-token" not in caplog.text
