"""DashScopeViduImageBackend 契约测试：文生图/参考生图/编辑、外部 URL 传图、输入规格校验、重试边界与计价。"""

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
from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.endpoint_prefill import image_endpoint_for_name, infer_endpoint
from lib.backends.external_image_inputs import (
    ExternalImageHolderKind,
    ExternalImageLeaseOutcome,
    external_image_lease_context,
    get_external_image_supply_adapter,
    install_external_image_supply_adapter,
)
from lib.backends.http_status_errors import AmbiguousGatewaySubmitError, AmbiguousSubmitError
from lib.backends.image_backends.base import (
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageOutputMissingError,
    ImageRequestFacts,
    ImageTaskExpiredError,
    ReferenceImage,
)
from lib.backends.image_backends.dashscope import DashScopeViduImageBackend
from lib.backends.image_capabilities import builtin_image_snapshot
from lib.backends.providers import PROVIDER_DASHSCOPE
from lib.billing.metering import price_usage
from lib.config.registry import PROVIDER_REGISTRY
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY
from lib.generation.task_failure import render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import _ as translate_key
from lib.i18n.display_names import DisplayNames
from lib.material.frozen_images import FrozenImageDescriptor, frozen_image_descriptors
from lib.material.storage import ObjectLocator
from lib.video_runtime.image_assembly import BuiltinImageSpec, image_spec_uses_image_url
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http

MAAS_HOST = "https://ws-4199.cn-beijing.maas.aliyuncs.com"
SUBMIT_URL = f"{MAAS_HOST}/api/v1/services/aigc/image-generation/generation"
IMAGE_DOWNLOAD_URL = "https://cdn.example.invalid/vidu-out.png"


class _FakeSupplyAdapter:
    def __init__(self, *, base_url: str = "https://signed.example.invalid/media") -> None:
        self.base_url = base_url
        self.issued_paths: list[Path] = []
        self.outcomes: list[tuple[tuple[str, ...], ExternalImageLeaseOutcome]] = []

    async def ensure_ready(self, session_factory: Any) -> None:
        return None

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
        return f"{self.base_url}/{idx}-{path.name}?sig=ok", f"vidu-lease-{idx}"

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
        with external_image_lease_context(holder_kind="task", holder_id="task-vidu", session_factory=object()):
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
    Image.new("RGB", size, (180, 90, 50)).save(path, format=fmt)
    return path


def _vidu_entry() -> CatalogEntry:
    raw = {
        "maker": "shengshu",
        "name": "viduq3.1-fast_reference2image",
        "media_type": "image",
        "display_name": "Vidu Q3.1 Fast 图像生成",
        "release_date": "2026-11-18",
        "facts": {
            "text_to_image": True,
            "image_to_image": True,
            "resolutions": ["1K", "2K", "4K"],
            "max_reference_images": 14,
        },
        "price": {
            "currency": "CNY",
            "meters": [
                {
                    "meter": "output_images",
                    "dims": ["resolution"],
                    "rows": [
                        {"when": {"resolution": "1K"}, "price": 0.25},
                        {"when": {"resolution": "2K"}, "price": 0.34375},
                        {"when": {"resolution": "4K"}, "price": 0.71875},
                    ],
                    "defaults": {"resolution": "1K"},
                }
            ],
        },
    }
    assert check_entry(raw) == []
    return parse_entry(raw)


def _submit_resp(task_id: str = "vidu-task-1") -> httpx.Response:
    return httpx.Response(200, json={"output": {"task_id": task_id, "task_status": "PENDING"}})


def _poll_resp(status: str = "SUCCEEDED", *, sr: str | None = "2K", image_count: int = 1) -> httpx.Response:
    payload: dict[str, Any] = {"output": {"task_status": status}}
    if status == "SUCCEEDED":
        payload["output"]["choices"] = [{"message": {"content": [{"image": IMAGE_DOWNLOAD_URL}]}}]
        usage: dict[str, Any] = {"image_count": image_count}
        if sr is not None:
            usage["SR"] = sr
        payload["usage"] = usage
    elif status == "FAILED":
        payload["output"]["code"] = "InvalidParameter"
        payload["output"]["message"] = "upstream rejected"
    return httpx.Response(200, json=payload)


class TestViduRequestsAndUrlSupply:
    async def test_t2i_submits_async_request_omits_seed_on_result_and_skips_url_supply(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        backend = DashScopeViduImageBackend(
            api_key="sk-test",
            model="vidu/viduq3.1-fast_reference2image",
            wan3_base_url=MAAS_HOST,
        )

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=_submit_resp("vidu-t2i"))
            poll_route = router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-t2i").mock(return_value=_poll_resp(sr="2K"))
            router.get(IMAGE_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=b"png-bytes"))

            result = await backend.generate(
                ImageGenerationRequest(
                    prompt="A cozy flower shop",
                    output_path=tmp_path / "t2i.png",
                    aspect_ratio="16:9",
                    image_size="2K",
                    seed=42,
                )
            )

        assert submit_route.call_count == 1
        assert poll_route.call_count == 1
        req = submit_route.calls[0].request
        assert req.headers["X-DashScope-Async"] == "enable"
        assert req.headers["Authorization"] == "Bearer sk-test"
        body = json.loads(req.content)
        assert body == {
            "model": "vidu/viduq3.1-fast_reference2image",
            "input": {"messages": [{"role": "user", "content": [{"text": "A cozy flower shop"}]}]},
            "parameters": {
                "resolution": "2K",
                "aspect_ratio": "16:9",
                "n": 1,
                "watermark": False,
                "seed": 42,
            },
        }
        assert fake_url_supply.issued_paths == []
        assert result.image_path.read_bytes() == b"png-bytes"
        assert result.seed is None
        assert result.usage is not None
        assert result.usage.quantities == {"output_images": 1, "input_images": 0}
        assert result.usage.dimensions == {"resolution": "2K"}

    async def test_reference_to_image_and_edit_up_to_14_references_use_http_urls_by_default(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        refs = [_make_image(tmp_path / f"ref-{i}.png") for i in range(14)]
        backend = DashScopeViduImageBackend(
            api_key="sk-test",
            model="vidu/viduq3.1-fast_reference2image",
            wan3_base_url=f"{MAAS_HOST}/api/v1/",
        )
        assert backend.prefer_image_url is False
        assert backend.image_input_uses_url("reference_images") is True
        assert backend.image_input_skips_inline_compression("reference_images") is True

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=_submit_resp("vidu-i2i"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-i2i").mock(return_value=_poll_resp(sr="4K"))
            router.get(IMAGE_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=b"png-4k"))

            result = await backend.generate(
                ImageGenerationRequest(
                    prompt="Combine all 14 references",
                    output_path=tmp_path / "edit.png",
                    reference_images=[ReferenceImage(path=str(p)) for p in refs],
                    aspect_ratio="auto",
                    image_size="4K",
                )
            )

        body = json.loads(submit_route.calls[0].request.content)
        content = body["input"]["messages"][0]["content"]
        assert content[0] == {"text": "Combine all 14 references"}
        image_parts = [part["image"] for part in content[1:]]
        assert len(image_parts) == 14
        for uri in image_parts:
            assert urlparse(uri).scheme in {"http", "https"}
            assert not uri.startswith("data:")
        assert fake_url_supply.issued_paths == refs
        assert len(fake_url_supply.outcomes) == 1
        assert fake_url_supply.outcomes[0][1] == "settled"
        assert result.usage is not None
        assert result.usage.quantities == {"output_images": 1, "input_images": 14}
        assert result.usage.dimensions == {"resolution": "4K"}

    async def test_remote_formal_object_references_skip_local_disk_read(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        remote_ref = tmp_path / "remote.handle"
        descriptor = _remote_descriptor(remote_ref, 1024)
        backend = DashScopeViduImageBackend(
            api_key="sk-test",
            model="vidu/viduq3.1-fast_reference2image",
            wan3_base_url=MAAS_HOST,
        )

        with frozen_image_descriptors({remote_ref: descriptor}), capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=_submit_resp("vidu-remote"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-remote").mock(return_value=_poll_resp(sr="1K"))
            router.get(IMAGE_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=b"ok"))

            await backend.generate(
                ImageGenerationRequest(
                    prompt="Edit remote image",
                    output_path=tmp_path / "out.png",
                    reference_images=[ReferenceImage(path=str(remote_ref))],
                    aspect_ratio="1:1",
                )
            )

        content = json.loads(submit_route.calls[0].request.content)["input"]["messages"][0]["content"]
        assert urlparse(content[1]["image"]).scheme in {"http", "https"}
        assert fake_url_supply.issued_paths == [remote_ref]

    async def test_rejects_oversized_frozen_input_before_url_issue(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        remote = tmp_path / "remote.png"
        local = _make_image(tmp_path / "local.png")
        descriptor = _remote_descriptor(remote, 50 * 1024 * 1024)
        backend = DashScopeViduImageBackend(
            api_key="sk-test", model="vidu/viduq3.1-fast_reference2image", wan3_base_url=MAAS_HOST
        )
        with frozen_image_descriptors({remote: descriptor}), capture_http() as router:
            with pytest.raises(ImageCapabilityError) as error:
                await backend.generate(
                    ImageGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "out.png",
                        reference_images=[ReferenceImage(path=str(p)) for p in [local, remote]],
                        aspect_ratio="1:1",
                    )
                )
            assert len(router.calls) == 0
        assert error.value.code == "image_reference_images_total_size_exceeded"
        assert fake_url_supply.issued_paths == []

    @pytest.mark.parametrize(
        ("status", "error_type", "outcome"),
        [
            ("FAILED", RuntimeError, "settled"),
            ("CANCELED", RuntimeError, "settled"),
            ("UNKNOWN", ImageTaskExpiredError, "settled"),
            ("SUCCEEDED", httpx.HTTPStatusError, "settled"),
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
        backend = DashScopeViduImageBackend(
            api_key="sk-test", model="vidu/viduq3.1-fast_reference2image", wan3_base_url=MAAS_HOST
        )
        with capture_http() as router, bounded_poll_clock(step=86400):
            router.post(SUBMIT_URL).mock(return_value=_submit_resp("lease-task"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/lease-task").mock(return_value=_poll_resp(status))
            if status == "SUCCEEDED":
                router.get(IMAGE_DOWNLOAD_URL).respond(400)
            with pytest.raises(error_type):
                await backend.generate(
                    ImageGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "out.png",
                        reference_images=[ReferenceImage(path=str(remote))],
                        aspect_ratio="1:1",
                    )
                )
        assert fake_url_supply.outcomes == [(("vidu-lease-1",), outcome)]

    async def test_workspace_url_absent_falls_back_to_base_url_at_http_boundary(self, tmp_path: Path):
        fallback_host = "https://relay-vidu.example.invalid"
        backend = DashScopeViduImageBackend(
            api_key="sk-test",
            model="opaque-vidu-alias",
            base_url=fallback_host,
        )

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(f"{fallback_host}/api/v1/services/aigc/image-generation/generation").mock(
                return_value=_submit_resp("vidu-fb")
            )
            poll_route = router.get(f"{fallback_host}/api/v1/tasks/vidu-fb").mock(return_value=_poll_resp(sr=None))
            router.get(IMAGE_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=b"fb"))

            result = await backend.generate(
                ImageGenerationRequest(prompt="Fallback host", output_path=tmp_path / "fb.png", aspect_ratio="1:1")
            )

        assert submit_route.call_count == 1
        assert poll_route.call_count == 1
        assert result.usage is not None
        assert result.usage.dimensions == {"resolution": "1K"}


class TestViduValidationAndSpecs:
    def test_image_spec_uses_image_url_is_true_by_default(self):
        spec = BuiltinImageSpec(
            snapshot=builtin_image_snapshot(
                PROVIDER_DASHSCOPE, "vidu/viduq3.1-fast_reference2image", endpoint="dashscope-vidu-image"
            ),
            endpoint="dashscope-vidu-image",
            registry_backend="dashscope-vidu-image",
            config=LoadedConfig(
                credentials={"api_key": "sk-test"},
                provider_meta=PROVIDER_REGISTRY[PROVIDER_DASHSCOPE],
                rate_limiter=None,
            ),
            prefer_image_url=False,
        )
        assert image_spec_uses_image_url(spec, "reference_images") is True
        assert ENDPOINT_REGISTRY["dashscope-vidu-image"].image_url_input_supported is True

    async def test_rejects_excess_references_format_aspect_ratio_and_total_size_before_issuing_url(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        backend = DashScopeViduImageBackend(api_key="sk-test", model="vidu/viduq3.1-fast_reference2image")

        refs_15 = [_make_image(tmp_path / f"r-{i}.png") for i in range(15)]
        with pytest.raises(ImageCapabilityError) as exc_count:
            await backend.generate(
                ImageGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.png",
                    reference_images=[ReferenceImage(path=str(p)) for p in refs_15],
                    aspect_ratio="1:1",
                )
            )
        assert exc_count.value.code == "image_reference_images_exceeded"

        bmp = _make_image(tmp_path / "bad.bmp", fmt="BMP")
        with pytest.raises(ImageCapabilityError) as exc_fmt:
            await backend.generate(
                ImageGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.png",
                    reference_images=[ReferenceImage(path=str(bmp))],
                    aspect_ratio="1:1",
                )
            )
        assert exc_fmt.value.code == "image_reference_image_format_unsupported"

        remote_bmp = tmp_path / "remote-bad.bmp"
        with pytest.raises(ImageCapabilityError) as exc_remote_fmt:
            await backend.generate(
                ImageGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.png",
                    reference_images=[ReferenceImage(path=str(remote_bmp))],
                    aspect_ratio="1:1",
                )
            )
        assert exc_remote_fmt.value.code == "image_reference_image_format_unsupported"

        extreme_wide = _make_image(tmp_path / "wide.png", size=(401, 100))
        with pytest.raises(ImageCapabilityError) as exc_ar:
            await backend.generate(
                ImageGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.png",
                    reference_images=[ReferenceImage(path=str(extreme_wide))],
                    aspect_ratio="1:1",
                )
            )
        assert exc_ar.value.code == "image_reference_image_aspect_ratio_out_of_range"

        big1 = _make_image(tmp_path / "big1.png", size=(16, 16))
        big2 = _make_image(tmp_path / "big2.png", size=(16, 16))
        for p in (big1, big2):
            with p.open("ab") as fh:
                fh.write(b"\x00" * (26 * 1024 * 1024))
        with pytest.raises(ImageCapabilityError) as exc_total:
            await backend.generate(
                ImageGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.png",
                    reference_images=[ReferenceImage(path=str(big1)), ReferenceImage(path=str(big2))],
                    aspect_ratio="1:1",
                )
            )
        assert exc_total.value.code == "image_reference_images_total_size_exceeded"

        with pytest.raises(ImageCapabilityError) as exc_out_ar:
            await backend.generate(
                ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", aspect_ratio="7:3")
            )
        assert exc_out_ar.value.code == "image_aspect_ratio_not_supported"
        assert fake_url_supply.issued_paths == []


class TestViduFailureRetryAndPricing:
    async def test_expired_task_raises_localized_error_without_leaking_task_id(self, tmp_path: Path):
        backend = DashScopeViduImageBackend(
            api_key="sk-test",
            model="vidu/viduq3.1-fast_reference2image",
            wan3_base_url=MAAS_HOST,
        )

        with capture_http() as router, bounded_poll_clock():
            router.post(SUBMIT_URL).mock(return_value=_submit_resp("secret-task-999"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/secret-task-999").mock(return_value=_poll_resp(status="UNKNOWN"))
            with pytest.raises(ImageTaskExpiredError) as exc_info:
                await backend.generate(
                    ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", aspect_ratio="1:1")
                )

        encoded = encode_task_failure_message(exc_info.value)
        assert encoded.startswith("[image_task_expired]")
        assert "secret-task-999" not in encoded
        for locale in ("zh", "en", "ru", "vi"):
            rendered = render_failure(
                encoded,
                lambda key, loc=locale, **kw: translate_key(key, locale=loc, **kw),
                DisplayNames(providers={}, models={}, deleted_provider="deleted"),
            )
            assert rendered is not None
            assert "vidu/viduq3.1-fast_reference2image" in rendered
            assert "secret-task-999" not in rendered

    async def test_missing_output_raises_image_output_missing_error(self, tmp_path: Path):
        backend = DashScopeViduImageBackend(
            api_key="sk-test",
            model="vidu/viduq3.1-fast_reference2image",
            wan3_base_url=MAAS_HOST,
        )
        with capture_http() as router, bounded_poll_clock():
            router.post(SUBMIT_URL).mock(return_value=_submit_resp("vidu-empty"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-empty").mock(
                return_value=httpx.Response(200, json={"output": {"task_status": "SUCCEEDED", "choices": []}})
            )
            with pytest.raises(ImageOutputMissingError):
                await backend.generate(
                    ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", aspect_ratio="1:1")
                )

    @pytest.mark.parametrize("status_code", [502, 504])
    async def test_gateway_ambiguous_status_does_not_retry_and_marks_lease_ambiguous(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter, status_code: int
    ):
        ref = _make_image(tmp_path / "ref.png")
        backend = DashScopeViduImageBackend(
            api_key="sk-test",
            model="vidu/viduq3.1-fast_reference2image",
            wan3_base_url=MAAS_HOST,
        )

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=httpx.Response(status_code, text="bad gateway"))
            with pytest.raises(AmbiguousGatewaySubmitError):
                await backend.generate(
                    ImageGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.png",
                        reference_images=[ReferenceImage(path=str(ref))],
                        aspect_ratio="1:1",
                    )
                )

        assert submit_route.call_count == 1
        assert fake_url_supply.outcomes == [(("vidu-lease-1",), "ambiguous")]

    async def test_read_timeout_does_not_retry_and_download_retry_does_not_resubmit(
        self, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        ref = _make_image(tmp_path / "ref.png")
        backend = DashScopeViduImageBackend(
            api_key="sk-test",
            model="vidu/viduq3.1-fast_reference2image",
            wan3_base_url=MAAS_HOST,
        )

        with capture_http() as router, bounded_poll_clock():
            timeout_route = router.post(SUBMIT_URL).mock(side_effect=httpx.ReadTimeout("timeout"))
            with pytest.raises(AmbiguousSubmitError):
                await backend.generate(
                    ImageGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.png",
                        reference_images=[ReferenceImage(path=str(ref))],
                        aspect_ratio="1:1",
                    )
                )
        assert timeout_route.call_count == 1
        assert fake_url_supply.outcomes[-1] == (("vidu-lease-1",), "ambiguous")

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=_submit_resp("vidu-dl"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-dl").mock(return_value=_poll_resp(sr="1K"))
            dl_route = router.get(IMAGE_DOWNLOAD_URL).mock(
                side_effect=[httpx.Response(503, text="temp"), httpx.Response(200, content=b"recovered")]
            )
            result = await backend.generate(
                ImageGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "recovered.png",
                    reference_images=[ReferenceImage(path=str(ref))],
                    aspect_ratio="1:1",
                )
            )
        assert submit_route.call_count == 1
        assert dl_route.call_count == 2
        assert result.image_path.read_bytes() == b"recovered"
        assert fake_url_supply.outcomes[-1] == (("vidu-lease-2",), "settled")

    @pytest.mark.parametrize(
        ("image_size", "expected_price"),
        [
            (None, 0.25),
            ("1K", 0.25),
            ("2K", 0.34375),
            ("4K", 0.71875),
        ],
    )
    def test_estimate_usage_matches_official_cny_prices(self, image_size: str | None, expected_price: float):
        entry = _vidu_entry()
        usage = DashScopeViduImageBackend.estimate_usage(
            ImageRequestFacts(
                model="vidu/viduq3.1-fast_reference2image",
                aspect_ratio="16:9",
                image_size=image_size,
                reference_count=2,
                entry=entry,
            )
        )
        priced = price_usage(entry.price, usage, multiplier=1.0)
        assert priced is not None
        assert priced.amount == pytest.approx(expected_price)


def test_prefill_narrows_vidu_image_to_viduq3_1_only():
    assert image_endpoint_for_name("dashscope", "vidu/viduq3.1-fast_reference2image") == "dashscope-vidu-image"
    assert infer_endpoint("vidu/viduq3.1-fast_reference2image", "openai") == "dashscope-vidu-image"
    assert image_endpoint_for_name("dashscope", "vidu/vidu-image_reference2image") != "dashscope-vidu-image"
    assert image_endpoint_for_name("dashscope", "vidu/vidu-i2.5-fos_reference2image") != "dashscope-vidu-image"
    assert infer_endpoint("vidu/vidu-image_reference2image", "openai") != "dashscope-vidu-image"
    assert infer_endpoint("viduq3-pro", "openai") == "vidu-video-q3-pro"
