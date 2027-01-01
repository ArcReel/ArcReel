"""ledger 直驱缝测试：直接驱动记账括号 / resume / Agent 轮次 / union 分发。

特征化矩阵（tests/test_accounting_characterization.py）从生成器公开方法端到端锁落库行为；
本文件补齐矩阵覆盖不到的 CM 契约语义：块内 call_id 可用、漏调成功声明抛 RuntimeError、
Exception 翻 failed（可识别的失败类别另落 error_code + error_params）后重抛、记账失败不吞原异常、
CancelledError 结算 cancelled 后重抛。
"""

import asyncio
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
import time_machine
from openai import BadRequestError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from arcreel_catalog_core import parse_entry
from arcreel_market_core.video_backend_contract import ResumeExpiredError
from lib.agent.pricing import AgentPricing
from lib.backends.audio_backends.base import AudioSynthesisRequest
from lib.backends.audio_backends.dashscope_speech_synthesizer import DashScopeSpeechSynthesizerBackend
from lib.backends.http_status_errors import ArtifactDownloadError, ProviderTaskFailedError
from lib.backends.providers import CallPurpose, CallStatus
from lib.backends.text_backends.base import TextGenerationResult, merge_billed_usage
from lib.backends.voice_sources import PresetVoice
from lib.billing.ledger import Ledger
from lib.billing.metering import Usage
from lib.db.models.api_call import ApiCall
from lib.db.models.task import Task
from lib.db.repositories.usage_repo import UsageRepository
from tests.http_capture import capture_http
from tests.integration.lib.billing.factories import agent_call

_HTTP_REQUEST = httpx2.Request("POST", "https://provider.example/v1/videos")


def _download_error_from_status(status: int) -> ArtifactDownloadError:
    """产物下载失败：状态码在它包裹的下载异常上，分类沿 ``__cause__`` 取。"""
    exc = ArtifactDownloadError(detail=f"{status} response")
    exc.__cause__ = httpx2.HTTPStatusError(
        f"{status} response",
        request=_HTTP_REQUEST,
        response=httpx2.Response(status, request=_HTTP_REQUEST),
    )
    return exc


async def _only_row(db_factory: async_sessionmaker) -> ApiCall:
    async with db_factory() as session:
        rows = (await session.execute(select(ApiCall))).scalars().all()
    assert len(rows) == 1, f"期望恰好 1 行，实际 {len(rows)}"
    return rows[0]


@dataclass
class _ImgResult:
    usage_tokens: int | None = 8
    image_input_tokens: int | None = None
    image_output_tokens: int | None = None
    text_input_tokens: int | None = None
    text_output_tokens: int | None = None
    usage: Usage | None = None


@dataclass
class _AudioResult:
    text: str = "念" * 25_000
    input_tokens: int | None = None
    audio_output_tokens: int | None = None
    billed_characters: int | None = None


@dataclass
class _VideoResult:
    usage_tokens: int | None = 0
    generate_audio: bool | None = False
    duration_seconds: int = 15


def _text_result(
    *, input_tokens: int | None = 100, output_tokens: int | None = 50, **cache_tokens: int
) -> TextGenerationResult:
    return TextGenerationResult(
        text="ok", provider="p", model="m", input_tokens=input_tokens, output_tokens=output_tokens, **cache_tokens
    )


class TestSettlementDispatch:
    """通过公开 Ledger.record 验证各渠道结果提取与落库计量。"""

    async def test_image_extracts_token_fields(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        async with ledger.record(project_name="demo", call_type="image", model="m", provider="gemini-aistudio") as call:
            call.success(_ImgResult(usage_tokens=8))
        row = await _only_row(db_factory)
        assert row.usage_tokens == 8

    async def test_audio_reports_raw_text_and_records_character_count(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        async with ledger.record(
            project_name="demo", call_type="audio", model="qwen3-tts-flash", provider="dashscope"
        ) as call:
            call.success(_AudioResult(text="念" * 25_000))
        row = await _only_row(db_factory)
        assert row.usage_tokens == 25_000
        assert row.currency == "CNY"
        assert row.cost_amount is not None
        assert row.cost_amount > 0

    async def test_audio_prefers_the_billed_character_count_the_provider_reports(
        self, db_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from tests.catalog_support import catalog_of, install_catalog

        entry = parse_entry(
            {
                "maker": "alibaba",
                "name": "qwen-audio-3.1-tts-plus",
                "media_type": "audio",
                "display_name": "TTS",
                "facts": {},
                "price": {
                    "currency": "CNY",
                    "meters": [{"meter": "characters", "dims": [], "rows": [{"when": {}, "price": 3.0}]}],
                },
            }
        )
        install_catalog(monkeypatch, catalog_of((entry,), {"dashscope": (entry.key.ref,)}))
        ledger = Ledger(session_factory=db_factory)
        backend = DashScopeSpeechSynthesizerBackend(api_key="sk", model=entry.name)
        request = AudioSynthesisRequest(
            text="你好，世界", voice_source=PresetVoice("longanhuan_v3.1"), output_path=tmp_path / "out.wav"
        )
        with capture_http() as http:
            url = "https://audio.example.com/out.wav"
            http.post("https://dashscope.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer").respond(
                json={
                    "output": {"audio": {"url": url}},
                    "usage": {"characters": 7, "input_tokens": 12, "output_tokens": 340},
                }
            )
            http.get(url).respond(content=b"audio")
            async with ledger.record(
                project_name="demo", call_type="audio", model=backend.model, provider=backend.name
            ) as call:
                call.success(await backend.synthesize(request))
        row = await _only_row(db_factory)
        assert row.usage_tokens == 7
        assert (row.input_tokens, row.output_tokens) == (12, 340)
        assert row.currency == "CNY"
        assert row.cost_amount == pytest.approx(0.0021)

    async def test_video_transcribes_duration_to_billed(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        async with ledger.record(
            project_name="demo", call_type="video", model="m", provider="gemini", duration_seconds=6
        ) as call:
            call.success(_VideoResult(duration_seconds=15, generate_audio=False))
        row = await _only_row(db_factory)
        assert row.duration_seconds == 15
        assert row.generate_audio is False

    async def test_text_splits_total_input_into_non_overlapping_meters(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        async with ledger.record(
            project_name="demo", call_type="text", model="claude-sonnet-4-6", provider="anthropic"
        ) as call:
            call.success(
                _text_result(input_tokens=100, output_tokens=50, cache_read_tokens=30, cache_write_1h_tokens=20)
            )
        row = await _only_row(db_factory)
        assert (row.input_tokens, row.output_tokens, row.cache_read_tokens, row.cache_write_1h_tokens) == (
            100,
            50,
            30,
            20,
        )
        # claude-sonnet-4-6 (USD / 1M): uncached=3.0, cache_read=0.3, cache_write_1h=6.0, output=15.0
        # 100 total input - 30 cache_read - 20 cache_write_1h = 50 uncached input tokens.
        expected_cost = (50 * 3.0 + 30 * 0.3 + 20 * 6.0 + 50 * 15.0) / 1_000_000
        assert row.currency == "USD"
        assert row.cost_amount == pytest.approx(expected_cost)

    async def test_text_fallback_reports_one_usage_per_billed_request(self, db_factory: async_sessionmaker) -> None:
        # qwen-plus (CNY / 1M) crosses context_tier at 128k:
        # tier 0 (<128k): uncached=0.8, cache_read=0.16, output=2.0
        # tier 128k (>=128k): uncached=2.4, cache_read=0.48, output=20.0
        # Each individual call is 80k input (<128k), whereas a naive merged Usage would be 160k (>=128k).
        kept = _text_result(input_tokens=80_000, output_tokens=1_000)
        merge_billed_usage(kept, _text_result(input_tokens=80_000, output_tokens=1_000, cache_read_tokens=20_000))
        ledger = Ledger(session_factory=db_factory)
        async with ledger.record(
            project_name="demo", call_type="text", model="qwen-plus", provider="dashscope"
        ) as call:
            call.success(kept)
        row = await _only_row(db_factory)
        assert (row.input_tokens, row.output_tokens, row.cache_read_tokens) == (160_000, 2_000, 20_000)
        expected_per_request = ((80_000 * 0.8 + 1_000 * 2.0) + (60_000 * 0.8 + 20_000 * 0.16 + 1_000 * 2.0)) / 1_000_000
        assert row.currency == "CNY"
        assert row.cost_amount == pytest.approx(expected_per_request)

    async def test_unknown_channel_raises(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        with pytest.raises(AssertionError, match="Expected code to be unreachable"):
            async with ledger.record(project_name="demo", call_type="bogus", model="m", provider="p") as call:
                call.success(object())


def _fail_settlement(monkeypatch: pytest.MonkeyPatch, fail_on: CallStatus) -> list[CallStatus]:
    attempts: list[CallStatus] = []
    finish_call = UsageRepository.finish_call

    async def finish(repo: UsageRepository, call_id: int, *, status: CallStatus, **kwargs: Any) -> bool:
        attempts.append(status)
        if status == fail_on:
            raise RuntimeError("settlement write down")
        return await finish_call(repo, call_id, status=status, **kwargs)

    monkeypatch.setattr(UsageRepository, "finish_call", finish)
    return attempts


class TestRecordBracket:
    async def test_call_id_available_in_block_and_success_flips_row(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        seen_call_id: int | None = None
        async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic") as call:
            seen_call_id = call.call_id
            call.success(_text_result(input_tokens=100, output_tokens=50))

        assert seen_call_id is not None
        assert seen_call_id > 0
        row = await _only_row(db_factory)
        assert row.status == "success"
        assert row.input_tokens == 100
        assert row.output_tokens == 50

    async def test_exception_flips_failed_and_reraises(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        with pytest.raises(ValueError, match="boom"):
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic"):
                raise ValueError("boom" * 200)

        row = await _only_row(db_factory)
        assert row.status == "failed"
        assert row.error_message is not None
        assert len(row.error_message) == 500

    async def test_cancellation_settles_cancelled_zero_cost_and_reraises(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        caught = False
        try:
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic"):
                raise asyncio.CancelledError()
        except asyncio.CancelledError:
            caught = True

        assert caught, "expected CancelledError to propagate"

        row = await _only_row(db_factory)
        assert row.status == "cancelled"
        assert row.cost_amount == 0.0
        assert row.finished_at is not None
        assert row.error_message is None

    async def test_cancel_during_success_settlement_lands_the_write_then_reraises(
        self, db_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """取消打在成功结算的写入上：写入照常落地（真实费用），取消随后传播，行不留 pending。"""
        ledger = Ledger(session_factory=db_factory)
        outer = asyncio.current_task()
        assert outer is not None
        real_finish_call = UsageRepository.finish_call
        write_done = False

        async def _cancel_then_finish(repo: UsageRepository, *args: Any, **kwargs: Any) -> None:
            nonlocal write_done
            if kwargs.get("status") is CallStatus.SUCCESS:
                outer.cancel()
                await asyncio.sleep(0.05)
            await real_finish_call(repo, *args, **kwargs)
            write_done = True

        monkeypatch.setattr(UsageRepository, "finish_call", _cancel_then_finish)

        with pytest.raises(asyncio.CancelledError):
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic") as call:
                call.success(_text_result(input_tokens=100, output_tokens=50))

        assert write_done, "取消重抛之前写入已经落地"
        row = await _only_row(db_factory)
        assert row.status == "success"
        assert row.input_tokens == 100
        assert row.output_tokens == 50
        assert row.finished_at is not None

    async def test_cancel_during_open_write_settles_cancelled_then_reraises(
        self, db_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """取消打在开账写入上（pending 行已提交、id 尚未返回）：等写入落地后按 cancelled 结算再传播取消。"""
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)
        real_start_call = UsageRepository.start_call
        committed = asyncio.Event()
        release = asyncio.Event()

        async def _commit_then_hold(repo: UsageRepository, **kwargs: Any) -> int:
            call_id = await real_start_call(repo, **kwargs)
            committed.set()
            await release.wait()
            return call_id

        monkeypatch.setattr(UsageRepository, "start_call", _commit_then_hold)
        entered = False

        async def _run() -> None:
            nonlocal entered
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic"):
                entered = True

        task = asyncio.create_task(_run())
        await committed.wait()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert not entered, "取消发生在开账期间，括号块不应执行"
        row = await _only_row(db_factory)
        assert row.status == "cancelled"
        assert row.cost_amount == 0.0
        assert row.finished_at is not None
        assert [(project, [c["status"] for c in changes]) for project, changes in publisher.batches] == [
            ("demo", ["cancelled"])
        ]

    async def test_cancellation_settlement_failure_still_reraises_cancellation(
        self, db_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """取消分支记账写入自身抛异常时，取消必须照常冒泡（行留 pending 交兜底处理）。"""

        attempts = _fail_settlement(monkeypatch, CallStatus.CANCELLED)
        ledger = Ledger(session_factory=db_factory)

        with pytest.raises(asyncio.CancelledError):
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic"):
                raise asyncio.CancelledError()

        assert attempts == [CallStatus.CANCELLED]
        assert (await _only_row(db_factory)).status == "pending"

    async def test_record_persists_task_purpose_session_and_inputs(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        inputs = {"reference_images": [{"path": "characters/婉儿.png", "label": "角色", "role": "array"}]}
        async with ledger.record(
            project_name="demo",
            call_type="image",
            model="m",
            provider="gemini-aistudio",
            prompt="p" * 900,
            task_id="T-1",
            purpose=CallPurpose.GENERATION_TASK,
            session_id="s1",
            inputs=inputs,
        ) as call:
            call.success(_ImgResult())

        row = await _only_row(db_factory)
        assert row.task_id == "T-1"
        assert row.purpose == "generation_task"
        assert row.session_id == "s1"
        assert row.inputs == inputs
        assert row.prompt == "p" * 900

    async def test_generate_audio_stays_null_unless_the_caller_declares_it(
        self, db_factory: async_sessionmaker
    ) -> None:
        """``generate_audio`` 只对视频有意义：调用方不声明就留空，不给非视频行填一个默认值。"""
        ledger = Ledger(session_factory=db_factory)
        async with ledger.record(project_name="demo", call_type="image", model="m", provider="gemini-aistudio") as call:
            call.success(_ImgResult())
        async with ledger.record(
            project_name="demo", call_type="video", model="m", provider="gemini-aistudio", generate_audio=False
        ) as call:
            call.success(_VideoResult(duration_seconds=6, generate_audio=False))

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall).order_by(ApiCall.id))).scalars().all()
        assert [row.call_type for row in rows] == ["image", "video"]
        assert rows[0].generate_audio is None
        assert rows[1].generate_audio is False

    @pytest.mark.parametrize(
        ("exc", "expected_code", "expected_params"),
        [
            pytest.param(
                httpx2.HTTPStatusError(
                    "429 response",
                    request=_HTTP_REQUEST,
                    response=httpx2.Response(429, headers={"Retry-After": "30"}, request=_HTTP_REQUEST),
                ),
                "rate_limited",
                {"retry_after_seconds": 30},
                id="rate_limited",
            ),
            pytest.param(
                httpx2.HTTPStatusError(
                    "429 response",
                    request=_HTTP_REQUEST,
                    response=httpx2.Response(429, headers={"Retry-After": "9" * 5000}, request=_HTTP_REQUEST),
                ),
                "rate_limited",
                {},
                id="oversized-retry-after",
            ),
            pytest.param(
                ProviderTaskFailedError("filtered", provider_code="content_filter"),
                "content_policy",
                {},
                id="video-content-filter",
            ),
            pytest.param(
                BadRequestError(
                    "rejected",
                    response=httpx2.Response(400, request=_HTTP_REQUEST),
                    body={"code": "content_policy_violation"},
                ),
                "content_policy",
                {},
                id="content_policy",
            ),
            pytest.param(TimeoutError("任务超时（600秒）"), "timeout", {}, id="timeout"),
            pytest.param(_download_error_from_status(404), "download_failed", {"status": 404}, id="download_failed"),
        ],
    )
    async def test_failure_lands_error_code_and_params_beside_the_raw_message(
        self,
        db_factory: async_sessionmaker,
        exc: Exception,
        expected_code: str,
        expected_params: dict[str, object],
    ) -> None:
        ledger = Ledger(session_factory=db_factory)
        with pytest.raises(type(exc)):
            async with ledger.record(project_name="demo", call_type="video", model="m", provider="kling"):
                raise exc

        row = await _only_row(db_factory)
        assert row.status == "failed"
        assert row.error_code == expected_code
        assert row.error_params == expected_params
        assert row.error_message == str(exc)

    async def test_unrecognised_failure_leaves_code_and_params_empty(self, db_factory: async_sessionmaker) -> None:
        ledger = Ledger(session_factory=db_factory)
        with pytest.raises(ValueError, match="API 未返回图片"):
            async with ledger.record(project_name="demo", call_type="image", model="m", provider="gemini-aistudio"):
                raise ValueError("API 未返回图片")

        row = await _only_row(db_factory)
        assert row.status == "failed"
        assert row.error_code is None
        assert row.error_params is None
        assert row.error_message == "API 未返回图片"

    async def test_accounting_failure_does_not_swallow_original_exception(
        self, db_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """失败分支记账写入自身抛异常时，必须让原异常照常冒泡（不被记账错误遮蔽）。"""

        attempts = _fail_settlement(monkeypatch, CallStatus.FAILED)
        ledger = Ledger(session_factory=db_factory)

        with pytest.raises(ValueError, match="original"):
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic"):
                raise ValueError("original")

        assert attempts == [CallStatus.FAILED]
        assert (await _only_row(db_factory)).status == "pending"

    async def test_success_write_failure_flips_failed_and_reraises(
        self, db_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """call.success() 已声明，但成功结算写入本身抛异常时，须尝试翻 failed 而非永久留 pending。"""

        attempts = _fail_settlement(monkeypatch, CallStatus.SUCCESS)
        ledger = Ledger(session_factory=db_factory)

        with pytest.raises(RuntimeError, match="settlement write down"):
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic") as call:
                call.success(_text_result(input_tokens=1, output_tokens=1))

        assert attempts == [CallStatus.SUCCESS, CallStatus.FAILED]
        assert (await _only_row(db_factory)).status == "failed"


async def _seed_pending_video(db_factory: async_sessionmaker) -> int:
    async with db_factory() as session:
        return await UsageRepository(session).start_call(
            project_name="demo",
            call_type="video",
            model="veo-3.1-generate-preview",
            duration_seconds=8,
            provider="gemini",
        )


class TestResumeAndAgentTurn:
    async def test_resume_success_flips_pending_by_call_id(self, db_factory: async_sessionmaker) -> None:
        call_id = await _seed_pending_video(db_factory)
        ledger = Ledger(session_factory=db_factory)

        affected = await ledger.resume_success(
            call_id=call_id, result=_VideoResult(duration_seconds=6, generate_audio=False)
        )
        assert affected == 1

        row = await _only_row(db_factory)
        assert row.status == "success"
        assert row.duration_seconds == 6

    async def test_resume_failed_flips_pending_zero_cost_and_empty_error_columns(
        self, db_factory: async_sessionmaker
    ) -> None:
        call_id = await _seed_pending_video(db_factory)
        ledger = Ledger(session_factory=db_factory)

        affected = await ledger.resume_failed(call_id=call_id)
        assert affected == 1

        row = await _only_row(db_factory)
        assert row.status == "failed"
        assert row.cost_amount == 0.0
        assert (row.error_message, row.error_code, row.error_params) == (None, None, None)

    async def test_resume_failed_lands_the_raw_message_of_the_expired_exception(
        self, db_factory: async_sessionmaker
    ) -> None:
        """续跑过期的失败原文只有调用方手上有；不传就只剩一个裸「失败」。"""
        call_id = await _seed_pending_video(db_factory)
        ledger = Ledger(session_factory=db_factory)
        expired = ResumeExpiredError(job_id="job-1", provider="ark")

        affected = await ledger.resume_failed(call_id=call_id, failure=expired)

        assert affected == 1
        row = await _only_row(db_factory)
        assert row.status == "failed"
        assert row.error_message == str(expired)
        assert (row.error_code, row.error_params) == (None, None)

    async def test_resume_failed_classifies_the_exception_it_is_given(self, db_factory: async_sessionmaker) -> None:
        """认得出类别的异常在 resume 路径也落码，与记账括号同一口径。"""
        call_id = await _seed_pending_video(db_factory)
        ledger = Ledger(session_factory=db_factory)
        exc = httpx2.HTTPStatusError(
            "429 response",
            request=_HTTP_REQUEST,
            response=httpx2.Response(429, headers={"Retry-After": "30"}, request=_HTTP_REQUEST),
        )

        await ledger.resume_failed(call_id=call_id, failure=exc)

        row = await _only_row(db_factory)
        assert row.error_code == "rate_limited"
        assert row.error_params == {"retry_after_seconds": 30}
        assert row.error_message == str(exc)

    async def test_resume_failed_takes_a_plain_failure_text(self, db_factory: async_sessionmaker) -> None:
        """派发前判死的出口手上没有异常，只有一段原文——照落，无码。"""
        call_id = await _seed_pending_video(db_factory)
        ledger = Ledger(session_factory=db_factory)

        await ledger.resume_failed(call_id=call_id, failure="provider has no video capacity")

        row = await _only_row(db_factory)
        assert row.error_message == "provider has no video capacity"
        assert (row.error_code, row.error_params) == (None, None)

    async def test_resume_cancelled_flips_pending_zero_cost(self, db_factory: async_sessionmaker) -> None:
        call_id = await _seed_pending_video(db_factory)
        ledger = Ledger(session_factory=db_factory)

        affected = await ledger.resume_cancelled(call_id=call_id)

        assert affected == 1
        row = await _only_row(db_factory)
        assert row.status == "cancelled"
        assert row.cost_amount == 0.0

    async def test_cancel_during_agent_turn_write_still_lands_the_rows(
        self, db_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """取消打在 Agent 轮次的写入上：等这一轮的行落库、事件发出后再传播取消，已产生的费用不丢。"""
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)
        real_record = UsageRepository.record_agent_turn
        committed = asyncio.Event()
        release = asyncio.Event()

        async def _commit_then_hold(repo: UsageRepository, **kwargs: Any) -> list[int]:
            call_ids = await real_record(repo, **kwargs)
            committed.set()
            await release.wait()
            return call_ids

        monkeypatch.setattr(UsageRepository, "record_agent_turn", _commit_then_hold)
        task = asyncio.create_task(
            ledger.record_agent_turn(
                project_name="demo",
                session_id="s1",
                prompt="u",
                user_id="default",
                provider="agent-1",
                pricing=AgentPricing(provider_id="agent-1", source_kind="direct"),
                status=CallStatus.CANCELLED,
                calls=[agent_call("claude-sonnet-4-6"), agent_call("claude-haiku-4-5")],
            )
        )
        await committed.wait()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall).order_by(ApiCall.id))).scalars().all()
        assert [(row.model, row.status, row.cost_amount) for row in rows] == [
            ("claude-sonnet-4-6", "cancelled", pytest.approx(3.0)),
            ("claude-haiku-4-5", "cancelled", pytest.approx(1.0)),
        ]
        assert [(project, [c["status"] for c in changes]) for project, changes in publisher.batches] == [
            ("demo", ["cancelled", "cancelled"])
        ]


class _RecordingPublisher:
    """记下发上项目变更总线的 (project_name, changes)。"""

    def __init__(self) -> None:
        self.batches: list[tuple[str, list[dict[str, Any]]]] = []

    def __call__(self, project_name: str, changes: Any) -> None:
        self.batches.append((project_name, [dict(change) for change in changes]))


class TestSettlementEvents:
    """结算即项目事件：usage_record / recorded 随三种终态发出，pending 与无项目名不发。"""

    async def test_success_emits_recorded_change_with_project(self, db_factory: async_sessionmaker) -> None:
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)

        async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic") as call:
            assert publisher.batches == [], "pending 阶段不发事件"
            call.success(_text_result())

        row = await _only_row(db_factory)
        assert publisher.batches == [
            (
                "demo",
                [
                    {
                        "entity_type": "usage_record",
                        "action": "recorded",
                        "entity_id": str(row.id),
                        "label": str(row.id),
                        "important": False,
                        "status": "success",
                    }
                ],
            )
        ]

    async def test_lost_success_commit_ack_does_not_reverse_the_charge(
        self, db_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)
        real_commit = db_factory.class_.commit

        async def commit_then_disconnect(session):
            await real_commit(session)
            monkeypatch.setattr(db_factory.class_, "commit", real_commit)
            raise ConnectionError("lost commit acknowledgement")

        async def charge() -> None:
            async with ledger.record(
                project_name="demo", call_type="audio", model="qwen3-tts-flash", provider="dashscope"
            ) as call:
                monkeypatch.setattr(db_factory.class_, "commit", commit_then_disconnect)
                call.success(_AudioResult())

        with pytest.raises(ConnectionError, match="lost commit acknowledgement"):
            await charge()

        row = await _only_row(db_factory)
        assert row.status == "success"
        assert row.cost_amount is not None
        assert row.cost_amount > 0
        assert row.error_message is None
        assert not any(change["status"] == "failed" for _, changes in publisher.batches for change in changes)

    async def test_failure_emits_recorded_change(self, db_factory: async_sessionmaker) -> None:
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)

        with pytest.raises(ValueError, match="boom"):
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic"):
                raise ValueError("boom")

        assert [(project, [c["status"] for c in changes]) for project, changes in publisher.batches] == [
            ("demo", ["failed"])
        ]

    async def test_cancellation_emits_recorded_change(self, db_factory: async_sessionmaker) -> None:
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)

        with pytest.raises(asyncio.CancelledError):
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic"):
                raise asyncio.CancelledError()

        assert [(project, [c["status"] for c in changes]) for project, changes in publisher.batches] == [
            ("demo", ["cancelled"])
        ]

    async def test_row_left_pending_emits_nothing(self, db_factory: async_sessionmaker) -> None:
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)

        with pytest.raises(RuntimeError, match=re.escape("未调用 call.success")):
            async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic"):
                pass

        assert (await _only_row(db_factory)).status == "pending"
        assert publisher.batches == []

    async def test_call_without_project_name_emits_nothing(self, db_factory: async_sessionmaker) -> None:
        """端点试跑没有项目归属，事件无处可送。"""
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)

        async with ledger.record(
            project_name=None,
            scope_kind="endpoint_trial",
            call_type="text",
            model="m",
            provider="anthropic",
            purpose=CallPurpose.ENDPOINT_TRIAL,
        ) as call:
            call.success(_text_result())

        assert (await _only_row(db_factory)).status == "success"
        assert publisher.batches == []

    async def test_resume_emits_once_and_stays_silent_on_idempotent_replay(
        self, db_factory: async_sessionmaker
    ) -> None:
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)
        call_id = await _seed_pending_video(db_factory)

        assert await ledger.resume_success(call_id=call_id, result=_VideoResult(duration_seconds=6)) == 1
        before = await _only_row(db_factory)
        assert (before.status, before.duration_seconds) == ("success", 6)

        assert await ledger.resume_success(call_id=call_id, result=_VideoResult(duration_seconds=12)) == 0
        after = await _only_row(db_factory)
        assert (after.status, after.duration_seconds, after.cost_amount, after.finished_at) == (
            before.status,
            before.duration_seconds,
            before.cost_amount,
            before.finished_at,
        )

        assert [(project, [c["status"] for c in changes]) for project, changes in publisher.batches] == [
            ("demo", ["success"])
        ]

    async def test_publisher_failure_does_not_break_settlement(self, db_factory: async_sessionmaker) -> None:
        """事件只是实时性优化：发布炸了，账照样落，调用方看不见异常。"""

        attempts = _RecordingPublisher()

        def _boom(project_name: str, changes: Any) -> None:
            attempts(project_name, changes)
            raise RuntimeError("bus down")

        ledger = Ledger(session_factory=db_factory, publish_change=_boom)
        async with ledger.record(project_name="demo", call_type="text", model="m", provider="anthropic") as call:
            call.success(_text_result())

        assert [(project, [change["status"] for change in changes]) for project, changes in attempts.batches] == [
            ("demo", ["success"])
        ]
        assert (await _only_row(db_factory)).status == "success"


class TestSettleInterruptedCalls:
    """启动收口：翻掉无存活任务的 pending 行，并按项目分组发结算事件。"""

    async def test_settles_orphan_rows_and_emits_one_batch_per_project(self, db_factory: async_sessionmaker) -> None:
        publisher = _RecordingPublisher()
        ledger = Ledger(session_factory=db_factory, publish_change=publisher)
        cutoff = datetime(2026, 1, 1, tzinfo=UTC)
        assert await ledger.settle_interrupted_calls(taskless_started_before=cutoff) == 0
        assert publisher.batches == []

        task_expectations = [
            ("queued", "pending", None),
            ("running", "pending", None),
            ("cancelled", "cancelled", None),
            ("succeeded", "failed", None),
            ("failed", "failed", None),
            ("purged", "failed", "interrupted"),
        ]
        expected: dict[int, tuple[str, str | None, float | None]] = {}

        async with db_factory() as session:
            session.add_all(
                Task(
                    task_id=state,
                    project_name="demo",
                    task_type="video",
                    media_type="video",
                    resource_id=state,
                    status=state,
                    queued_at=cutoff,
                    updated_at=cutoff,
                )
                for state, _, _ in task_expectations
                if state != "purged"
            )
            await session.commit()
            repo = UsageRepository(session)

            # 活任务和已结束任务都在截止时刻之后记账，只有无任务的调用受截止时刻限制。
            with time_machine.travel(cutoff + timedelta(seconds=1), tick=False):
                for state, status, error in task_expectations:
                    call_id = await repo.start_call(
                        project_name="demo",
                        call_type="video",
                        model="m",
                        provider="anthropic",
                        task_id=state,
                        billing_mode="subscription",
                    )
                    expected[call_id] = (status, error, None)

            old_calls = {}
            with time_machine.travel(cutoff - timedelta(seconds=1), tick=False):
                for project in ("demo", "other"):
                    old_calls[project] = await repo.start_call(
                        project_name=project, call_type="text", model="m", provider="anthropic"
                    )

            with time_machine.travel(cutoff, tick=False) as clock:
                for offset in (0, 1):
                    clock.move_to(cutoff + timedelta(seconds=offset))
                    call_id = await repo.start_call(
                        project_name="demo", call_type="text", model="m", provider="anthropic"
                    )
                    expected[call_id] = ("pending", None, 0.0)

        def batches():
            return [
                (project, sorted((change["entity_id"], change["status"]) for change in changes))
                for project, changes in publisher.batches
            ]

        task_events = sorted(
            (str(call_id), status) for call_id, (status, _, _) in expected.items() if status != "pending"
        )
        assert await ledger.settle_interrupted_calls(taskless_started_before=None) == 4
        assert batches() == [("demo", task_events)]

        assert await ledger.settle_interrupted_calls(taskless_started_before=cutoff) == 2
        for call_id in old_calls.values():
            expected[call_id] = ("failed", "interrupted", 0.0)
        assert sorted(batches()) == sorted(
            [("demo", task_events), *((project, [(str(call_id), "failed")]) for project, call_id in old_calls.items())]
        )

        async with db_factory() as session:
            rows = (await session.execute(select(ApiCall))).scalars().all()
        assert {row.id: (row.status, row.error_code, row.cost_amount) for row in rows} == expected
        for row in rows:
            assert (row.finished_at is None) == (expected[row.id][0] == "pending")
            assert row.api_equivalent_cost is None
            assert row.duration_ms is None

        assert await ledger.settle_interrupted_calls(taskless_started_before=cutoff) == 0
        assert len(publisher.batches) == 3
