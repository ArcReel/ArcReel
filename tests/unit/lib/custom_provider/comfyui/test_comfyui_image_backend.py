"""ComfyUI 图像通道：能力推导、参考图上传、产物白名单、不续跑与叫停远端。

提交之后那一段（轮询、终态判定、判丢失、留痕摘要）与视频通道共用
``lib.custom_provider.comfyui.comfyui_execution``，已由 ``test_comfyui_video_backend.py`` 逐条钉住；本文件
只覆盖图像这一侧独有的部分，以及那份共用实现在图像通道上必须仍然成立的几处（白名单、叫停）。
"""

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest

from arcreel_market_core.endpoint_definition import validate_definition
from lib.backends.image_backends.base import (
    ImageCapabilityError,
    ImageGenerationRequest,
    ReferenceImage,
)
from lib.custom_provider.comfyui.comfyui_image_backend import ComfyuiImageBackend
from lib.custom_provider.comfyui.failures import ComfyuiError
from tests.factories import comfyui_endpoint_definition, image_bytes
from tests.fakes import PNG_BYTES
from tests.http_capture import capture_http, only_request, request_json

BASE_URL = "https://comfy.test"


def _definition(*, reference_slots: int = 0) -> dict[str, Any]:
    """一份最小可用的图像端点定义：产物节点存图，可带若干参考图格子。

    图像端点的语义键里没有首尾帧与帧数帧率（见 ``comfyui.bindings.IMAGE_BINDING_KEYS``），故绑定
    表整张重写而不是在视频那份上删几个键——后者留下的 ``output`` 仍指着一个存视频的节点。
    """
    definition = comfyui_endpoint_definition(media_type="image")
    workflow = definition["workflow"]
    workflow["9"] = {
        "class_type": "SaveImage",
        "inputs": {"images": ["8", 0], "filename_prefix": "ArcReel"},
        "_meta": {"title": "存图"},
    }
    bindings: dict[str, Any] = {
        "prompt": [{"node": "6", "input": "text", "class_type": "CLIPTextEncode", "title": "正向"}],
        "negative_prompt": [{"node": "7", "input": "text", "class_type": "CLIPTextEncode", "title": "负向"}],
        "width": [{"node": "5", "input": "width", "class_type": "EmptyLatentImage", "step": 16}],
        "height": [{"node": "5", "input": "height", "class_type": "EmptyLatentImage", "step": 16}],
        "seed": [{"node": "3", "input": "seed", "class_type": "KSampler", "policy": "random"}],
        "output": [{"node": "9", "class_type": "SaveImage", "title": "存图"}],
    }
    if reference_slots:
        targets = []
        for slot in range(reference_slots):
            node_id = str(20 + slot)
            workflow[node_id] = {"class_type": "LoadImage", "inputs": {"image": f"draft-{slot}.png"}}
            targets.append({"node": node_id, "input": "image", "class_type": "LoadImage"})
        bindings["reference_images"] = targets
    definition["bindings"] = bindings
    assert validate_definition(definition).valid
    return definition


def _backend(definition: dict[str, Any] | None = None, *, api_key: str = "") -> ComfyuiImageBackend:
    return ComfyuiImageBackend(
        provider_id="custom-1",
        model="flux-workflow",
        base_url=BASE_URL,
        api_key=api_key,
        definition=definition if definition is not None else _definition(),
        job_label="job-7",
    )


def _request(tmp_path: Path, **overrides: Any) -> ImageGenerationRequest:
    values: dict[str, Any] = {"prompt": "一只猫走过屋顶", "output_path": tmp_path / "out.png", "aspect_ratio": "9:16"}
    values.update(overrides)
    return ImageGenerationRequest(**values)


def _history(outputs: dict[str, Any]) -> dict[str, Any]:
    return {"status": {"completed": True, "status_str": "success"}, "outputs": outputs}


def _image_output(filename: str = "ArcReel_00001_.png") -> dict[str, Any]:
    return {"images": [{"filename": filename, "subfolder": "", "type": "output"}]}


def _cancel_here(_request: httpx2.Request) -> httpx2.Response:
    """让这一条路由的请求撞上一次任务取消。

    ``CancelledError`` 继承 ``BaseException``，capture_http() 的异常型 ``side_effect`` 只收 ``Exception``，
    故经可调用的那一路抛。
    """
    raise asyncio.CancelledError


def _queue(*, running: tuple[str, ...] = (), pending: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "queue_running": [[index, job, {}, [], {}] for index, job in enumerate(running)],
        "queue_pending": [[index, job, {}, [], {}] for index, job in enumerate(pending)],
    }


class TestGenerate:
    async def test_an_image_to_image_generation_uploads_submits_polls_and_stores_the_artifact(self, tmp_path: Path):
        """端到端一条：参考图回填 → 提交 → 轮询 → 产物落到 output_path，实发种子随结果回来。"""
        definition = _definition(reference_slots=2)
        reference = tmp_path / "ref.jpg"
        reference.write_bytes(image_bytes(fmt="JPEG"))

        with capture_http() as router:
            upload = router.post(f"{BASE_URL}/upload/image").mock(
                return_value=httpx2.Response(200, json={"name": "job-7-reference_images-1.jpg", "subfolder": "arcreel"})
            )
            submit = router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(200, json={"prompt_id": "p-1", "node_errors": {}})
            )
            history = router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json={"p-1": _history({"9": _image_output()})})
            )
            view = router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=PNG_BYTES))

            result = await _backend(definition).generate(
                _request(tmp_path, reference_images=[ReferenceImage(path=str(reference))])
            )

        assert result.image_path.read_bytes() == PNG_BYTES
        assert (result.provider, result.model) == ("custom-1", "flux-workflow")
        assert history.call_count == 1
        sent = request_json(only_request(submit))
        assert sent["prompt"]["20"]["inputs"]["image"] == "arcreel/job-7-reference_images-1.jpg"
        assert sent["client_id"] == "arcreel-job-7"
        assert upload.call_count == 1
        assert only_request(view).url.params["filename"] == "ArcReel_00001_.png"
        assert result.seed == sent["prompt"]["3"]["inputs"]["seed"]
        assert result.image_uri == f"{BASE_URL}/view?filename=ArcReel_00001_.png&subfolder=&type=output"

    async def test_excess_references_rejected_before_upload_or_submit(self, tmp_path: Path):
        references = [ReferenceImage(path=str(tmp_path / f"ref{i}.png")) for i in range(3)]
        with capture_http() as router, pytest.raises(ImageCapabilityError) as exc:
            await _backend(_definition(reference_slots=1)).generate(_request(tmp_path, reference_images=references))

        assert exc.value.code == "image_reference_images_exceeded"
        assert exc.value.params["limit"] == 1
        assert exc.value.params["count"] == 3
        assert not router.calls

    async def test_a_text_to_image_generation_uploads_nothing(self, tmp_path: Path):
        with capture_http() as router:
            upload = router.post(f"{BASE_URL}/upload/image")
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _image_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=PNG_BYTES))

            await _backend().generate(_request(tmp_path))

        assert upload.call_count == 0

    async def test_the_requested_size_is_derived_on_the_image_tier_table(self, tmp_path: Path):
        """图像与视频的分辨率档位短边表不是同一张；构造层按定义的 media_type 选表。"""
        with capture_http() as router:
            submit = router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(200, json={"prompt_id": "p-1"})
            )
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _image_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=PNG_BYTES))

            await _backend().generate(_request(tmp_path, aspect_ratio="1:1", image_size="1k"))

        latent = request_json(only_request(submit))["prompt"]["5"]["inputs"]
        assert latent["width"] == latent["height"]
        assert latent["width"] > 832

    async def test_the_credentials_ride_every_route(self, tmp_path: Path):
        definition = _definition(reference_slots=1)
        definition["auth"] = {"headers": {"Authorization": "Bearer {{api_key}}"}}
        assert validate_definition(definition).valid
        reference = tmp_path / "ref.png"
        reference.write_bytes(image_bytes())

        with capture_http() as router:
            upload = router.post(f"{BASE_URL}/upload/image").mock(
                return_value=httpx2.Response(200, json={"name": "stored.png", "subfolder": "arcreel"})
            )
            submit = router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(200, json={"prompt_id": "p-1"})
            )
            history = router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _image_output()}))
            )
            view = router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=PNG_BYTES))

            await _backend(definition, api_key="k-1").generate(
                _request(tmp_path, reference_images=[ReferenceImage(path=str(reference))])
            )

        for route in (upload, submit, history, view):
            assert route.calls.last.request.headers["authorization"] == "Bearer k-1"


class TestArtifactWhitelist:
    """产物是不是这个端点该产的那一类：先看扩展名，落盘后再按文件头核一遍容器。"""

    @pytest.mark.parametrize("filename", ["out.png", "out.jpg", "out.jpeg", "out.webp", "OUT.PNG"])
    async def test_a_whitelisted_suffix_is_stored(self, tmp_path: Path, filename: str):
        with capture_http() as router:
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _image_output(filename)}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=PNG_BYTES))

            result = await _backend().generate(_request(tmp_path))

        assert result.image_path.read_bytes() == PNG_BYTES

    @pytest.mark.parametrize("filename", ["out.gif", "out.apng", "out.mp4"])
    async def test_an_animated_or_video_artifact_is_a_type_mismatch(self, tmp_path: Path, filename: str):
        """一份图像端点产出动图意味着产物绑定指在了视频合成节点上；入库会得到一张只有首帧的图。"""
        with capture_http() as router:
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _image_output(filename)}))
            )
            view = router.get(f"{BASE_URL}/view")

            with pytest.raises(ComfyuiError) as caught:
                await _backend().generate(_request(tmp_path))

        assert caught.value.code == "comfyui_output_type_mismatch"
        assert caught.value.params == {"filename": filename, "media_type": "image"}
        assert view.call_count == 0

    async def test_bytes_that_are_not_an_image_container_are_refused(self, tmp_path: Path):
        """文件头对不上 PNG / JPEG / WEBP 时删掉落盘的文件并判容器不符，不留一份打不开的图。"""
        with capture_http() as router:
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _image_output("out.png")}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=b"GIF89a-not-a-png"))

            with pytest.raises(ComfyuiError) as caught:
                await _backend().generate(_request(tmp_path))

        assert caught.value.code == "comfyui_output_container_mismatch"
        assert caught.value.params == {"filename": "out.png", "media_type": "image"}
        assert not (tmp_path / "out.png").exists()

    @pytest.mark.parametrize(
        "content", [b"\xff\xd8\xff\xe0-jpeg", b"RIFF\x10\x00\x00\x00WEBPVP8 "], ids=["jpeg", "webp"]
    )
    async def test_the_other_whitelisted_containers_pass_the_head_check(self, tmp_path: Path, content: bytes):
        with capture_http() as router:
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _image_output("out.jpg")}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=content))

            result = await _backend().generate(_request(tmp_path))

        assert result.image_path.read_bytes() == content

    async def test_nothing_produced_by_the_output_node_is_its_own_code(self, tmp_path: Path):
        with capture_http() as router:
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"99": _image_output()}))
            )

            with pytest.raises(ComfyuiError) as caught:
                await _backend().generate(_request(tmp_path))

        assert caught.value.code == "comfyui_output_missing"
        assert caught.value.params == {"nodes": "9"}


class TestStoppingTheRemote:
    """不续跑不等于不叫停：取消与超时那一刻 ``prompt_id`` 就在手里，远端还占着用户的显卡。"""

    @staticmethod
    def _version(router: Any, version: str) -> None:
        router.get(f"{BASE_URL}/system_stats").mock(
            return_value=httpx2.Response(200, json={"system": {"comfyui_version": version}})
        )

    async def test_a_cancelled_generation_stops_the_remote_job(self, tmp_path: Path):
        with capture_http() as router:
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(side_effect=_cancel_here)
            self._version(router, "0.26.0")
            cancel = router.post(f"{BASE_URL}/api/jobs/p-1/cancel").mock(return_value=httpx2.Response(200, json={}))

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert cancel.call_count == 1

    async def test_an_older_server_interrupts_a_running_entry(self, tmp_path: Path):
        with capture_http() as router:
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(side_effect=_cancel_here)
            self._version(router, "0.25.14")
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue(running=("p-1",))))
            interrupt = router.post(f"{BASE_URL}/interrupt").mock(return_value=httpx2.Response(200, json={}))

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert interrupt.call_count == 1


async def test_missing_aspect_mapping_fails_before_image_upload(tmp_path):
    definition = _definition(reference_slots=1)
    definition["workflow"]["30"] = {"class_type": "ResolutionSelector", "inputs": {"aspect_ratio": "landscape"}}
    definition["bindings"]["aspect_ratio"] = [
        {
            "node": "30",
            "input": "aspect_ratio",
            "class_type": "ResolutionSelector",
            "values": {"16:9": "landscape"},
        }
    ]
    reference = tmp_path / "image.png"
    reference.write_bytes(PNG_BYTES)
    with capture_http() as router, pytest.raises(ComfyuiError, match="comfyui_aspect_ratio_unmapped"):
        await _backend(definition).generate(_request(tmp_path, reference_images=[ReferenceImage(path=str(reference))]))
    assert not router.calls


async def test_corrupt_and_missing_references_are_reported_before_submission(tmp_path):
    from lib.backends.image_errors import ImageCapabilityError
    from tests.http_capture import capture_http

    backend = _backend(_definition(reference_slots=2))
    corrupt = tmp_path / "broken.png"
    corrupt.write_bytes(b"bad")
    refs = [ReferenceImage(path=str(path)) for path in (corrupt, tmp_path / "gone.png")]
    with capture_http() as router, pytest.raises(ImageCapabilityError) as caught:
        await backend.generate(
            ImageGenerationRequest(prompt="p", reference_images=refs, output_path=tmp_path / "out.png")
        )
    assert caught.value.code == "image_reference_images_unreadable"
    assert caught.value.params["names"] == "broken.png, gone.png"
    assert not router.calls
