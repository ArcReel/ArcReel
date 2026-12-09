"""Focused behavioral tests for CustomImageBackend / CustomVideoBackend (metering, endpoint injection, sparse overrides)."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from arcreel_market_core.video_backend_contract import (
    VideoAudioMode,
    VideoCapabilities,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.image_backends.base import (
    ImageCapability,
    ImageGenerationRequest,
    ImageGenerationResult,
    ReferenceImage,
)
from lib.backends.video_backends.kling import KlingProAudioVideoBackend
from lib.backends.video_backends.registry import backend_metered_usage
from lib.billing.metering import Usage
from lib.custom_provider.backends import CustomImageBackend, CustomVideoBackend


async def test_custom_image_backend_fills_default_output_and_reference_counts(tmp_path: Path):
    output_path = tmp_path / "output.png"

    class _Delegate:
        capabilities = frozenset({ImageCapability.IMAGE_TO_IMAGE})

        async def generate(self, _request):
            return ImageGenerationResult(image_path=output_path, provider="custom-img", model="wf")

    backend = CustomImageBackend(provider_id="custom-img", delegate=cast(Any, _Delegate()), model="wf")
    request = ImageGenerationRequest(
        prompt="p",
        output_path=output_path,
        reference_images=[ReferenceImage(path=str(tmp_path / "a.png")), ReferenceImage(path=str(tmp_path / "b.png"))],
    )
    result = await backend.generate(request)
    assert result.usage == Usage(quantities={"output_images": 1, "input_images": 2})


def test_custom_video_backend_metered_usage_delegates_and_falls_back(tmp_path: Path):
    entry = cast(Any, object())
    declared = Usage(quantities={"video_tokens": 1000})
    seen: list[tuple[Any, ...]] = []

    class _MeteringDelegate:
        catalog_entry = entry

        def metered_usage(self, model, req, resp=None, *, entry=None):
            seen.append((model, entry))
            return declared

    backend = CustomVideoBackend(provider_id="custom-vid", delegate=cast(Any, _MeteringDelegate()), model="relay-x")
    request = VideoGenerationRequest(
        prompt="p", output_path=tmp_path / "v.mp4", duration_seconds=8, resolution="720p", generate_audio=True
    )
    assert backend_metered_usage(backend, request) is declared
    assert seen == [("relay-x", entry)]

    class _UnknownModelDelegate:
        def metered_usage(self, *_a, **_kw):
            raise ValueError("unknown model")

    fallback = CustomVideoBackend(
        provider_id="custom-vid", delegate=cast(Any, _UnknownModelDelegate()), model="relay-x"
    )
    usage = fallback.metered_usage("relay-x", request)
    assert usage.quantities["output_seconds"] == 8
    assert (usage.dimensions["resolution"], usage.dimensions["audio"]) == ("720p", True)

    bare = CustomVideoBackend(provider_id="custom-vid", delegate=cast(Any, SimpleNamespace()), model="wf")
    assert bare.metered_usage("wf", request).quantities["output_seconds"] == 8


async def test_custom_video_backend_injects_execution_endpoint_without_mutating_caller_request(tmp_path: Path):
    output_path = tmp_path / "vid.mp4"
    forwarded: list[VideoGenerationRequest] = []

    class _Delegate:
        video_capabilities = VideoCapabilities()

        async def generate(self, req):
            forwarded.append(req)
            return VideoGenerationResult(video_path=output_path, provider="x", model="y", duration_seconds=5)

    backend = CustomVideoBackend(provider_id="p", delegate=cast(Any, _Delegate()), model="m", endpoint="openai-video")
    request = VideoGenerationRequest(prompt="test", output_path=output_path, task_id="T-1")
    await backend.generate(request)

    assert forwarded[0].execution_endpoint == "openai-video"
    assert request.execution_endpoint is None


def test_custom_video_backend_merges_sparse_overrides_over_tier_capabilities(tmp_path: Path):
    delegate = KlingProAudioVideoBackend(access_key="ak", secret_key="sk", model="kling-v2-6")
    # Full injected capabilities without overrides must not shadow tier-aware lookup.
    unshadowed = CustomVideoBackend(
        provider_id="custom-1", delegate=delegate, model="kling-v2-6"
    ).with_video_capabilities(VideoCapabilities(first_frame=True, last_frame=False))
    assert unshadowed.video_capabilities_for_tier("pro", resolution="1080p").last_frame is True

    # Sparse override flips only overridden fields while respecting tier audio protocol.
    overridden = CustomVideoBackend(
        provider_id="custom-1", delegate=delegate, model="kling-v2-6"
    ).with_video_capabilities(
        delegate.video_capabilities, overrides={"last_frame": False, "audio_track": "controllable"}
    )
    std_caps = overridden.video_capabilities_for_tier("std", resolution="720p")
    pro_caps = overridden.video_capabilities_for_tier("pro", resolution="1080p")
    assert pro_caps.last_frame is False
    assert pro_caps.first_frame is True
    assert std_caps.audio_track is VideoAudioMode.ALWAYS_OFF
    assert pro_caps.audio_track is VideoAudioMode.CONTROLLABLE

    first_frame = tmp_path / "start.png"
    first_frame.write_bytes(b"\x89PNG\r\n\x1a\n")
    muted_req = VideoGenerationRequest(
        prompt="p",
        output_path=tmp_path / "out.mp4",
        start_image=first_frame,
        service_tier="std",
        resolution="720p",
        generate_audio=False,
        video_capabilities=std_caps,
    )
    assert overridden.metered_usage("kling-v2-6", muted_req).dimensions["audio"] is False
