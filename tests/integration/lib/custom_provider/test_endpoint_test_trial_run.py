"""测试连接：真发一次生成、记账、写盘、TTL 与取消。

出站一律走 capture_http()，记账走真实 ``Ledger`` + 内存库——本票的判据是「跑的是生产那条路」，用替身
顶掉 backend 或账本就把这条判据换成了「替身被调用过」。
"""

import asyncio
import base64
import json
import os
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker

from arcreel_market_core.video_backend_contract import VideoCapabilities, VideoGenerationRequest
from lib.billing.ledger import Ledger
from lib.catalog.errors import ModelDiscontinuedError, ModelNotInCatalogError
from lib.custom_provider.declarative_backend import DeclarativeVideoBackend
from lib.custom_provider.endpoint_test import (
    TRIAL_RUN_TTL_SECONDS,
    EndpointTestCredentials,
    EndpointTestParameters,
    TrialRunBusyError,
    TrialRunManager,
    TrialRunStatus,
    TrialRunTarget,
    declarative_target,
    provider_from_base_url,
)
from lib.db.models.api_call import ApiCall
from lib.generation.task_failure import parse_failure
from tests.factories import custom_endpoint_definition, image_bytes, image_endpoint_definition
from tests.fakes import PNG_BYTES, bounded_poll_clock
from tests.http_capture import capture_http

PARAMETERS = EndpointTestParameters(model="video-x", prompt="纸船顺流而下", duration_seconds=5)
CREDENTIALS = EndpointTestCredentials(base_url="https://relay.test", api_key="sk-secret-key-1234")


@pytest.fixture
def trial_runs(tmp_path: Path, db_factory: async_sessionmaker) -> TrialRunManager:
    return TrialRunManager(
        root=tmp_path / "trial_runs",
        ledger=Ledger(session_factory=db_factory),
        read_poll_timeout=_fixed_timeout,
    )


async def _fixed_timeout() -> int:
    return 600


def _target(model: str = PARAMETERS.model, *, name: str | None = None):
    params = replace(PARAMETERS, model=model)
    definition = custom_endpoint_definition()
    if name is not None:
        definition = {**definition, "meta": {**definition["meta"], "name": name}}
    return declarative_target(definition, CREDENTIALS, params)


def _mock_successful_run(router) -> None:
    router.post("https://relay.test/v1/video/create").mock(
        return_value=httpx2.Response(200, json={"task_id": "job-42"})
    )
    router.get("https://relay.test/v1/video/fetch/job-42").mock(
        side_effect=[
            httpx2.Response(200, json={"status": "processing"}),
            httpx2.Response(200, json={"status": "completed", "video_url": "https://relay.test/files/job-42.mp4"}),
        ]
    )
    router.get("https://relay.test/files/job-42.mp4").mock(return_value=httpx2.Response(200, content=b"video"))


async def _await_terminal(trial_runs: TrialRunManager, run_id: str):
    """等后台 run 停下并取回终态。"""
    run = await trial_runs.wait(run_id)
    assert run is not None
    assert run.status in (TrialRunStatus.SUCCEEDED, TrialRunStatus.FAILED)
    return run


def _mock_pending_run(router) -> asyncio.Event:
    """一直停在 processing 的 run；返回的事件在提交请求发出时置位。

    pending 记账行在发这一枪之前就落了库（``run.api_call_id`` 同点赋值），所以等这次握手
    等到的正是「取消要翻的那一行已经存在」，不必去猜事件循环要让步多少次。

    首次轮询回 processing，之后的轮询停在请求上直到 run 被取消。``bounded_poll_clock`` 把轮询
    间隔换成不让出的空等、并替换全局 ``time.monotonic``：一直回 processing 的话，这条 run 会在
    用例的其他让出点上反复轮询，连同事件循环的读表一起耗掉超时预算，提前以超时失败。
    """
    submitted = asyncio.Event()
    parked = asyncio.Event()
    fetches: list[httpx2.Request] = []

    def _create(_request: httpx2.Request) -> httpx2.Response:
        submitted.set()
        return httpx2.Response(200, json={"task_id": "job-42"})

    async def _fetch(request: httpx2.Request) -> httpx2.Response:
        if fetches:
            await parked.wait()
        fetches.append(request)
        return httpx2.Response(200, json={"status": "processing"})

    router.post("https://relay.test/v1/video/create").mock(side_effect=_create)
    router.get("https://relay.test/v1/video/fetch/job-42").mock(side_effect=_fetch)
    return submitted


def _hold_result_write(monkeypatch) -> tuple[asyncio.Event, threading.Event]:
    """把终态写盘停在线程里：返回「写盘已开始」与「放行写盘」两个信号。

    写盘窗口在真实运行里只有毫秒级，停住它才能确定地把取消落进这个窗口。
    """
    loop = asyncio.get_running_loop()
    writing = asyncio.Event()
    release = threading.Event()
    write_text = Path.write_text

    def _held(path: Path, *args, **kwargs) -> int:
        if path.name == "result.json":
            loop.call_soon_threadsafe(writing.set)
            if not release.wait(timeout=10):
                raise TimeoutError("result write was not released")
        return write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", _held)
    return writing, release


class _TierAwareBackend(DeclarativeVideoBackend):
    """1080p 档收窄能力的声明式端点：尾帧不可用、带首帧只收 adaptive，其余档位照定义声明。

    出站仍走声明式端点的真实路径，只多一个 ``video_capabilities_for_tier``——这正是生产侧
    ``resolve_video_capabilities`` 探测的那个可选成员。
    """

    def video_capabilities_for_tier(self, service_tier: str, resolution: str | None = None) -> VideoCapabilities:
        caps = self.video_capabilities
        if resolution == "1080p":
            return replace(caps, last_frame=False, first_frame_ratio_adaptive_only=True)
        return caps


def _tier_aware_target(parameters: EndpointTestParameters) -> TrialRunTarget:
    definition = custom_endpoint_definition(
        inputs={
            "first_frame": {"source": "start_image", "encoding": "data_uri"},
            "last_frame": {"source": "end_image", "encoding": "data_uri"},
        },
        capabilities={"first_frame": True, "last_frame": True},
    )
    definition["submit"]["body"]["last_image"] = "{{ inputs.last_frame }}"
    definition["submit"]["body"]["ratio"] = "{{ aspect_ratio }}"
    target = declarative_target(definition, CREDENTIALS, parameters)

    async def build() -> _TierAwareBackend:
        return _TierAwareBackend(
            api_key=CREDENTIALS.api_key,
            base_url=CREDENTIALS.base_url,
            model=parameters.model,
            definition=definition,
            provider=target.provider,
        )

    return replace(target, build_backend=build)


IMAGE_PARAMETERS = EndpointTestParameters(model="gpt-image-2", prompt="黄昏的灯塔")


def _image_target():
    return declarative_target(image_endpoint_definition(), CREDENTIALS, IMAGE_PARAMETERS)


def _image_task(status: str, **data: object) -> httpx2.Response:
    return httpx2.Response(200, json={"code": 200, "data": {"status": status, **data}})


def _mock_image_submit(router) -> None:
    router.post("https://relay.test/v1/images/generations").mock(
        return_value=httpx2.Response(200, json={"code": 200, "data": [{"status": "submitted", "task_id": "task_9"}]})
    )


class TestImageDefinitionTrialRun:
    async def test_an_image_definition_runs_to_an_image_artifact(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker
    ):
        with capture_http() as router, bounded_poll_clock():
            _mock_image_submit(router)
            router.get("https://relay.test/v1/tasks/task_9").mock(
                side_effect=[
                    _image_task("processing"),
                    _image_task("completed", result={"images": [{"url": ["https://cdn.test/img/a.png"]}]}),
                ]
            )
            router.get("https://cdn.test/img/a.png").mock(return_value=httpx2.Response(200, content=PNG_BYTES))
            started = await trial_runs.start(_image_target(), IMAGE_PARAMETERS)
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED
        assert run.media_type == "image"
        assert run.has_artifact
        assert trial_runs.artifact_path(run.id).read_bytes() == PNG_BYTES
        assert run.extractions["poll"]["image_url"] == "https://cdn.test/img/a.png"
        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert [row.call_type for row in rows] == ["image"]

    async def test_a_base64_image_lands_as_the_artifact_and_is_reported_by_size(self, trial_runs: TrialRunManager):
        definition = image_endpoint_definition()
        definition["poll"]["extract"]["image_b64"] = ["$.data.result.images[0].b64_json"]
        encoded = base64.b64encode(PNG_BYTES * 64).decode("ascii")
        with capture_http() as router, bounded_poll_clock():
            _mock_image_submit(router)
            router.get("https://relay.test/v1/tasks/task_9").mock(
                return_value=_image_task("completed", result={"images": [{"b64_json": encoded}]})
            )
            started = await trial_runs.start(
                declarative_target(definition, CREDENTIALS, IMAGE_PARAMETERS), IMAGE_PARAMETERS
            )
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED
        assert trial_runs.artifact_path(run.id).read_bytes() == PNG_BYTES * 64
        assert run.extractions["poll"]["image_bytes"] == len(PNG_BYTES * 64)
        assert run.video_url is None
        assert encoded not in json.dumps(run.extractions)

    @pytest.mark.parametrize(
        ("poll_body", "reason"),
        [
            (_image_task("failed", error={"message": "content policy violation"}), "content policy violation"),
            (_image_task("cancelled"), "cancelled"),
        ],
    )
    async def test_a_provider_side_failure_lands_as_a_failed_image_run(
        self, trial_runs: TrialRunManager, poll_body: httpx2.Response, reason: str
    ):
        with capture_http() as router, bounded_poll_clock():
            _mock_image_submit(router)
            router.get("https://relay.test/v1/tasks/task_9").mock(return_value=poll_body)
            started = await trial_runs.start(_image_target(), IMAGE_PARAMETERS)
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.FAILED
        assert run.media_type == "image"
        assert not run.has_artifact
        assert reason in (run.error or "")

    async def test_reference_images_beyond_the_effective_limit_are_rejected_before_billing(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker, tmp_path: Path
    ):
        """测试连接与生产出图读同一个参考图上限：qwen-image-2.0 的条目记 3 张，带 4 张在提交前拒绝、不记账。"""
        from lib.backends.image_backends.dashscope import DashScopeImageBackend

        parameters = EndpointTestParameters(model="qwen-image-2.0", prompt="黄昏的灯塔")

        async def build() -> DashScopeImageBackend:
            return DashScopeImageBackend(api_key="sk-test", model=parameters.model)

        refs = []
        for index in range(4):
            ref = tmp_path / f"ref{index}.png"
            ref.write_bytes(image_bytes())
            refs.append(ref)
        target = TrialRunTarget(provider="dashscope", model=parameters.model, build_backend=build, media_type="image")
        with capture_http() as router, bounded_poll_clock():
            started = await trial_runs.start(target, parameters, assets={"reference_images": refs})
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.FAILED
        assert "image_reference_images_exceeded" in (run.error or "")
        assert router.calls.call_count == 0
        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert rows == []


class TestTrialRun:
    async def test_runs_the_production_path_to_a_terminal_state(self, trial_runs: TrialRunManager):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED
        assert run.video_url == "https://relay.test/files/job-42.mp4"
        assert trial_runs.artifact_path(run.id) is not None
        assert trial_runs.artifact_path(run.id).read_bytes() == b"video"

    async def test_records_the_call_in_the_ledger(self, trial_runs: TrialRunManager, db_factory: async_sessionmaker):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            run = await _await_terminal(trial_runs, started.id)

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert len(rows) == 1
        assert rows[0].id == run.api_call_id
        assert rows[0].status == "success"
        assert rows[0].call_type == "video"
        assert rows[0].task_id is None
        assert rows[0].purpose == "endpoint_trial"
        assert rows[0].provider == "relay.test"

    async def test_result_carries_the_rendered_request_responses_and_extractions(self, trial_runs: TrialRunManager):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            started = await trial_runs.start(
                _target(), PARAMETERS, request_preview={"method": "POST", "url": "https://relay.test/v1/video/create"}
            )
            run = await _await_terminal(trial_runs, started.id)

        assert run.request == {"method": "POST", "url": "https://relay.test/v1/video/create"}
        assert run.submit_response == {"task_id": "job-42"}
        assert len(run.poll_responses) == 2
        assert run.extractions["submit"]["task_id"] == "job-42"
        assert run.extractions["poll"]["status"] == "succeeded"

    async def test_submit_retry_keeps_the_successful_submit_response(self, trial_runs: TrialRunManager):
        with capture_http() as router, bounded_poll_clock():
            router.post("https://relay.test/v1/video/create").mock(
                side_effect=[
                    httpx2.Response(429, json={"error": "busy"}),
                    httpx2.Response(200, json={"task_id": "job-42"}),
                ]
            )
            router.get("https://relay.test/v1/video/fetch/job-42").mock(
                side_effect=[
                    httpx2.Response(200, json={"status": "processing"}),
                    httpx2.Response(
                        200,
                        json={"status": "completed", "video_url": "https://relay.test/files/job-42.mp4"},
                    ),
                ]
            )
            router.get("https://relay.test/files/job-42.mp4").mock(return_value=httpx2.Response(200, content=b"video"))

            started = await trial_runs.start(_target(), PARAMETERS)
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED, run.error
        assert run.submit_response == {"task_id": "job-42"}
        assert run.poll_responses == [
            {"status": "processing"},
            {"status": "completed", "video_url": "https://relay.test/files/job-42.mp4"},
        ]

    async def test_result_response_is_not_counted_as_polling(self, trial_runs: TrialRunManager):
        definition = custom_endpoint_definition()
        definition["poll"]["extract"] = {"status": ["$.status"], "result_id": ["$.result_id"]}
        definition["result"] = {
            "method": "GET",
            "url": "{{ base_url }}/v1/video/result/{{ result_id }}",
            "extract": {"video_url": ["$.video_url"]},
        }
        poll_body = {"status": "completed", "result_id": "result-9"}
        result_body = {"video_url": "https://relay.test/files/job-42.mp4"}

        with capture_http() as router, bounded_poll_clock(step=1.0):
            router.post("https://relay.test/v1/video/create").mock(
                return_value=httpx2.Response(200, json={"task_id": "job-42"})
            )
            router.get("https://relay.test/v1/video/fetch/job-42").mock(
                return_value=httpx2.Response(200, json=poll_body)
            )
            router.get("https://relay.test/v1/video/result/result-9").mock(
                return_value=httpx2.Response(200, json=result_body)
            )
            router.get("https://relay.test/files/job-42.mp4").mock(return_value=httpx2.Response(200, content=b"video"))

            target = declarative_target(definition, CREDENTIALS, PARAMETERS)
            started = await trial_runs.start(target, PARAMETERS)
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED, run.error
        assert run.poll_responses == [poll_body]
        assert run.result_response == result_body
        assert run.extractions["poll"]["status"] == "succeeded"
        assert run.extractions["result"]["video_url"] == result_body["video_url"]

    async def test_terminal_result_is_read_from_disk(self, trial_runs: TrialRunManager):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            await _await_terminal(trial_runs, started.id)

        stored = json.loads((trial_runs.root / started.id / "result.json").read_text(encoding="utf-8"))
        assert stored["status"] == "succeeded"
        assert trial_runs.get(started.id).video_url == stored["video_url"]

    async def test_a_declared_capability_violation_is_rejected_before_billing(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker, tmp_path: Path
    ):
        """生产路径在记账前跑能力闸；测试连接同一道闸——违约请求一个字节不外发、一分钱不记账。"""
        face = tmp_path / "face.png"
        face.write_bytes(image_bytes())
        with capture_http() as router, bounded_poll_clock():
            started = await trial_runs.start(_target(), PARAMETERS, assets={"reference_images": [face]})
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.FAILED
        assert router.calls.call_count == 0
        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert rows == []

    async def test_a_reference_driven_endpoint_passes_the_gate_without_a_first_frame(
        self, tmp_path: Path, trial_runs: TrialRunManager
    ):
        """参考图驱动的端点（如 S2V）没有首帧但带参考图：闸看整份槽位计划，不能判成纯文生。"""
        definition = custom_endpoint_definition(
            inputs={"refs": {"source": "reference_images", "encoding": "data_uri"}},
            capabilities={"text_to_video": False, "max_reference_images": 3},
        )
        definition["submit"]["body"] = {
            "model": "{{ model }}",
            "prompt": "{{ prompt }}",
            "subject_reference": "{{ inputs.refs }}",
        }
        face = tmp_path / "face.png"
        face.write_bytes(image_bytes())

        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            started = await trial_runs.start(
                declarative_target(definition, CREDENTIALS, PARAMETERS),
                PARAMETERS,
                assets={"reference_images": [face]},
            )
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED, run.error

    async def test_a_first_frame_request_sends_the_adaptive_ratio_when_the_endpoint_requires_it(
        self, tmp_path: Path, trial_runs: TrialRunManager, db_factory: async_sessionmaker
    ):
        """声明 first_frame_ratio_adaptive_only 的端点只接受 adaptive；账本仍记用户填的比例意图。"""
        definition = custom_endpoint_definition(
            capabilities={"first_frame": True, "first_frame_ratio_adaptive_only": True}
        )
        definition["submit"]["body"]["ratio"] = "{{ aspect_ratio }}"
        frame = tmp_path / "frame.png"
        frame.write_bytes(image_bytes())

        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            submit = router.post("https://relay.test/v1/video/create").mock(
                return_value=httpx2.Response(200, json={"task_id": "job-42"})
            )
            started = await trial_runs.start(
                declarative_target(definition, CREDENTIALS, PARAMETERS),
                PARAMETERS,
                assets={"start_image": frame},
            )
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED, run.error
        assert json.loads(submit.calls.last.request.content)["ratio"] == "adaptive"
        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert rows[0].aspect_ratio == PARAMETERS.aspect_ratio

    @pytest.mark.parametrize(
        ("resolution", "expected", "error_code"),
        [("1080p", "failed", "video_last_frame_unsupported"), ("720p", "succeeded", None)],
    )
    async def test_the_gate_reads_the_capabilities_narrowed_to_the_requested_resolution(
        self,
        tmp_path: Path,
        trial_runs: TrialRunManager,
        db_factory: async_sessionmaker,
        resolution: str,
        expected: str,
        error_code: str | None,
    ):
        """档位感知的端点按请求分辨率收窄能力：生产在收窄后的能力上拒绝的请求，测试连接同样拒绝。"""
        parameters = replace(PARAMETERS, resolution=resolution)
        frame = tmp_path / "frame.png"
        frame.write_bytes(image_bytes())
        last = tmp_path / "last.png"
        last.write_bytes(image_bytes())

        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            started = await trial_runs.start(
                _tier_aware_target(parameters), parameters, assets={"start_image": frame, "end_image": last}
            )
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus(expected), run.error
        if error_code is not None:
            assert (run.error or "").startswith(f"[{error_code}]")
        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert len(rows) == (1 if expected == "succeeded" else 0)

    async def test_the_adaptive_ratio_follows_the_capabilities_narrowed_to_the_requested_resolution(
        self, tmp_path: Path, trial_runs: TrialRunManager
    ):
        """比例覆盖与能力闸读同一份收窄结果：只在该分辨率声明 adaptive 的端点也要下发 adaptive。"""
        parameters = replace(PARAMETERS, resolution="1080p")
        frame = tmp_path / "frame.png"
        frame.write_bytes(image_bytes())

        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            submit = router.post("https://relay.test/v1/video/create").mock(
                return_value=httpx2.Response(200, json={"task_id": "job-42"})
            )
            started = await trial_runs.start(_tier_aware_target(parameters), parameters, assets={"start_image": frame})
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED, run.error
        assert json.loads(submit.calls.last.request.content)["ratio"] == "adaptive"

    async def test_a_provider_failure_lands_as_a_failed_run(self, trial_runs: TrialRunManager):
        with capture_http() as router, bounded_poll_clock():
            router.post("https://relay.test/v1/video/create").mock(
                return_value=httpx2.Response(200, json={"error": {"message": "quota exceeded"}})
            )
            started = await trial_runs.start(_target(), PARAMETERS)
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.FAILED
        assert "quota exceeded" in (run.error or "")

    @pytest.mark.parametrize("failure", [ModelDiscontinuedError, ModelNotInCatalogError])
    async def test_unavailable_catalog_model_has_structured_failure(self, trial_runs: TrialRunManager, failure):
        error = failure(provider_id="custom-9", model_id="video-x", media_type="video")

        async def build():
            raise error

        target = TrialRunTarget(provider="custom-9", model="video-x", build_backend=build)
        started = await trial_runs.start(target, PARAMETERS)
        run = await _await_terminal(trial_runs, started.id)
        assert run.status is TrialRunStatus.FAILED
        assert run.diagnostic_error_code == "unsupported"
        assert parse_failure(run.error) == (error.code, error.params)

    async def test_a_backend_that_cannot_be_built_is_not_billed(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker
    ):
        """装配失败时一个字节都没发出去，账本上就不该多一条调用。"""

        async def _explode():
            raise ValueError("自定义供应商 custom-9 不存在")

        target = TrialRunTarget(provider="custom-9", model="video-x", build_backend=_explode)
        started = await trial_runs.start(target, PARAMETERS)
        run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.FAILED
        assert run.api_call_id is None
        async with db_factory() as session:
            assert (await session.execute(select(ApiCall))).scalars().all() == []

    async def test_terminal_status_is_not_exposed_until_slot_is_released(
        self, trial_runs: TrialRunManager, monkeypatch: pytest.MonkeyPatch
    ):
        """写盘期间 GET 仍应看到 RUNNING；一旦读到终态，并发名额已释放，立即提交下一笔不会 409。"""
        writing, release = _hold_result_write(monkeypatch)

        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            first = await trial_runs.start(_target(), PARAMETERS)
            try:
                await asyncio.wait_for(writing.wait(), timeout=10)
                mid = trial_runs.get(first.id)
                assert mid is not None
                assert mid.status is TrialRunStatus.RUNNING
            finally:
                release.set()
            settled = await _await_terminal(trial_runs, first.id)
            assert settled.status is TrialRunStatus.SUCCEEDED
            _mock_successful_run(router)
            second = await trial_runs.start(_target(), PARAMETERS)
            second_settled = await _await_terminal(trial_runs, second.id)
            assert second_settled.status is TrialRunStatus.SUCCEEDED


class _RecordingBackend(DeclarativeVideoBackend):
    """记下后端实际收到的请求，出站仍走声明式端点的真实路径。"""

    requests: ClassVar[list[VideoGenerationRequest]] = []

    async def generate(self, request: VideoGenerationRequest):
        type(self).requests.append(request)
        return await super().generate(request)


class TestBuiltinUserAddedOverrides:
    """内置供应商下用户添加的模型：测试连接与生产执行闸门同样叠加用户的能力覆盖（docs/adr/0104）。"""

    @pytest.fixture
    def builtin_target(self):
        from lib.catalog import query as catalog

        def install(overrides: dict[str, object], *, declared_last_frame: bool) -> TrialRunTarget:
            catalog.install_user_added_models(
                [catalog.UserAddedModel("ark", PARAMETERS.model, "video", capability_overrides=overrides)]
            )
            definition = custom_endpoint_definition(
                inputs={
                    "first_frame": {"source": "start_image", "encoding": "data_uri"},
                    "last_frame": {"source": "end_image", "encoding": "data_uri"},
                },
                capabilities={"first_frame": True, "last_frame": declared_last_frame, "max_prompt_chars": 100},
            )
            definition["submit"]["body"]["last_image"] = "{{ inputs.last_frame }}"
            _RecordingBackend.requests = []

            async def build() -> _RecordingBackend:
                return _RecordingBackend(
                    api_key=CREDENTIALS.api_key,
                    base_url=CREDENTIALS.base_url,
                    model=PARAMETERS.model,
                    definition=definition,
                    provider="ark",
                )

            from lib.backends.backend_assembly.specs import builtin_video_snapshot

            return TrialRunTarget(
                "ark",
                PARAMETERS.model,
                build_backend=build,
                snapshot=builtin_video_snapshot("ark", PARAMETERS.model, endpoint="ark-seedance-2"),
            )

        yield install
        catalog.install_user_added_models(())

    def _frames(self, tmp_path: Path) -> dict[str, Path]:
        frame = tmp_path / "frame.png"
        frame.write_bytes(image_bytes())
        last = tmp_path / "last.png"
        last.write_bytes(image_bytes())
        return {"start_image": frame, "end_image": last}

    async def test_relaxed_override_passes_and_rides_the_request(
        self, tmp_path: Path, trial_runs: TrialRunManager, builtin_target
    ):
        target = builtin_target({"last_frame": True, "max_prompt_chars": 200}, declared_last_frame=True)

        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            started = await trial_runs.start(target, PARAMETERS, assets=self._frames(tmp_path))
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED, run.error
        caps = _RecordingBackend.requests[0].video_capabilities
        assert caps.last_frame is True
        assert caps.max_prompt_chars == 200

    async def test_narrowed_override_is_rejected_before_billing(
        self, tmp_path: Path, trial_runs: TrialRunManager, db_factory: async_sessionmaker, builtin_target
    ):
        target = builtin_target({"last_frame": False}, declared_last_frame=True)

        with capture_http() as router, bounded_poll_clock():
            started = await trial_runs.start(target, PARAMETERS, assets=self._frames(tmp_path))
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.FAILED
        assert (run.error or "").startswith("[video_last_frame_unsupported]")
        assert router.calls.call_count == 0
        async with db_factory() as session:
            assert (await session.execute(select(ApiCall))).scalars().all() == []


class TestConcurrencyAndCancel:
    async def test_a_second_run_for_the_same_inline_endpoint_is_refused_even_with_another_model(
        self, trial_runs: TrialRunManager
    ):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            first = await trial_runs.start(_target("video-a"), replace(PARAMETERS, model="video-a"))
            with pytest.raises(TrialRunBusyError) as exc_info:
                await trial_runs.start(_target("video-b"), replace(PARAMETERS, model="video-b"))
            assert exc_info.value.reason == "target_busy"
            await _await_terminal(trial_runs, first.id)

    async def test_up_to_three_different_targets_run_concurrently_and_fourth_is_refused_until_cancel(
        self, tmp_path: Path, file_db_factory: async_sessionmaker
    ):
        manager = TrialRunManager(
            root=tmp_path / "trial_runs",
            ledger=Ledger(session_factory=file_db_factory),
            read_poll_timeout=_fixed_timeout,
        )
        with capture_http() as router, bounded_poll_clock():
            _mock_pending_run(router)
            runs = [await manager.start(_target(name=f"endpoint-{i}"), PARAMETERS) for i in range(3)]
            with pytest.raises(TrialRunBusyError) as exc_info:
                await manager.start(_target(name="endpoint-3"), PARAMETERS)
            assert exc_info.value.reason == "limit_reached"

            assert await manager.cancel(runs[0].id) is True
            fourth = await manager.start(_target(name="endpoint-3"), PARAMETERS)
            for run in [*runs[1:], fourth]:
                assert await manager.cancel(run.id) is True

    async def test_vertex_credentials_failure_settles_with_code_and_releases_slot(self, trial_runs: TrialRunManager):
        from lib.backends.gemini_shared import VertexCredentialsError

        async def _broken_backend():
            raise VertexCredentialsError("vertex_json_missing_project_id", "missing project_id")

        target = TrialRunTarget(
            provider="gemini-vertex",
            model="veo-3.1-lite-generate-001",
            build_backend=_broken_backend,
            media_type="video",
            dedup_key=("model_ref", "gemini-vertex", "veo-3.1-lite-generate-001"),
        )
        first = await trial_runs.start(target, PARAMETERS)
        settled = await _await_terminal(trial_runs, first.id)
        assert settled.status is TrialRunStatus.FAILED
        assert settled.diagnostic_error_code == "invalid_config"
        assert settled.error == "[vertex_json_missing_project_id]"

        retried = await trial_runs.start(target, PARAMETERS)
        settled_retry = await _await_terminal(trial_runs, retried.id)
        assert settled_retry.status is TrialRunStatus.FAILED

    async def test_a_new_run_is_allowed_after_the_previous_one_finishes(self, trial_runs: TrialRunManager):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            first = await trial_runs.start(_target(), PARAMETERS)
            await _await_terminal(trial_runs, first.id)
            _mock_successful_run(router)
            second = await trial_runs.start(_target(), PARAMETERS)
            await _await_terminal(trial_runs, second.id)

        assert second.id != first.id

    async def test_cancel_settles_the_call_as_cancelled_and_frees_the_slot(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker
    ):
        with capture_http() as router, bounded_poll_clock():
            submitted = _mock_pending_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            await submitted.wait()

            assert await trial_runs.cancel(started.id) is True
            _mock_successful_run(router)
            retried = await trial_runs.start(_target(), PARAMETERS)
            await _await_terminal(trial_runs, retried.id)

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall).order_by(ApiCall.id))).scalars().all()
        assert [row.status for row in rows] == ["cancelled", "success"]
        assert trial_runs.get(started.id) is None

    async def test_cancelling_an_unknown_run_reports_nothing_to_cancel(self, trial_runs: TrialRunManager):
        assert await trial_runs.cancel("no-such-run") is False

    async def test_a_failed_settlement_still_frees_the_slot(self, trial_runs: TrialRunManager, monkeypatch):
        """结算抛错时任务已停、task 已移除：名额不还就永远 busy，重试取消也只会 404。"""

        async def _boom(*, call_id: int) -> None:
            raise RuntimeError("db down")

        with capture_http() as router, bounded_poll_clock():
            submitted = _mock_pending_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            await submitted.wait()

            monkeypatch.setattr(trial_runs._ledger, "resume_cancelled", _boom)
            with pytest.raises(RuntimeError):
                await trial_runs.cancel(started.id)

            monkeypatch.undo()
            _mock_successful_run(router)
            retried = await trial_runs.start(_target(), PARAMETERS)
            await _await_terminal(trial_runs, retried.id)

    async def test_cancel_still_settles_and_releases_slot_when_pending_diagnostic_write_fails(
        self,
        tmp_path: Path,
        trial_runs: TrialRunManager,
        db_factory: async_sessionmaker,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """取消时挂起的诊断写库抛 SQLAlchemyError，仍必须按取消结算、释放并发名额并清理暂存目录。"""
        write_entered = asyncio.Event()
        release_write = asyncio.Event()

        async def _failing_record_response(*, call_id: int, body: object) -> None:
            write_entered.set()
            await release_write.wait()
            raise OperationalError("UPDATE api_calls", {}, OSError("database is locked"))

        staging_dir = tmp_path / "trial-staging"
        staging_dir.mkdir()
        frame = staging_dir / "frame.png"
        frame.write_bytes(image_bytes())

        with capture_http() as router, bounded_poll_clock():
            with monkeypatch.context() as mp:
                mp.setattr(trial_runs._ledger, "record_provider_response", _failing_record_response)
                _mock_pending_run(router)
                started = await trial_runs.start(
                    _target(), PARAMETERS, assets={"start_image": frame}, staging=staging_dir
                )
                await asyncio.wait_for(write_entered.wait(), timeout=5)
                assert staging_dir.exists()

                cancel_task = asyncio.create_task(trial_runs.cancel(started.id))
                await asyncio.sleep(0)
                release_write.set()
                assert await cancel_task is True

            assert not staging_dir.exists()
            _mock_successful_run(router)
            retried = await trial_runs.start(_target(), PARAMETERS)
            settled = await _await_terminal(trial_runs, retried.id)
            assert settled.status is TrialRunStatus.SUCCEEDED

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall).order_by(ApiCall.id))).scalars().all()
        assert [row.status for row in rows] == ["cancelled", "success"]

    async def test_cancelling_cancel_caller_propagates_cancellation_and_still_releases_slot(
        self,
        tmp_path: Path,
        trial_runs: TrialRunManager,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """等待诊断写库期间若 cancel() 调用方被取消，必须传播 CancelledError 且仍释放并发名额和暂存目录。"""
        write_entered = asyncio.Event()
        release_write = asyncio.Event()

        async def _slow_record_response(*, call_id: int, body: object) -> None:
            write_entered.set()
            await release_write.wait()

        staging_dir = tmp_path / "trial-staging-cancel"
        staging_dir.mkdir()
        frame = staging_dir / "frame.png"
        frame.write_bytes(image_bytes())

        with capture_http() as router, bounded_poll_clock():
            with monkeypatch.context() as mp:
                mp.setattr(trial_runs._ledger, "record_provider_response", _slow_record_response)
                _mock_pending_run(router)
                started = await trial_runs.start(
                    _target(), PARAMETERS, assets={"start_image": frame}, staging=staging_dir
                )
                await asyncio.wait_for(write_entered.wait(), timeout=5)

                run_task = trial_runs._tasks[started.id]
                run_done = asyncio.Event()
                run_task.add_done_callback(lambda _t: run_done.set())
                cancel_task = asyncio.create_task(trial_runs.cancel(started.id))
                try:
                    await asyncio.wait_for(run_done.wait(), timeout=5)
                    await asyncio.sleep(0)
                    cancel_task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await cancel_task
                finally:
                    release_write.set()
                await trial_runs.shutdown()

            assert not staging_dir.exists()
            _mock_successful_run(router)
            retried = await trial_runs.start(_target(), PARAMETERS)
            settled = await _await_terminal(trial_runs, retried.id)
            assert settled.status is TrialRunStatus.SUCCEEDED

    async def test_cancelling_cancel_caller_while_run_task_is_still_settling_still_cleans_up(
        self,
        tmp_path: Path,
        trial_runs: TrialRunManager,
        db_factory: async_sessionmaker,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """调用方在后台任务尚未退出（如正在做账本取消结算）时取消 cancel()，受管收尾任务仍须释放名额并清理暂存目录。"""
        from lib.backends.providers import CallStatus
        from lib.db.repositories.usage_repo import UsageRepository

        ledger_cancel_entered = asyncio.Event()
        release_ledger_cancel = asyncio.Event()
        original_finish_call = UsageRepository.finish_call

        async def _slow_finish_call(repo_self, call_id, *, status, **kwargs):
            if status is CallStatus.CANCELLED:
                ledger_cancel_entered.set()
                await release_ledger_cancel.wait()
            return await original_finish_call(repo_self, call_id, status=status, **kwargs)

        staging_dir = tmp_path / "trial-staging-early-cancel"
        staging_dir.mkdir()
        frame = staging_dir / "frame.png"
        frame.write_bytes(image_bytes())

        with capture_http() as router, bounded_poll_clock():
            with monkeypatch.context() as mp:
                mp.setattr(UsageRepository, "finish_call", _slow_finish_call)
                submitted = _mock_pending_run(router)
                started = await trial_runs.start(
                    _target(), PARAMETERS, assets={"start_image": frame}, staging=staging_dir
                )
                await asyncio.wait_for(submitted.wait(), timeout=5)

                run_task = trial_runs._tasks[started.id]
                cancel_task = asyncio.create_task(trial_runs.cancel(started.id))
                try:
                    await asyncio.wait_for(ledger_cancel_entered.wait(), timeout=5)
                    assert not run_task.done()
                    cancel_task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await cancel_task
                finally:
                    release_ledger_cancel.set()

                await trial_runs.shutdown()

            assert not staging_dir.exists()
            _mock_successful_run(router)
            retried = await trial_runs.start(_target(), PARAMETERS)
            settled = await _await_terminal(trial_runs, retried.id)
            assert settled.status is TrialRunStatus.SUCCEEDED

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall).order_by(ApiCall.id))).scalars().all()
        assert [row.status for row in rows] == ["cancelled", "success"]

    async def test_a_failed_directory_frees_the_slot(self, trial_runs: TrialRunManager, monkeypatch):
        """建结果目录失败时名额没让出去，后续测试会被永远拒成 busy，而取消又还没有 task 可停。"""

        def _boom(*_args, **_kwargs) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(Path, "mkdir", _boom)
        with pytest.raises(OSError, match="disk full"):
            await trial_runs.start(_target(), PARAMETERS)

        monkeypatch.undo()
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            retried = await trial_runs.start(_target(), PARAMETERS)
            await _await_terminal(trial_runs, retried.id)

    async def test_shutdown_keeps_draining_after_a_failed_settlement(
        self, tmp_path: Path, file_db_factory: async_sessionmaker, monkeypatch
    ):
        """一条 run 结算失败不能中断关停：后面的 run 一条都不会停，关库等后续步骤也一起跳过。"""
        # 两条 run 并发记账：内存库只有一条共享连接，一边的提交或回滚会带走另一边未提交的写入，
        # 这里用各自独立连接的文件库。
        trial_runs = TrialRunManager(
            root=tmp_path / "trial_runs",
            ledger=Ledger(session_factory=file_db_factory),
            read_poll_timeout=_fixed_timeout,
        )
        settled: list[int] = []
        original = trial_runs._ledger.resume_cancelled

        async def _boom_once(*, call_id: int) -> None:
            if not settled:
                settled.append(call_id)
                raise RuntimeError("db down")
            settled.append(call_id)
            await original(call_id=call_id)

        with capture_http() as router, bounded_poll_clock():
            submitted = _mock_pending_run(router)
            first = await trial_runs.start(_target(), PARAMETERS, user_id="user-a")
            await submitted.wait()
            submitted.clear()
            second = await trial_runs.start(_target(), PARAMETERS, user_id="user-b")
            await submitted.wait()

            monkeypatch.setattr(trial_runs._ledger, "resume_cancelled", _boom_once)
            await trial_runs.shutdown()

        assert len(settled) == 2
        assert trial_runs.get(first.id) is None
        assert trial_runs.get(second.id) is None

    async def test_shutdown_settles_every_active_run_as_cancelled(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker
    ):
        """进程关停不能把 pending 记账行留给一个不会回来的进程。"""
        with capture_http() as router, bounded_poll_clock():
            submitted = _mock_pending_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            await submitted.wait()

            await trial_runs.shutdown()

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert [row.status for row in rows] == ["cancelled"]
        assert trial_runs.get(started.id) is None

    async def test_a_cancel_after_the_provider_succeeded_keeps_the_result(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker, monkeypatch
    ):
        """供应商已经成功返回、正在写盘时才到的取消：钱已花、账已记成功，结果不能被删。"""
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            writing, release = _hold_result_write(monkeypatch)
            started = await trial_runs.start(_target(), PARAMETERS)
            await writing.wait()

            assert await trial_runs.cancel(started.id) is False
            release.set()
            run = await _await_terminal(trial_runs, started.id)

        assert run.status is TrialRunStatus.SUCCEEDED
        assert trial_runs.artifact_path(started.id) is not None
        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert [row.status for row in rows] == ["success"]

    async def test_shutdown_keeps_a_run_that_is_already_settling(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker, monkeypatch
    ):
        """关停排空遇到正在写盘的 run：等它写完，不按取消删目录。"""
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            writing, release = _hold_result_write(monkeypatch)
            started = await trial_runs.start(_target(), PARAMETERS)
            await writing.wait()

            shutdown = asyncio.create_task(trial_runs.shutdown())
            await asyncio.sleep(0)
            release.set()
            await shutdown

        run = trial_runs.get(started.id)
        assert run is not None
        assert run.status is TrialRunStatus.SUCCEEDED
        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert [row.status for row in rows] == ["success"]

    @pytest.mark.parametrize("stop", ["cancel", "shutdown"])
    async def test_cancellation_during_backend_artifact_write_keeps_the_success(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker, monkeypatch, stop: str
    ):
        loop = asyncio.get_running_loop()
        writing = asyncio.Event()
        release = threading.Event()
        write_bytes = Path.write_bytes

        def held_write(path: Path, data: bytes) -> int:
            loop.call_soon_threadsafe(writing.set)
            if not release.wait(timeout=10):
                raise TimeoutError("artifact write was not released")
            return write_bytes(path, data)

        monkeypatch.setattr(Path, "write_bytes", held_write)
        definition = image_endpoint_definition()
        definition["poll"]["extract"]["image_b64"] = ["$.data.result.images[0].b64_json"]
        with capture_http() as router, bounded_poll_clock():
            _mock_image_submit(router)
            router.get("https://relay.test/v1/tasks/task_9").mock(
                return_value=_image_task(
                    "completed", result={"images": [{"b64_json": base64.b64encode(PNG_BYTES).decode("ascii")}]}
                )
            )
            started = await trial_runs.start(
                declarative_target(definition, CREDENTIALS, IMAGE_PARAMETERS), IMAGE_PARAMETERS
            )
            try:
                await writing.wait()
                stopping = asyncio.create_task(
                    trial_runs.cancel(started.id) if stop == "cancel" else trial_runs.shutdown()
                )
                await asyncio.sleep(0)
            finally:
                release.set()
            stopped = await stopping

        if stop == "cancel":
            assert stopped is False
        run = trial_runs.get(started.id)
        assert run is not None
        assert run.status is TrialRunStatus.SUCCEEDED
        assert trial_runs.artifact_path(started.id).read_bytes() == PNG_BYTES
        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert [row.status for row in rows] == ["success"]


class TestRunIdShape:
    """run_id 是调用方传入的路径段：非生成格式的值不许触达盘上路径。"""

    def test_a_traversal_shaped_run_id_reads_nothing(self, trial_runs: TrialRunManager):
        (trial_runs.root.parent / "result.json").write_text("{}", encoding="utf-8")

        assert trial_runs.get("..") is None
        assert trial_runs.artifact_path("..") is None

    async def test_a_generated_run_id_still_round_trips(self, trial_runs: TrialRunManager):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            await _await_terminal(trial_runs, started.id)

        assert trial_runs.get(started.id) is not None


class TestRetention:
    def test_results_older_than_the_ttl_are_purged(self, trial_runs: TrialRunManager):
        stale = trial_runs.root / "stale"
        stale.mkdir(parents=True)
        (stale / "result.json").write_text("{}", encoding="utf-8")
        fresh = trial_runs.root / "fresh"
        fresh.mkdir(parents=True)

        removed = trial_runs.purge_expired(now=time.time() + TRIAL_RUN_TTL_SECONDS + 1)

        assert removed == 2
        assert not stale.exists()

    def test_a_result_file_with_ill_typed_fields_reads_as_missing(self, trial_runs: TrialRunManager):
        """坏掉的结果文件走受控失败路径：读接口据此 404，而不是让响应校验在出口炸成 500。"""
        run_id = "0" * 32
        (trial_runs.root / run_id).mkdir(parents=True)
        (trial_runs.root / run_id / "result.json").write_text(
            json.dumps({"id": run_id, "status": "succeeded", "finished_at": "invalid"}), encoding="utf-8"
        )

        assert trial_runs.get(run_id) is None

    async def test_a_result_past_the_ttl_is_no_longer_readable(self, trial_runs: TrialRunManager):
        """读接口自己判过期：一台长时间没有新 run 的服务器上，清理不会被触发。"""
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            await _await_terminal(trial_runs, started.id)

        assert trial_runs.get(started.id) is not None
        aged = time.time() - TRIAL_RUN_TTL_SECONDS - 1
        os.utime(trial_runs.root / started.id, (aged, aged))

        assert trial_runs.get(started.id) is None
        assert trial_runs.artifact_path(started.id) is None

    def test_a_result_within_the_ttl_survives(self, trial_runs: TrialRunManager):
        recent = trial_runs.root / "recent"
        recent.mkdir(parents=True)

        assert trial_runs.purge_expired() == 0
        assert recent.exists()

    def test_provider_falls_back_to_the_host_of_the_base_url(self):
        assert provider_from_base_url("https://relay.test/v1") == "relay.test"
