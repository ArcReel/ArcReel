"""DashScopePixVerseVideoBackend 契约测试：文生/首帧图生、外部 URL 传图、规格校验、重试边界、续跑与计价。"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
from PIL import Image

from arcreel_catalog_core import CatalogEntry, check_entry, parse_entry
from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoAudioMode,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.backend_assembly.specs import builtin_video_snapshot
from lib.backends.endpoint_prefill import dashscope_video_endpoint_for_name, infer_endpoint
from lib.backends.external_image_inputs import (
    ExternalImageHolderKind,
    ExternalImageLeaseOutcome,
    external_image_lease_context,
    get_external_image_supply_adapter,
    install_external_image_supply_adapter,
)
from lib.backends.http_status_errors import AmbiguousGatewaySubmitError, AmbiguousSubmitError, ArtifactDownloadError
from lib.backends.providers import PROVIDER_DASHSCOPE
from lib.backends.video_backends.dashscope import DashScopePixVerseVideoBackend
from lib.backends.video_capabilities import entry_video_facts, projected_video_capabilities, resolve_video_model
from lib.billing.metering import price_usage
from lib.config.registry import PROVIDER_REGISTRY
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY
from lib.material.frozen_images import FrozenImageDescriptor, frozen_image_descriptors
from lib.material.storage import ObjectLocator
from lib.video_runtime.assembly import BuiltinVideoSpec, video_spec_uses_image_url
from tests.fakes import bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import capture_http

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
def fake_url_supply() -> Iterator[_FakeSupplyAdapter]:
    previous = get_external_image_supply_adapter()
    adapter = _FakeSupplyAdapter()
    install_external_image_supply_adapter(adapter)
    try:
        with external_image_lease_context(holder_kind="task", holder_id="task-pixverse", session_factory=object()):
            yield adapter
    finally:
        if previous is not None:
            install_external_image_supply_adapter(previous)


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


def _submit_resp(task_id: str = "pv-task-1") -> httpx.Response:
    return httpx.Response(200, json={"output": {"task_id": task_id, "task_status": "PENDING"}})


def _poll_resp(status: str = "SUCCEEDED", *, duration: int | None = 6) -> httpx.Response:
    payload: dict[str, Any] = {"output": {"task_status": status}}
    if status == "SUCCEEDED":
        payload["output"]["video_url"] = VIDEO_DOWNLOAD_URL
        if duration is not None:
            payload["usage"] = {"duration": duration}
    elif status == "FAILED":
        payload["output"]["code"] = "InvalidParameter"
        payload["output"]["message"] = "bad prompt"
    return httpx.Response(200, json=payload)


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
            router.get(VIDEO_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=b"mp4-bytes"))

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
            router.get(VIDEO_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=b"mp4-it2v"))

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
            router.get(VIDEO_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=b"ok"))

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

    @pytest.mark.parametrize(
        ("status", "error_type", "outcome"),
        [
            ("FAILED", RuntimeError, "settled"),
            ("CANCELED", RuntimeError, "settled"),
            ("UNKNOWN", RuntimeError, "settled"),
            ("SUCCEEDED", ArtifactDownloadError, "settled"),
            ("RUNNING", TimeoutError, "ambiguous"),
        ],
    )
    async def test_poll_outcome_finalizes_input_lease(
        self,
        tmp_path: Path,
        fake_url_supply: _FakeSupplyAdapter,
        status: str,
        error_type: type[Exception],
        outcome: str,
    ):
        remote = tmp_path / "input.png"
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test", model="pixverse/pixverse-v6-max-it2v", wan3_base_url=MAAS_HOST
        )
        with capture_http() as router, bounded_poll_clock(step=86400):
            router.post(SUBMIT_URL).mock(return_value=_submit_resp("lease-task"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/lease-task").mock(return_value=_poll_resp(status))
            if status == "SUCCEEDED":
                router.get(VIDEO_DOWNLOAD_URL).respond(400)
            with pytest.raises(error_type):
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", start_image=remote)
                )
        assert fake_url_supply.outcomes == [(("lease-1",), outcome)]

    async def test_workspace_url_absent_falls_back_to_base_url_at_http_boundary(self, tmp_path: Path):
        fallback_host = "https://relay-dashscope.example.invalid"
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test",
            model="opaque-pixverse-alias",
            base_url=fallback_host,
        )

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(f"{fallback_host}/api/v1/services/aigc/video-generation/video-synthesis").mock(
                return_value=_submit_resp("pv-fb")
            )
            poll_route = router.get(f"{fallback_host}/api/v1/tasks/pv-fb").mock(return_value=_poll_resp(duration=4))
            router.get(VIDEO_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=b"fb"))

            await backend.generate(
                VideoGenerationRequest(prompt="Fallback host", output_path=tmp_path / "fb.mp4", duration_seconds=4)
            )

        assert submit_route.call_count == 1
        assert poll_route.call_count == 1


class TestPixVerseValidationAndCapabilities:
    def test_protocol_declares_only_t2v_first_frame_and_controllable_audio(self):
        caps = DashScopePixVerseVideoBackend.video_capabilities_for_model("opaque-model")
        assert caps.text_to_video is True
        assert caps.first_frame is True
        assert caps.last_frame is False
        assert caps.max_reference_images == 0
        assert caps.audio_track is VideoAudioMode.CONTROLLABLE
        assert ENDPOINT_REGISTRY["dashscope-pixverse-video"].image_url_input_supported is True

    def test_video_spec_uses_image_url_is_true_for_start_image_by_default(self):
        spec = BuiltinVideoSpec(
            snapshot=builtin_video_snapshot(
                PROVIDER_DASHSCOPE, "pixverse/pixverse-v6-max-it2v", endpoint="dashscope-pixverse-video"
            ),
            endpoint="dashscope-pixverse-video",
            registry_backend="dashscope-pixverse-video",
            config=LoadedConfig(
                credentials={"api_key": "sk-test"},
                provider_meta=PROVIDER_REGISTRY[PROVIDER_DASHSCOPE],
                rate_limiter=None,
            ),
            definition=None,
            entry=None,
            prefer_image_url=False,
        )
        assert video_spec_uses_image_url(spec, "start_image") is True
        assert video_spec_uses_image_url(spec, "reference_images") is False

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
    @pytest.mark.parametrize("status_code", [502, 504])
    async def test_gateway_ambiguous_status_does_not_retry_and_marks_lease_ambiguous(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter, status_code: int
    ):
        frame = _make_image(tmp_path / "first.png")
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test",
            model="pixverse/pixverse-v6-max-it2v",
            wan3_base_url=MAAS_HOST,
        )

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=httpx.Response(status_code, text="bad gateway"))
            with pytest.raises(AmbiguousGatewaySubmitError):
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=frame)
                )

        assert submit_route.call_count == 1
        assert fake_url_supply.outcomes == [(("lease-1",), "ambiguous")]

    async def test_read_timeout_does_not_retry_and_400_marks_lease_rejected(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        frame = _make_image(tmp_path / "first.png")
        backend = DashScopePixVerseVideoBackend(
            api_key="sk-test",
            model="pixverse/pixverse-v6-max-it2v",
            wan3_base_url=MAAS_HOST,
        )

        with capture_http() as router, bounded_poll_clock():
            timeout_route = router.post(SUBMIT_URL).mock(side_effect=httpx.ReadTimeout("timed out"))
            with pytest.raises(AmbiguousSubmitError):
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=frame)
                )
        assert timeout_route.call_count == 1
        assert fake_url_supply.outcomes[-1] == (("lease-1",), "ambiguous")

        with capture_http() as router, bounded_poll_clock():
            reject_route = router.post(SUBMIT_URL).mock(return_value=httpx.Response(400, json={"code": "Invalid"}))
            with pytest.raises(httpx.HTTPStatusError):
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
            router.get(VIDEO_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=b"ok"))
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

    @pytest.mark.parametrize(
        ("resolution", "audio", "unit_price"),
        [
            ("360p", True, 0.27),
            ("540p", True, 0.33),
            ("720p", True, 0.44),
            ("1080p", True, 0.83),
            ("360p", False, 0.18),
            ("540p", False, 0.27),
            ("720p", False, 0.33),
            ("1080p", False, 0.65),
        ],
    )
    def test_estimate_and_settlement_match_official_cny_prices(
        self, tmp_path: Path, resolution: str, audio: bool, unit_price: float
    ):
        entry = _pixverse_entry(text_to_video=True, first_frame=False)
        req = VideoGenerationRequest(
            prompt="p",
            output_path=tmp_path / "o.mp4",
            duration_seconds=5,
            resolution=resolution,
            generate_audio=audio,
        )
        est_usage = DashScopePixVerseVideoBackend.metered_usage("pixverse/pixverse-v6-max-t2v", req, entry=entry)
        est_price = price_usage(entry.price, est_usage, multiplier=1.0)
        assert est_price is not None
        assert est_price.amount == pytest.approx(unit_price * 5)

        settled_result = VideoGenerationResult(
            video_path=tmp_path / "o.mp4",
            provider=PROVIDER_DASHSCOPE,
            model="pixverse/pixverse-v6-max-t2v",
            duration_seconds=5,
            generate_audio=audio,
        )
        settled_usage = DashScopePixVerseVideoBackend.metered_usage(
            "pixverse/pixverse-v6-max-t2v", req, settled_result, entry=entry
        )
        settled_price = price_usage(entry.price, settled_usage, multiplier=1.0)
        assert settled_price is not None
        assert settled_price.amount == pytest.approx(unit_price * 5)


def test_prefill_narrows_pixverse_to_v6_max_only():
    assert dashscope_video_endpoint_for_name("pixverse/pixverse-v6-max-t2v") == "dashscope-pixverse-video"
    assert dashscope_video_endpoint_for_name("pixverse/pixverse-v6-max-it2v") == "dashscope-pixverse-video"
    assert infer_endpoint("pixverse/pixverse-v6-max-t2v", "openai") == "dashscope-pixverse-video"
    assert infer_endpoint("pixverse/pixverse-v6-max-it2v", "openai") == "dashscope-pixverse-video"
    assert dashscope_video_endpoint_for_name("pixverse/pixverse-v6-t2v") == "dashscope-video"
    assert dashscope_video_endpoint_for_name("pixverse/pixverse-v5.6-t2v") == "dashscope-video"
    assert dashscope_video_endpoint_for_name("pixverse/pixverse-c1-t2v") == "dashscope-video"
    assert infer_endpoint("pixverse/pixverse-v6-t2v", "openai") != "dashscope-pixverse-video"
