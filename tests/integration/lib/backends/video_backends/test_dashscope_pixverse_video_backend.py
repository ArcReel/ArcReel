"""DashScopePixVerseVideoBackend 契约测试：文生/首帧图生、外部 URL 传图、规格校验、重试边界、续跑与计价。"""

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx2
import pytest
from PIL import Image

from arcreel_catalog_core import CatalogEntry, check_entry, parse_entry
from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.backend_assembly.specs import get_provider_spec
from lib.backends.external_image_inputs import (
    ExternalImageHolderKind,
    ExternalImageLeaseOutcome,
    external_image_lease_context,
)
from lib.backends.video_backends.dashscope import DashScopePixVerseReferenceVideoBackend, DashScopePixVerseVideoBackend
from lib.backends.video_capabilities import entry_video_facts, projected_video_capabilities, resolve_video_model
from lib.config.registry import PROVIDER_REGISTRY
from lib.material.frozen_images import FrozenImageDescriptor, frozen_image_descriptors
from lib.material.storage import ObjectLocator
from lib.video_runtime.builtin import build_builtin_backend
from tests.factories import run_bundled_ffmpeg, wav_bytes
from tests.fakes import bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import capture_http, only_request, request_json

MAAS_HOST = "https://ws-4199.cn-beijing.maas.aliyuncs.com"
SUBMIT_URL = f"{MAAS_HOST}/api/v1/services/aigc/video-generation/video-synthesis"
VIDEO_DOWNLOAD_URL = "https://cdn.example.invalid/pixverse-out.mp4"


class _FakeSupplyAdapter:
    def __init__(self, *, base_url: str = "https://signed.example.invalid/media") -> None:
        self.base_url = base_url
        self.ready_checks = 0
        self.issued_paths: list[Path] = []
        self.outcomes: list[tuple[tuple[str, ...], ExternalImageLeaseOutcome]] = []

    async def ensure_ready(self, session_factory: Any) -> None:
        self.ready_checks += 1

    async def issue_url_for_path(
        self,
        session_factory: Any,
        *,
        path: Path,
        holder_kind: ExternalImageHolderKind,
        holder_id: str,
        data_root: Path | None,
    ) -> tuple[str, str]:
        self.issued_paths.append(path)
        idx = len(self.issued_paths)
        return f"{self.base_url}/{idx}-{path.name}?sig=ok", f"lease-{idx}"

    async def mark_outcome(
        self,
        session_factory: Any,
        *,
        lease_ids: Sequence[str],
        outcome: ExternalImageLeaseOutcome,
    ) -> None:
        self.outcomes.append((tuple(lease_ids), outcome))


@pytest.fixture
def fake_url_supply(monkeypatch: pytest.MonkeyPatch) -> Iterator[_FakeSupplyAdapter]:
    adapter = _FakeSupplyAdapter()
    monkeypatch.setattr("lib.backends.external_image_inputs._supply_adapter", adapter)
    with external_image_lease_context(holder_kind="task", holder_id="task-pixverse", session_factory=object()):
        yield adapter


def _remote_descriptor(path: Path, size: int) -> FrozenImageDescriptor:
    return FrozenImageDescriptor(
        handle_path=path,
        source_path=path,
        content_digest="a" * 64,
        extension=".png",
        size_bytes=size,
        formal_locator=ObjectLocator(connection_id=1, bucket="media", key="image.png"),
    )


def _make_image(path: Path, *, size: tuple[int, int] = (64, 64), fmt: str = "PNG") -> Path:
    Image.new("RGB", size, (40, 110, 200)).save(path, format=fmt)
    return path


def _pixverse_entry(*, text_to_video: bool, first_frame: bool) -> CatalogEntry:
    raw = {
        "maker": "pixverse",
        "name": "pixverse-v6-max-t2v" if text_to_video else "pixverse-v6-max-it2v",
        "media_type": "video",
        "display_name": "PixVerse V6 Max",
        "release_date": "2026-11-18",
        "facts": {
            "durations": list(range(1, 16)),
            "resolutions": ["360p", "540p", "720p", "1080p"],
            "max_reference_images": 0,
            "text_to_video": text_to_video,
            "first_frame": first_frame,
            "last_frame": False,
            "reference_audio": False,
        },
        "price": {
            "currency": "CNY",
            "meters": [
                {
                    "meter": "output_seconds",
                    "dims": ["resolution", "audio"],
                    "rows": [
                        {"when": {"resolution": "360p", "audio": True}, "price": 0.27},
                        {"when": {"resolution": "540p", "audio": True}, "price": 0.33},
                        {"when": {"resolution": "720p", "audio": True}, "price": 0.44},
                        {"when": {"resolution": "1080p", "audio": True}, "price": 0.83},
                        {"when": {"resolution": "360p", "audio": False}, "price": 0.18},
                        {"when": {"resolution": "540p", "audio": False}, "price": 0.27},
                        {"when": {"resolution": "720p", "audio": False}, "price": 0.33},
                        {"when": {"resolution": "1080p", "audio": False}, "price": 0.65},
                    ],
                    "defaults": {"resolution": "720p", "audio": False},
                }
            ],
        },
    }
    assert check_entry(raw) == []
    return parse_entry(raw)


def _submit_resp(task_id: str = "pv-task-1") -> httpx2.Response:
    return httpx2.Response(200, json={"output": {"task_id": task_id, "task_status": "PENDING"}})


def _poll_resp(status: str = "SUCCEEDED", *, duration: int | None = 6) -> httpx2.Response:
    payload: dict[str, Any] = {"output": {"task_status": status}}
    if status == "SUCCEEDED":
        payload["output"]["video_url"] = VIDEO_DOWNLOAD_URL
        if duration is not None:
            payload["usage"] = {"duration": duration}
    elif status == "FAILED":
        payload["output"]["code"] = "InvalidParameter"
        payload["output"]["message"] = "bad prompt"
    return httpx2.Response(200, json=payload)


class TestPixVerseRequestsAndUrlSupply:
    async def test_t2v_submits_aspect_ratio_audio_and_does_not_require_url_supply(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test",
            model="pixverse/pixverse-v6-max-t2v",
            wan3_base_url=MAAS_HOST,
        ).with_catalog_entry(_pixverse_entry(text_to_video=True, first_frame=False))

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=_submit_resp("pv-t2v"))
            poll_route = router.get(f"{MAAS_HOST}/api/v1/tasks/pv-t2v").mock(return_value=_poll_resp(duration=8))
            router.get(VIDEO_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"mp4-bytes"))

            result = await backend.generate(
                VideoGenerationRequest(
                    prompt="A lantern drifts across the river",
                    output_path=tmp_path / "t2v.mp4",
                    duration_seconds=8,
                    resolution="1080p",
                    aspect_ratio="16:9",
                    generate_audio=True,
                )
            )

        assert submit_route.call_count == 1
        assert poll_route.call_count == 1
        req = submit_route.calls[0].request
        assert req.headers["X-DashScope-Async"] == "enable"
        assert req.headers["Authorization"] == "Bearer sk-test"
        body = json.loads(req.content)
        assert body == {
            "model": "pixverse/pixverse-v6-max-t2v",
            "input": {"prompt": "A lantern drifts across the river"},
            "parameters": {
                "resolution": "1080P",
                "duration": 8,
                "watermark": False,
                "aspect_ratio": "16:9",
                "audio": True,
            },
        }
        assert "ratio" not in body["parameters"]
        assert fake_url_supply.issued_paths == []
        assert result.video_path.read_bytes() == b"mp4-bytes"
        assert result.duration_seconds == 8
        assert result.generate_audio is True

    async def test_it2v_sends_http_url_even_when_prefer_image_url_is_false_and_omits_aspect_ratio(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        frame = _make_image(tmp_path / "first.png")
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test",
            model="pixverse/pixverse-v6-max-it2v",
            wan3_base_url=f"{MAAS_HOST}/api/v1/",
        ).with_catalog_entry(_pixverse_entry(text_to_video=False, first_frame=True))
        assert backend.prefer_image_url is False
        assert backend.image_input_uses_url("start_image") is True
        assert backend.image_input_skips_inline_compression("start_image") is True

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=_submit_resp("pv-it2v"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/pv-it2v").mock(return_value=_poll_resp(duration=5))
            router.get(VIDEO_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"mp4-it2v"))

            result = await backend.generate(
                VideoGenerationRequest(
                    prompt="Camera pushes forward",
                    output_path=tmp_path / "it2v.mp4",
                    start_image=frame,
                    duration_seconds=5,
                    resolution="720p",
                    aspect_ratio="9:16",
                    generate_audio=False,
                )
            )

        body = json.loads(submit_route.calls[0].request.content)
        media = body["input"]["media"]
        assert len(media) == 1
        assert media[0]["type"] == "image_url"
        parsed = urlparse(media[0]["url"])
        assert parsed.scheme in {"http", "https"}
        assert not media[0]["url"].startswith("data:")
        assert "aspect_ratio" not in body["parameters"]
        assert "ratio" not in body["parameters"]
        assert body["parameters"]["audio"] is False
        assert fake_url_supply.issued_paths == [frame]
        assert fake_url_supply.outcomes == [(("lease-1",), "settled")]
        assert result.generate_audio is False

    async def test_remote_formal_object_first_frame_skips_local_disk_read(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        remote_handle = tmp_path / "remote.handle"
        descriptor = _remote_descriptor(remote_handle, 1024)
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test",
            model="pixverse/pixverse-v6-max-it2v",
            wan3_base_url=MAAS_HOST,
        )

        with frozen_image_descriptors({remote_handle: descriptor}), capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=_submit_resp("pv-remote"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/pv-remote").mock(return_value=_poll_resp(duration=5))
            router.get(VIDEO_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"ok"))

            await backend.generate(
                VideoGenerationRequest(
                    prompt="Animate remote frame",
                    output_path=tmp_path / "out.mp4",
                    start_image=remote_handle,
                    duration_seconds=5,
                )
            )

        media = json.loads(submit_route.calls[0].request.content)["input"]["media"]
        assert urlparse(media[0]["url"]).scheme in {"http", "https"}
        assert fake_url_supply.issued_paths == [remote_handle]

    async def test_rejects_oversized_frozen_input_before_url_issue(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        remote = tmp_path / "remote.png"
        descriptor = _remote_descriptor(remote, 20 * 1024 * 1024 + 1)
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test", model="pixverse/pixverse-v6-max-it2v", wan3_base_url=MAAS_HOST
        )
        with frozen_image_descriptors({remote: descriptor}), capture_http() as router:
            with pytest.raises(VideoCapabilityError) as error:
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", start_image=remote)
                )
            assert len(router.calls) == 0
        assert error.value.code == "video_start_image_too_large"
        assert fake_url_supply.issued_paths == []


class TestPixVerseValidationAndCapabilities:
    async def test_rejects_unsupported_modalities_and_aspect_ratio_before_submit(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        frame = _make_image(tmp_path / "frame.png")
        backend = DashScopePixVerseVideoBackend(api_key="sk-test", model="pixverse/pixverse-v6-max-t2v")

        with capture_http() as router:
            sent = router.route().mock(return_value=_submit_resp())

            with pytest.raises(VideoCapabilityError) as exc_end:
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", end_image=frame)
                )
            assert exc_end.value.code == "video_last_frame_unsupported"

            with pytest.raises(VideoCapabilityError) as exc_ref:
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", reference_images=[frame])
                )
            assert exc_ref.value.code == "video_reference_images_unsupported"

            with pytest.raises(VideoCapabilityError) as exc_ratio:
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", aspect_ratio="5:4")
                )
            assert exc_ratio.value.code == "video_aspect_ratio_not_supported"

            it2v_entry = _pixverse_entry(text_to_video=False, first_frame=True)
            it2v_caps = projected_video_capabilities(
                resolve_video_model(
                    DashScopePixVerseVideoBackend.describe_video_endpoint("pixverse/pixverse-v6-max-it2v", it2v_entry),
                    entry_video_facts(it2v_entry),
                )
            )
            assert it2v_caps.text_to_video is False
            assert it2v_caps.first_frame is True
            with pytest.raises(VideoCapabilityError) as exc_t2v:
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.mp4",
                        video_capabilities=it2v_caps,
                    )
                )
            assert exc_t2v.value.code == "video_capability_missing_t2v"

            assert sent.call_count == 0
            assert fake_url_supply.issued_paths == []

    async def test_rejects_first_frame_format_size_and_dimensions_before_issuing_url(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        backend = DashScopePixVerseVideoBackend(api_key="sk-test", model="pixverse/pixverse-v6-max-it2v")

        bmp = _make_image(tmp_path / "bad.bmp", fmt="BMP")
        with pytest.raises(VideoCapabilityError) as exc_fmt:
            await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=bmp))
        assert exc_fmt.value.code == "video_start_image_format_unsupported"

        remote_bmp = tmp_path / "remote-bad.bmp"
        with pytest.raises(VideoCapabilityError) as exc_remote_fmt:
            await backend.generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=remote_bmp)
            )
        assert exc_remote_fmt.value.code == "video_start_image_format_unsupported"

        oversized = _make_image(tmp_path / "huge.png", size=(16, 16))
        with oversized.open("ab") as fh:
            fh.write(b"\x00" * (20 * 1024 * 1024 + 1))
        with pytest.raises(VideoCapabilityError) as exc_size:
            await backend.generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=oversized)
            )
        assert exc_size.value.code == "video_start_image_too_large"

        too_wide = _make_image(tmp_path / "wide.png", size=(10001, 10))
        with pytest.raises(VideoCapabilityError) as exc_edge:
            await backend.generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=too_wide)
            )
        assert exc_edge.value.code == "video_start_image_dimensions_exceeded"
        assert fake_url_supply.issued_paths == []


class TestPixVerseRetryResumeAndPricing:
    async def test_read_timeout_retries_three_times_and_400_marks_lease_rejected(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        frame = _make_image(tmp_path / "first.png")
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test",
            model="pixverse/pixverse-v6-max-it2v",
            wan3_base_url=MAAS_HOST,
        )

        with capture_http() as router, bounded_poll_clock():
            timeout_route = router.post(SUBMIT_URL).mock(side_effect=httpx2.ReadTimeout("timed out"))
            with pytest.raises(httpx2.ReadTimeout):
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=frame)
                )
        assert timeout_route.call_count == 3
        assert fake_url_supply.outcomes[-1] == (("lease-1",), "ambiguous")

        with capture_http() as router, bounded_poll_clock():
            reject_route = router.post(SUBMIT_URL).mock(return_value=httpx2.Response(400, json={"code": "Invalid"}))
            with pytest.raises(httpx2.HTTPStatusError):
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=frame)
                )
        assert reject_route.call_count == 1
        assert fake_url_supply.outcomes[-1] == (("lease-2",), "rejected")

    async def test_resume_replays_submitted_base_url_and_handles_expiry(self, tmp_path: Path):
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test",
            model="pixverse/pixverse-v6-max-t2v",
            wan3_base_url="https://ws-new.cn-beijing.maas.aliyuncs.com",
        )
        old_base = f"{MAAS_HOST}/api/v1"

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            router.post(
                "https://ws-new.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/video-generation/video-synthesis"
            ).mock(return_value=_submit_resp("pv-persist"))
            router.get("https://ws-new.cn-beijing.maas.aliyuncs.com/api/v1/tasks/pv-persist").mock(
                return_value=_poll_resp(duration=5)
            )
            router.get(VIDEO_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"ok"))
            await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "p.mp4", task_id="task-1"))
        assert persisted[0]["base_url"] == "https://ws-new.cn-beijing.maas.aliyuncs.com/api/v1"

        with capture_http() as router, bounded_poll_clock():
            poll_route = router.get(f"{old_base}/tasks/pv-old").mock(return_value=_poll_resp(status="UNKNOWN"))
            with pytest.raises(ResumeExpiredError):
                await backend.resume_video(
                    "pv-old",
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "r.mp4", submitted_base_url=old_base),
                )
        assert poll_route.call_count == 1


_R2V_MODEL = "pixverse/pixverse-v7-r2v"


@pytest.fixture
def reference_backend() -> DashScopePixVerseReferenceVideoBackend:
    return build_builtin_backend(
        get_provider_spec("dashscope", "video", "dashscope-pixverse-reference-video"),
        LoadedConfig(
            credentials={"api_key": "test", "base_url": "https://fallback.example", "wan3_base_url": MAAS_HOST},
            provider_meta=PROVIDER_REGISTRY["dashscope"],
            rate_limiter=None,
        ),
        _R2V_MODEL,
    )


async def test_reference_media_bindings_poll_and_billing(tmp_path, reference_backend, fake_url_supply):
    images = [_make_image(tmp_path / "a.jpg", fmt="JPEG"), _make_image(tmp_path / "b.webp", fmt="WEBP")]
    voice = tmp_path / "speech.wav"
    voice.write_bytes(wav_bytes(3))
    request = VideoGenerationRequest(
        prompt="<街景>@图片2、<主角>@图片1，@图1 说话。台词音色参考 @音频1，只取音色。",
        output_path=tmp_path / "out.mp4",
        duration_seconds=60,
        resolution="2k",
        aspect_ratio="auto",
        reference_images=images,
        reference_audio_files=[voice],
        generate_audio=False,
        seed=0,
        task_id="task-1",
    )
    estimate = reference_backend.metered_usage(_R2V_MODEL, request)
    assert estimate.quantities["output_seconds"] == 60
    assert estimate.quantities["input_images"] == 2
    assert estimate.dimensions["audio"] is False
    assert estimate.dimensions["resolution"] == "2K"
    assert estimate.dimensions["reference_to_video"] is True
    with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
        submit = router.post(SUBMIT_URL).mock(return_value=_submit_resp())
        poll = router.get(f"{MAAS_HOST}/api/v1/tasks/pv-task-1").mock(
            side_effect=[_poll_resp("RUNNING"), _poll_resp(duration=58)]
        )
        router.get(VIDEO_DOWNLOAD_URL).respond(200, content=b"movie")
        result = await reference_backend.generate(request)
    assert persisted[0]["base_url"] == f"{MAAS_HOST}/api/v1"
    assert poll.call_count == 2
    assert result.video_path.read_bytes() == b"movie"
    assert result.generate_audio is False
    assert reference_backend.metered_usage(_R2V_MODEL, request, result).quantities["output_seconds"] == 58
    sent = only_request(submit)
    assert sent.headers["X-DashScope-Async"] == "enable"
    assert request_json(sent) == {
        "model": _R2V_MODEL,
        "input": {
            "prompt": "<街景>@图片2 、<主角>@图片1 ，@图片1 说话。台词音色参考 @音频1 ，只取音色。",
            "media": [
                {"type": "image_url", "url": f"{fake_url_supply.base_url}/1-a.jpg?sig=ok", "ref_name": "图片1"},
                {"type": "image_url", "url": f"{fake_url_supply.base_url}/2-b.webp?sig=ok", "ref_name": "图片2"},
                {"type": "audio_url", "url": f"{fake_url_supply.base_url}/3-speech.wav?sig=ok", "ref_name": "音频1"},
            ],
        },
        "parameters": {
            "resolution": "2K",
            "duration": 60,
            "aspect_ratio": "auto",
            "audio": False,
            "seed": 0,
            "watermark": False,
        },
    }
    assert fake_url_supply.outcomes == [(("lease-1", "lease-2", "lease-3"), "settled")]


@pytest.mark.parametrize(("resolution", "sent_resolution"), [(None, "720P"), ("480p", "480P"), ("1080p", "1080P")])
async def test_reference_images_natural_prompt_and_fallback_host(
    tmp_path, fake_url_supply, resolution, sent_resolution
):
    backend = DashScopePixVerseReferenceVideoBackend(api_key="test", model=_R2V_MODEL, base_url=MAAS_HOST)
    image = _make_image(tmp_path / "ref.png", size=(10000, 1))
    request = VideoGenerationRequest(
        prompt="雪" * 20000,
        output_path=tmp_path / "out.mp4",
        duration_seconds=3,
        resolution=resolution,
        reference_images=[image] * 30,
        aspect_ratio="21:9",
    )
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(SUBMIT_URL).mock(return_value=_submit_resp())
        router.get(f"{MAAS_HOST}/api/v1/tasks/pv-task-1").mock(return_value=_poll_resp(duration=None))
        router.get(VIDEO_DOWNLOAD_URL).respond(200, content=b"movie")
        result = await backend.generate(request)
    assert result.duration_seconds == 3
    payload = request_json(only_request(submit))
    assert payload["input"]["prompt"] == request.prompt
    assert payload["input"]["media"] == [
        {"type": "image_url", "url": f"{fake_url_supply.base_url}/{i}-ref.png?sig=ok"} for i in range(1, 31)
    ]
    assert payload["parameters"] == {
        "duration": 3,
        "resolution": sent_resolution,
        "aspect_ratio": "21:9",
        "watermark": False,
        "audio": True,
    }


async def test_partial_reference_names_and_audio_limit(tmp_path, reference_backend, fake_url_supply):
    remote = tmp_path / "scene.handle"
    audio = tmp_path / "voice.wav"
    audio.write_bytes(wav_bytes(6))
    request = VideoGenerationRequest(
        prompt="@图片10 说话，音色参考 @音频5 。",
        output_path=tmp_path / "out.mp4",
        reference_images=[remote] * 10,
        reference_audio_files=[audio] * 5,
    )
    with (
        frozen_image_descriptors({remote: _remote_descriptor(remote, 10 * 1024 * 1024)}),
        capture_http() as router,
        bounded_poll_clock(),
    ):
        submit = router.post(SUBMIT_URL).mock(return_value=_submit_resp())
        router.get(f"{MAAS_HOST}/api/v1/tasks/pv-task-1").mock(return_value=_poll_resp())
        router.get(VIDEO_DOWNLOAD_URL).respond(200, content=b"movie")
        await reference_backend.generate(request)
    media = request_json(only_request(submit))["input"]["media"]
    assert len(media) == 15
    assert [(index, item["ref_name"]) for index, item in enumerate(media) if "ref_name" in item] == [
        (9, "图片10"),
        (14, "音频5"),
    ]


@pytest.mark.parametrize("ext", ["mp3", "m4a", "wav"])
async def test_audio_only_is_a_reference_request(tmp_path, reference_backend, fake_url_supply, ext):
    audio = tmp_path / f"voice.{ext}"
    if ext == "wav":
        audio.write_bytes(wav_bytes(30))
    else:
        run_bundled_ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=4", str(audio))
    request = VideoGenerationRequest(prompt="跟随节奏", output_path=tmp_path / "out.mp4", reference_audio_files=[audio])
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(SUBMIT_URL).mock(return_value=_submit_resp())
        router.get(f"{MAAS_HOST}/api/v1/tasks/pv-task-1").mock(return_value=_poll_resp())
        router.get(VIDEO_DOWNLOAD_URL).respond(200, content=b"movie")
        result = await reference_backend.generate(request)
    assert request_json(only_request(submit))["input"]["media"] == [
        {"type": "audio_url", "url": f"{fake_url_supply.base_url}/1-voice.{ext}?sig=ok"}
    ]
    usage = reference_backend.metered_usage(_R2V_MODEL, request, result)
    assert usage.dimensions["reference_to_video"] is True
    assert usage.quantities["input_images"] == 0


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"reference_images": None}, "video_capability_missing_t2v"),
        ({"start_image": Path("start.png")}, "video_first_frame_unsupported"),
        ({"end_image": Path("end.png")}, "video_last_frame_unsupported"),
        ({"duration_seconds": 2}, "video_duration_not_supported"),
        ({"duration_seconds": 61}, "video_duration_not_supported"),
        ({"duration_seconds": 3.5}, "video_duration_invalid"),
        ({"resolution": "4k"}, "video_resolution_not_supported"),
        ({"aspect_ratio": "5:4"}, "video_aspect_ratio_not_supported"),
        ({"prompt": " "}, "prompt_text_empty"),
        ({"prompt": "a" * 20001}, "video_prompt_too_long"),
        ({"prompt": "@图片1" + "a" * 19996}, "video_prompt_too_long"),
        ({"reference_images": [Path("a.png")] * 31}, "video_reference_images_exceeded"),
        ({"reference_audio_files": [Path("a.wav")] * 6}, "video_reference_audio_exceeded"),
        ({"reference_audio_files": [Path("a.ogg")]}, "video_reference_audio_format_unsupported"),
        ({"reference_audio_files": [Path("missing.wav")]}, "video_reference_audio_unreadable"),
    ],
)
async def test_r2v_invalid_inputs_never_issue_urls(tmp_path, reference_backend, fake_url_supply, fields, code):
    data = {"prompt": "p", "reference_images": [_make_image(tmp_path / "a.png")], **fields}
    with pytest.raises(VideoCapabilityError) as error:
        await reference_backend.generate(VideoGenerationRequest(output_path=tmp_path / "o.mp4", **data))
    assert error.value.code == code
    assert fake_url_supply.issued_paths == []


@pytest.mark.parametrize(
    ("durations", "code"),
    [
        ([2], "audio_duration_out_of_range"),
        ([31], "audio_duration_out_of_range"),
        ([16, 15], "video_reference_audio_duration_exceeded"),
    ],
)
async def test_reference_audio_durations_before_upload(tmp_path, reference_backend, fake_url_supply, durations, code):
    paths = []
    for index, seconds in enumerate(durations):
        path = tmp_path / f"voice{index}.wav"
        path.write_bytes(wav_bytes(seconds))
        paths.append(path)
    with pytest.raises(VideoCapabilityError) as error:
        await reference_backend.generate(
            VideoGenerationRequest(
                prompt="p",
                output_path=tmp_path / "o.mp4",
                reference_images=[_make_image(tmp_path / "a.png")],
                reference_audio_files=paths,
            )
        )
    assert error.value.code == code
    assert fake_url_supply.issued_paths == []


async def test_reference_files_checked_before_any_url(tmp_path, reference_backend, fake_url_supply):
    image = _make_image(tmp_path / "ref.png")
    large = _make_image(tmp_path / "large.png")
    audio = tmp_path / "voice.wav"
    for path, mb in [(large, 10), (audio, 15)]:
        with path.open("ab") as out:
            out.truncate(mb * 1024 * 1024 + 1)
    fake_mp3 = tmp_path / "wrong.mp3"
    fake_mp3.write_bytes(wav_bytes(4))
    for ref, voice, code in [
        (_make_image(tmp_path / "bad.bmp", fmt="BMP"), None, "image_reference_image_format_unsupported"),
        (_make_image(tmp_path / "big.png", size=(1, 10001)), None, "video_reference_image_dimensions_exceeded"),
        (large, None, "image_reference_image_size_exceeded"),
        (image, audio, "upload_too_large"),
        (image, fake_mp3, "video_reference_audio_format_unsupported"),
    ]:
        with pytest.raises(VideoCapabilityError) as error:
            await reference_backend.generate(
                VideoGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.mp4",
                    reference_images=[ref],
                    reference_audio_files=[voice] if voice else None,
                )
            )
        assert error.value.code == code
    assert fake_url_supply.issued_paths == []


async def test_reference_resume_uses_submitted_host_without_reissuing_media(
    tmp_path, reference_backend, fake_url_supply
):
    base = "https://previous.example/api/v1"
    request = VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", submitted_base_url=base)
    with capture_http() as router, bounded_poll_clock():
        router.get(f"{base}/tasks/old").mock(return_value=_poll_resp(duration=7))
        router.get(VIDEO_DOWNLOAD_URL).respond(200, content=b"movie")
        result = await reference_backend.resume_video("old", request)
        assert result.duration_seconds == 7
        router.get(f"{base}/tasks/gone").mock(return_value=_poll_resp("UNKNOWN"))
        with pytest.raises(ResumeExpiredError):
            await reference_backend.resume_video("gone", request)
    assert fake_url_supply.issued_paths == []


@pytest.mark.parametrize("with_image", [False, True])
async def test_reference_audio_supply_checked_before_submission(tmp_path, db_factory, with_image):
    from types import SimpleNamespace

    from lib.custom_provider.endpoints import get_endpoint_spec
    from lib.generation.media_generator import MediaGenerator
    from lib.material.external_image_supply import ExternalImageSupplyUnavailableError

    provider = SimpleNamespace(provider_id="custom-test", api_key="test", base_url=MAAS_HOST)
    backend = get_endpoint_spec("dashscope-pixverse-reference-video").build_backend(provider, _R2V_MODEL)
    generator = MediaGenerator(tmp_path, video_backend=backend, video_provider_id=provider.provider_id)
    audio = tmp_path / "voice.wav"
    audio.write_bytes(wav_bytes(4))

    async def unexpected_submit():
        pytest.fail("external URL supply should have been checked before submission")

    with (
        external_image_lease_context(holder_kind="task", holder_id="no-relay", session_factory=db_factory),
        pytest.raises(ExternalImageSupplyUnavailableError),
    ):
        await generator.generate_video_async(
            prompt="p",
            resource_type="reference_videos",
            resource_id="E1U1",
            reference_images=[_make_image(tmp_path / "a.png")] if with_image else None,
            reference_audio_files=[audio],
            before_submit=unexpected_submit,
        )
