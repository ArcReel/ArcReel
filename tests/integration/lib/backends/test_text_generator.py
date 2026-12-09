"""Tests for TextGenerator wrapper."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.backends.providers import CallPurpose
from lib.backends.text_backends.base import (
    TextCapability,
    TextGenerationRequest,
    TextGenerationResult,
    TextOutputTruncatedError,
)
from lib.backends.text_generator import TextGenerator
from lib.billing.ledger import Ledger
from lib.billing.metering import RequestTokens
from lib.db.models.api_call import ApiCall


@dataclass
class _Wired:
    """记账写侧注入 Ledger，读侧直查 api_calls 行，共享同一内存库。"""

    ledger: Ledger
    session_factory: async_sessionmaker[AsyncSession]

    async def stored_calls(self, project_name: str | None = None) -> list[ApiCall]:
        stmt = select(ApiCall).order_by(ApiCall.id)
        if project_name is not None:
            stmt = stmt.where(ApiCall.project_name == project_name)
        async with self.session_factory() as session:
            return list((await session.execute(stmt)).scalars().all())


@pytest.fixture
async def wired(db_factory):
    return _Wired(ledger=Ledger(session_factory=db_factory), session_factory=db_factory)


@dataclass
class _FakeTextBackend:
    name: str = "gemini"
    model: str = "gemini-3-flash-preview"
    result: TextGenerationResult | None = None
    error: BaseException | None = None
    handler: Callable[[TextGenerationRequest], Awaitable[TextGenerationResult]] | None = None
    requests: list[TextGenerationRequest] = field(default_factory=list)

    @property
    def capabilities(self) -> set[TextCapability]:
        return {TextCapability.TEXT_GENERATION}

    async def generate(self, request: TextGenerationRequest) -> TextGenerationResult:
        self.requests.append(request)
        if self.handler is not None:
            return await self.handler(request)
        if self.error is not None:
            raise self.error
        if self.result is not None:
            return self.result
        return TextGenerationResult(
            text="生成的文本",
            provider=self.name,
            model=self.model,
            input_tokens=100,
            output_tokens=50,
        )


class TestTextGenerator:
    async def test_generate_records_usage_on_success(self, wired):
        backend = _FakeTextBackend()
        gen = TextGenerator(backend, wired.ledger, "gemini-aistudio", purpose=CallPurpose.SCRIPT_GENERATION)

        result = await gen.generate(TextGenerationRequest(prompt="测试"), project_name="demo")

        assert result.text == "生成的文本"
        assert result.input_tokens == 100
        assert result.output_tokens == 50

        calls = await wired.stored_calls("demo")
        assert len(calls) == 1
        item = calls[0]
        assert item.call_type == "text"
        assert item.status == "success"
        assert item.input_tokens == 100
        assert item.output_tokens == 50
        assert item.provider == "gemini-aistudio"
        assert item.cost_amount == pytest.approx((100 * 0.50 + 50 * 3.00) / 1_000_000)

    async def test_generate_records_usage_on_failure(self, wired):
        backend = _FakeTextBackend(error=RuntimeError("API 超时"))
        gen = TextGenerator(backend, wired.ledger, "gemini-aistudio", purpose=CallPurpose.SCRIPT_GENERATION)

        with pytest.raises(RuntimeError, match="API 超时"):
            await gen.generate(TextGenerationRequest(prompt="测试"), project_name="demo")

        calls = await wired.stored_calls("demo")
        assert len(calls) == 1
        item = calls[0]
        assert item.status == "failed"
        assert item.cost_amount == 0.0
        assert "API 超时" in item.error_message

    async def test_generate_without_project_name(self, wired):
        backend = _FakeTextBackend()
        gen = TextGenerator(backend, wired.ledger, "gemini-aistudio", purpose=CallPurpose.SCRIPT_GENERATION)

        result = await gen.generate(TextGenerationRequest(prompt="工具箱调用"))

        assert result.text == "生成的文本"
        calls = await wired.stored_calls()
        assert len(calls) == 1
        assert calls[0].project_name == ""


class TestOutputTokenCeiling:
    """文本请求的输出上限取 min(登记值, 64000)，未登记时省略请求上限。"""

    @pytest.mark.parametrize(
        ("registered", "requested", "sent"),
        [
            (8192, 64000, 8192),
            (8192, None, 8192),
            (None, None, None),
            (None, 4000, 4000),
            (128000, 64000, 64000),
            (128000, None, 64000),
            (8192, 4000, 4000),
        ],
    )
    async def test_request_carries_effective_ceiling(self, wired, registered, requested, sent):
        backend = _FakeTextBackend()
        gen = TextGenerator(
            backend,
            wired.ledger,
            "gemini-aistudio",
            purpose=CallPurpose.SCRIPT_GENERATION,
            registered_max_output_tokens=registered,
        )

        await gen.generate(TextGenerationRequest(prompt="测试", max_output_tokens=requested))

        assert backend.requests[-1].max_output_tokens == sent
        assert gen.planning_output_budget == (min(registered, 64000) if registered else 8192)

    async def test_truncation_reports_the_resolved_provider(self, wired):
        backend = _FakeTextBackend(
            error=TextOutputTruncatedError(provider="openai", model="my-model", output_tokens=8192)
        )
        gen = TextGenerator(backend, wired.ledger, "custom-7", purpose=CallPurpose.EPISODE_PLANNING, custom_model=True)

        with pytest.raises(TextOutputTruncatedError) as caught:
            await gen.generate(TextGenerationRequest(prompt="测试", response_schema={"type": "object"}))

        assert caught.value.provider_id == "custom-7"
        assert caught.value.model == "gemini-3-flash-preview"
        assert caught.value.custom_model is True

    async def test_truncated_free_text_raises_only_when_the_caller_needs_it_whole(self, wired):
        backend = _FakeTextBackend(
            result=TextGenerationResult(
                text='{"segments": [', provider="openai", model="my-model", output_tokens=8192, truncated=True
            )
        )
        gen = TextGenerator(backend, wired.ledger, "custom-7", purpose=CallPurpose.SCRIPT_GENERATION, custom_model=True)

        result = await gen.generate(TextGenerationRequest(prompt="测试"))
        assert result.truncated is True

        with pytest.raises(TextOutputTruncatedError) as caught:
            await gen.generate(TextGenerationRequest(prompt="测试"), require_complete=True)

        assert caught.value.provider_id == "custom-7"
        assert caught.value.model == "gemini-3-flash-preview"
        assert caught.value.output_tokens == 8192
        assert caught.value.custom_model is True


async def test_cancellation_after_a_completed_request_settles_at_zero(wired):
    async def cancel_during_fallback(request: TextGenerationRequest) -> TextGenerationResult:
        assert request.on_usage is not None
        request.on_usage(RequestTokens(input_tokens=100, output_tokens=50))
        raise asyncio.CancelledError()

    backend = _FakeTextBackend(handler=cancel_during_fallback)
    generator = TextGenerator(backend, wired.ledger, "gemini-aistudio", purpose=CallPurpose.SCRIPT_GENERATION)
    with pytest.raises(asyncio.CancelledError):
        await generator.generate(TextGenerationRequest(prompt="q"), "demo")
    (call,) = await wired.stored_calls("demo")
    assert (call.status, call.cost_amount) == ("cancelled", 0.0)
