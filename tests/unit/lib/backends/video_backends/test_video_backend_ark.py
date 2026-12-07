"""ArkVideoBackend 单元测试 — mock Ark SDK。"""

import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx

from arcreel_market_core.video_backend_contract import (
    ReferenceAudioMode,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.video_backends.ark import (
    SEEDANCE_BACKENDS,
    ArkVideoBackend,
    Seedance1VideoBackend,
    Seedance2VideoBackend,
    Seedance25VideoBackend,
)
from lib.backends.video_frame_slots import FIRST_FRAME_ADAPTIVE_RATIO, resolve_first_frame_aspect_ratio
from tests.factories import image_bytes
from tests.fakes import (
    blocking_file_read_gate,
    bounded_poll_clock,
    captured_ark_clients,
    captured_provider_job_ids,
)
from tests.http_capture import capture_http, only_request

_SEEDANCE_1_5_PRO = "doubao-seedance-1-5-pro-251215"


@pytest.fixture
def mock_ark_client():
    client = MagicMock()
    client.content_generation = MagicMock()
    client.content_generation.tasks = MagicMock()
    return client


@pytest.fixture
def ark_backend(mock_ark_client):
    with patch("lib.backends.video_backends.ark.create_ark_client", return_value=mock_ark_client):
        b = Seedance1VideoBackend(
            api_key="test-ark-key",
            model=_SEEDANCE_1_5_PRO,
        )
    b._client = mock_ark_client
    return b


def _mock_httpx_stream(data: bytes = b"fake-mp4-data"):
    """成片下载的出站流：respx 在 transport 层拦截，任一下载 URL 都回给定字节。

    保留 start/stop 形态（调用方以 try/finally 收尾），换掉的是拦截层——落在断言范围内的
    是真实序列化后的流式 GET，而不是客户端替身记录的调用参数。
    """
    router = respx.mock(assert_all_called=False)
    router.start()
    router.get(url__regex=r".*").mock(return_value=httpx.Response(200, content=data))
    return router


class TestArkProperties:
    def test_name(self, ark_backend):
        assert ark_backend.name == "ark"


class TestArkGenerate:
    async def test_text_to_video(self, ark_backend, tmp_path):
        """文生视频：无 start_image。"""
        output = tmp_path / "out.mp4"

        create_result = MagicMock()
        create_result.id = "cgt-20250101-test"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        get_result = MagicMock()
        get_result.status = "succeeded"
        get_result.content = MagicMock()
        get_result.content.video_url = "https://cdn.example.com/video.mp4"
        get_result.seed = 58944
        get_result.usage = MagicMock()
        get_result.usage.completion_tokens = 246840
        ark_backend._client.content_generation.tasks.get = MagicMock(return_value=get_result)

        patcher = _mock_httpx_stream()
        try:
            request = VideoGenerationRequest(
                prompt="a flower field",
                output_path=output,
                duration_seconds=5,
            )
            result = await ark_backend.generate(request)
        finally:
            patcher.stop()

        assert isinstance(result, VideoGenerationResult)
        assert result.provider == "ark"
        assert result.model == "doubao-seedance-1-5-pro-251215"
        assert result.seed == 58944
        assert result.usage_tokens == 246840
        assert result.task_id == "cgt-20250101-test"

    async def test_image_to_video(self, ark_backend, tmp_path):
        """图生视频：有 start_image，必须带 role=first_frame。"""
        output = tmp_path / "out.mp4"
        frame = tmp_path / "scene_E1S01.png"
        frame.write_bytes(image_bytes())

        create_result = MagicMock()
        create_result.id = "cgt-i2v-test"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        get_result = MagicMock()
        get_result.status = "succeeded"
        get_result.content = MagicMock()
        get_result.content.video_url = "https://cdn.example.com/video2.mp4"
        get_result.seed = 12345
        get_result.usage = MagicMock()
        get_result.usage.completion_tokens = 200000
        ark_backend._client.content_generation.tasks.get = MagicMock(return_value=get_result)

        patcher = _mock_httpx_stream()
        try:
            request = VideoGenerationRequest(
                prompt="girl opens eyes",
                output_path=output,
                start_image=frame,
                generate_audio=True,
            )
            result = await ark_backend.generate(request)
        finally:
            patcher.stop()

        assert result.provider == "ark"
        create_call = ark_backend._client.content_generation.tasks.create
        call_kwargs = create_call.call_args
        content_arg = call_kwargs.kwargs.get("content") or call_kwargs[1].get("content")
        assert len(content_arg) == 2
        assert content_arg[1]["type"] == "image_url"
        assert content_arg[1]["image_url"]["url"].startswith("data:image/")
        assert content_arg[1]["role"] == "first_frame"

    async def test_start_image_encoding_keeps_event_loop_running(self, ark_backend, tmp_path, monkeypatch):
        """首帧 base64 编码要读整张图，必须卸载到线程，否则事件循环被读堵住。"""
        output = tmp_path / "out.mp4"
        frame = tmp_path / "scene_E1S01.png"
        frame.write_bytes(image_bytes())

        create_result = MagicMock()
        create_result.id = "cgt-i2v-gate"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        get_result = MagicMock()
        get_result.status = "succeeded"
        get_result.content = MagicMock()
        get_result.content.video_url = "https://cdn.example.com/video-gate.mp4"
        get_result.usage = MagicMock()
        get_result.usage.completion_tokens = 1
        ark_backend._client.content_generation.tasks.get = MagicMock(return_value=get_result)

        patcher = _mock_httpx_stream()
        try:
            request = VideoGenerationRequest(
                prompt="girl opens eyes",
                output_path=output,
                start_image=frame,
            )
            with blocking_file_read_gate(monkeypatch, frame) as gate:
                task = asyncio.create_task(ark_backend.generate(request))
                await gate.wait_until_read_started()
                gate.release()
                result = await task
                gate.assert_read_was_offloaded()
        finally:
            patcher.stop()

        assert result.provider == "ark"
        content_arg = ark_backend._client.content_generation.tasks.create.call_args.kwargs["content"]
        assert content_arg[1]["image_url"]["url"].startswith("data:image/png;base64,")

    async def test_first_last_frame_role_fields(self, ark_backend, tmp_path):
        """首尾帧：start_image/end_image 必须分别带 role=first_frame / role=last_frame，
        image_url 对象不带 position，位置由 role 表达。"""
        output = tmp_path / "out.mp4"
        first = tmp_path / "first.png"
        first.write_bytes(image_bytes())
        last = tmp_path / "last.png"
        last.write_bytes(image_bytes(1))

        create_result = MagicMock()
        create_result.id = "cgt-fl-test"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        get_result = MagicMock()
        get_result.status = "succeeded"
        get_result.content = MagicMock()
        get_result.content.video_url = "https://cdn.example.com/video.mp4"
        get_result.seed = None
        get_result.usage = None
        ark_backend._client.content_generation.tasks.get = MagicMock(return_value=get_result)

        patcher = _mock_httpx_stream()
        try:
            request = VideoGenerationRequest(
                prompt="morph",
                output_path=output,
                start_image=first,
                end_image=last,
            )
            await ark_backend.generate(request)
        finally:
            patcher.stop()

        create_kwargs = ark_backend._client.content_generation.tasks.create.call_args.kwargs
        content_arg = create_kwargs["content"]
        image_items = [c for c in content_arg if c["type"] == "image_url"]
        assert len(image_items) == 2
        assert image_items[0]["role"] == "first_frame"
        assert image_items[1]["role"] == "last_frame"
        assert "position" not in image_items[1]["image_url"]

    async def test_reference_images_role(self, ark_backend, tmp_path):
        """参考图：每张 reference_images 必须带 role=reference_image（Ark 多图触发条件）。"""
        output = tmp_path / "out.mp4"
        ref1 = tmp_path / "ref1.jpg"
        ref1.write_bytes(image_bytes())
        ref2 = tmp_path / "ref2.jpg"
        ref2.write_bytes(image_bytes(1))

        create_result = MagicMock()
        create_result.id = "cgt-refs-test"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        get_result = MagicMock()
        get_result.status = "succeeded"
        get_result.content = MagicMock()
        get_result.content.video_url = "https://cdn.example.com/video.mp4"
        get_result.seed = None
        get_result.usage = None
        ark_backend._client.content_generation.tasks.get = MagicMock(return_value=get_result)

        patcher = _mock_httpx_stream()
        try:
            request = VideoGenerationRequest(
                prompt="[图1] 与 [图2] 对话",
                output_path=output,
                reference_images=[ref1, ref2],
            )
            await ark_backend.generate(request)
        finally:
            patcher.stop()

        create_kwargs = ark_backend._client.content_generation.tasks.create.call_args.kwargs
        content_arg = create_kwargs["content"]
        image_items = [c for c in content_arg if c["type"] == "image_url"]
        assert len(image_items) == 2
        assert all(item["role"] == "reference_image" for item in image_items)

    async def test_missing_end_image_fails_loud(self, ark_backend, tmp_path):
        """尾帧文件不存在时中止提交：静默跳过会照常计费并产出没有尾帧的成片。"""
        ark_backend._client.content_generation.tasks.create = MagicMock()

        request = VideoGenerationRequest(
            prompt="morph",
            output_path=tmp_path / "out.mp4",
            end_image=tmp_path / "gone.png",
        )
        with pytest.raises(VideoCapabilityError) as exc:
            await ark_backend.generate(request)
        assert exc.value.code == "video_end_image_unreadable"
        ark_backend._client.content_generation.tasks.create.assert_not_called()

    async def test_missing_reference_image_fails_loud(self, ark_backend, tmp_path):
        """参考图缺失时中止提交，理由同尾帧：少一张仍会出片，成片却与意图不符。"""
        present = tmp_path / "ref1.jpg"
        present.write_bytes(image_bytes())
        ark_backend._client.content_generation.tasks.create = MagicMock()

        request = VideoGenerationRequest(
            prompt="[图1] 与 [图2] 对话",
            output_path=tmp_path / "out.mp4",
            reference_images=[present, tmp_path / "gone.jpg"],
        )
        with pytest.raises(VideoCapabilityError) as exc:
            await ark_backend.generate(request)
        assert exc.value.code == "video_reference_images_unreadable"
        ark_backend._client.content_generation.tasks.create.assert_not_called()

    async def test_failed_task_raises(self, ark_backend, tmp_path):
        output = tmp_path / "out.mp4"

        create_result = MagicMock()
        create_result.id = "cgt-fail"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        get_result = MagicMock()
        get_result.status = "failed"
        get_result.error = "content violation"
        ark_backend._client.content_generation.tasks.get = MagicMock(return_value=get_result)

        request = VideoGenerationRequest(prompt="test", output_path=output)
        with pytest.raises(RuntimeError, match="Ark 视频生成失败"):
            await ark_backend.generate(request)

    async def test_with_seed_and_flex(self, ark_backend, tmp_path):
        output = tmp_path / "out.mp4"

        create_result = MagicMock()
        create_result.id = "cgt-flex"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        get_result = MagicMock()
        get_result.status = "succeeded"
        get_result.content = MagicMock()
        get_result.content.video_url = "https://cdn.example.com/video.mp4"
        get_result.seed = 42
        get_result.usage = MagicMock()
        get_result.usage.completion_tokens = 100000
        ark_backend._client.content_generation.tasks.get = MagicMock(return_value=get_result)

        patcher = _mock_httpx_stream()
        try:
            request = VideoGenerationRequest(
                prompt="test",
                output_path=output,
                seed=42,
                service_tier="flex",
            )
            await ark_backend.generate(request)
        finally:
            patcher.stop()

        create_call = ark_backend._client.content_generation.tasks.create
        call_kwargs = create_call.call_args
        assert call_kwargs.kwargs.get("seed") == 42 or call_kwargs[1].get("seed") == 42
        assert call_kwargs.kwargs.get("service_tier") == "flex" or call_kwargs[1].get("service_tier") == "flex"

    def test_missing_api_key_raises(self):
        with patch.dict(os.environ, {}, clear=True), pytest.raises(ValueError, match="Ark API Key"):
            Seedance1VideoBackend(api_key=None, model=_SEEDANCE_1_5_PRO)


class TestArkRetryBehavior:
    """测试任务创建与轮询的重试分离行为。"""

    async def test_poll_transient_error_retries_without_recreating_task(self, ark_backend, tmp_path):
        """轮询阶段瞬态错误应重试轮询，而不是重新创建任务。"""
        output = tmp_path / "out.mp4"

        create_result = MagicMock()
        create_result.id = "cgt-retry-test"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        get_success = MagicMock()
        get_success.status = "succeeded"
        get_success.content = MagicMock()
        get_success.content.video_url = "https://cdn.example.com/video.mp4"
        get_success.seed = None
        get_success.usage = None

        ark_backend._client.content_generation.tasks.get = MagicMock(
            side_effect=[ConnectionError("connection reset"), get_success]
        )

        patcher = _mock_httpx_stream()
        try:
            request = VideoGenerationRequest(prompt="test", output_path=output)
            with bounded_poll_clock():
                result = await ark_backend.generate(request)
        finally:
            patcher.stop()

        assert result.task_id == "cgt-retry-test"
        assert ark_backend._client.content_generation.tasks.create.call_count == 1
        assert ark_backend._client.content_generation.tasks.get.call_count == 2

    async def test_create_retries_on_transient_error(self, ark_backend, tmp_path):
        """任务创建阶段确定未送达的建连错误应由共享提交重试机制重试。"""
        output = tmp_path / "out.mp4"

        create_result = MagicMock()
        create_result.id = "cgt-create-retry"
        ark_backend._client.content_generation.tasks.create = MagicMock(
            side_effect=[httpx.ConnectError("connection refused"), create_result]
        )

        get_result = MagicMock()
        get_result.status = "succeeded"
        get_result.content = MagicMock()
        get_result.content.video_url = "https://cdn.example.com/video.mp4"
        get_result.seed = None
        get_result.usage = None
        ark_backend._client.content_generation.tasks.get = MagicMock(return_value=get_result)

        patcher = _mock_httpx_stream()
        try:
            request = VideoGenerationRequest(prompt="test", output_path=output)
            with (
                bounded_poll_clock(),
            ):
                result = await ark_backend.generate(request)
        finally:
            patcher.stop()

        assert result.task_id == "cgt-create-retry"
        assert ark_backend._client.content_generation.tasks.create.call_count == 2

    async def test_poll_non_retryable_error_propagates(self, ark_backend, tmp_path):
        """轮询阶段不可重试的错误应直接抛出。"""
        output = tmp_path / "out.mp4"

        create_result = MagicMock()
        create_result.id = "cgt-no-retry"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        ark_backend._client.content_generation.tasks.get = MagicMock(side_effect=ValueError("invalid response"))

        request = VideoGenerationRequest(prompt="test", output_path=output)
        with pytest.raises(ValueError, match="invalid response"), bounded_poll_clock():
            await ark_backend.generate(request)

        assert ark_backend._client.content_generation.tasks.create.call_count == 1
        assert ark_backend._client.content_generation.tasks.get.call_count == 1


def _effective(model: str):
    """自定义供应商下按名字预填的 Seedance 端点与模型条目两侧求值的生效能力。"""
    from lib.custom_provider.capabilities import two_sided_video_capabilities
    from lib.custom_provider.endpoints import infer_endpoint

    return two_sided_video_capabilities(endpoint=infer_endpoint(model, "openai", "video"), model_id=model)


class TestArkModelCapabilities:
    """方舟通道的声明与按名字对应条目后的生效能力（两侧求值，docs/adr/0104）。

    通道声明随端点、与型号名无关；首尾帧、参考图与参考音频按型号的差异来自条目。对应不上条目的型号（未上条目的
    1.0 系列、上游未来新增、未知后缀）按保守回落取：首帧跟随通道，尾帧与参考音频不开，参考图上限只受通道约束。
    """

    @pytest.mark.parametrize("backend", list(SEEDANCE_BACKENDS.values()))
    @pytest.mark.parametrize("model", ["doubao-seedance-1-5-pro-251215", "doubao-seedance-9-9-ultra-future"])
    def test_channel_declares_every_input_path_regardless_of_model(self, backend: type[ArkVideoBackend], model: str):
        caps = backend.video_capabilities_for_model(model)
        assert caps.text_to_video is True
        assert caps.first_frame is True
        assert caps.last_frame is True
        assert caps.max_reference_images is None
        assert caps.reference_audio_mode is ReferenceAudioMode.DIRECT
        assert caps.max_reference_audio_count is None

    @pytest.mark.parametrize("model", ["doubao-seedance-1-5-pro-251215", "doubao-seedance-1.5-pro"])
    def test_seedance_1_5_pro_entry_opens_last_frame_and_rejects_references(self, model: str):
        """1.5 Pro 的条目记录首尾帧可用、参考图不接受（显式 0），不作为参考生视频的候选，带参考图在执行时被拒。"""
        caps = _effective(model)
        assert caps.last_frame is True
        assert caps.max_reference_images == 0
        assert caps.reference_audio_mode is ReferenceAudioMode.NONE

    @pytest.mark.parametrize(
        "model",
        [
            "doubao-seedance-1-0-pro-fast-251015",
            "doubao-seedance-1-0-lite-t2v-250428",
            "doubao-seedance-9-9-ultra-future",
            "doubao-seedance-1-5-pro-future",
            "doubao-seedance-2-0-future",
        ],
    )
    def test_model_without_entry_falls_back_conservatively(self, model: str):
        """对应不上条目：首帧跟随通道，尾帧与参考音频不开，参考图上限只受通道约束（通道不设上限，为未收录）。"""
        caps = _effective(model)
        assert caps.first_frame is True
        assert caps.last_frame is False
        assert caps.max_reference_images is None
        assert caps.reference_audio_mode is ReferenceAudioMode.NONE
        assert caps.max_reference_audio_count == 0

    @pytest.mark.parametrize(
        "model",
        [
            "doubao-seedance-2-0-260128",
            "doubao-seedance-2-0-fast-260128",
            "doubao-seedance-2-0-mini-260615",
            "doubao-seedance-2.0",
            "doubao-seedance-2.0-fast",
            "doubao-seedance-2.0-mini",
        ],
    )
    def test_seedance_2_known_variants_support_last_frame(self, model: str):
        caps = _effective(model)
        assert caps.last_frame is True
        assert caps.max_reference_images == 9
        assert caps.max_reference_audio_count == 3

    @pytest.mark.parametrize("model", ["doubao-seedance-2-5-260628", "doubao-seedance-2.5"])
    def test_seedance_2_5_declares_own_material_limits(self, model: str):
        """2.5 的素材上限比 2.0 宽（参考图 30 / 音频 10 段 30 秒），来自 2.5 自己的条目。"""
        caps = _effective(model)
        assert caps.last_frame is True
        assert caps.max_reference_images == 30
        assert caps.reference_audio_mode == ReferenceAudioMode.DIRECT
        assert caps.max_reference_audio_count == 10
        assert caps.max_reference_audio_total_seconds == 30.0

    @pytest.mark.parametrize("model", ["doubao-seedance-2-5-260628", "ep-20261103-opaque"])
    def test_seedance_2_5_endpoint_requires_adaptive_first_frame_ratio(self, model: str):
        """2.5 端点有首帧时比例交给上游按首帧自适应：下发固定 ratio 会与首帧尺寸冲突。这是端点的请求结构，与型号名无关。"""
        assert Seedance25VideoBackend.video_capabilities_for_model(model).first_frame_ratio_adaptive_only is True

    @pytest.mark.parametrize("aspect_ratio", ["16:9", "9:16"])
    def test_seedance_2_5_first_frame_request_ratio_resolves_to_adaptive(self, aspect_ratio: str):
        """能力声明经共享解析器落到实际下发值：带首帧时任何用户比例都被覆盖成 adaptive。

        单测 caps 标志位只锁住声明，锁不住「首帧任务 ratio 恒为 adaptive」这条对外承诺——
        承诺是声明与 resolve_first_frame_aspect_ratio 合起来才成立的，故在此合测。
        """
        caps = Seedance25VideoBackend.video_capabilities_for_model("doubao-seedance-2-5-260628")
        resolved = resolve_first_frame_aspect_ratio(caps=caps, aspect_ratio=aspect_ratio, has_first_frame=True)
        assert resolved == FIRST_FRAME_ADAPTIVE_RATIO
        assert (
            resolve_first_frame_aspect_ratio(caps=caps, aspect_ratio=aspect_ratio, has_first_frame=False)
            == aspect_ratio
        )

    @pytest.mark.parametrize("backend", [Seedance1VideoBackend, Seedance2VideoBackend])
    def test_other_endpoints_keep_passthrough_first_frame_ratio(self, backend: type[ArkVideoBackend]):
        """1.x 与 2.0 端点不声明 adaptive，即使型号名写着 2.5：比例语义只随端点走。"""
        assert (
            backend.video_capabilities_for_model("doubao-seedance-2-5-260628").first_frame_ratio_adaptive_only is False
        )


class TestArkPollBudget:
    async def test_uses_request_poll_timeout(self, ark_backend, tmp_path):
        request = VideoGenerationRequest(
            prompt="p",
            output_path=tmp_path / "out.mp4",
            duration_seconds=30,
            service_tier="flex",
            poll_timeout_seconds=7200,
        )
        with patch("lib.backends.video_backends.ark.poll_with_retry", new_callable=AsyncMock) as poll:
            poll.side_effect = RuntimeError("stop")
            with pytest.raises(RuntimeError):
                await ark_backend._poll_until_done("task-1", request)
        assert poll.call_args.kwargs["max_wait"] == 7200
        assert "poll_interval" not in poll.call_args.kwargs


async def _created_params(backend_class: type[ArkVideoBackend], model: str, tmp_path, **request_fields) -> dict:
    """``backend_class`` 对一次请求发出的创建任务参数（只走到创建任务为止）。"""
    with patch("lib.backends.video_backends.ark.create_ark_client", return_value=MagicMock()):
        backend = backend_class(api_key="test", model=model)
    captured: dict = {}

    def fake_create(**kwargs):
        captured.update(kwargs)
        raise RuntimeError("stop")

    backend._client.content_generation.tasks.create = fake_create
    with pytest.raises(RuntimeError):
        await backend._create_task(VideoGenerationRequest(prompt="x", output_path=tmp_path / "o.mp4", **request_fields))
    return captured


class TestArkServiceTierParam:
    """service_tier 只在 Seedance 1.x 端点上发送：2.0 在参考生视频下以 400 拒绝该参数，2.5 按同代口径不带。"""

    @pytest.mark.parametrize(
        ("backend", "sends_tier"),
        [(Seedance1VideoBackend, True), (Seedance2VideoBackend, False), (Seedance25VideoBackend, False)],
    )
    async def test_service_tier_follows_the_endpoint(self, tmp_path, backend: type[ArkVideoBackend], sends_tier: bool):
        """不透明模型 ID 也按端点决定，请求里仍是原模型 ID。"""
        params = await _created_params(backend, "ep-20261103-opaque", tmp_path, service_tier="flex")

        assert params["model"] == "ep-20261103-opaque"
        assert (params.get("service_tier") == "flex") is sends_tier
        assert ("service_tier" in params) is sends_tier

    @pytest.mark.parametrize("backend", list(SEEDANCE_BACKENDS.values()))
    async def test_model_name_does_not_change_request_or_metering(self, tmp_path, backend: type[ArkVideoBackend]):
        """同一端点下换型号名（含写着别的代际的名字），请求与计量都不变：代际只由端点决定。"""
        fields = {"service_tier": "flex", "resolution": "720p", "aspect_ratio": "16:9", "duration_seconds": 5}
        names = ("doubao-seedance-1-5-pro-251215", "doubao-seedance-2-0-260128", "dreamina-seedance-2-5-x", "ep-opaque")
        requests = [await _created_params(backend, name, tmp_path, **fields) for name in names]
        for params in requests:
            params.pop("model")
        assert all(params == requests[0] for params in requests)

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "o.mp4", **fields)
        usages = [backend.metered_usage(name, request) for name in names]
        assert all(usage == usages[0] for usage in usages)

    @pytest.mark.parametrize("resolution", ["4k", "4K"])
    async def test_seedance_2_5_4k_request_serialization(self, tmp_path, resolution: str):
        params = await _created_params(
            Seedance25VideoBackend,
            "doubao-seedance-2-5-260628",
            tmp_path,
            resolution=resolution,
            aspect_ratio="16:9",
            duration_seconds=5,
            service_tier="default",
        )

        assert params["model"] == "doubao-seedance-2-5-260628"
        assert params["resolution"] == "4k"
        assert params["ratio"] == "16:9"
        assert params["duration"] == 5
        assert "service_tier" not in params

    async def test_seedance_1_5_sends_service_tier(self, ark_backend, tmp_path):
        output = tmp_path / "out.mp4"

        create_result = MagicMock()
        create_result.id = "cgt-seedance15"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        get_result = MagicMock()
        get_result.status = "succeeded"
        get_result.content = MagicMock()
        get_result.content.video_url = "https://cdn.example.com/v.mp4"
        get_result.seed = None
        get_result.usage = None
        ark_backend._client.content_generation.tasks.get = MagicMock(return_value=get_result)

        patcher = _mock_httpx_stream()
        try:
            request = VideoGenerationRequest(prompt="test", output_path=output)
            with bounded_poll_clock():
                await ark_backend.generate(request)
        finally:
            patcher.stop()

        create_kwargs = ark_backend._client.content_generation.tasks.create.call_args.kwargs
        assert create_kwargs.get("service_tier") == "default"


class TestArkVideoBackendBaseUrl:
    def test_custom_base_url_passed_through(self):
        with captured_ark_clients("lib.backends.video_backends.ark") as created:
            Seedance1VideoBackend(
                api_key="k", model=_SEEDANCE_1_5_PRO, base_url="https://ark.cn-beijing.volces.com/api/plan/v3"
            )
        assert created == [
            {
                "api_key": "k",
                "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
                "transport_layer": None,
            }
        ]

    def test_default_base_url_is_none(self):
        with captured_ark_clients("lib.backends.video_backends.ark") as created:
            Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO)
        assert created == [{"api_key": "k", "base_url": None, "transport_layer": None}]


_RELAY_A = "https://relay-a.example.com/api/v3"
_RELAY_B = "https://relay-b.example.com/api/v3"
_ARK_VIDEO_URL = "https://cdn.example.com/relay.mp4"


def _ark_task_json(task_id: str) -> dict:
    return {
        "id": task_id,
        "model": _SEEDANCE_1_5_PRO,
        "status": "succeeded",
        "content": {"video_url": _ARK_VIDEO_URL},
        "usage": {"completion_tokens": 10, "total_tokens": 10},
        "seed": 7,
        "created_at": 1,
        "updated_at": 2,
    }


class TestArkSubmittedBaseUrlReplay:
    """挂在自定义供应商下的 Ark 协议：提交时落下实际请求域名，续跑按该域名轮询（真实 SDK，respx 拦截）。"""

    async def test_generate_persists_request_base_url(self, tmp_path):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx.Response(200, json={"id": "cgt-a"})
            )
            router.get(f"{_RELAY_A}/contents/generations/tasks/cgt-a").mock(
                return_value=httpx.Response(200, json=_ark_task_json("cgt-a"))
            )
            router.get(_ARK_VIDEO_URL).mock(return_value=httpx.Response(200, content=b"mp4"))

            await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=f"{_RELAY_A}/").generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", task_id="db-task-a")
            )

        assert [(r["job_id"], r["base_url"]) for r in persisted] == [("cgt-a", _RELAY_A)]

    async def test_resume_polls_submitted_base_url_after_config_change(self, tmp_path):
        with capture_http() as router, bounded_poll_clock():
            submitted = router.get(f"{_RELAY_A}/contents/generations/tasks/cgt-a").mock(
                return_value=httpx.Response(200, json=_ark_task_json("cgt-a"))
            )
            current = router.get(url__regex=r"^https://relay-b\.example\.com/").mock(
                return_value=httpx.Response(404, json={"error": {"code": "ResourceNotFound", "message": "not found"}})
            )
            router.get(_ARK_VIDEO_URL).mock(return_value=httpx.Response(200, content=b"resumed"))

            result = await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_B).resume_video(
                "cgt-a",
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", submitted_base_url=_RELAY_A),
            )

            assert only_request(submitted).headers["Authorization"] == "Bearer k"
            assert current.call_count == 0

        assert result.task_id == "cgt-a"
        assert (tmp_path / "o.mp4").read_bytes() == b"resumed"


class TestIsArkNotFound:
    """用 task_not_found / tasknotfound 精确匹配，剔除宽泛 "not found" 兜底；
    保留 "expired" 字串识别（_poll_until_done 把 status=expired 转 RuntimeError）。"""

    def test_excludes_business_not_found(self):
        from lib.backends.video_backends.ark import _is_ark_not_found

        exc = RuntimeError("reference image not found in storage")
        assert _is_ark_not_found(exc) is False

    def test_recognizes_task_not_found(self):
        from lib.backends.video_backends.ark import _is_ark_not_found

        assert _is_ark_not_found(RuntimeError("task_not_found: invalid id")) is True

    def test_recognizes_expired_status(self):
        from lib.backends.video_backends.ark import _is_ark_not_found

        assert _is_ark_not_found(RuntimeError("Ark 任务失败 ... status=expired")) is True

    def test_recognizes_404(self):
        from lib.backends.video_backends.ark import _is_ark_not_found

        exc = RuntimeError("any")
        exc.status_code = 404
        assert _is_ark_not_found(exc) is True


class TestArkReferenceAudio:
    """Seedance 2.0 参考音频：content 数组条目 + 顺序契约。"""

    @staticmethod
    def _seedance_2_backend():
        with patch("lib.backends.video_backends.ark.create_ark_client", return_value=MagicMock()):
            return Seedance2VideoBackend(api_key="test", model="doubao-seedance-2-0-260128")

    def test_request_log_view_collapses_media_without_base64(self):
        """素材不进日志：content 内的图片与音频都是 base64 data URI，原样交给日志格式化
        只会截断成前缀而非剔除，等于把素材内容（音频还可能带 mp3 的 ID3 元数据）写进 info 日志。
        prompt 是用户文本、排查生成效果要用，保留。"""
        from lib.backends.video_backends.ark import _safe_create_params_for_log

        view = _safe_create_params_for_log(
            {
                "model": "doubao-seedance-2-0-260128",
                "content": [
                    {"type": "text", "text": "两人对话"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                    {"type": "audio_url", "audio_url": {"url": "data:audio/mp3;base64,BBBB"}},
                ],
            }
        )

        assert "base64" not in json.dumps(view, ensure_ascii=False)
        assert view["content"] == "<1 audio_url, 1 image_url, 1 text>"
        assert view["prompt"] == "两人对话"

    def test_seedance_2_declares_audio_capability(self):
        caps = _effective("doubao-seedance-2-0-260128")
        assert caps.reference_audio_mode is ReferenceAudioMode.DIRECT
        assert caps.max_reference_audio_count == 3

    @pytest.mark.parametrize("model", ["doubao-seedance-2.0-fast", "doubao-seedance-2-0-mini-260615"])
    def test_seedance_2_variants_declare_audio_capability(self, model):
        assert _effective(model).reference_audio_mode is ReferenceAudioMode.DIRECT

    def test_unverified_seedance_2_variant_does_not_inherit_audio(self):
        """对应不上条目的 2.0 变体不开参考音频：条目未收录参考音频时不开。"""
        caps = _effective("doubao-seedance-2-0-future")
        assert caps.reference_audio_mode is ReferenceAudioMode.NONE
        assert caps.max_reference_audio_count == 0

    def test_seedance_1_5_declares_no_audio_capability(self):
        assert _effective("doubao-seedance-1-5-pro-251215").reference_audio_mode is ReferenceAudioMode.NONE

    async def test_reference_audio_sent_as_audio_url_entries(self, tmp_path):
        """每段音频发一条 type=audio_url + role=reference_audio，且顺序与请求字段一致。"""
        ark_backend = self._seedance_2_backend()
        first_audio = tmp_path / "a.mp3"
        first_audio.write_bytes(b"id3-first")
        second_audio = tmp_path / "b.wav"
        second_audio.write_bytes(b"riff-second")
        ref = tmp_path / "r.png"
        ref.write_bytes(image_bytes())

        ark_backend._client.content_generation.tasks.create = MagicMock(side_effect=RuntimeError("stop"))

        request = VideoGenerationRequest(
            prompt="两人对话",
            output_path=tmp_path / "out.mp4",
            reference_images=[ref],
            reference_audio_files=[first_audio, second_audio],
        )
        with pytest.raises(RuntimeError):
            await ark_backend._create_task(request)

        content = ark_backend._client.content_generation.tasks.create.call_args.kwargs["content"]
        audio_items = [c for c in content if c["type"] == "audio_url"]
        assert len(audio_items) == 2
        assert [c["role"] for c in audio_items] == ["reference_audio", "reference_audio"]
        assert audio_items[0]["audio_url"]["url"].startswith("data:audio/mp3;base64,")
        assert audio_items[1]["audio_url"]["url"].startswith("data:audio/wav;base64,")

    async def test_reference_audio_encoding_keeps_event_loop_running(self, tmp_path, monkeypatch):
        """参考音频 base64 编码要读整段音频，必须卸载到线程，否则事件循环被读堵住。"""
        ark_backend = self._seedance_2_backend()
        audio = tmp_path / "voice.mp3"
        audio.write_bytes(b"ID3" + b"\x00" * 100)

        create_result = MagicMock()
        create_result.id = "cgt-audio-gate"
        ark_backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)

        request = VideoGenerationRequest(
            prompt="两人对话",
            output_path=tmp_path / "out.mp4",
            reference_audio_files=[audio],
        )
        with blocking_file_read_gate(monkeypatch, audio) as gate:
            task = asyncio.create_task(ark_backend._create_task(request))
            await gate.wait_until_read_started()
            gate.release()
            task_id = await task
            gate.assert_read_was_offloaded()

        assert task_id == "cgt-audio-gate"
        content = ark_backend._client.content_generation.tasks.create.call_args.kwargs["content"]
        audio_items = [c for c in content if c["type"] == "audio_url"]
        assert audio_items[0]["audio_url"]["url"].startswith("data:audio/mp3;base64,")

    async def test_no_audio_entries_when_request_has_none(self, tmp_path):
        ark_backend = self._seedance_2_backend()
        ref = tmp_path / "r.png"
        ref.write_bytes(image_bytes())
        ark_backend._client.content_generation.tasks.create = MagicMock(side_effect=RuntimeError("stop"))

        with pytest.raises(RuntimeError):
            await ark_backend._create_task(
                VideoGenerationRequest(prompt="x", output_path=tmp_path / "o.mp4", reference_images=[ref])
            )

        content = ark_backend._client.content_generation.tasks.create.call_args.kwargs["content"]
        assert not [c for c in content if c["type"] == "audio_url"]

    async def test_unsupported_audio_format_raises(self, tmp_path):
        """格式不受支持时抛错而非跳过：跳过会让其后所有音频编号整体前移、错绑角色音色。"""
        ark_backend = self._seedance_2_backend()
        bad = tmp_path / "a.ogg"
        bad.write_bytes(b"ogg")

        with pytest.raises(VideoCapabilityError) as exc:
            await ark_backend._create_task(
                VideoGenerationRequest(prompt="x", output_path=tmp_path / "o.mp4", reference_audio_files=[bad])
            )

        assert exc.value.code == "video_reference_audio_format_unsupported"

    async def test_missing_audio_file_raises(self, tmp_path):
        ark_backend = self._seedance_2_backend()

        with pytest.raises(VideoCapabilityError) as exc:
            await ark_backend._create_task(
                VideoGenerationRequest(
                    prompt="x",
                    output_path=tmp_path / "o.mp4",
                    reference_audio_files=[tmp_path / "missing.mp3"],
                )
            )

        assert exc.value.code == "video_reference_audio_unreadable"


class TestArkProviderAssets:
    """供应商素材引用：Seedance 2.x 的参考图槽位就地换成 ``asset://``；输入图片被拒时给出可点名的结构化错误。"""

    _PRIVACY_CODE = "InputImageSensitiveContentDetected.PrivacyInformation"

    @staticmethod
    def _backend(
        backend: type[ArkVideoBackend] = Seedance2VideoBackend, model: str = "doubao-seedance-2-0-260128"
    ) -> ArkVideoBackend:
        client = MagicMock()
        with patch("lib.backends.video_backends.ark.create_ark_client", return_value=client):
            return backend(api_key="TEST-ark-key", model=model)

    @staticmethod
    def _rejection(code: str) -> Exception:
        from volcenginesdkarkruntime._exceptions import ArkBadRequestError

        response = httpx.Response(400, request=httpx.Request("POST", "https://ark.test/api/v3/contents"))
        return ArkBadRequestError(
            "rejected",
            response=response,
            body={"code": code, "message": "input image may contain a real person"},
            request_id="req-1",
        )

    def test_only_seedance_2_reference_slots_accept_asset_references(self):
        """按端点认定：2.0 / 2.5 端点声明参考图槽位，1.x 端点不声明，与型号名无关。"""
        from lib.backends.provider_assets import REFERENCE_IMAGE_ROLE

        assert self._backend().provider_asset_roles == frozenset({REFERENCE_IMAGE_ROLE})
        assert self._backend(Seedance25VideoBackend, "ep-opaque").provider_asset_roles == frozenset(
            {REFERENCE_IMAGE_ROLE}
        )
        assert self._backend(Seedance1VideoBackend, "doubao-seedance-2-0-260128").provider_asset_roles == frozenset()

    async def test_asset_reference_replaces_its_image_in_place(self, tmp_path):
        """素材引用占原图片的位置，不读本地内容；其余参考图照常内嵌，条目数量与顺序不变。"""
        backend = self._backend()
        scene = tmp_path / "scene.png"
        scene.write_bytes(image_bytes())
        create_result = MagicMock()
        create_result.id = "cgt-asset"
        backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)
        backend._client.content_generation.tasks.get = MagicMock(side_effect=RuntimeError("stop after create"))

        request = VideoGenerationRequest(
            prompt="@图片1 的角色走进 @图片2",
            output_path=tmp_path / "out.mp4",
            reference_images=[tmp_path / "missing-character.png", scene],
            reference_image_asset_uris=["asset://asset-alice-1", None],
        )
        with pytest.raises(RuntimeError, match="stop after create"):
            await backend.generate(request)

        content = backend._client.content_generation.tasks.create.call_args.kwargs["content"]
        images = [item for item in content if item["type"] == "image_url"]
        assert [item["role"] for item in images] == ["reference_image", "reference_image"]
        assert images[0]["image_url"]["url"] == "asset://asset-alice-1"
        assert images[1]["image_url"]["url"].startswith("data:image/")
        assert content[0] == {"type": "text", "text": "@图片1 的角色走进 @图片2"}

    async def test_model_without_asset_support_refuses_asset_references(self, tmp_path):
        backend = self._backend(Seedance1VideoBackend, _SEEDANCE_1_5_PRO)
        backend._client.content_generation.tasks.create = MagicMock()
        request = VideoGenerationRequest(
            prompt="p",
            output_path=tmp_path / "out.mp4",
            reference_images=[tmp_path / "a.png"],
            reference_image_asset_uris=["asset://asset-alice-1"],
        )
        with pytest.raises(ValueError, match="provider asset"):
            await backend.generate(request)
        backend._client.content_generation.tasks.create.assert_not_called()

    @pytest.mark.parametrize(
        ("asset_uris", "frame", "endpoint", "expected_index", "code"),
        [
            ([None], None, Seedance2VideoBackend, 0, "provider_input_image_rejected"),
            (["asset://a"], None, Seedance2VideoBackend, 0, "provider_input_asset_rejected"),
            ([None, None], None, Seedance2VideoBackend, None, "provider_input_image_rejected"),
            (["asset://a", None], None, Seedance2VideoBackend, None, "provider_input_image_rejected"),
            (["asset://a", "asset://b"], None, Seedance2VideoBackend, None, "provider_input_asset_rejected"),
            ([], "start_image", Seedance2VideoBackend, None, "provider_input_frame_rejected"),
            (["asset://a"], "end_image", Seedance2VideoBackend, None, "provider_input_frame_rejected"),
            ([None], None, Seedance1VideoBackend, None, "provider_input_image_rejected_plain"),
        ],
        ids=["image", "asset", "images", "mixed", "assets", "first-frame", "last-frame-with-ref", "seedance-1"],
    )
    async def test_input_image_rejection_uses_the_submitted_inputs(
        self, tmp_path, asset_uris, frame, endpoint, expected_index, code
    ):
        from lib.backends.provider_assets import ProviderInputImageRejectedError

        backend = endpoint(api_key="k", model="ep-test", base_url=_RELAY_A)
        image = tmp_path / "image.png"
        image.write_bytes(image_bytes())
        request = VideoGenerationRequest(
            prompt="p",
            output_path=tmp_path / "out.mp4",
            reference_images=[image] * len(asset_uris),
            reference_image_asset_uris=asset_uris,
            start_image=image if frame == "start_image" else None,
            end_image=image if frame == "end_image" else None,
        )

        error = {"code": self._PRIVACY_CODE, "message": "input image may contain a real person"}
        with capture_http() as router:
            router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx.Response(400, json={"error": error})
            )
            with pytest.raises(ProviderInputImageRejectedError) as excinfo:
                await backend.generate(request)

        assert excinfo.value.provider_code == self._PRIVACY_CODE
        assert excinfo.value.reference_index == expected_index
        assert excinfo.value.code == code
        assert excinfo.value.sent_as_asset is (code == "provider_input_asset_rejected")
        assert excinfo.value.params == {
            "error_code": self._PRIVACY_CODE,
            "provider_reason": "input image may contain a real person",
        }

    async def test_input_image_rejection_reported_by_the_task_is_structured(self, tmp_path):
        from lib.backends.provider_assets import ProviderInputImageRejectedError

        backend = self._backend()
        ref = tmp_path / "ref.png"
        ref.write_bytes(image_bytes())
        create_result = MagicMock()
        create_result.id = "cgt-rejected"
        backend._client.content_generation.tasks.create = MagicMock(return_value=create_result)
        task = MagicMock()
        task.status = "failed"
        task.error = MagicMock(code=self._PRIVACY_CODE, message="flagged")
        backend._client.content_generation.tasks.get = MagicMock(return_value=task)

        with pytest.raises(ProviderInputImageRejectedError) as excinfo:
            await backend.generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", reference_images=[ref])
            )
        assert excinfo.value.reference_index == 0

    async def test_resumed_image_rejection_has_no_reference_context(self, tmp_path):
        from lib.backends.provider_assets import ProviderInputImageRejectedError

        backend = Seedance2VideoBackend(api_key="k", model="ep-test", base_url=_RELAY_A)
        task = _ark_task_json("job") | {
            "status": "failed",
            "error": {"code": self._PRIVACY_CODE, "message": "review expired"},
        }
        with capture_http() as router:
            router.get(f"{_RELAY_A}/contents/generations/tasks/job").mock(return_value=httpx.Response(200, json=task))
            with pytest.raises(ProviderInputImageRejectedError) as caught:
                await backend.resume_video("job", VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))

        assert caught.value.code == "provider_input_image_rejected_plain"
        assert caught.value.reference_index is None
        assert not caught.value.sent_as_asset
        assert caught.value.params == {"error_code": self._PRIVACY_CODE, "provider_reason": "review expired"}

    async def test_other_bad_requests_propagate_unchanged(self, tmp_path):
        from volcenginesdkarkruntime._exceptions import ArkBadRequestError

        backend = self._backend()
        backend._client.content_generation.tasks.create = MagicMock(side_effect=self._rejection("InvalidParameter"))
        with pytest.raises(ArkBadRequestError):
            await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))


class TestArkSubmitRetryBoundary:
    """Ark SDK 视频创建提交边界：真实 Ark Client + respx 验证实际出站 POST 次数。"""

    @pytest.mark.parametrize("status", [502, 504])
    async def test_gateway_status_retries_single_layer_budget_without_sdk_stacking(self, tmp_path, status: int):
        from volcenginesdkarkruntime._exceptions import ArkInternalServerError

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx.Response(status, text="bad gateway")
            )

            with pytest.raises(ArkInternalServerError):
                await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
                )

        assert create.call_count == 3

    @pytest.mark.parametrize(
        "transport_exc",
        [httpx.ReadTimeout("read timed out"), httpx.RemoteProtocolError("server disconnected")],
        ids=["read-timeout", "remote-disconnect"],
    )
    async def test_transport_error_retries_single_layer_budget(self, tmp_path, transport_exc: Exception):
        from volcenginesdkarkruntime._exceptions import ArkAPIConnectionError, ArkAPITimeoutError

        from lib.billing.call_failure import CallErrorCode, classify_call_failure

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(side_effect=transport_exc)

            with pytest.raises((ArkAPITimeoutError, ArkAPIConnectionError)) as ei:
                await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
                )

        assert create.call_count == 3
        if isinstance(transport_exc, httpx.ReadTimeout):
            assert classify_call_failure(ei.value).error_code == CallErrorCode.TIMEOUT

    @pytest.mark.parametrize(
        "first_failure",
        [
            httpx.ConnectError("refused"),
            httpx.ConnectTimeout("connect timed out"),
            httpx.ReadTimeout("read timed out"),
            httpx.Response(408, text="timeout"),
            httpx.Response(409, text="conflict"),
            httpx.Response(429, text="rate limited"),
            httpx.Response(500, text="internal"),
            httpx.Response(502, text="bad gateway"),
            httpx.Response(503, text="unavailable"),
            httpx.Response(504, text="gateway timeout"),
        ],
        ids=["connect-error", "connect-timeout", "read-timeout", "408", "409", "429", "500", "502", "503", "504"],
    )
    async def test_retryable_submit_errors_retry_and_succeed(self, tmp_path, first_failure):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                side_effect=[first_failure, httpx.Response(200, json={"id": "cgt-ok"})]
            )
            router.get(f"{_RELAY_A}/contents/generations/tasks/cgt-ok").mock(
                return_value=httpx.Response(200, json=_ark_task_json("cgt-ok"))
            )
            router.get(_ARK_VIDEO_URL).mock(return_value=httpx.Response(200, content=b"mp4"))

            result = await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
            )

        assert create.call_count == 2
        assert result.task_id == "cgt-ok"
        assert (tmp_path / "o.mp4").read_bytes() == b"mp4"

    async def test_retryable_submit_exhausts_single_layer_budget_without_sdk_stacking(self, tmp_path):
        from volcenginesdkarkruntime._exceptions import ArkInternalServerError

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx.Response(503, text="unavailable")
            )

            with pytest.raises(ArkInternalServerError):
                await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
                )

        assert create.call_count == 3

    @pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
    async def test_deterministic_4xx_sends_single_post(self, tmp_path, status: int):
        from volcenginesdkarkruntime._exceptions import ArkAPIStatusError

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx.Response(status, json={"error": {"code": "Invalid", "message": "rejected"}})
            )

            with pytest.raises(ArkAPIStatusError) as ei:
                await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
                )

        assert create.call_count == 1
        assert ei.value.status_code == status

    async def test_poll_still_retries_gateway_and_read_timeout_without_recreating(self, tmp_path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx.Response(200, json={"id": "cgt-poll"})
            )
            poll = router.get(f"{_RELAY_A}/contents/generations/tasks/cgt-poll").mock(
                side_effect=[
                    httpx.Response(502, text="bad gateway"),
                    httpx.ReadTimeout("poll timeout"),
                    httpx.Response(200, json=_ark_task_json("cgt-poll")),
                ]
            )
            router.get(_ARK_VIDEO_URL).mock(return_value=httpx.Response(200, content=b"mp4"))

            result = await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
            )

        assert create.call_count == 1
        assert poll.call_count == 3
        assert result.task_id == "cgt-poll"
