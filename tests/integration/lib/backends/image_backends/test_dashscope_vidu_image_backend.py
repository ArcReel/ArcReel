"""DashScopeViduImageBackend 契约测试：文生图/参考生图/编辑、外部 URL 传图、输入规格校验、重试边界与计价。"""

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx2
import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from PIL import Image

from lib.backends.external_image_inputs import (
    ExternalImageHolderKind,
    ExternalImageLeaseOutcome,
    external_image_lease_context,
)
from lib.backends.image_backends.base import (
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageOutputMissingError,
    ImageTaskExpiredError,
    ReferenceImage,
)
from lib.backends.image_backends.dashscope import DashScopeViduI25ImageBackend, DashScopeViduImageBackend
from lib.billing.metering import Usage
from lib.generation.task_failure import render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import _ as translate_key
from lib.i18n.display_names import DisplayNames
from lib.material.frozen_images import FrozenImageDescriptor, frozen_image_descriptors
from lib.material.storage import ObjectLocator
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
def fake_url_supply(monkeypatch: pytest.MonkeyPatch) -> Iterator[_FakeSupplyAdapter]:
    adapter = _FakeSupplyAdapter()
    monkeypatch.setattr("lib.backends.external_image_inputs._supply_adapter", adapter)
    with external_image_lease_context(holder_kind="task", holder_id="task-vidu", session_factory=object()):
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
    Image.new("RGB", size, (180, 90, 50)).save(path, format=fmt)
    return path


def _submit_resp(task_id: str = "vidu-task-1") -> httpx2.Response:
    return httpx2.Response(200, json={"output": {"task_id": task_id, "task_status": "PENDING"}})


def _poll_resp(status: str = "SUCCEEDED", *, sr: str | None = "2K", image_count: int = 1) -> httpx2.Response:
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
    return httpx2.Response(200, json=payload)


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
            router.get(IMAGE_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"png-bytes"))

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
            router.get(IMAGE_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"png-4k"))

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

    @pytest.mark.parametrize("backend_cls", [DashScopeViduImageBackend, DashScopeViduI25ImageBackend])
    async def test_remote_formal_object_references_skip_local_disk_read(
        self, backend_cls, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        remote_ref = tmp_path / "remote.handle"
        descriptor = _remote_descriptor(remote_ref, 50 * 1024 * 1024)
        backend = backend_cls(api_key="sk-test", wan3_base_url=MAAS_HOST)

        with frozen_image_descriptors({remote_ref: descriptor}), capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=_submit_resp("vidu-remote"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-remote").mock(return_value=_poll_resp(sr="1K"))
            router.get(IMAGE_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"ok"))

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

    @pytest.mark.parametrize("backend_cls", [DashScopeViduImageBackend, DashScopeViduI25ImageBackend])
    async def test_rejects_oversized_frozen_input_before_url_issue(
        self, backend_cls, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        remote = tmp_path / "remote.png"
        local = _make_image(tmp_path / "local.png")
        descriptor = _remote_descriptor(remote, 50 * 1024 * 1024)
        backend = backend_cls(api_key="sk-test", wan3_base_url=MAAS_HOST)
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


class TestViduValidationAndSpecs:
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
    @pytest.mark.parametrize("backend_cls", [DashScopeViduImageBackend, DashScopeViduI25ImageBackend])
    async def test_expired_task_raises_localized_error_without_leaking_task_id(self, backend_cls, tmp_path: Path):
        backend = backend_cls(api_key="sk-test", wan3_base_url=MAAS_HOST)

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
            assert backend.model in rendered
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
                return_value=httpx2.Response(200, json={"output": {"task_status": "SUCCEEDED", "choices": []}})
            )
            with pytest.raises(ImageOutputMissingError):
                await backend.generate(
                    ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", aspect_ratio="1:1")
                )

    @pytest.mark.parametrize("backend_cls", [DashScopeViduImageBackend, DashScopeViduI25ImageBackend])
    async def test_read_timeout_retries_and_download_retry_does_not_resubmit(
        self, backend_cls, tmp_path: Path, fake_url_supply: _FakeSupplyAdapter
    ):
        ref = _make_image(tmp_path / "ref.png")
        backend = backend_cls(api_key="sk-test", wan3_base_url=MAAS_HOST)

        with capture_http() as router, bounded_poll_clock():
            timeout_route = router.post(SUBMIT_URL).mock(side_effect=httpx2.ReadTimeout("timeout"))
            with pytest.raises(httpx2.ReadTimeout):
                await backend.generate(
                    ImageGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.png",
                        reference_images=[ReferenceImage(path=str(ref))],
                        aspect_ratio="1:1",
                    )
                )
        assert timeout_route.call_count == 3
        assert fake_url_supply.outcomes[-1] == (("vidu-lease-1",), "ambiguous")

        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post(SUBMIT_URL).mock(return_value=_submit_resp("vidu-dl"))
            router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-dl").mock(return_value=_poll_resp(sr="1K"))
            dl_route = router.get(IMAGE_DOWNLOAD_URL).mock(
                side_effect=[httpx2.Response(503, text="temp"), httpx2.Response(200, content=b"recovered")]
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


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize(("resolution", "sent"), [("2K", "2k"), ("4K", "4k"), ("8K", "8k"), (None, "2k")])
async def test_kling_single_image_contract(
    tmp_path: Path, fake_url_supply: _FakeSupplyAdapter, resolution, sent, custom: bool
):
    from lib.backends.image_backends.registry import create_backend
    from lib.custom_provider.endpoints import ProviderConnectionSnapshot, get_endpoint_spec

    refs = [_make_image(tmp_path / f"kling-ref-{i}.png", size=(300, 300)) for i in range(2)]
    backend = (
        get_endpoint_spec("dashscope-kling-image").build_backend(
            ProviderConnectionSnapshot(None, "relay-test", MAAS_HOST, "sk-test"), "relay-kling"
        )
        if custom
        else create_backend("dashscope-kling-image", api_key="sk-test", model="relay-kling", wan3_base_url=MAAS_HOST)
    )
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(SUBMIT_URL).mock(return_value=_submit_resp("kling-job"))
        poll = router.get(f"{MAAS_HOST}/api/v1/tasks/kling-job").mock(
            side_effect=[
                _poll_resp("RUNNING"),
                httpx2.Response(
                    200,
                    json={
                        "output": {
                            "task_status": "SUCCEEDED",
                            "choices": [
                                {
                                    "message": {
                                        "content": [
                                            {
                                                "type": "image",
                                                "image": IMAGE_DOWNLOAD_URL,
                                                "watermark_image": "https://unused.invalid/w.png",
                                            }
                                        ]
                                    }
                                }
                            ],
                        },
                        "usage": {"image_count": 1, "input_image_count": 2, "SR": sent, "credits_consumed": 99},
                    },
                ),
            ]
        )
        router.get(IMAGE_DOWNLOAD_URL).respond(200, content=b"kling-image")
        result = await backend.generate(
            ImageGenerationRequest(
                prompt="Combine <<<image_1>>> and <<<image_2>>>",
                output_path=tmp_path / "kling.png",
                reference_images=[ReferenceImage(path=str(p)) for p in refs],
                image_size=resolution,
                aspect_ratio="21:9",
                seed=42,
            )
        )
    assert submit.call_count == 1
    assert poll.call_count == 2
    request = submit.calls[0].request
    assert request.headers["X-DashScope-Async"] == "enable"
    assert poll.calls[0].request.headers["Authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert body["model"] == "relay-kling"
    assert body["parameters"] == {"resolution": sent, "aspect_ratio": "21:9", "n": 1, "watermark": False}
    assert body["input"]["messages"] == [
        {
            "role": "user",
            "content": [
                {"text": "Combine <<<image_1>>> and <<<image_2>>>"},
                {"image": "https://signed.example.invalid/media/1-kling-ref-0.png?sig=ok"},
                {"image": "https://signed.example.invalid/media/2-kling-ref-1.png?sig=ok"},
            ],
        }
    ]
    assert result.image_path.read_bytes() == b"kling-image"
    assert result.seed is None
    assert result.usage is not None
    assert result.usage.quantities == {"output_images": 1, "input_images": 2}
    assert result.usage.dimensions == {"resolution": sent.upper()}

    from arcreel_catalog_core import parse_catalog
    from lib.billing.metering import Priced, price_usage

    raw = json.loads(
        (Path(__file__).parents[4] / "fixtures" / "provider_contracts" / "dashscope-kling.catalog.json").read_text()
    )
    entry = parse_catalog(raw).entries[0]
    expected_cost = {"2k": 0.44, "4k": 0.64, "8k": 1.04}[sent]
    assert price_usage(entry.price, result.usage, multiplier=1.0) == Priced(pytest.approx(expected_cost), "CNY")


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("count", "image_reference_images_exceeded"),
        ("resolution", "image_resolution_not_supported"),
        ("aspect", "image_aspect_ratio_not_supported"),
        ("small", "image_reference_image_too_small"),
        ("ratio", "image_reference_image_aspect_ratio_out_of_range"),
        ("bytes", "image_reference_image_size_exceeded"),
        ("format", "image_reference_image_format_unsupported"),
        ("heic", "image_reference_image_format_unsupported"),
    ],
)
async def test_kling_rejects_invalid_inputs_before_paid_submission(
    tmp_path: Path, fake_url_supply: _FakeSupplyAdapter, case: str, code: str
):
    from lib.backends.image_backends.dashscope import DashScopeKlingImageBackend

    path = tmp_path / "ref.png"
    _make_image(
        path,
        fmt="WEBP" if case == "format" else "PNG",
        size=(299, 300) if case == "small" else (900, 300) if case == "ratio" else (300, 300),
    )
    if case == "heic":
        path = Path(__file__).parents[4] / "fixtures/provider_contracts/320x240.heic"
    refs = [ReferenceImage(path=str(path))] * (11 if case == "count" else 1)
    descriptor = _remote_descriptor(tmp_path / "remote.handle", 30 * 1024 * 1024 + 1)
    if case == "bytes":
        refs = [ReferenceImage(path=str(descriptor.handle_path))]
    backend = DashScopeKlingImageBackend(api_key="k", wan3_base_url=MAAS_HOST)
    with frozen_image_descriptors({descriptor.handle_path: descriptor}), capture_http() as router:
        submit = router.post(SUBMIT_URL).mock(return_value=_submit_resp())
        with pytest.raises(ImageCapabilityError) as exc:
            await backend.generate(
                ImageGenerationRequest(
                    prompt="test",
                    output_path=tmp_path / "out.png",
                    reference_images=refs,
                    image_size="1K" if case == "resolution" else "2K",
                    aspect_ratio="1:8" if case == "aspect" else "1:1",
                )
            )
    assert exc.value.code == code
    encoded = encode_task_failure_message(exc.value)
    assert encoded.startswith(f"[{code}]")
    for locale in ("zh", "en", "ru", "vi"):
        rendered = render_failure(
            encoded,
            lambda key, loc=locale, **kw: translate_key(key, locale=loc, **kw),
            DisplayNames(providers={}, models={}, deleted_provider="deleted"),
        )
        assert rendered is not None
        assert code not in rendered
    assert submit.call_count == 0
    assert fake_url_supply.issued_paths == []


@pytest.mark.invariant
@pytest.mark.parametrize(("resolution", "output_price"), [("1K", None), ("2K", 0.4), ("4K", 0.6), ("8K", 1.0)])
@example(reference_count=0)
@given(reference_count=st.integers(min_value=0, max_value=10))
def test_kling_quote_includes_every_reference_and_resolution_price(
    resolution: str, output_price: float | None, reference_count: int
):
    from arcreel_catalog_core import check_catalog, parse_catalog
    from lib.backends.image_backends.base import ImageRequestFacts
    from lib.billing.metering import Priced, Unpriced, UnpricedReason
    from lib.custom_provider.endpoints import get_endpoint_spec
    from lib.custom_provider.metering import CustomPriceSource
    from lib.db.repositories.custom_provider_repo import CustomModelPricing
    from tests.catalog_support import install_catalog

    raw = json.loads(
        (Path(__file__).parents[4] / "fixtures" / "provider_contracts" / "dashscope-kling.catalog.json").read_text()
    )
    assert check_catalog(raw) == []
    source = CustomPriceSource(
        CustomModelPricing(endpoint="dashscope-kling-image", entry_binding="kuaishou/kling-v4-image-generation"),
        get_endpoint_spec("dashscope-kling-image"),
    )
    facts = ImageRequestFacts(
        model="opaque-relay", aspect_ratio="16:9", image_size=resolution, reference_count=reference_count
    )
    with pytest.MonkeyPatch.context() as patch:
        install_catalog(patch, parse_catalog(raw))
        cost = source.price(
            model=facts.model,
            media_type="image",
            requests=[source.image_usage(facts)],
            provider_multiplier=1,
            estimate=True,
        )
    if output_price is None:
        assert cost == Unpriced(UnpricedReason.NO_USAGE_ESTIMATE)
    else:
        assert cost == Priced(pytest.approx(output_price + reference_count * 0.02), "CNY")


def test_kling_endpoint_prefill_matches_standard_v4_only():
    from lib.backends.endpoint_prefill import infer_builtin_endpoint, infer_endpoint

    assert infer_builtin_endpoint("dashscope", "image", "kling/kling-v4-image-generation") == "dashscope-kling-image"
    assert infer_endpoint("kling/kling-v4-image-generation", "openai", "image") == "dashscope-kling-image"
    assert (
        infer_builtin_endpoint("dashscope", "image", "kling/kling-v4-long-image-generation") != "dashscope-kling-image"
    )
    assert infer_endpoint("kling/kling-v4-long-image-generation", "openai", "image") != "dashscope-kling-image"


@pytest.mark.parametrize(
    ("ratio", "size", "sent"),
    [
        ("16:9", "4K", "3840*2160"),
        ("9:16", "9999*9999", "2160*3840"),
        ("3:1", "4K", "3840*1280"),
        ("1:3", "4K", "1280*3840"),
        ("4:3", "9000", "3264*2448"),
        ("1:1", "512px", "816*816"),
        ("5:2", "16*16", "1280*512"),
        ("21:9", "16*16", "1344*576"),
        ("9:16", "1920*1080", "1152*2048"),
        ("1:1", None, "1024*1024"),
    ],
)
async def test_i25_sends_only_pixel_size_for_project_ratio(tmp_path: Path, ratio, size, sent):
    backend = DashScopeViduI25ImageBackend(api_key="sk-test", base_url=MAAS_HOST)
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(SUBMIT_URL).mock(return_value=_submit_resp())
        router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-task-1").mock(return_value=_poll_resp())
        router.get(IMAGE_DOWNLOAD_URL).respond(200, content=b"img")
        result = await backend.generate(
            ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", aspect_ratio=ratio, image_size=size)
        )
    body = json.loads(submit.calls[0].request.content)
    assert body == {
        "model": "vidu/vidu-i2.5-fos_reference2image",
        "input": {"messages": [{"role": "user", "content": [{"text": "p"}]}]},
        "parameters": {"size": sent, "n": 1, "watermark": False},
    }
    assert result.usage == Usage(quantities={"output_images": 1, "input_images": 0}, dimensions={"resolution": sent})


@pytest.mark.parametrize(("custom", "seed"), [(False, 0), (True, 2_147_483_647)])
async def test_i25_url_references_and_raw_token_usage(
    tmp_path: Path, fake_url_supply: _FakeSupplyAdapter, custom, seed
):
    from lib.backends.image_backends.registry import create_backend
    from lib.custom_provider.endpoints import ProviderConnectionSnapshot, get_endpoint_spec

    endpoint = "dashscope-vidu-i25-image"
    model = "vidu/vidu-i2.5-solis_reference2image"
    backend = (
        get_endpoint_spec(endpoint).build_backend(
            ProviderConnectionSnapshot(None, "relay", MAAS_HOST, "sk-test"), model
        )
        if custom
        else create_backend(
            endpoint, api_key="sk-test", model=model, base_url="https://unused.invalid", wan3_base_url=MAAS_HOST
        )
    )
    paths = [_make_image(tmp_path / f"ref-{i}.png", size=(400, 100)) for i in range(14)]
    paths += [_make_image(tmp_path / "a.jpg", fmt="JPEG"), _make_image(tmp_path / "b.webp", fmt="WEBP")]
    prompt = "画" * 32_000
    response = _poll_resp().json()
    response["usage"] = {
        "SR": "1080",
        "size": "2048*2048",
        "image_count": 2,
        "input_tokens": 120,
        "input_tokens_details": {"image_tokens": 20, "text_tokens": 100},
        "output_tokens": 180,
        "output_tokens_details": {"image_tokens": 180, "text_tokens": 0},
        "total_tokens": 300,
        "credits_consumed": 1.29,
    }
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(SUBMIT_URL).mock(return_value=_submit_resp())
        poll = router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-task-1").mock(
            side_effect=[_poll_resp("RUNNING"), httpx2.Response(200, json=response)]
        )
        router.get(IMAGE_DOWNLOAD_URL).respond(200, content=b"image")
        result = await backend.generate(
            ImageGenerationRequest(
                prompt=prompt,
                output_path=tmp_path / "o.png",
                aspect_ratio="1:1",
                seed=seed,
                reference_images=[ReferenceImage(str(path)) for path in paths],
            )
        )
    assert submit.call_count == 1
    assert poll.call_count == 2
    request = submit.calls[0].request
    assert request.headers["X-DashScope-Async"] == "enable"
    body = json.loads(request.content)
    assert body["model"] == model
    assert body["parameters"] == {"size": "1024*1024", "n": 1, "watermark": False, "seed": seed}
    assert fake_url_supply.issued_paths == paths
    images = [{"image": f"https://signed.example.invalid/media/{i}-{p.name}?sig=ok"} for i, p in enumerate(paths, 1)]
    assert body["input"]["messages"] == [{"role": "user", "content": [{"text": prompt}, *images]}]
    assert (
        result.text_input_tokens,
        result.image_input_tokens,
        result.text_output_tokens,
        result.image_output_tokens,
        result.usage_tokens,
    ) == (100, 20, 0, 180, 300)
    assert result.usage == Usage(
        quantities={
            "input_images": 16,
            "output_images": 2,
            "uncached_input_tokens": 100,
            "uncached_image_input_tokens": 20,
            "output_tokens": 0,
            "image_output_tokens": 180,
        },
        dimensions={"resolution": "2048*2048"},
    )


@pytest.mark.parametrize(
    ("usage", "meters", "image_out"),
    [
        (None, {}, None),
        (
            {"input_tokens": 10, "output_tokens": 15, "output_tokens_details": {"image_tokens": 12}},
            {"uncached_input_tokens": 10, "image_output_tokens": 12},
            12,
        ),
        (
            {"input_tokens": 10, "output_tokens": 15, "size": "auto", "image_count": False},
            {"uncached_input_tokens": 10, "output_tokens": 15},
            None,
        ),
        ({"input_tokens": True, "output_tokens": "33", "total_tokens": False, "image_count": 0}, {}, None),
        (
            {
                "input_tokens": 10,
                "input_tokens_details": {"text_tokens": False, "image_tokens": "10"},
                "output_tokens": 15,
                "output_tokens_details": {"image_tokens": 1.5},
                "size": "  ",
            },
            {},
            None,
        ),
    ],
)
async def test_i25_does_not_invent_token_details(tmp_path: Path, usage, meters, image_out):
    response = _poll_resp().json()
    response["usage"] = usage
    with capture_http() as router, bounded_poll_clock():
        router.post(SUBMIT_URL).mock(return_value=_submit_resp())
        router.get(f"{MAAS_HOST}/api/v1/tasks/vidu-task-1").respond(200, json=response)
        router.get(IMAGE_DOWNLOAD_URL).respond(200, content=b"image")
        result = await DashScopeViduI25ImageBackend(api_key="sk-test", wan3_base_url=MAAS_HOST).generate(
            ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", aspect_ratio="1:1")
        )
    assert result.text_input_tokens is result.image_input_tokens is None
    assert result.text_output_tokens is result.usage_tokens is None
    assert result.image_output_tokens == image_out
    assert result.usage == Usage(
        quantities={"output_images": 1, "input_images": 0, **meters}, dimensions={"resolution": "1024*1024"}
    )


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("4:1", "image_aspect_ratio_not_supported"),
        ("1:4", "image_aspect_ratio_not_supported"),
        ("241:240", "image_aspect_ratio_not_supported"),
        ("auto", "image_aspect_ratio_not_supported"),
        ("prompt", "image_prompt_too_long"),
        ("bool_seed", "image_seed_out_of_range"),
        ("negative_seed", "image_seed_out_of_range"),
        ("large_seed", "image_seed_out_of_range"),
        ("count", "image_reference_images_exceeded"),
        ("format", "image_reference_image_format_unsupported"),
        ("ratio", "image_reference_image_aspect_ratio_out_of_range"),
        ("url", "image_reference_images_unreadable"),
    ],
)
async def test_i25_rejects_invalid_inputs_before_submit(
    tmp_path: Path, fake_url_supply: _FakeSupplyAdapter, case, code
):
    path = _make_image(
        tmp_path / "ref.png", size=(401, 100) if case == "ratio" else (64, 64), fmt="BMP" if case == "format" else "PNG"
    )
    if case == "url":
        fake_url_supply.base_url = "data:image/png;base64,abcd"
    request = ImageGenerationRequest(
        prompt="p" * 32_001 if case == "prompt" else "p",
        output_path=tmp_path / "o.png",
        aspect_ratio=case if ":" in case or case == "auto" else "1:1",
        seed={"bool_seed": True, "negative_seed": -1, "large_seed": 2_147_483_648}.get(case),
        reference_images=[ReferenceImage(str(path))] * (17 if case == "count" else 1),
    )
    with capture_http() as router, pytest.raises(ImageCapabilityError) as exc:
        await DashScopeViduI25ImageBackend(api_key="sk-test").generate(request)
    assert exc.value.code == code
    assert len(router.calls) == 0
    if case != "url":
        assert fake_url_supply.issued_paths == []
