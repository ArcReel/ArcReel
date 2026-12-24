"""ComfyUI 视频通道：上传、提交、轮询、产物入库、续跑、叫停远端与八个失败码。"""

import asyncio
import itertools
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx2
import pytest

from arcreel_market_core.endpoint_definition import validate_definition
from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoAudioMode,
    VideoCapabilities,
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.artifact_download_guard import (
    VIDEO_ARTIFACT_MAX_BYTES,
    ArtifactDestinationRejectedError,
    ArtifactTooLargeError,
)
from lib.backends.backend_runtime import VIDEO_POLL_MAX_CONSECUTIVE_FAILURES
from lib.backends.video_frame_slots import gate_video_request, resolve_video_capabilities
from lib.custom_provider.comfyui.comfyui_backend import ComfyuiVideoBackend
from lib.custom_provider.comfyui.failures import ComfyuiError
from lib.custom_provider.comfyui.request_builder import workflow_sha256
from lib.generation.task_failure import render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from tests.factories import comfyui_endpoint_definition, image_bytes, make_display_names, make_translator
from tests.fakes import MP4_BYTES, bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import capture_http, only_request, request_json

BASE_URL = "https://comfy.test"


def _definition(**overrides: Any) -> dict[str, Any]:
    definition = comfyui_endpoint_definition(**overrides)
    assert validate_definition(definition).valid
    return definition


def _backend(definition: dict[str, Any] | None = None, *, api_key: str = "") -> ComfyuiVideoBackend:
    return ComfyuiVideoBackend(
        provider_id="custom-1",
        model="wan-t2v",
        base_url=BASE_URL,
        api_key=api_key,
        definition=definition if definition is not None else _definition(),
    )


def _request(tmp_path: Path, **overrides: Any) -> VideoGenerationRequest:
    values: dict[str, Any] = {
        "prompt": "一只猫走过屋顶",
        "output_path": tmp_path / "out.mp4",
        "aspect_ratio": "9:16",
        "duration_seconds": 5,
        "task_id": "task-7",
    }
    values.update(overrides)
    return VideoGenerationRequest(**values)


def _history(outputs: dict[str, Any], *, completed: bool = True) -> dict[str, Any]:
    return {"status": {"completed": completed, "status_str": "success"}, "outputs": outputs}


def _video_output(filename: str = "final_00001.mp4") -> dict[str, Any]:
    return {"images": [], "gifs": [{"filename": filename, "subfolder": "video", "type": "output"}]}


def _cancel_here(_request: httpx2.Request) -> httpx2.Response:
    """让这一条路由的请求撞上一次任务取消。

    ``CancelledError`` 继承 ``BaseException``，capture_http() 的异常型 ``side_effect`` 只收 ``Exception``，
    故经可调用的那一路抛。
    """
    raise asyncio.CancelledError


def _queue(*, running: Sequence[str] = (), pending: Sequence[str] = ()) -> dict[str, Any]:
    """``/queue`` 的形状：条目是 ``[序号, prompt_id, prompt, 待执行节点, 额外数据]``。"""
    return {
        "queue_running": [[index, job, {}, [], {}] for index, job in enumerate(running)],
        "queue_pending": [[index, job, {}, [], {}] for index, job in enumerate(pending)],
    }


def _with_image_bindings() -> dict[str, Any]:
    """在最小定义上补首帧与两个参考图格子，把上传那一段带进来。"""
    definition = comfyui_endpoint_definition()
    definition["workflow"]["10"] = {"class_type": "LoadImage", "inputs": {"image": "draft.png"}}
    definition["workflow"]["11"] = {"class_type": "LoadImage", "inputs": {"image": "ref-a.png"}}
    definition["workflow"]["12"] = {"class_type": "LoadImage", "inputs": {"image": "ref-b.png"}}
    definition["bindings"]["start_image"] = [{"node": "10", "input": "image", "class_type": "LoadImage"}]
    definition["bindings"]["reference_images"] = [
        {"node": "11", "input": "image", "class_type": "LoadImage"},
        {"node": "12", "input": "image", "class_type": "LoadImage"},
    ]
    assert validate_definition(definition).valid
    return definition


class TestGenerate:
    async def test_a_generation_uploads_submits_polls_and_stores_the_artifact(self, tmp_path: Path):
        """端到端一条：素材回填 → 提交 → 轮询 → 产物落到 output_path，溯源随结果回来。"""
        definition = _with_image_bindings()
        start = tmp_path / "first.png"
        start.write_bytes(image_bytes())
        reference = tmp_path / "ref.jpg"
        reference.write_bytes(image_bytes(fmt="JPEG"))

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            upload = router.post(f"{BASE_URL}/upload/image").mock(
                side_effect=[
                    httpx2.Response(200, json={"name": "task-7-start_image.png", "subfolder": "arcreel"}),
                    httpx2.Response(200, json={"name": "task-7-reference_images-1.jpg", "subfolder": "arcreel"}),
                ]
            )
            submit = router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(200, json={"prompt_id": "p-1", "node_errors": {}})
            )
            history = router.get(f"{BASE_URL}/history/p-1").mock(
                side_effect=[
                    httpx2.Response(200, json={}),
                    httpx2.Response(200, json={"p-1": _history({"9": _video_output()})}),
                ]
            )
            queue = router.get(f"{BASE_URL}/queue").mock(
                return_value=httpx2.Response(200, json=_queue(pending=["p-1"]))
            )
            view = router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend(definition).generate(
                _request(tmp_path, start_image=start, reference_images=[reference])
            )

        assert result.video_path.read_bytes() == MP4_BYTES
        assert result.task_id == "p-1"
        assert result.generate_audio is False
        assert upload.call_count == 2
        assert history.call_count == 2
        assert queue.call_count == 1
        submitted = request_json(submit.calls.last.request)["prompt"]
        assert submitted["10"]["inputs"]["image"] == "arcreel/task-7-start_image.png"
        assert submitted["11"]["inputs"]["image"] == "arcreel/task-7-reference_images-1.jpg"
        assert request_json(submit.calls.last.request)["client_id"] == "arcreel-task-7"
        assert view.calls.last.request.url.params["filename"] == "final_00001.mp4"
        assert persisted == [
            {
                "task_id": "task-7",
                "job_id": "p-1",
                "provider": "custom-1",
                "endpoint": None,
                "base_url": BASE_URL,
            }
        ]

    async def test_the_version_metadata_gets_the_actual_seed_and_the_workflow_fingerprint(self, tmp_path: Path):
        """两者都只有生成过一次才知道：种子是提交那一刻现随机的，指纹是那份实发 workflow 的。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            submit = router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(200, json={"prompt_id": "p-1"})
            )
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend().generate(_request(tmp_path))

        sent = request_json(submit.calls.last.request)["prompt"]
        assert result.seed == sent["3"]["inputs"]["seed"]
        assert result.provenance == {"workflow_sha256": workflow_sha256(sent)}

    async def test_an_unbound_duration_is_forwarded_untouched(self, tmp_path: Path):
        """``frames`` 未绑定即时长不由 ArcReel 驱动：照常提交，帧数保持 workflow 字面值。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            submit = router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(200, json={"prompt_id": "p-1"})
            )
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend().generate(_request(tmp_path, duration_seconds=5))

        assert "frames" not in _definition()["bindings"]
        assert result.video_path.exists()
        assert request_json(submit.calls.last.request)["prompt"]["9"]["inputs"]["fps"] == 16

    async def test_excess_references_rejected_before_upload_or_submit(self, tmp_path: Path):
        references = [tmp_path / f"ref{i}.png" for i in range(4)]
        from lib.custom_provider.backends import CustomVideoBackend

        delegate = _backend(_with_image_bindings())
        backend = CustomVideoBackend(
            provider_id="custom-1",
            delegate=delegate,
            model=delegate.model,
            capability_overrides={"max_reference_images": 4},
        )
        gate_video_request(
            caps=resolve_video_capabilities(backend),
            provider=backend.name,
            model=backend.model,
            has_image=True,
            reference_images=references,
        )
        with capture_http() as router, pytest.raises(VideoCapabilityError) as exc:
            await backend.generate(_request(tmp_path, reference_images=references))

        assert exc.value.code == "video_reference_images_exceeded"
        assert exc.value.params["limit"] == 2
        assert exc.value.params["count"] == 4
        assert not router.calls

    async def test_a_root_level_history_entry_is_accepted(self, tmp_path: Path):
        """两种形状都得认：不同版本与代理各回一种，只认包裹那种会让另一半部署永远等不到终态。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend().generate(_request(tmp_path))

        assert result.video_path.read_bytes() == MP4_BYTES

    async def test_credentials_render_once_and_ride_every_route(self, tmp_path: Path):
        definition = _with_image_bindings()
        definition["auth"] = {"headers": {"Authorization": "Bearer {{api_key}}"}}
        assert validate_definition(definition).valid
        start = tmp_path / "first.png"
        start.write_bytes(image_bytes())

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            upload = router.post(f"{BASE_URL}/upload/image").mock(
                return_value=httpx2.Response(200, json={"name": "stored.png", "subfolder": "arcreel"})
            )
            submit = router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(200, json={"prompt_id": "p-1"})
            )
            history = router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            view = router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            await _backend(definition, api_key="k-1").generate(_request(tmp_path, start_image=start))

        for route in (upload, submit, history, view):
            assert route.calls.last.request.headers["authorization"] == "Bearer k-1"

    async def test_query_credentials_ride_every_route_too(self, tmp_path: Path):
        """按 query 传凭证的反代同样要认：拼进每一条路由的 URL，不只是头那一张表。"""
        definition = _definition(auth={"query": {"token": "{{api_key}}"}})

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            submit = router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(200, json={"prompt_id": "p-1"})
            )
            history = router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            view = router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            await _backend(definition, api_key="k-1").generate(_request(tmp_path))

        for route in (submit, history, view):
            assert route.calls.last.request.url.params["token"] == "k-1"
        assert view.calls.last.request.url.params["filename"] == "final_00001.mp4"

    @pytest.mark.parametrize("route", ["upload", "submit", "history", "view"])
    async def test_a_cross_origin_redirect_never_takes_the_credential_along(self, tmp_path: Path, route: str):
        """反代把某条路由 302 到别处时凭证不许跟过去。

        httpx2 的 follow_redirects 跨源只摘 ``Authorization``，而 auth 节允许任意头名——交给它
        自动跟随，一次指向对象存储的 ``/view`` 跳转就会把 ``X-API-Key`` 送进第三方的访问日志。
        """
        definition = _with_image_bindings()
        definition["auth"] = {"headers": {"X-API-Key": "{{api_key}}"}}
        assert validate_definition(definition).valid
        start = tmp_path / "first.png"
        start.write_bytes(image_bytes())
        elsewhere = "https://elsewhere.test"
        redirect = httpx2.Response(307, headers={"location": f"{elsewhere}/moved"})

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            moved_post = router.post(f"{elsewhere}/moved")
            moved_get = router.get(f"{elsewhere}/moved")
            upload = router.post(f"{BASE_URL}/upload/image").mock(
                return_value=redirect
                if route == "upload"
                else httpx2.Response(200, json={"name": "stored.png", "subfolder": "arcreel"})
            )
            moved_post.mock(
                return_value=httpx2.Response(200, json={"name": "stored.png", "subfolder": "arcreel"})
                if route == "upload"
                else httpx2.Response(200, json={"prompt_id": "p-1"})
            )
            router.post(f"{BASE_URL}/prompt").mock(
                return_value=redirect if route == "submit" else httpx2.Response(200, json={"prompt_id": "p-1"})
            )
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=redirect
                if route == "history"
                else httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(
                return_value=redirect if route == "view" else httpx2.Response(200, content=MP4_BYTES)
            )
            moved_get.mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
                if route == "history"
                else httpx2.Response(200, content=MP4_BYTES)
            )

            await _backend(definition, api_key="secret").generate(_request(tmp_path, start_image=start))

        followed = moved_post if route in {"upload", "submit"} else moved_get
        assert followed.call_count == 1
        assert "x-api-key" not in followed.calls.last.request.headers
        assert upload.calls.last.request.headers["x-api-key"] == "secret"

    async def test_view_redirect_to_a_link_local_address_is_not_followed(self, tmp_path: Path):
        metadata = "http://169.254.169.254/latest/"
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            view = router.get(f"{BASE_URL}/view").mock(
                return_value=httpx2.Response(302, headers={"location": metadata})
            )
            target = router.get(metadata).mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            with pytest.raises(ArtifactDestinationRejectedError):
                await _backend().generate(_request(tmp_path))

        assert view.call_count == 1
        assert target.call_count == 0

    async def test_view_body_over_the_video_limit_is_aborted(self, tmp_path: Path):
        oversized = {"Content-Length": str(VIDEO_ARTIFACT_MAX_BYTES + 1)}
        request = _request(tmp_path)
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            view = router.get(f"{BASE_URL}/view").mock(
                return_value=httpx2.Response(200, headers=oversized, content=b"")
            )

            with pytest.raises(ArtifactTooLargeError):
                await _backend().generate(request)

        assert view.call_count == 1
        assert not request.output_path.exists()

    async def test_a_same_origin_redirect_keeps_the_query_credential(self, tmp_path: Path):
        """``Location`` 整串替换查询串，凭证不补回就会在一次 ``/view`` → ``/view/`` 规范化跳转上丢掉。"""
        definition = _definition(auth={"query": {"token": "{{api_key}}"}})

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(
                return_value=httpx2.Response(302, headers={"location": f"{BASE_URL}/files/final.mp4"})
            )
            moved = router.get(f"{BASE_URL}/files/final.mp4").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            await _backend(definition, api_key="k-1").generate(_request(tmp_path))

        assert moved.calls.last.request.url.params["token"] == "k-1"

    async def test_an_empty_api_key_leaves_the_auth_section_unrendered(self, tmp_path: Path):
        """ComfyUI 原生无鉴权：发一个空的 ``Bearer `` 只会让反代以 401 拒掉本该放行的请求。"""
        definition = _definition(auth={"headers": {"Authorization": "Bearer {{api_key}}"}})

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            submit = router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(200, json={"prompt_id": "p-1"})
            )
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            await _backend(definition, api_key="").generate(_request(tmp_path))

        assert "authorization" not in submit.calls.last.request.headers


class TestFailures:
    async def test_an_upload_failure_stops_before_any_submit(self, tmp_path: Path):
        definition = _with_image_bindings()
        start = tmp_path / "first.png"
        start.write_bytes(image_bytes())

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/upload/image").mock(return_value=httpx2.Response(507, text="disk full"))
            submit = router.post(f"{BASE_URL}/prompt")

            with pytest.raises(ComfyuiError) as caught:
                await _backend(definition).generate(_request(tmp_path, start_image=start))

        assert caught.value.code == "comfyui_upload_failed"
        assert submit.call_count == 0

    @pytest.mark.parametrize("status", [200, 400])
    async def test_node_errors_fail_the_task_without_polling(self, tmp_path: Path, status: int):
        definition = _definition()
        definition["workflow"]["3"]["_meta"]["title"] = "采样器"
        node_errors = {
            "3": {"class_type": "KSampler", "errors": [{"message": "value 4096 out of range"}]},
            "4": {"class_type": "CheckpointLoaderSimple", "errors": [{"message": "model not found"}]},
        }

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(status, json={"prompt_id": "p-1", "node_errors": node_errors})
            )
            history = router.get(f"{BASE_URL}/history/p-1")

            with pytest.raises(ComfyuiError) as caught:
                await _backend(definition).generate(_request(tmp_path))

        assert caught.value.code == "comfyui_node_errors"
        assert caught.value.params == {"nodes": 2, "summary": "采样器: value 4096 out of range"}
        assert caught.value.status_code == status
        assert caught.value.node_type == "KSampler"
        assert caught.value.exception_type is None
        assert history.call_count == 0
        assert persisted == []

    async def test_validation_exception_preserves_types_and_redacts_structured_message(self, tmp_path: Path):
        error = {
            "message": {"reason": "invalid model", "password": ["private-value"]},
            "extra_info": {"exception_type": "ValueError"},
        }
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(
                return_value=httpx2.Response(400, json={"node_errors": {"4": {"errors": [error]}}})
            )
            with pytest.raises(ComfyuiError) as caught:
                await _backend().generate(_request(tmp_path))

        assert "invalid model" in caught.value.params["summary"]
        assert "private-value" not in caught.value.params["summary"]
        assert caught.value.node_type == "CheckpointLoaderSimple"
        assert caught.value.exception_type == "ValueError"

    async def test_a_failed_job_id_persistence_stops_before_polling(self, tmp_path: Path):
        """job_id 没落库就进轮询，进程一重启这笔已在跑的任务就再也找不回来。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids(fail=RuntimeError("db is down")):
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            history = router.get(f"{BASE_URL}/history/p-1")

            with pytest.raises(RuntimeError, match="db is down"):
                await _backend().generate(_request(tmp_path))

        assert history.call_count == 0

    async def test_webm_bytes_under_an_mp4_name_are_refused_and_nothing_is_left_on_disk(self, tmp_path: Path):
        """扩展名只是 history 里的一个字符串：保存节点可以把别的容器写进 ``.mp4`` 的名字。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=b"\x1a\x45\xdf\xa3webm"))

            with pytest.raises(ComfyuiError) as caught:
                await _backend().generate(_request(tmp_path))

        assert caught.value.code == "comfyui_output_container_mismatch"
        assert caught.value.params == {"filename": "final_00001.mp4", "media_type": "video"}
        assert not (tmp_path / "out.mp4").exists()
        rendered = render_failure(
            encode_task_failure_message(caught.value), make_translator("zh"), make_display_names("zh")
        )
        assert ".m4v / .mov / .mp4" in rendered


class TestJobLost:
    """history 一直空着的时候，这次执行到底还在不在这台机器上。"""

    async def test_an_id_in_neither_queue_is_reported_lost(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            history = router.get(f"{BASE_URL}/history/p-1").mock(return_value=httpx2.Response(200, json={}))
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue(running=["other"])))

            with pytest.raises(ComfyuiError) as caught:
                await _backend().generate(_request(tmp_path))

        assert caught.value.code == "comfyui_job_lost"
        assert caught.value.params == {"prompt_id": "p-1"}
        assert history.call_count == 2

    @pytest.mark.parametrize("lane", ["running", "pending"])
    async def test_an_id_still_on_the_queue_keeps_polling(self, tmp_path: Path, lane: str):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                side_effect=[
                    httpx2.Response(200, json={}),
                    httpx2.Response(200, json=_history({"9": _video_output()})),
                ]
            )
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue(**{lane: ["p-1"]})))
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend().generate(_request(tmp_path))

        assert result.video_path.read_bytes() == MP4_BYTES

    async def test_a_run_that_finished_between_the_two_requests_is_not_lost(self, tmp_path: Path):
        """队列与 history 是两次独立请求：执行恰好在两次之间走完时它两边都不在。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                side_effect=[
                    httpx2.Response(200, json={}),
                    httpx2.Response(200, json=_history({"9": _video_output()})),
                ]
            )
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue()))
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend().generate(_request(tmp_path))

        assert result.video_path.read_bytes() == MP4_BYTES

    async def test_a_broken_queue_route_never_fails_a_healthy_run(self, tmp_path: Path):
        """只挡掉 ``/queue`` 的反向代理：任务本身的地址好着，别拿辅助判据把出片中的执行判死。"""
        rounds = itertools.count()

        def _history_route(_request: httpx2.Request) -> httpx2.Response:
            if next(rounds) < VIDEO_POLL_MAX_CONSECUTIVE_FAILURES:
                return httpx2.Response(200, json={})
            return httpx2.Response(200, json=_history({"9": _video_output()}))

        with capture_http() as router, bounded_poll_clock(step=1.0), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(side_effect=_history_route)
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(503, text="bad gateway"))
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend().generate(_request(tmp_path))

        assert result.video_path.read_bytes() == MP4_BYTES

    async def test_an_unreadable_queue_never_declares_a_loss(self, tmp_path: Path):
        """代理重启期回一页 HTML：读不出这张表不等于队列是空的。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                side_effect=[
                    httpx2.Response(200, json={}),
                    httpx2.Response(200, json=_history({"9": _video_output()})),
                ]
            )
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, html="<html>502</html>"))
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend().generate(_request(tmp_path))

        assert result.video_path.read_bytes() == MP4_BYTES

    async def test_a_json_body_without_the_two_lists_is_unreadable_too(self, tmp_path: Path):
        """代理重启期回 ``{"error": "restarting"}``：解得出 JSON 不代表读得到队列。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(
                side_effect=[
                    httpx2.Response(200, json={}),
                    httpx2.Response(200, json={}),
                    httpx2.Response(200, json=_history({"9": _video_output()})),
                ]
            )
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json={"error": "restarting"}))
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend().generate(_request(tmp_path))

        assert result.video_path.read_bytes() == MP4_BYTES


class TestResume:
    """``provider_job_id`` 就是 ``prompt_id``：接续的是同一次执行，不重传也不重提交。"""

    @pytest.mark.parametrize("frozen_audio", [None, True, False])
    async def test_a_resume_goes_straight_to_polling(self, tmp_path: Path, frozen_audio):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            upload = router.post(f"{BASE_URL}/upload/image")
            submit = router.post(f"{BASE_URL}/prompt")
            router.get(f"{BASE_URL}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            router.get(f"{BASE_URL}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            caps = (
                VideoCapabilities(audio_track=VideoAudioMode.ALWAYS_ON if frozen_audio else VideoAudioMode.ALWAYS_OFF)
                if frozen_audio is not None
                else None
            )
            result = await _backend(_with_image_bindings()).resume_video(
                "p-1", _request(tmp_path, video_capabilities=caps)
            )

        assert result.video_path.read_bytes() == MP4_BYTES
        assert result.task_id == "p-1"
        assert result.generate_audio is (frozen_audio or False)
        assert upload.call_count == 0
        assert submit.call_count == 0
        assert persisted == []

    async def test_a_resume_polls_the_host_the_job_was_submitted_to(self, tmp_path: Path):
        """供应商的 base_url 可以在提交之后被改，而这一笔活在原来那台 ComfyUI 上。

        照当前域名去问，问的是另一台机器，它答「没有这个 prompt_id」——一次仍在出片的执行会被
        判成丢失，用户的显卡还在为它转。
        """
        submitted = "https://old-comfy.test"
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            current = router.get(f"{BASE_URL}/history/p-1")
            router.get(f"{submitted}/history/p-1").mock(
                return_value=httpx2.Response(200, json=_history({"9": _video_output()}))
            )
            view = router.get(f"{submitted}/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))

            result = await _backend().resume_video("p-1", _request(tmp_path, submitted_base_url=submitted))

        assert result.video_path.read_bytes() == MP4_BYTES
        assert current.call_count == 0
        assert view.call_count == 1

    async def test_a_lost_job_on_resume_becomes_resume_expired(self, tmp_path: Path):
        """续跑期的丢失归 resume_expired：worker 据此标失败并结算那条 pending 的调用行。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.get(f"{BASE_URL}/history/p-1").mock(return_value=httpx2.Response(200, json={}))
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue()))

            with pytest.raises(ResumeExpiredError) as caught:
                await _backend().resume_video("p-1", _request(tmp_path))

        assert caught.value.job_id == "p-1"


class TestStoppingTheRemote:
    """本地这一侧被取消或等超时的时候，别把一个没人要的执行扔在用户的显卡上。"""

    @staticmethod
    def _polling_cancelled(router: Any) -> None:
        router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
        router.get(f"{BASE_URL}/history/p-1").mock(side_effect=_cancel_here)

    @staticmethod
    def _version(router: Any, version: str | None) -> None:
        body = {"system": {"comfyui_version": version}} if version is not None else {"system": {}}
        router.get(f"{BASE_URL}/system_stats").mock(return_value=httpx2.Response(200, json=body))

    async def test_a_new_enough_server_gets_one_cancel_call(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            self._polling_cancelled(router)
            self._version(router, "0.26.0")
            cancel = router.post(f"{BASE_URL}/api/jobs/p-1/cancel").mock(return_value=httpx2.Response(200, json={}))
            queue = router.get(f"{BASE_URL}/queue")

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert cancel.call_count == 1
        assert queue.call_count == 0

    async def test_an_older_server_deletes_a_pending_entry(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            self._polling_cancelled(router)
            self._version(router, "0.25.14")
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue(pending=["p-1"])))
            drop = router.post(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json={}))
            interrupt = router.post(f"{BASE_URL}/interrupt")

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert request_json(only_request(drop)) == {"delete": ["p-1"]}
        assert interrupt.call_count == 0

    async def test_an_older_server_interrupts_a_running_entry(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            self._polling_cancelled(router)
            self._version(router, "0.25.14")
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue(running=["p-1"])))
            drop = router.post(f"{BASE_URL}/queue")
            interrupt = router.post(f"{BASE_URL}/interrupt").mock(return_value=httpx2.Response(200, json={}))

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert interrupt.call_count == 1
        assert drop.call_count == 0

    async def test_someone_elses_run_is_never_interrupted(self, tmp_path: Path):
        """``/interrupt`` 打断的是「当前正在执行的那一个」、不认 id。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            self._polling_cancelled(router)
            self._version(router, "0.25.14")
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue(running=["other"])))
            drop = router.post(f"{BASE_URL}/queue")
            interrupt = router.post(f"{BASE_URL}/interrupt")

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert interrupt.call_count == 0
        assert drop.call_count == 0

    async def test_an_unreadable_version_takes_the_older_path(self, tmp_path: Path):
        """老版本与部分代理不回这一字段；据此走新路会打在一个 404 上、什么都没停掉。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            self._polling_cancelled(router)
            router.get(f"{BASE_URL}/system_stats").mock(return_value=httpx2.Response(500, text="boom"))
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue(pending=["p-1"])))
            drop = router.post(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json={}))

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert drop.call_count == 1

    async def test_a_failed_stop_leaves_the_local_outcome_alone(self, tmp_path: Path):
        """叫停是 best-effort：远端拒了只记日志，抛出去的仍是取消本身。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            self._polling_cancelled(router)
            self._version(router, "0.26.1")
            cancel = router.post(f"{BASE_URL}/api/jobs/p-1/cancel").mock(return_value=httpx2.Response(500, text="boom"))

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert cancel.call_count == 1

    async def test_the_remote_is_stopped_before_a_timeout_surfaces(self, tmp_path: Path):
        """全局超时同样叫停：跑到一半没人要的执行照样占着卡。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get(f"{BASE_URL}/history/p-1").mock(return_value=httpx2.Response(200, json={}))
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue(running=["p-1"])))
            self._version(router, "0.26.0")
            cancel = router.post(f"{BASE_URL}/api/jobs/p-1/cancel").mock(return_value=httpx2.Response(200, json={}))

            with pytest.raises(TimeoutError):
                await _backend().generate(_request(tmp_path, poll_timeout_seconds=60))

        assert cancel.call_count == 1

    async def test_nothing_is_stopped_when_the_job_was_never_submitted(self, tmp_path: Path):
        """提交之前没有 prompt_id 可停，也没有任何执行在跑。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            router.post(f"{BASE_URL}/prompt").mock(side_effect=_cancel_here)
            stats = router.get(f"{BASE_URL}/system_stats")

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert stats.call_count == 0

    async def test_a_missing_version_field_takes_the_older_path(self, tmp_path: Path):
        """``/system_stats`` 可达但不回版本号：与读不到同一处置。"""
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids():
            self._polling_cancelled(router)
            self._version(router, None)
            router.get(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json=_queue(pending=["p-1"])))
            drop = router.post(f"{BASE_URL}/queue").mock(return_value=httpx2.Response(200, json={}))

            with pytest.raises(asyncio.CancelledError):
                await _backend().generate(_request(tmp_path))

        assert drop.call_count == 1


async def test_unbound_frame_is_rejected_before_upload_or_submit(tmp_path):
    frame = tmp_path / "frame.png"
    frame.write_bytes(image_bytes())
    with capture_http() as router, pytest.raises(VideoCapabilityError) as error:
        await _backend().generate(_request(tmp_path, start_image=frame))
    assert error.value.code == "video_first_frame_unsupported"
    assert not router.calls
