"""ArkVideoBackend 单元测试。"""

import asyncio
import json

import httpx2
import pytest

from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.ark_shared import ARK_BASE_URL
from lib.backends.http_status_errors import ProviderRejectedError
from lib.backends.video_backends.ark import (
    SEEDANCE_BACKENDS,
    ArkVideoBackend,
    Seedance1VideoBackend,
    Seedance2VideoBackend,
    Seedance25VideoBackend,
)
from tests.factories import image_bytes
from tests.fakes import (
    ark_video_routes,
    blocking_file_read_gate,
    bounded_poll_clock,
    captured_provider_job_ids,
)
from tests.http_capture import capture_http, only_request, request_json

_SEEDANCE_1_5_PRO = "doubao-seedance-1-5-pro-251215"


_TASKS = f"{ARK_BASE_URL}/contents/generations/tasks"


@pytest.fixture
def ark_backend():
    return Seedance1VideoBackend(api_key="test-ark-key", model=_SEEDANCE_1_5_PRO)


@pytest.fixture
def router():
    with capture_http() as routes:
        yield routes


async def _created_params(
    backend_class: type[ArkVideoBackend], model: str, tmp_path, *, base_url: str | None = None, **request_fields
) -> dict:
    """通过公开 generate() 走完真实 HTTP 提交并捕获出站创建任务 JSON 参数。"""
    backend = backend_class(api_key="test", model=model, base_url=base_url)
    tasks_url = (base_url or ARK_BASE_URL).rstrip("/") + "/contents/generations/tasks"
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(tasks_url).respond(200, json={"id": "job"})
        router.get(tasks_url + "/job").respond(200, json=_ark_task_json("job"))
        router.get(_ARK_VIDEO_URL).respond(200, content=b"mp4")
        await backend.generate(VideoGenerationRequest(prompt="x", output_path=tmp_path / "o.mp4", **request_fields))
    return request_json(only_request(submit))


class TestArkGenerate:
    async def test_start_image_encoding_keeps_event_loop_running(self, ark_backend, tmp_path, monkeypatch, router):
        """首帧 base64 编码要读整张图，必须卸载到线程，否则事件循环被读堵住。"""
        output = tmp_path / "out.mp4"
        frame = tmp_path / "scene_E1S01.png"
        frame.write_bytes(image_bytes())

        submit = ark_video_routes(router, "cgt-i2v-gate", "https://cdn.example.com/video-gate.mp4", tokens=1)
        router.get("https://cdn.example.com/video-gate.mp4").respond(200, content=b"fake-mp4-data")

        request = VideoGenerationRequest(
            prompt="girl opens eyes",
            output_path=output,
            start_image=frame,
        )
        with blocking_file_read_gate(monkeypatch, frame) as gate:
            task = asyncio.create_task(ark_backend.generate(request))
            await gate.wait_until_read_started()
            gate.release()
            result = await task
            gate.assert_read_was_offloaded()

        assert result.provider == "ark"
        content_arg = request_json(only_request(submit))["content"]
        assert content_arg[1]["image_url"]["url"].startswith("data:image/png;base64,")

    async def test_first_last_frame_role_fields(self, ark_backend, tmp_path, router):
        """首尾帧：start_image/end_image 必须分别带 role=first_frame / role=last_frame，
        image_url 对象不带 position，位置由 role 表达。"""
        output = tmp_path / "out.mp4"
        first = tmp_path / "first.png"
        first.write_bytes(image_bytes())
        last = tmp_path / "last.png"
        last.write_bytes(image_bytes(1))

        submit = ark_video_routes(router, "cgt-fl-test", "https://cdn.example.com/video.mp4")
        router.get("https://cdn.example.com/video.mp4").respond(200, content=b"fake-mp4-data")

        request = VideoGenerationRequest(
            prompt="morph",
            output_path=output,
            start_image=first,
            end_image=last,
        )
        await ark_backend.generate(request)

        create_kwargs = request_json(only_request(submit))
        content_arg = create_kwargs["content"]
        image_items = [c for c in content_arg if c["type"] == "image_url"]
        assert len(image_items) == 2
        assert image_items[0]["role"] == "first_frame"
        assert image_items[1]["role"] == "last_frame"
        assert "position" not in image_items[1]["image_url"]

    async def test_reference_images_role(self, ark_backend, tmp_path, router):
        """参考图：每张 reference_images 必须带 role=reference_image（Ark 多图触发条件）。"""
        output = tmp_path / "out.mp4"
        ref1 = tmp_path / "ref1.jpg"
        ref1.write_bytes(image_bytes())
        ref2 = tmp_path / "ref2.jpg"
        ref2.write_bytes(image_bytes(1))

        submit = ark_video_routes(router, "cgt-refs-test", "https://cdn.example.com/video.mp4")
        router.get("https://cdn.example.com/video.mp4").respond(200, content=b"fake-mp4-data")

        request = VideoGenerationRequest(
            prompt="[图1] 与 [图2] 对话",
            output_path=output,
            reference_images=[ref1, ref2],
        )
        await ark_backend.generate(request)

        create_kwargs = request_json(only_request(submit))
        content_arg = create_kwargs["content"]
        image_items = [c for c in content_arg if c["type"] == "image_url"]
        assert len(image_items) == 2
        assert all(item["role"] == "reference_image" for item in image_items)

    async def test_missing_end_image_fails_loud(self, ark_backend, tmp_path, router):
        """尾帧文件不存在时中止提交：静默跳过会照常计费并产出没有尾帧的成片。"""
        submit = router.post(_TASKS)

        request = VideoGenerationRequest(
            prompt="morph",
            output_path=tmp_path / "out.mp4",
            end_image=tmp_path / "gone.png",
        )
        with pytest.raises(VideoCapabilityError) as exc:
            await ark_backend.generate(request)
        assert exc.value.code == "video_end_image_unreadable"
        assert not submit.called

    async def test_missing_reference_image_fails_loud(self, ark_backend, tmp_path, router):
        """参考图缺失时中止提交，理由同尾帧：少一张仍会出片，成片却与意图不符。"""
        present = tmp_path / "ref1.jpg"
        present.write_bytes(image_bytes())
        submit = router.post(_TASKS)

        request = VideoGenerationRequest(
            prompt="[图1] 与 [图2] 对话",
            output_path=tmp_path / "out.mp4",
            reference_images=[present, tmp_path / "gone.jpg"],
        )
        with pytest.raises(VideoCapabilityError) as exc:
            await ark_backend.generate(request)
        assert exc.value.code == "video_reference_images_unreadable"
        assert not submit.called

    async def test_text_to_video(self, ark_backend, tmp_path, router):
        """文生视频：无 start_image。"""
        output = tmp_path / "out.mp4"

        submit = ark_video_routes(
            router, "cgt-20250101-test", "https://cdn.example.com/video.mp4", seed=58944, tokens=246840
        )
        router.get("https://cdn.example.com/video.mp4").respond(200, content=b"fake-mp4-data")

        request = VideoGenerationRequest(
            prompt="a flower field",
            output_path=output,
            duration_seconds=5,
        )
        result = await ark_backend.generate(request)

        assert request_json(only_request(submit))["content"] == [{"type": "text", "text": "a flower field"}]
        assert isinstance(result, VideoGenerationResult)
        assert result.provider == "ark"
        assert result.model == "doubao-seedance-1-5-pro-251215"
        assert result.seed == 58944
        assert result.usage_tokens == 246840
        assert result.task_id == "cgt-20250101-test"


class TestArkRetryBehavior:
    """测试任务创建与轮询的重试分离行为。"""

    async def test_poll_transient_error_retries_without_recreating_task(self, ark_backend, tmp_path, router):
        """轮询阶段瞬态错误应重试轮询，而不是重新创建任务。"""
        output = tmp_path / "out.mp4"

        submit = router.post(_TASKS).respond(200, json={"id": "cgt-retry-test"})

        poll = router.get(_TASKS + "/cgt-retry-test").mock(
            side_effect=[
                httpx2.ConnectError("connection reset"),
                httpx2.Response(200, json=_ark_task_json("cgt-retry-test")),
            ]
        )
        router.get(_ARK_VIDEO_URL).respond(200, content=b"video")

        request = VideoGenerationRequest(prompt="test", output_path=output)
        with bounded_poll_clock():
            result = await ark_backend.generate(request)

        assert result.task_id == "cgt-retry-test"
        assert submit.call_count == 1
        assert poll.call_count == 2

    async def test_create_retries_on_transient_error(self, ark_backend, tmp_path, router):
        """任务创建阶段确定未送达的建连错误应由共享提交重试机制重试。"""
        output = tmp_path / "out.mp4"

        submit = router.post(_TASKS).mock(
            side_effect=[
                httpx2.ConnectError("connection refused"),
                httpx2.Response(200, json={"id": "cgt-create-retry"}),
            ]
        )

        router.get(_TASKS + "/cgt-create-retry").respond(
            200, json={"status": "succeeded", "content": {"video_url": "https://cdn.example.com/video.mp4"}}
        )
        router.get("https://cdn.example.com/video.mp4").respond(200, content=b"fake-mp4-data")

        request = VideoGenerationRequest(prompt="test", output_path=output)
        with bounded_poll_clock():
            result = await ark_backend.generate(request)

        assert result.task_id == "cgt-create-retry"
        assert submit.call_count == 2

    async def test_video_not_ready_retries_only_the_download(self, ark_backend, router, tmp_path):
        url = "https://cdn.example.com/video.mp4"
        submit = ark_video_routes(router, "job", url)
        download = router.get(url).mock(
            side_effect=[
                httpx2.Response(400, json={"error": "video_not_ready"}),
                httpx2.Response(200, content=b"ready"),
            ]
        )
        with bounded_poll_clock():
            result = await ark_backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "v.mp4"))
        assert result.video_path.read_bytes() == b"ready"
        assert submit.call_count == 1
        assert download.call_count == 2

    async def test_poll_non_retryable_error_propagates(self, ark_backend, tmp_path, router):
        """轮询阶段不可重试的错误应直接抛出。"""
        output = tmp_path / "out.mp4"

        submit = router.post(_TASKS).respond(200, json={"id": "cgt-no-retry"})

        poll = router.get(_TASKS + "/cgt-no-retry").respond(200, content=b"invalid JSON")

        request = VideoGenerationRequest(prompt="test", output_path=output)
        with pytest.raises(json.JSONDecodeError), bounded_poll_clock():
            await ark_backend.generate(request)

        assert submit.call_count == 1
        assert poll.call_count == 1


class TestArkPollBudget:
    async def test_uses_request_poll_timeout(self, ark_backend, tmp_path, router):
        from lib.infra.retry import bind_clock

        class _StepClock:
            def __init__(self) -> None:
                self.now = 0.0

            def monotonic(self) -> float:
                return self.now

            async def sleep(self, delay: float) -> None:
                self.now += delay

        clock = _StepClock()
        router.post(_TASKS).respond(200, json={"id": "task-1"})
        router.get(_TASKS + "/task-1").respond(200, json={"status": "running"})

        request = VideoGenerationRequest(
            prompt="p",
            output_path=tmp_path / "out.mp4",
            duration_seconds=30,
            service_tier="flex",
            poll_timeout_seconds=7200,
        )
        with bind_clock(clock), pytest.raises(TimeoutError):
            await ark_backend.generate(request)
        assert clock.now == request.poll_timeout_seconds


_RELAY_A = "https://relay-a.example.com/api/v3"
_RELAY_B = "https://relay-b.example.com/api/v3"
_ARK_VIDEO_URL = "https://cdn.example.com/relay.mp4"


def _ark_task_json(task_id: str) -> dict:
    return {
        "id": task_id,
        "model": _SEEDANCE_1_5_PRO,
        "status": "succeeded",
        "content": {"video_url": _ARK_VIDEO_URL},
        "usage": {"completion_tokens": 10, "total_tokens": 10},
        "seed": 7,
        "created_at": 1,
        "updated_at": 2,
    }


class TestArkSubmittedBaseUrlReplay:
    """挂在自定义供应商下的 Ark 协议：提交时落下实际请求域名，续跑按该域名轮询。"""

    async def test_generate_persists_request_base_url(self, tmp_path):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx2.Response(200, json={"id": "cgt-a"})
            )
            router.get(f"{_RELAY_A}/contents/generations/tasks/cgt-a").mock(
                return_value=httpx2.Response(200, json=_ark_task_json("cgt-a"))
            )
            router.get(_ARK_VIDEO_URL).mock(return_value=httpx2.Response(200, content=b"mp4"))

            await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=f"{_RELAY_A}/").generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", task_id="db-task-a")
            )

        assert [(r["job_id"], r["base_url"]) for r in persisted] == [("cgt-a", _RELAY_A)]

    async def test_resume_polls_submitted_base_url_after_config_change(self, tmp_path):
        with capture_http() as router, bounded_poll_clock():
            submitted = router.get(f"{_RELAY_A}/contents/generations/tasks/cgt-a").mock(
                return_value=httpx2.Response(200, json=_ark_task_json("cgt-a"))
            )
            current = router.get(url__regex=r"^https://relay-b\.example\.com/").mock(
                return_value=httpx2.Response(404, json={"error": {"code": "ResourceNotFound", "message": "not found"}})
            )
            router.get(_ARK_VIDEO_URL).mock(return_value=httpx2.Response(200, content=b"resumed"))

            result = await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_B).resume_video(
                "cgt-a",
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", submitted_base_url=_RELAY_A),
            )

            assert only_request(submitted).headers["Authorization"] == "Bearer k"
            assert current.call_count == 0

        assert result.task_id == "cgt-a"
        assert (tmp_path / "o.mp4").read_bytes() == b"resumed"


class TestArkResumeExpiryClassification:
    """用 404 / TaskNotFound / expired 判定任务过期；普通业务 not found 文本不误判为过期。"""

    @pytest.mark.parametrize(
        ("status", "body"),
        [
            (404, {}),
            (400, {"error": {"code": "TaskNotFound"}}),
            (400, {"error": {"message": "task expired"}}),
            (200, {"status": "expired"}),
            (200, {"status": "failed", "error": "task_not_found: invalid id"}),
        ],
    )
    async def test_resume_expired_without_resubmitting(self, ark_backend, router, tmp_path, status, body):
        poll = router.get(_TASKS + "/old-job").respond(status, json=body)
        with pytest.raises(ResumeExpiredError):
            await ark_backend.resume_video(
                "old-job", VideoGenerationRequest(prompt="p", output_path=tmp_path / "v.mp4")
            )
        assert only_request(poll).headers["Authorization"] == "Bearer test-ark-key"

    @pytest.mark.parametrize(
        ("status", "body", "exc_type"),
        [
            (
                400,
                {"error": {"code": "InvalidParameter", "message": "reference image not found in storage"}},
                httpx2.HTTPStatusError,
            ),
            (200, {"status": "failed", "error": "content_moderation_rejected"}, RuntimeError),
        ],
    )
    async def test_business_not_found_message_is_not_classified_as_resume_expired(
        self, ark_backend, router, tmp_path, status, body, exc_type
    ):
        router.get(_TASKS + "/live-job").respond(status, json=body)
        with pytest.raises(exc_type) as ei:
            await ark_backend.resume_video(
                "live-job", VideoGenerationRequest(prompt="p", output_path=tmp_path / "v.mp4")
            )
        assert not isinstance(ei.value, ResumeExpiredError)


class TestArkSubmitRetryBoundary:
    """Ark 视频创建提交边界：验证实际出站 POST 次数。"""

    @pytest.mark.parametrize("status", [502, 504])
    async def test_gateway_status_retries_single_layer_budget_without_sdk_stacking(self, tmp_path, status: int):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx2.Response(status, text="bad gateway")
            )

            with pytest.raises(httpx2.HTTPStatusError):
                await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
                )

        assert create.call_count == 3

    @pytest.mark.parametrize(
        "transport_exc",
        [httpx2.ReadTimeout("read timed out"), httpx2.RemoteProtocolError("server disconnected")],
        ids=["read-timeout", "remote-disconnect"],
    )
    async def test_transport_error_retries_single_layer_budget(self, tmp_path, transport_exc: Exception):
        from lib.billing.call_failure import CallErrorCode, classify_call_failure

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(side_effect=transport_exc)

            with pytest.raises(type(transport_exc)) as ei:
                await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
                )

        assert create.call_count == 3
        if isinstance(transport_exc, httpx2.ReadTimeout):
            assert classify_call_failure(ei.value).error_code == CallErrorCode.TIMEOUT

    @pytest.mark.parametrize(
        "first_failure",
        [
            httpx2.ConnectError("refused"),
            httpx2.ConnectTimeout("connect timed out"),
            httpx2.ReadTimeout("read timed out"),
            httpx2.Response(408, text="timeout"),
            httpx2.Response(409, text="conflict"),
            httpx2.Response(429, text="rate limited"),
            httpx2.Response(500, text="internal"),
            httpx2.Response(502, text="bad gateway"),
            httpx2.Response(503, text="unavailable"),
            httpx2.Response(504, text="gateway timeout"),
        ],
        ids=["connect-error", "connect-timeout", "read-timeout", "408", "409", "429", "500", "502", "503", "504"],
    )
    async def test_retryable_submit_errors_retry_and_succeed(self, tmp_path, first_failure):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                side_effect=[first_failure, httpx2.Response(200, json={"id": "cgt-ok"})]
            )
            router.get(f"{_RELAY_A}/contents/generations/tasks/cgt-ok").mock(
                return_value=httpx2.Response(200, json=_ark_task_json("cgt-ok"))
            )
            router.get(_ARK_VIDEO_URL).mock(return_value=httpx2.Response(200, content=b"mp4"))

            result = await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
            )

        assert create.call_count == 2
        assert result.task_id == "cgt-ok"
        assert (tmp_path / "o.mp4").read_bytes() == b"mp4"

    async def test_retryable_submit_exhausts_single_layer_budget_without_sdk_stacking(self, tmp_path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx2.Response(503, text="unavailable")
            )

            with pytest.raises(httpx2.HTTPStatusError):
                await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
                )

        assert create.call_count == 3

    @pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
    async def test_deterministic_4xx_sends_single_post(self, tmp_path, status: int):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx2.Response(status, json={"error": {"code": "Invalid", "message": "rejected"}})
            )

            with pytest.raises(ProviderRejectedError) as ei:
                await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
                )

        assert create.call_count == 1
        assert ei.value.response.status_code == status

    async def test_poll_still_retries_gateway_and_read_timeout_without_recreating(self, tmp_path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(
                return_value=httpx2.Response(200, json={"id": "cgt-poll"})
            )
            poll = router.get(f"{_RELAY_A}/contents/generations/tasks/cgt-poll").mock(
                side_effect=[
                    httpx2.Response(502, text="bad gateway"),
                    httpx2.ReadTimeout("poll timeout"),
                    httpx2.Response(200, json=_ark_task_json("cgt-poll")),
                ]
            )
            router.get(_ARK_VIDEO_URL).mock(return_value=httpx2.Response(200, content=b"mp4"))

            result = await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4")
            )

        assert create.call_count == 1
        assert poll.call_count == 3
        assert result.task_id == "cgt-poll"

    @pytest.mark.parametrize(
        ("response", "exc_match"),
        [
            (httpx2.Response(200, text="not-json"), r"Expecting value"),
            (httpx2.Response(200, json=["not", "a", "dict"]), r"缺少任务 ID"),
            (httpx2.Response(200, json={"id": ""}), r"缺少任务 ID"),
        ],
    )
    async def test_2xx_parse_failure_broadcasts_resubmit_unsafe_and_raises_value_error(
        self, tmp_path, response: httpx2.Response, exc_match: str
    ):
        unsafe_calls = 0

        def _mark_unsafe() -> None:
            nonlocal unsafe_calls
            unsafe_calls += 1

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/contents/generations/tasks").mock(return_value=response)
            with pytest.raises(ValueError, match=exc_match):
                await Seedance1VideoBackend(api_key="k", model=_SEEDANCE_1_5_PRO, base_url=_RELAY_A).generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.mp4",
                        on_provider_resubmit_unsafe=_mark_unsafe,
                    )
                )

        assert create.call_count == 1
        assert unsafe_calls == 1


class TestArkReferenceAudio:
    """Seedance 2.0 reference audio ordering and omitted empty input."""

    @staticmethod
    def _seedance_2_backend():
        return Seedance2VideoBackend(api_key="test", model="doubao-seedance-2-0-260128")

    async def test_reference_audio_sent_as_audio_url_entries(self, tmp_path, router):
        ark_backend = self._seedance_2_backend()
        first_audio = tmp_path / "a.mp3"
        first_audio.write_bytes(b"id3-first")
        second_audio = tmp_path / "b.wav"
        second_audio.write_bytes(b"riff-second")
        ref = tmp_path / "r.png"
        ref.write_bytes(image_bytes())

        submit = ark_video_routes(router, "job", _ARK_VIDEO_URL)
        router.get(_ARK_VIDEO_URL).respond(200, content=b"mp4")

        request = VideoGenerationRequest(
            prompt="两人对话",
            output_path=tmp_path / "out.mp4",
            reference_images=[ref],
            reference_audio_files=[first_audio, second_audio],
        )
        await ark_backend.generate(request)

        content = request_json(only_request(submit))["content"]
        audio_items = [c for c in content if c["type"] == "audio_url"]
        assert len(audio_items) == 2
        assert [c["role"] for c in audio_items] == ["reference_audio", "reference_audio"]
        assert audio_items[0]["audio_url"]["url"].startswith("data:audio/mp3;base64,")
        assert audio_items[1]["audio_url"]["url"].startswith("data:audio/wav;base64,")

    async def test_no_audio_entries_when_request_has_none(self, tmp_path, router):
        ark_backend = self._seedance_2_backend()
        ref = tmp_path / "r.png"
        ref.write_bytes(image_bytes())
        submit = ark_video_routes(router, "job", _ARK_VIDEO_URL)
        router.get(_ARK_VIDEO_URL).respond(200, content=b"mp4")

        await ark_backend.generate(
            VideoGenerationRequest(prompt="x", output_path=tmp_path / "o.mp4", reference_images=[ref])
        )

        content = request_json(only_request(submit))["content"]
        assert not [c for c in content if c["type"] == "audio_url"]


class TestArkServiceTierParam:
    """service_tier 只在 Seedance 1.x 端点上发送：2.0 在参考生视频下以 400 拒绝该参数，2.5 按同代口径不带。"""

    @pytest.mark.parametrize(
        ("backend", "sends_tier"),
        [(Seedance1VideoBackend, True), (Seedance2VideoBackend, False), (Seedance25VideoBackend, False)],
    )
    async def test_service_tier_follows_the_endpoint(self, tmp_path, backend: type[ArkVideoBackend], sends_tier: bool):
        """不透明模型 ID 也按端点决定，请求里仍是原模型 ID。"""
        params = await _created_params(backend, "ep-20261103-opaque", tmp_path, service_tier="flex")

        assert params["model"] == "ep-20261103-opaque"
        assert (params.get("service_tier") == "flex") is sends_tier
        assert ("service_tier" in params) is sends_tier

    @pytest.mark.parametrize("backend", list(SEEDANCE_BACKENDS.values()))
    async def test_model_name_does_not_change_request_or_metering(self, tmp_path, backend: type[ArkVideoBackend]):
        """同一端点下换型号名（含写着别的代际的名字），请求与计量都不变：代际只由端点决定。"""
        fields = {"service_tier": "flex", "resolution": "720p", "aspect_ratio": "16:9", "duration_seconds": 5}
        names = ("doubao-seedance-1-5-pro-251215", "doubao-seedance-2-0-260128", "dreamina-seedance-2-5-x", "ep-opaque")
        requests = [await _created_params(backend, name, tmp_path, **fields) for name in names]
        for params in requests:
            params.pop("model")
        assert all(params == requests[0] for params in requests)

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "o.mp4", **fields)
        usages = [backend.metered_usage(name, request) for name in names]
        assert all(usage == usages[0] for usage in usages)

    @pytest.mark.parametrize("resolution", ["4k", "4K"])
    async def test_seedance_2_5_4k_request_serialization(self, tmp_path, resolution: str):
        params = await _created_params(
            Seedance25VideoBackend,
            "doubao-seedance-2-5-260628",
            tmp_path,
            resolution=resolution,
            aspect_ratio="16:9",
            duration_seconds=5,
            service_tier="default",
        )

        assert params["model"] == "doubao-seedance-2-5-260628"
        assert params["resolution"] == "4k"
        assert params["ratio"] == "16:9"
        assert params["duration"] == 5
        assert "service_tier" not in params

    @pytest.mark.parametrize("resolution", [None, "720p"])
    async def test_resolution_sent_only_when_specified(self, tmp_path, resolution):
        params = await _created_params(
            Seedance2VideoBackend,
            "ep-test",
            tmp_path,
            base_url="https://ark.test/api/v3",
            aspect_ratio="9:16",
            duration_seconds=5,
            resolution=resolution,
        )
        assert params["ratio"] == "9:16"
        assert params["duration"] == 5
        if resolution is None:
            assert "resolution" not in params
        else:
            assert params["resolution"] == resolution
