"""Focused unit tests for GrokImageBackend gRPC boundary, offloaded I2I encoding, moderation, and pricing."""

import asyncio
from base64 import b64encode
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import pytest

from lib.backends.image_backends.base import ImageGenerationRequest, ImageRequestFacts, ReferenceImage
from lib.backends.image_backends.grok import GrokImageBackend
from lib.backends.image_capabilities import gate_image_request
from lib.backends.image_errors import ImageCapabilityError
from lib.billing.catalog_pricing import price_builtin_call
from lib.billing.metering import Priced
from lib.custom_provider.backends import CustomImageBackend
from tests.factories import image_bytes
from tests.fakes import blocking_file_read_gate, captured_grok_clients
from tests.http_capture import capture_http


@dataclass(frozen=True)
class _FakeImageReply:
    url: str
    respect_moderation: bool = True


@dataclass
class _FakeGrokImageService:
    reply: _FakeImageReply = field(default_factory=lambda: _FakeImageReply(url="https://example.com/generated.png"))
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def sample(self, **kwargs: Any) -> _FakeImageReply:
        self.calls.append(kwargs)
        return self.reply


class _FakeGrokImageClient:
    def __init__(self, image: _FakeGrokImageService) -> None:
        self.image = image


def _make_backend(
    *,
    reply: _FakeImageReply | None = None,
    model: str | None = None,
) -> tuple[GrokImageBackend, _FakeGrokImageService]:
    service = _FakeGrokImageService(reply=reply or _FakeImageReply(url="https://example.com/generated.png"))
    with captured_grok_clients("lib.backends.image_backends.grok", _FakeGrokImageClient(service)):
        backend = GrokImageBackend(api_key="fake-xai-key", model=model)
    return backend, service


@pytest.mark.parametrize(("image_size", "expected_res"), [(None, None), ("2K", "2k")])
async def test_t2i_request_resolution_and_download(tmp_path: Path, image_size: str | None, expected_res: str | None):
    output = tmp_path / "out.png"
    url = "https://example.com/generated.png"
    backend, service = _make_backend(reply=_FakeImageReply(url=url))

    with capture_http() as router:
        router.get(url).mock(return_value=httpx2.Response(200, content=b"\x89PNG-body"))
        result = await backend.generate(
            ImageGenerationRequest(prompt="sunset", output_path=output, aspect_ratio="16:9", image_size=image_size)
        )

    assert len(service.calls) == 1
    kwargs = service.calls[0]
    assert kwargs["prompt"] == "sunset"
    assert kwargs["aspect_ratio"] == "16:9"
    if expected_res is None:
        assert "resolution" not in kwargs
    else:
        assert kwargs["resolution"] == expected_res
    assert result.image_uri == url
    assert output.read_bytes() == b"\x89PNG-body"


async def test_i2i_sends_data_uris_offloads_file_reads_and_rejects_unreadable(tmp_path: Path, monkeypatch):
    ref1 = tmp_path / "ref1.png"
    ref2 = tmp_path / "ref2.jpg"
    raw1 = image_bytes(0)
    raw2 = image_bytes(1, fmt="JPEG")
    ref1.write_bytes(raw1)
    ref2.write_bytes(raw2)
    url = "https://example.com/merged.png"
    backend, service = _make_backend(reply=_FakeImageReply(url=url))

    with capture_http() as router:
        router.get(url).mock(return_value=httpx2.Response(200, content=b"png"))
        with blocking_file_read_gate(monkeypatch, ref1) as gate:
            task = asyncio.create_task(
                backend.generate(
                    ImageGenerationRequest(
                        prompt="merge",
                        output_path=tmp_path / "out.png",
                        reference_images=[ReferenceImage(path=str(ref1)), ReferenceImage(path=str(ref2))],
                    )
                )
            )
            await gate.wait_until_read_started()
            gate.release()
            await task
            gate.assert_read_was_offloaded()

    assert service.calls[-1]["image_urls"] == [
        "data:image/png;base64," + b64encode(raw1).decode("ascii"),
        "data:image/jpeg;base64," + b64encode(raw2).decode("ascii"),
    ]

    # Corrupt + missing references fail before calling SDK
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not-an-image")
    calls_before = len(service.calls)
    with pytest.raises(ImageCapabilityError) as caught:
        await backend.generate(
            ImageGenerationRequest(
                prompt="cat",
                output_path=tmp_path / "bad.png",
                reference_images=[
                    ReferenceImage(path=str(corrupt)),
                    ReferenceImage(path=str(tmp_path / "missing.png")),
                ],
            )
        )
    assert caught.value.code == "image_reference_images_unreadable"
    assert caught.value.params["names"] == "corrupt.png, missing.png"
    assert len(service.calls) == calls_before


async def test_i2i_sends_every_reference_above_the_channel_limit(tmp_path: Path):
    """自定义通道覆写参考图上限后，7 张参考图全部编码为 data URI 下发给 SDK。"""
    refs: list[ReferenceImage] = []
    expected_uris: list[str] = []
    for index in range(7):
        raw = image_bytes(index)
        ref_path = tmp_path / f"ref{index}.png"
        ref_path.write_bytes(raw)
        refs.append(ReferenceImage(path=str(ref_path)))
        expected_uris.append("data:image/png;base64," + b64encode(raw).decode())

    url = "https://example.com/merged-7.png"
    backend, service = _make_backend(reply=_FakeImageReply(url=url))
    wrapped = CustomImageBackend(
        provider_id="custom-1",
        delegate=backend,
        model=backend.model,
        reference_limit_override=7,
    )
    await gate_image_request(wrapped, provider_id="custom-1", reference_count=7)
    with capture_http() as router:
        router.get(url).mock(return_value=httpx2.Response(200, content=b"\x89PNG-7"))
        await wrapped.generate(
            ImageGenerationRequest(prompt="Merge", output_path=tmp_path / "out-7.png", reference_images=refs)
        )

    assert service.calls[-1]["image_urls"] == expected_uris


async def test_moderation_failure_raises_runtime_error(tmp_path: Path):
    backend, _service = _make_backend(reply=_FakeImageReply(url="", respect_moderation=False))
    with pytest.raises(RuntimeError, match="内容审核"):
        await backend.generate(ImageGenerationRequest(prompt="bad", output_path=tmp_path / "out.png"))


@pytest.mark.parametrize(
    ("size", "reference_count", "quality", "amount"),
    [("1K", 0, "low", 0.04), ("2K", 0, "low", 0.06), ("1K", 1, "medium", 0.07), ("2K", 1, "medium", 0.09)],
)
async def test_default_quality_prices_actual_request(
    tmp_path: Path, size: str, reference_count: int, quality: str, amount: float
):
    ref = tmp_path / "ref.png"
    ref.write_bytes(image_bytes())
    url = "https://example.com/generated.png"
    backend, service = _make_backend(reply=_FakeImageReply(url=url), model="grok-imagine-image-2.0")

    request = ImageGenerationRequest(
        prompt="cat",
        output_path=tmp_path / "out.png",
        image_size=size,
        reference_images=[ReferenceImage(path=str(ref))] if reference_count else [],
    )
    with capture_http() as router:
        router.get(url).mock(return_value=httpx2.Response(200, content=b"img"))
        result = await backend.generate(request)

    estimate = backend.estimate_usage(
        ImageRequestFacts(
            model=backend.model,
            aspect_ratio=request.aspect_ratio,
            image_size=size,
            reference_count=reference_count,
        )
    )
    expected: dict[str, Any] = {
        "prompt": "cat",
        "model": backend.model,
        "aspect_ratio": request.aspect_ratio,
        "resolution": size.lower(),
    }
    if reference_count:
        expected["image_urls"] = ["data:image/png;base64," + b64encode(image_bytes()).decode()]
    assert service.calls == [expected]
    for usage, estimating in [(estimate, True), (result.usage, False)]:
        assert usage is not None
        assert usage.dimensions == {"resolution": size, "quality": quality}
        assert price_builtin_call(
            provider="grok",
            model=backend.model,
            media_type="image",
            requests=(usage,),
            provider_multiplier=1.0,
            estimate=estimating,
        ) == Priced(pytest.approx(amount), "USD")
