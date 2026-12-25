"""视频调用通道按用量契约上报的计量（ADR 0016）：计量项、选择维度与方舟视频 token 估算。"""

from pathlib import Path

import pytest

from arcreel_market_core.video_backend_contract import VideoGenerationRequest, VideoGenerationResult
from lib.backends.video_backends.agnes import AgnesVideoBackend
from lib.backends.video_backends.ark import (
    Seedance2VideoBackend,
    Seedance25VideoBackend,
)
from lib.backends.video_backends.dashscope import DashScopeVideoBackend
from lib.backends.video_backends.kling import KlingAudioVideoBackend, KlingProAudioVideoBackend, KlingVideoBackend
from lib.backends.video_backends.metering import video_usage
from lib.backends.video_backends.openai import OpenAIVideoBackend
from lib.backends.video_backends.vidu import Vidu2VideoBackend, ViduQ3TurboVideoBackend
from lib.billing.metering import Priced, price_usage
from lib.catalog import query as catalog
from lib.db.repositories.usage_repo import MAX_BILLED_DURATION_SECONDS


def _request(**fields: object) -> VideoGenerationRequest:
    base: dict[str, object] = {"prompt": "p", "output_path": Path("out.mp4"), "aspect_ratio": "16:9"}
    base.update(fields)
    return VideoGenerationRequest(**base)


def _result(**fields: object) -> VideoGenerationResult:
    base: dict[str, object] = {"video_path": Path("out.mp4"), "provider": "p", "model": "m", "duration_seconds": 8}
    base.update(fields)
    return VideoGenerationResult(**base)


class TestVideoUsage:
    def test_estimate_reports_sent_fields(self) -> None:
        usage = video_usage(
            _request(duration_seconds=6, reference_images=[Path("a.png"), Path("b.png")]),
            None,
            seconds=6,
            resolution="1080p",
            audio=True,
        )

        assert usage.quantities == {"output_seconds": 6, "input_images": 2, "input_video_seconds": 0, "requests": 1}
        assert usage.dimensions == {
            "duration": 6,
            "input_video": False,
            "reference_to_video": True,
            "resolution": "1080p",
            "audio": True,
        }

    def test_unsent_dimensions_are_left_to_table_defaults(self) -> None:
        usage = video_usage(_request(duration_seconds=8), None, seconds=8, resolution=None, audio=None)

        assert "resolution" not in usage.dimensions
        assert "audio" not in usage.dimensions

    @pytest.mark.parametrize(
        ("reported", "billed"),
        [(5, 5), (0, 8), (MAX_BILLED_DURATION_SECONDS + 1, 8)],
        ids=["reported", "non-positive", "over-limit"],
    )
    def test_settlement_takes_reported_seconds_within_bounds(self, reported: int, billed: int) -> None:
        usage = video_usage(
            _request(duration_seconds=8), _result(duration_seconds=reported), seconds=8, resolution="720p", audio=True
        )

        assert usage.quantities["output_seconds"] == billed
        assert usage.dimensions["duration"] == 8

    def test_settlement_takes_reported_audio_flag(self) -> None:
        usage = video_usage(
            _request(duration_seconds=8), _result(generate_audio=False), seconds=8, resolution="720p", audio=True
        )

        assert usage.dimensions["audio"] is False


class TestArkVideoTokens:
    """视频 token 估算与服务档随 Seedance 端点声明，与型号名无关。"""

    def test_settlement_takes_reported_tokens_and_never_the_estimate(self) -> None:
        request = _request(duration_seconds=5, resolution="720p")
        model = "doubao-seedance-2-0-260128"

        assert (
            Seedance2VideoBackend.metered_usage(model, request, _result(usage_tokens=99_000)).quantities["video_tokens"]
            == 99_000
        )
        assert "video_tokens" not in Seedance2VideoBackend.metered_usage(model, request, _result()).quantities


class TestEntryBoundMetering:
    """不透明 API 模型名带上对应的条目时，各调用通道的计量与同条目的官方模型相同（ADR 0013）。

    覆盖按模型名派生计量的全部读点：方舟各端点的视频 token 与服务档（与条目无关，同样相等）、可灵的有声约束、Vidu 的时长校正与音轨、Agnes 的
    契约有声、OpenAI 的 ``size``、百炼的音轨与参考图上限。
    """

    _OPAQUE = "relay-opaque-video"

    @pytest.mark.parametrize(
        ("backend", "official"),
        [
            (Seedance2VideoBackend, "doubao-seedance-2-0-260128"),
            (Seedance25VideoBackend, "doubao-seedance-2-5-260628"),
            (KlingProAudioVideoBackend, "kling-v2-6"),
            (KlingAudioVideoBackend, "kling-v3"),
            (ViduQ3TurboVideoBackend, "viduq3-turbo"),
            (Vidu2VideoBackend, "vidu2.0"),
            (AgnesVideoBackend, "agnes-video-2.5"),
            (OpenAIVideoBackend, "sora-2-pro"),
            (DashScopeVideoBackend, "wan3.0-video"),
            (DashScopeVideoBackend, "wan2.7-r2v"),
        ],
    )
    @pytest.mark.parametrize(
        "fields",
        [
            {"duration_seconds": 5, "resolution": "720p", "generate_audio": True},
            {"duration_seconds": 10, "resolution": "1080p", "generate_audio": False, "aspect_ratio": "9:16"},
            {"duration_seconds": 5, "resolution": "480p", "start_image": Path("first.png"), "service_tier": "pro"},
            {"duration_seconds": 8, "reference_images": [Path("a.png"), Path("b.png")], "generate_audio": True},
        ],
    )
    def test_opaque_model_with_entry_meters_like_the_official_model(
        self, backend: type, official: str, fields: dict[str, object]
    ) -> None:
        entry = catalog.find_entry(official, media_type="video")
        assert entry is not None
        request = _request(**fields)

        assert backend.metered_usage(self._OPAQUE, request, entry=entry) == backend.metered_usage(official, request)
        settled = _result(duration_seconds=7, usage_tokens=50_000)
        assert backend.metered_usage(self._OPAQUE, request, settled, entry=entry) == backend.metered_usage(
            official, request, settled
        )

    def test_openai_explicit_size_keeps_legacy_pricing_tier(self) -> None:
        entry = catalog.find_entry("sora-2-pro", media_type="video")
        assert entry is not None
        assert entry.price is not None
        request = _request(duration_seconds=8, resolution="704x1280", aspect_ratio="9:16")

        usage = OpenAIVideoBackend.metered_usage("sora-2-pro", request, entry=entry)
        cost = price_usage(entry.price, usage, multiplier=1.0)

        assert usage.dimensions["resolution"] == "720p"
        assert isinstance(cost, Priced)
        assert cost.amount == pytest.approx(2.4)
        assert cost.currency == "USD"

    @pytest.mark.parametrize(("official", "generates_audio"), [("kling-v3", True), ("kling-v2-6", False)])
    def test_kling_default_tier_audio_follows_the_entry(self, official: str, generates_audio: bool) -> None:
        entry = catalog.find_entry(official, media_type="video")

        assert KlingVideoBackend.effective_generate_audio_for_model(self._OPAQUE) is False
        backend = KlingAudioVideoBackend if generates_audio else KlingProAudioVideoBackend
        assert backend.effective_generate_audio_for_model(self._OPAQUE, entry) is generates_audio


@pytest.mark.parametrize(("resolution", "expected"), [("720p", False), ("1080p", True)])
def test_custom_kling_estimate_preserves_actual_audio_tier(resolution, expected):
    from lib.custom_provider.capabilities import synthesize_video_capabilities
    from lib.custom_provider.metering import custom_video_usage

    request = _request(
        resolution=resolution,
        generate_audio=True,
        video_capabilities=synthesize_video_capabilities(
            endpoint="kling-video-pro-audio", model_id="kling-v2-6", overrides={}
        ),
    )
    usage = custom_video_usage(KlingProAudioVideoBackend.metered_usage, "kling-v2-6", request)
    assert usage.dimensions["audio"] is expected


@pytest.mark.parametrize(
    ("backend", "model"),
    [
        (DashScopeVideoBackend, "wan2.2-i2v-plus"),
        (ViduQ3TurboVideoBackend, "viduq3-turbo"),
        (OpenAIVideoBackend, "sora-2"),
    ],
)
def test_silent_model_override_is_shared_by_estimate_and_settlement(backend, model):
    from arcreel_market_core.video_backend_contract import VideoAudioMode, VideoCapabilities

    request = _request(video_capabilities=VideoCapabilities(audio_track=VideoAudioMode.ALWAYS_OFF))
    assert backend.metered_usage(model, request).dimensions["audio"] is False
    assert backend.metered_usage(model, request, _result(generate_audio=False)).dimensions["audio"] is False
