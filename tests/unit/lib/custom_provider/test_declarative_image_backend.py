import base64
from pathlib import Path
from typing import Any

import httpx2
import pytest

from lib.backends.image_backends.base import ImageGenerationRequest, ReferenceImage
from lib.custom_provider.declarative_backend import DeclarativeRuntimeError
from lib.custom_provider.declarative_image_backend import DeclarativeImageBackend
from tests.factories import image_bytes, image_endpoint_definition
from tests.fakes import PNG_BYTES, bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json
from tests.unit.lib.backends.image_references import assert_unreadable_references_rejected


def _backend(definition: dict[str, Any] | None = None) -> DeclarativeImageBackend:
    return DeclarativeImageBackend(
        api_key="secret",
        base_url="https://relay.test",
        model="gpt-image-2",
        definition=definition or image_endpoint_definition(),
        provider="custom-1",
    )


def _image_to_image_definition(*, encoding: str = "data_uri", max_reference_images: int | float = 2) -> dict[str, Any]:
    """同时声明文生图与图生图、参考图可选的定义：参考图逐张铺进 ``image_urls``。"""
    definition = image_endpoint_definition(
        capabilities={"text_to_image": True, "image_to_image": True, "max_reference_images": max_reference_images},
        inputs={"refs": {"source": "reference_images", "encoding": encoding}},
    )
    definition["submit"]["body"]["image_urls"] = [
        {"$each": {"in": "inputs.refs", "as": "image", "item": "{{ image }}"}}
    ]
    return definition


def _reference_files(tmp_path: Path, count: int) -> list[ReferenceImage]:
    references = []
    for index in range(count):
        path = tmp_path / f"ref{index}.png"
        path.write_bytes(image_bytes(index))
        references.append(ReferenceImage(path=str(path)))
    return references


def _completed() -> httpx2.Response:
    return _task("completed", result={"images": [{"url": ["https://cdn.test/img/first.png"]}]})


def _url_then_base64_definition() -> dict[str, Any]:
    definition = image_endpoint_definition()
    definition["poll"]["extract"]["image_b64"] = ["$.data.result.images[0].b64_json"]
    return definition


def _base64_only_definition() -> dict[str, Any]:
    definition = _url_then_base64_definition()
    del definition["poll"]["extract"]["image_url"]
    return definition


PNG_B64 = base64.b64encode(PNG_BYTES).decode("ascii")


def _request(tmp_path: Path, **overrides) -> ImageGenerationRequest:
    values = {
        "prompt": "a lighthouse at dusk",
        "output_path": tmp_path / "out.png",
        "aspect_ratio": "1:1",
        "image_size": "1K",
        "seed": 7,
    }
    values.update(overrides)
    return ImageGenerationRequest(**values)


def _submitted() -> httpx2.Response:
    return httpx2.Response(200, json={"code": 200, "data": [{"status": "submitted", "task_id": "task_9"}]})


def _task(status: str, **data: object) -> httpx2.Response:
    return httpx2.Response(200, json={"code": 200, "data": {"status": status, **data}})


class TestDeclarativeImageBackend:
    @pytest.mark.parametrize(
        ("encoding", "prefix"),
        [("data_uri", "data:image/png;base64,"), ("base64", "")],
    )
    async def test_reference_images_above_the_channel_limit_all_enter_the_body(
        self, tmp_path: Path, encoding: str, prefix: str
    ):
        references = _reference_files(tmp_path, 3)
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://relay.test/v1/images/generations").mock(return_value=_submitted())
            router.get("https://relay.test/v1/tasks/task_9").mock(return_value=_completed())
            router.get("https://cdn.test/img/first.png").mock(return_value=httpx2.Response(200, content=PNG_BYTES))

            from lib.backends.image_capabilities import gate_image_request
            from lib.custom_provider.backends import CustomImageBackend

            delegate = _backend(_image_to_image_definition(encoding=encoding, max_reference_images=2.0))
            backend = CustomImageBackend(
                provider_id="custom-1",
                delegate=delegate,
                model=delegate.model,
                reference_limit_override=3,
            )
            await gate_image_request(backend, provider_id="custom-1", reference_count=3)
            await backend.generate(_request(tmp_path, prompt="把头发改成红色", reference_images=references))

        body = request_json(only_request(submit))
        assert body["prompt"] == "把头发改成红色"
        assert body["image_urls"] == [prefix + base64.b64encode(image_bytes(index)).decode() for index in range(3)]

    async def test_single_slot_template_rejects_overridden_extra_references_before_submit(self, tmp_path: Path):
        """对象式 ``$each`` 把参考图写进固定键：覆盖放行多张时提交前拒绝，不让后一张悄悄盖掉前一张。"""
        definition = _image_to_image_definition(max_reference_images=1)
        del definition["submit"]["body"]["image_urls"]
        definition["submit"]["body"]["$each"] = {"in": "inputs.refs", "as": "ref", "key": "image", "value": "{{ ref }}"}
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://relay.test/v1/images/generations").mock(return_value=_submitted())

            from lib.backends.image_capabilities import gate_image_request
            from lib.custom_provider.backends import CustomImageBackend

            delegate = _backend(definition)
            backend = CustomImageBackend(
                provider_id="custom-1", delegate=delegate, model=delegate.model, reference_limit_override=2
            )
            await gate_image_request(backend, provider_id="custom-1", reference_count=2)
            with pytest.raises(DeclarativeRuntimeError) as caught:
                await backend.generate(_request(tmp_path, reference_images=_reference_files(tmp_path, 2)))

        assert caught.value.code == "declarative_template_render_failed"
        assert submit.call_count == 0

    async def test_definition_drives_submit_poll_and_image_download(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://relay.test/v1/images/generations").mock(return_value=_submitted())
            router.get("https://relay.test/v1/tasks/task_9").mock(
                side_effect=[
                    _task("pending"),
                    _task("processing"),
                    _task(
                        "completed",
                        result={
                            "images": [
                                {"url": ["https://cdn.test/img/first.png"]},
                                {"url": ["https://cdn.test/img/second.png"]},
                            ]
                        },
                    ),
                ]
            )
            router.get("https://cdn.test/img/first.png").mock(return_value=httpx2.Response(200, content=PNG_BYTES))

            result = await _backend().generate(_request(tmp_path))

        sent = only_request(submit)
        assert sent.headers["Authorization"] == "Bearer secret"
        assert request_json(sent) == {
            "model": "gpt-image-2",
            "prompt": "a lighthouse at dusk",
            "size": "1024x1024",
            "seed": 7,
        }
        assert result.image_path == tmp_path / "out.png"
        assert result.image_path.read_bytes() == PNG_BYTES
        assert (result.provider, result.model) == ("custom-1", "gpt-image-2")
        assert result.image_uri == "https://cdn.test/img/first.png"

    @pytest.mark.parametrize("encoded", [PNG_B64, f"data:image/png;base64,{PNG_B64}"])
    async def test_inline_base64_image_is_written_without_a_download(self, tmp_path: Path, encoded: str):
        with capture_http() as router, bounded_poll_clock():
            router.post("https://relay.test/v1/images/generations").mock(return_value=_submitted())
            router.get("https://relay.test/v1/tasks/task_9").mock(
                return_value=_task("completed", result={"images": [{"b64_json": encoded}]})
            )

            result = await _backend(_base64_only_definition()).generate(_request(tmp_path))

        assert result.image_path.read_bytes() == PNG_BYTES
        assert result.image_uri is None

    @pytest.mark.parametrize(("extra", "padding"), [(0, True), (1, False)])
    async def test_inline_base64_size_limit(self, tmp_path: Path, monkeypatch, extra: int, padding: bool):
        limit = len(PNG_BYTES) + (1 - len(PNG_BYTES)) % 3
        monkeypatch.setattr("lib.custom_provider.declarative_image_backend.IMAGE_ARTIFACT_MAX_BYTES", limit)
        image = PNG_BYTES.ljust(limit + extra, b"\0")
        encoded = base64.b64encode(image).decode("ascii")
        if not padding:
            encoded = encoded.rstrip("=")
        with capture_http() as router, bounded_poll_clock():
            router.post("https://relay.test/v1/images/generations").mock(return_value=_submitted())
            router.get("https://relay.test/v1/tasks/task_9").mock(
                return_value=_task("completed", result={"images": [{"b64_json": encoded}]})
            )
            backend = _backend(_base64_only_definition())
            if extra:
                with pytest.raises(DeclarativeRuntimeError, match="exceeds"):
                    await backend.generate(_request(tmp_path))
                assert not (tmp_path / "out.png").exists()
            else:
                result = await backend.generate(_request(tmp_path))
                assert result.image_path.read_bytes() == image

    @pytest.mark.parametrize("value", ["not base64!", "0123456789abcdef0123456789abcdef", "SUCCESS"])
    async def test_invalid_inline_image_fails_without_writing(self, tmp_path: Path, value: str):
        with capture_http() as router, bounded_poll_clock():
            router.post("https://relay.test/v1/images/generations").mock(return_value=_submitted())
            router.get("https://relay.test/v1/tasks/task_9").mock(
                return_value=_task("completed", result={"images": [{"b64_json": value}]})
            )

            with pytest.raises(DeclarativeRuntimeError) as caught:
                await _backend(_base64_only_definition()).generate(_request(tmp_path))

        assert caught.value.code == "declarative_response_extract_failed"
        assert not (tmp_path / "out.png").exists()

    async def test_exhausted_image_download_asks_for_regeneration_not_a_download_retry(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            router.post("https://relay.test/v1/images/generations").mock(return_value=_submitted())
            router.get("https://relay.test/v1/tasks/task_9").mock(return_value=_completed())
            router.get("https://cdn.test/img/first.png").mock(return_value=httpx2.Response(503))

            with pytest.raises(DeclarativeRuntimeError) as caught:
                await _backend().generate(_request(tmp_path))

        assert caught.value.code == "declarative_image_save_failed"

    async def test_inline_image_that_cannot_be_written_fails_with_a_stable_code(self, tmp_path: Path):
        (tmp_path / "blocked").write_bytes(b"")
        with capture_http() as router, bounded_poll_clock():
            router.post("https://relay.test/v1/images/generations").mock(return_value=_submitted())
            router.get("https://relay.test/v1/tasks/task_9").mock(
                return_value=_task("completed", result={"images": [{"b64_json": PNG_B64}]})
            )

            with pytest.raises(DeclarativeRuntimeError) as caught:
                await _backend(_base64_only_definition()).generate(
                    _request(tmp_path, output_path=tmp_path / "blocked" / "out.png")
                )

        assert caught.value.code == "declarative_image_save_failed"


async def test_corrupt_and_missing_references_are_reported_before_submission(tmp_path):
    await assert_unreadable_references_rejected(_backend(_image_to_image_definition()), tmp_path)
