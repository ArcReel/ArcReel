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

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker

from lib.billing.ledger import Ledger
from lib.custom_provider.endpoint_test import (
    TRIAL_RUN_TTL_SECONDS,
    EndpointTestCredentials,
    EndpointTestParameters,
    TrialRunBusyError,
    TrialRunManager,
    TrialRunStatus,
    TrialRunTarget,
    comfyui_target,
    declarative_target,
    trial_run,
)
from lib.db.models.api_call import ApiCall
from lib.telemetry import client
from tests.factories import (
    comfyui_endpoint_definition,
    custom_endpoint_definition,
    image_bytes,
    image_endpoint_definition,
)
from tests.fakes import PNG_BYTES, bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json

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


def _stage_frame(staging_dir: Path) -> Path:
    staging_dir.mkdir()
    frame = staging_dir / "frame.png"
    frame.write_bytes(image_bytes())
    return frame


async def _assert_retry_succeeds(trial_runs: TrialRunManager, router) -> None:
    _mock_successful_run(router)
    retried = await trial_runs.start(_target(), PARAMETERS)
    settled = await _await_terminal(trial_runs, retried.id)
    assert settled.status is TrialRunStatus.SUCCEEDED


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


IMAGE_PARAMETERS = EndpointTestParameters(model="gpt-image-2", prompt="黄昏的灯塔")


def _image_task(status: str, **data: object) -> httpx2.Response:
    return httpx2.Response(200, json={"code": 200, "data": {"status": status, **data}})


def _mock_image_submit(router) -> None:
    router.post("https://relay.test/v1/images/generations").mock(
        return_value=httpx2.Response(200, json={"code": 200, "data": [{"status": "submitted", "task_id": "task_9"}]})
    )


def _trial_sender(monkeypatch, *, enabled: bool) -> client.TelemetryClient:
    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    monkeypatch.setenv("DO_NOT_TRACK", "0" if enabled else "1")
    monkeypatch.setenv("ARCREEL_OFFICIAL_SERVICE_URL", "https://official.test")
    sender = client.TelemetryClient()
    monkeypatch.setattr(trial_run, "telemetry", sender)
    return sender


class TestTrialRun:
    @pytest.mark.parametrize("enabled", [True, False])
    async def test_trial_failure_reports_only_technical_facts(self, trial_runs: TrialRunManager, monkeypatch, enabled):
        sender = _trial_sender(monkeypatch, enabled=enabled)
        target = comfyui_target(comfyui_endpoint_definition(), CREDENTIALS, PARAMETERS)
        error = {
            "node_type": "KSampler",
            "exception_type": "torch.OutOfMemoryError",
            "exception_message": "private-text https://relay.test/path?custom_sig=private-signature",
            "traceback": ["private-trace"],
        }
        async with httpx2.AsyncClient() as network:
            monkeypatch.setattr(client, "get_http_client", lambda: network)
            with capture_http() as router, bounded_poll_clock():
                router.post("https://relay.test/prompt").respond(200, json={"prompt_id": "private-job"})
                router.get("https://relay.test/history/private-job").respond(
                    200, json={"private-job": {"status": {"messages": [["execution_error", error]]}}}
                )
                report = router.post("https://official.test/api/v1/telemetry/batch").respond(202)
                started = await trial_runs.start(target, PARAMETERS)
                run = await _await_terminal(trial_runs, started.id)
                await sender.flush(force=True)

        assert run.status == TrialRunStatus.FAILED
        assert run.error
        assert "private-text" in run.error
        assert "private-signature" not in run.error
        if not enabled:
            assert not report.called
            return
        [event] = request_json(only_request(report))["events"]
        assert event["event"] == "provider_tested"
        props = event["properties"]
        assert props["check_kind"] == "trial_gen"
        assert props["ok"] is False
        assert props["error_code"] == run.diagnostic_error_code
        assert props["endpoint_kind"] == "comfyui"
        assert props["provider_host"] == "local_or_intranet"
        assert props["model_id"] == PARAMETERS.model
        assert "relay.test" not in str(event)
        assert props["media_type"] == "video"
        assert props["failure_code"] == "comfyui_execution_error"
        assert props["failure_stage"] == "execution"
        assert props["failure_category"] == "out_of_memory"
        assert props["node_type"] == "KSampler"
        assert props["exception_type"] == "torch.OutOfMemoryError"
        assert all(value not in str(event) for value in ("private-", CREDENTIALS.api_key, PARAMETERS.prompt))

    @pytest.mark.parametrize(
        ("submit_result", "stage", "category"),
        [
            (httpx2.ReadTimeout("slow"), "submit", "timeout"),
            (httpx2.ConnectError("down"), "submit", "network_error"),
            (httpx2.Response(400, json={"data": {"job": "private-job"}}), "submit", "invalid_request"),
            (httpx2.Response(200, json={"data": {"job": "private-job"}}), "poll", "network_error"),
            (
                httpx2.Response(200, json={"padding": "x" * 70_000, "data": {"job": "private-job"}}),
                "poll",
                "network_error",
            ),
        ],
        ids=["submit-timeout", "submit-offline", "rejected-with-id", "first-poll", "large-submit"],
    )
    async def test_declarative_failure_before_first_poll_response(
        self, trial_runs: TrialRunManager, monkeypatch, submit_result, stage, category
    ):
        sender = _trial_sender(monkeypatch, enabled=True)
        definition = custom_endpoint_definition()
        definition["submit"]["extract"]["task_id"] = ["$.data.job"]
        target = declarative_target(definition, CREDENTIALS, PARAMETERS)
        async with httpx2.AsyncClient() as network:
            monkeypatch.setattr(client, "get_http_client", lambda: network)
            with capture_http() as router, bounded_poll_clock():
                submit = router.post("https://relay.test/v1/video/create")
                if isinstance(submit_result, httpx2.Response):
                    submit.mock(return_value=submit_result)
                else:
                    submit.mock(side_effect=submit_result)
                poll = router.get("https://relay.test/v1/video/fetch/private-job").mock(
                    side_effect=httpx2.ConnectError("down")
                )
                report = router.post("https://official.test/api/v1/telemetry/batch").respond(202)
                started = await trial_runs.start(target, PARAMETERS)
                run = await _await_terminal(trial_runs, started.id)
                await sender.flush(force=True)

        assert run.status == TrialRunStatus.FAILED
        [event] = request_json(only_request(report))["events"]
        assert poll.called == (stage == "poll")
        assert event["properties"]["failure_category"] == category
        assert event["properties"]["failure_stage"] == stage
        assert "private-job" not in str(event)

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
        assert rows[0].scope_kind == "endpoint_trial"
        assert rows[0].project_name is None
        assert rows[0].provider == "relay.test"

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

    async def test_trial_fallback_keeps_endpoint_path_without_private_query(self, trial_runs: TrialRunManager):
        async def fail():
            raise RuntimeError("failed https://relay.test/models?custom_signature=private-value")

        target = TrialRunTarget(provider="custom-1", model="model", build_backend=fail)
        run = await trial_runs.start(target, PARAMETERS)
        settled = await _await_terminal(trial_runs, run.id)
        assert settled.error == "failed https://relay.test/models"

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

    async def test_cancel_settles_the_call_as_cancelled_and_frees_the_slot(
        self, trial_runs: TrialRunManager, db_factory: async_sessionmaker
    ):
        with capture_http() as router, bounded_poll_clock():
            submitted = _mock_pending_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            await submitted.wait()

            assert await trial_runs.cancel(started.id) is True
            await _assert_retry_succeeds(trial_runs, router)

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall).order_by(ApiCall.id))).scalars().all()
        assert [row.status for row in rows] == ["cancelled", "success"]
        assert trial_runs.get(started.id) is None

    async def test_a_failed_settlement_still_frees_the_slot(self, trial_runs: TrialRunManager, monkeypatch):
        """结算抛错时任务已停、task 已移除：名额不还就永远 busy，重试取消也只会 404。"""

        async def _boom(_self, *, call_id: int) -> None:
            raise RuntimeError("db down")

        with capture_http() as router, bounded_poll_clock():
            submitted = _mock_pending_run(router)
            started = await trial_runs.start(_target(), PARAMETERS)
            await submitted.wait()

            with monkeypatch.context() as patch:
                patch.setattr(Ledger, "resume_cancelled", _boom)
                with pytest.raises(RuntimeError, match="db down"):
                    await trial_runs.cancel(started.id)

            await _assert_retry_succeeds(trial_runs, router)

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

        async def _failing_record_response(_self, *, call_id: int, body: object) -> None:
            write_entered.set()
            await release_write.wait()
            raise OperationalError("UPDATE api_calls", {}, OSError("database is locked"))

        staging_dir = tmp_path / "trial-staging"
        frame = _stage_frame(staging_dir)

        with capture_http() as router, bounded_poll_clock():
            with monkeypatch.context() as mp:
                mp.setattr(Ledger, "record_provider_response", _failing_record_response)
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
            await _assert_retry_succeeds(trial_runs, router)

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

        async def _slow_record_response(_self, *, call_id: int, body: object) -> None:
            write_entered.set()
            await release_write.wait()

        staging_dir = tmp_path / "trial-staging-cancel"
        frame = _stage_frame(staging_dir)

        with capture_http() as router, bounded_poll_clock():
            with monkeypatch.context() as mp:
                mp.setattr(Ledger, "record_provider_response", _slow_record_response)
                _mock_pending_run(router)
                started = await trial_runs.start(
                    _target(), PARAMETERS, assets={"start_image": frame}, staging=staging_dir
                )
                await asyncio.wait_for(write_entered.wait(), timeout=5)

                cancel_task = asyncio.create_task(trial_runs.cancel(started.id))
                try:
                    await asyncio.wait_for(trial_runs.wait(started.id), timeout=5)
                    await asyncio.sleep(0)
                    cancel_task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await cancel_task
                finally:
                    release_write.set()
                await trial_runs.shutdown()

            assert not staging_dir.exists()
            await _assert_retry_succeeds(trial_runs, router)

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
        frame = _stage_frame(staging_dir)

        with capture_http() as router, bounded_poll_clock():
            with monkeypatch.context() as mp:
                mp.setattr(UsageRepository, "finish_call", _slow_finish_call)
                submitted = _mock_pending_run(router)
                started = await trial_runs.start(
                    _target(), PARAMETERS, assets={"start_image": frame}, staging=staging_dir
                )
                await asyncio.wait_for(submitted.wait(), timeout=5)

                cancel_task = asyncio.create_task(trial_runs.cancel(started.id))
                try:
                    await asyncio.wait_for(ledger_cancel_entered.wait(), timeout=5)
                    cancel_task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await cancel_task
                finally:
                    release_ledger_cancel.set()

                await trial_runs.shutdown()

            assert not staging_dir.exists()
            await _assert_retry_succeeds(trial_runs, router)

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall).order_by(ApiCall.id))).scalars().all()
        assert [row.status for row in rows] == ["cancelled", "success"]

    async def test_a_failed_directory_frees_the_slot(self, trial_runs: TrialRunManager, monkeypatch):
        """建结果目录失败时名额没让出去，后续测试会被永远拒成 busy，而取消又还没有 task 可停。"""

        def _boom(*_args, **_kwargs) -> None:
            raise OSError("disk full")

        with monkeypatch.context() as patch:
            patch.setattr(Path, "mkdir", _boom)
            with pytest.raises(OSError, match="disk full"):
                await trial_runs.start(_target(), PARAMETERS)

        with capture_http() as router, bounded_poll_clock():
            await _assert_retry_succeeds(trial_runs, router)

    async def test_shutdown_keeps_draining_after_a_failed_settlement(
        self, tmp_path: Path, file_db_factory: async_sessionmaker, monkeypatch
    ):
        # 两条 run 并发记账：内存库只有一条共享连接，一边的提交或回滚会带走另一边未提交的写入，
        # 这里用各自独立连接的文件库。
        """一条 run 结算失败不能中断关停：后面的 run 一条都不会停，关库等后续步骤也一起跳过。"""
        ledger = Ledger(session_factory=file_db_factory)
        trial_runs = TrialRunManager(
            root=tmp_path / "trial_runs",
            ledger=ledger,
            read_poll_timeout=_fixed_timeout,
        )
        settled: list[int] = []
        original = ledger.resume_cancelled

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

            monkeypatch.setattr(ledger, "resume_cancelled", _boom_once)
            await trial_runs.shutdown()

        assert first.api_call_id is not None
        assert second.api_call_id is not None
        assert first.api_call_id != second.api_call_id
        assert sorted(settled) == sorted([first.api_call_id, second.api_call_id])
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


def test_a_traversal_shaped_run_id_reads_nothing(trial_runs: TrialRunManager):
    parent = trial_runs.root.parent
    (parent / "result.json").write_text(
        json.dumps({"id": "..", "status": "succeeded", "has_artifact": True}), encoding="utf-8"
    )
    (parent / "artifact.mp4").write_bytes(b"video")

    assert trial_runs.get("..") is None
    assert trial_runs.artifact_path("..") is None


class TestRetention:
    async def test_result_write_failure_keeps_terminal_state_until_expiry(
        self, trial_runs: TrialRunManager, monkeypatch, tmp_path: Path
    ):
        write_text = Path.write_text

        def disk_full(path: Path, *args, **kwargs):
            if path.name == "result.json":
                raise OSError("disk full")
            return write_text(path, *args, **kwargs)

        staging = tmp_path / "inputs"
        staging.mkdir()
        with capture_http() as router, bounded_poll_clock(), monkeypatch.context() as patch:
            patch.setattr(Path, "write_text", disk_full)
            _mock_successful_run(router)
            started = await trial_runs.start(_target(), PARAMETERS, staging=staging)
            run = await _await_terminal(trial_runs, started.id)
            assert run.status == TrialRunStatus.SUCCEEDED
            assert run.api_call_id is not None
            assert run.has_artifact
            assert not (trial_runs.root / started.id / "result.json").exists()
            assert not staging.exists()
            assert not await trial_runs.cancel(started.id)

        with capture_http() as router, bounded_poll_clock():
            await _assert_retry_succeeds(trial_runs, router)

        assert trial_runs.get(started.id) is not None
        trial_runs.purge_expired(now=time.time() + TRIAL_RUN_TTL_SECONDS + 1)
        assert trial_runs.get(started.id) is None

    def test_results_older_than_the_ttl_are_purged(self, trial_runs: TrialRunManager):
        stale = trial_runs.root / "stale"
        stale.mkdir(parents=True)
        (stale / "result.json").write_text("{}", encoding="utf-8")
        fresh = trial_runs.root / "fresh"
        fresh.mkdir(parents=True)

        removed = trial_runs.purge_expired(now=time.time() + TRIAL_RUN_TTL_SECONDS + 1)

        assert removed == 2
        assert not stale.exists()
        assert not fresh.exists()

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
        assert trial_runs.artifact_path(started.id) is not None
        aged = time.time() - TRIAL_RUN_TTL_SECONDS - 1
        os.utime(trial_runs.root / started.id, (aged, aged))

        assert trial_runs.get(started.id) is None
        assert trial_runs.artifact_path(started.id) is None

    def test_a_result_within_the_ttl_survives(self, trial_runs: TrialRunManager):
        recent = trial_runs.root / "recent"
        recent.mkdir(parents=True)

        assert trial_runs.purge_expired() == 0
        assert recent.exists()
