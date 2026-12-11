"""KlingModelPathImageBackend 单元测试（capture_http() 拦截全部出站 HTTP，不调用真实供应商）。

覆盖可灵新版图像 API（``POST /image-generation/<model>`` + ``GET /tasks?task_ids=``）的：
- Bearer 鉴权与 base_url 版本段剥离（拒绝 JWT / 缺失 API Key）
- 文生图（无参考图）与多图参考生图（1–10 张有序编码、唯一 id、纯 base64）
- 官方约束校验（2K/4K/8K 分辨率、9 种比例含 auto、参考图上限 10 与缺失/不可读均在提交前拒绝）
- 提交 → 异步轮询 → 过滤 outputs[type=image] 无水印 URL → 产物下载（含下载重试不重复提交）
- 失败路径（任务 failed、提交 code 非 0、4xx 不重试、成功但缺图报 ImageOutputMissingError）
- 预估与结算计量一致，且与官方国内 CNY 与国际 USD 两套价目表对齐（不套用汇率）
- 内置装配（含两栖别名 kling-4.0-image → kling-4.0）、自定义供应商（含路径覆盖）与目录校验
"""

import base64
from collections.abc import Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import httpx2
import pytest

from lib.backends.image_backends.base import (
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageOutputMissingError,
    ReferenceImage,
)
from lib.backends.image_backends.kling_model_path import KlingModelPathImageBackend
from lib.backends.image_capabilities import gate_image_request
from lib.custom_provider.backends import CustomImageBackend
from lib.generation.task_failure import parse_failure, render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import SUPPORTED_LOCALES
from lib.i18n import _ as translate_message
from tests.factories import image_bytes, make_display_names
from tests.fakes import bounded_poll_clock
from tests.http_capture import HttpMockRoute, capture_http, only_request, request_json

_BASE = "https://api-beijing.klingai.com"
_DOWNLOAD_URL = "https://cdn.test/final.png"
_IMAGE_BYTES = b"\x89PNG\r\n\x1a\nkling4-image"


def _submitted(task_id: str = "img-task-1") -> httpx2.Response:
    return httpx2.Response(
        200,
        json={"code": 0, "message": "SUCCEED", "request_id": "req-1", "data": {"id": task_id, "status": "submitted"}},
    )


def _task(status: str, *, task_id: str = "img-task-1", message: str = "", **extra) -> httpx2.Response:
    task: dict = {"id": task_id, "status": status, "message": message, **extra}
    return httpx2.Response(200, json={"code": 0, "message": "SUCCEED", "request_id": "req-q", "data": [task]})


def _succeeded(
    urls: list[str] | None = None, *, task_id: str = "img-task-1", outputs: list[dict] | None = None
) -> httpx2.Response:
    items = (
        outputs
        if outputs is not None
        else [
            {"type": "image", "url": url, "watermark_url": f"{url}?wm=1"}
            for url in (urls if urls is not None else [_DOWNLOAD_URL])
        ]
    )
    return _task("succeeded", task_id=task_id, outputs=items)


def _backend(model: str = "kling-4.0", **kwargs) -> KlingModelPathImageBackend:
    return KlingModelPathImageBackend(api_key="static-key", model=model, **kwargs)


def _request(tmp_path: Path, **overrides) -> ImageGenerationRequest:
    kwargs: dict = {
        "prompt": "a film still in natural daylight",
        "output_path": tmp_path / "out.png",
        "aspect_ratio": "16:9",
        "image_size": "2K",
    }
    kwargs.update(overrides)
    return ImageGenerationRequest(**kwargs)


def _refs(tmp_path: Path, count: int) -> list[ReferenceImage]:
    refs = []
    for index in range(count):
        path = tmp_path / f"ref-{index + 1}.png"
        path.write_bytes(image_bytes(index + 1))
        refs.append(ReferenceImage(path=str(path)))
    return refs


@contextmanager
def _routes(
    base: str = _BASE, *, model: str = "kling-4.0"
) -> Generator[tuple[HttpMockRoute, HttpMockRoute, HttpMockRoute]]:
    with capture_http() as router:
        submit = router.post(f"{base}/image-generation/{model}")
        poll = router.get(f"{base}/tasks")
        download = router.get(_DOWNLOAD_URL)
        yield submit, poll, download


class TestConstructionAndCapabilities:
    @pytest.mark.parametrize(
        ("configured", "expected_base"),
        [
            (None, _BASE),
            ("https://api-beijing.klingai.com/v1", "https://api-beijing.klingai.com"),
            ("https://api-singapore.klingai.com/v1/", "https://api-singapore.klingai.com"),
            ("relay.test", "https://relay.test"),
            ("https://relay.test/kling", "https://relay.test/kling"),
        ],
    )
    async def test_base_url_strips_trailing_version(self, tmp_path: Path, configured: str | None, expected_base: str):
        with _routes(expected_base) as (submit, poll, download):
            submit.mock(return_value=_submitted("t-base"))
            poll.mock(return_value=_succeeded(task_id="t-base"))
            download.mock(return_value=httpx2.Response(200, content=_IMAGE_BYTES))

            await _backend(base_url=configured).generate(_request(tmp_path))

        assert str(only_request(submit).url) == f"{expected_base}/image-generation/kling-4.0"
        assert str(only_request(poll).url).startswith(f"{expected_base}/tasks?")

    def test_jwt_capability_error_encodes_and_renders_in_all_locales(self):
        with pytest.raises(ImageCapabilityError) as caught:
            KlingModelPathImageBackend(auth_mode="jwt", access_key="ak", secret_key="sk", model="kling-4.0-image")
        assert caught.value.code == "image_kling_api_key_required"
        assert caught.value.params == {"model": "kling-4.0-image"}

        stored = encode_task_failure_message(caught.value)
        assert parse_failure(stored) == ("image_kling_api_key_required", {"model": "kling-4.0-image"})

        messages = [
            render_failure(stored, partial(translate_message, locale=locale), make_display_names(locale))
            for locale in SUPPORTED_LOCALES
        ]
        assert len(set(messages)) == len(SUPPORTED_LOCALES)
        for message in messages:
            assert message
            assert "kling-4.0-image" in message
            assert "image_kling_api_key_required" not in message


class TestPayloadAndValidation:
    async def test_text_to_image_payload_uses_contents_and_single_settings(self, tmp_path: Path):
        with _routes() as (submit, poll, download):
            submit.mock(return_value=_submitted())
            poll.mock(return_value=_succeeded())
            download.mock(return_value=httpx2.Response(200, content=_IMAGE_BYTES))

            await _backend().generate(_request(tmp_path, image_size="4K", aspect_ratio="3:4"))

        sent = only_request(submit)
        assert str(sent.url) == f"{_BASE}/image-generation/kling-4.0"
        assert request_json(sent) == {
            "contents": [{"type": "prompt", "text": "a film still in natural daylight"}],
            "settings": {
                "result_type": "single",
                "n": 1,
                "resolution": "4k",
                "aspect_ratio": "3:4",
            },
        }

    async def test_amphibious_alias_sends_api_model_name_in_path(self, tmp_path: Path):
        backend = _backend(model="kling-4.0-image", api_model_name="kling-4.0")
        with _routes(model="kling-4.0") as (submit, poll, download):
            submit.mock(return_value=_submitted())
            poll.mock(return_value=_succeeded())
            download.mock(return_value=httpx2.Response(200, content=_IMAGE_BYTES))

            result = await backend.generate(_request(tmp_path))

        assert backend.model == "kling-4.0-image"
        assert result.model == "kling-4.0-image"
        assert str(only_request(submit).url) == f"{_BASE}/image-generation/kling-4.0"

    @pytest.mark.parametrize("bad_size", ["1K", "1k", "512px", "3K", "1024x1024", "1080p"])
    async def test_unsupported_resolution_is_rejected_before_submission(self, tmp_path: Path, bad_size: str):
        with capture_http() as router, pytest.raises(ImageCapabilityError) as caught:
            await _backend().generate(_request(tmp_path, image_size=bad_size))
        assert caught.value.code == "image_resolution_not_supported"
        assert caught.value.params["resolution"] == bad_size
        assert caught.value.params["supported"] == "2K, 4K, 8K"
        assert not router.calls

    @pytest.mark.parametrize("bad_ratio", ["4:5", "5:4", "1:4", "10:1", "invalid"])
    async def test_unsupported_aspect_ratio_is_rejected_before_submission(self, tmp_path: Path, bad_ratio: str):
        with capture_http() as router, pytest.raises(ImageCapabilityError) as caught:
            await _backend().generate(_request(tmp_path, aspect_ratio=bad_ratio))
        assert caught.value.code == "image_aspect_ratio_not_supported"
        assert caught.value.params["aspect_ratio"] == bad_ratio
        assert not router.calls

    async def test_multi_reference_preserves_order_unique_ids_and_pure_base64(self, tmp_path: Path):
        refs = _refs(tmp_path, 10)
        with _routes() as (submit, poll, download):
            submit.mock(return_value=_submitted())
            poll.mock(return_value=_succeeded())
            download.mock(return_value=httpx2.Response(200, content=_IMAGE_BYTES))

            await _backend().generate(_request(tmp_path, reference_images=refs, image_size="8K"))

        payload = request_json(only_request(submit))
        contents = payload["contents"]
        assert len(contents) == 11
        assert contents[0] == {"type": "prompt", "text": "a film still in natural daylight"}
        ref_items = contents[1:]
        assert [item["type"] for item in ref_items] == ["refer_image"] * 10
        assert len({item["id"] for item in ref_items}) == 10
        assert [item["url"] for item in ref_items] == [
            base64.b64encode(image_bytes(index + 1)).decode("ascii") for index in range(len(refs))
        ]
        assert all(not item["url"].startswith("data:") for item in ref_items)
        assert payload["settings"]["resolution"] == "8k"

    async def test_eleven_references_rejected_before_http_even_with_override(self, tmp_path: Path):
        refs = _refs(tmp_path, 11)
        wrapped = CustomImageBackend(
            provider_id="custom-1",
            delegate=_backend(),
            model="kling-4.0",
            reference_limit_override=12,
        )
        await gate_image_request(wrapped, provider_id="custom-1", reference_count=11)
        with capture_http() as router, pytest.raises(ImageCapabilityError) as caught:
            await wrapped.generate(_request(tmp_path, reference_images=refs))

        assert caught.value.code == "image_reference_images_exceeded"
        assert caught.value.params["limit"] == 10
        assert caught.value.params["count"] == 11
        assert not router.calls

    async def test_generate_log_omits_prompt_text_and_reference_base64(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ):
        secret_prompt = "unique-prompt-sentinel-value"
        refs = _refs(tmp_path, 2)
        raw_b64 = base64.b64encode(image_bytes(1)).decode("ascii")
        with (
            caplog.at_level("INFO", logger="lib.backends.image_backends.kling_model_path"),
            _routes() as (
                submit,
                poll,
                download,
            ),
        ):
            submit.mock(return_value=_submitted())
            poll.mock(return_value=_succeeded())
            download.mock(return_value=httpx2.Response(200, content=_IMAGE_BYTES))

            await _backend().generate(_request(tmp_path, prompt=secret_prompt, reference_images=refs))

        logged = "\n".join(record.getMessage() for record in caplog.records)
        assert "'reference_count': 2" in logged
        assert f"'prompt_len': {len(secret_prompt)}" in logged
        assert secret_prompt not in logged
        assert raw_b64 not in logged


class TestGenerateFlow:
    async def test_multi_reference_and_outputs_filtering_takes_first_non_watermark_image(self, tmp_path: Path):
        refs = _refs(tmp_path, 3)
        with _routes() as (submit, poll, download):
            submit.mock(return_value=_submitted("task-multi"))
            poll.mock(
                return_value=_succeeded(
                    task_id="task-multi",
                    outputs=[
                        {"type": "audio", "mp3_url": "https://cdn.test/a.mp3"},
                        {"type": "image", "url": "", "watermark_url": "https://cdn.test/wm-only.png"},
                        {"type": "image", "url": _DOWNLOAD_URL, "watermark_url": "https://cdn.test/wm.png"},
                        {"type": "image", "url": "https://cdn.test/second.png"},
                    ],
                )
            )
            download.mock(return_value=httpx2.Response(200, content=_IMAGE_BYTES))

            result = await _backend().generate(_request(tmp_path, reference_images=refs, image_size="8K"))

        assert len(request_json(only_request(submit))["contents"]) == 4
        assert str(only_request(download).url) == _DOWNLOAD_URL
        assert result.image_uri == _DOWNLOAD_URL
        assert result.usage is not None
        assert result.usage.quantities == {"output_images": 1, "input_images": 3}
        assert result.usage.dimensions == {"resolution": "8K"}

    async def test_download_transient_failure_retries_without_resubmitting(self, tmp_path: Path):
        with _routes() as (submit, poll, download), bounded_poll_clock():
            submit.mock(return_value=_submitted("task-dl"))
            poll.mock(return_value=_succeeded(task_id="task-dl"))
            download.mock(
                side_effect=[
                    httpx2.Response(404, text="not ready"),
                    httpx2.Response(200, content=_IMAGE_BYTES),
                ]
            )

            result = await _backend().generate(_request(tmp_path))

        assert submit.call_count == 1
        assert download.call_count == 2
        assert result.image_path.read_bytes() == _IMAGE_BYTES

    async def test_failed_task_raises_with_upstream_message_and_skips_download(self, tmp_path: Path):
        with _routes() as (submit, poll, download):
            submit.mock(return_value=_submitted("task-fail"))
            poll.mock(return_value=_task("failed", task_id="task-fail", message="risk control triggered"))

            with pytest.raises(RuntimeError, match="risk control triggered"):
                await _backend().generate(_request(tmp_path))

        assert download.call_count == 0

    async def test_succeeded_task_without_image_output_raises_missing_output(self, tmp_path: Path):
        with _routes() as (submit, poll, download):
            submit.mock(return_value=_submitted("task-empty"))
            poll.mock(return_value=_succeeded(task_id="task-empty", outputs=[]))

            with pytest.raises(ImageOutputMissingError):
                await _backend().generate(_request(tmp_path))

        assert download.call_count == 0

    async def test_submit_error_envelope_raises(self, tmp_path: Path):
        with _routes() as (submit, poll, _download):
            submit.mock(
                return_value=httpx2.Response(
                    200, json={"code": 1102, "message": "flagship resource pack required", "data": None}
                )
            )
            with pytest.raises(RuntimeError, match="flagship resource pack required"):
                await _backend().generate(_request(tmp_path))

        assert poll.call_count == 0

    async def test_http_4xx_does_not_retry(self, tmp_path: Path):
        with _routes() as (submit, _poll, _download), bounded_poll_clock():
            submit.mock(return_value=httpx2.Response(400, json={"code": 1201, "message": "invalid parameter"}))
            with pytest.raises(httpx2.HTTPStatusError):
                await _backend().generate(_request(tmp_path))

        assert submit.call_count == 1
