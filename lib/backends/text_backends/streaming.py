"""异步文本协议的流消费、等待边界、复验与逐请求计量。"""

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import aclosing, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, replace

import httpx2

from lib.backends.backend_runtime import is_retryable_http_status
from lib.backends.grok_shared import grok_should_retry
from lib.backends.http_status_errors import TextWaitTimeout as TextWaitTimeout
from lib.backends.text_backends.base import (
    StreamingBodyCounter,
    TextGenerationRequest,
    TextGenerationResult,
    TextOutputTruncatedError,
    TextProgress,
    merge_billed_usage,
    prompt_json_fallback,
    strip_json_code_fence,
    strip_leading_think_block,
    structured_fallback_reason,
)
from lib.infra.retry import resolve_clock

logger = logging.getLogger(__name__)


@dataclass
class TextTaskContext:
    task_id: str
    task_type: str
    on_progress: Callable[[TextProgress], None] | None = None
    characters: int = 0


_text_task: ContextVar[TextTaskContext | None] = ContextVar("text_task", default=None)


def current_text_task() -> TextTaskContext | None:
    return _text_task.get()


@contextmanager
def bind_text_task(context: TextTaskContext) -> Generator[None]:
    token = _text_task.set(context)
    try:
        yield
    finally:
        _text_task.reset(token)


class NativeSchemaRejected(Exception):
    pass


_REASONING_PARAM_PREFIXES = (
    "reasoning",
    "reasoning_effort",
    "thinking",
    "enable_thinking",
    "thinking_config",
    "thinkingconfig",
    "output_config.effort",
)

_SCHEMA_PARAM_PREFIXES = (
    "response_format",
    "text.format",
    "output_config.format",
    "response_schema",
    "responseschema",
    "generation_config.response_schema",
    "generationconfig.responseschema",
)

_STRONG_REASONING_ERROR_RE = re.compile(
    r"reasoning_effort|reasoning\.effort|reasoning\s+effort|enable_thinking"
    r"|thinking_config|thinkingconfig|thinking_level|thinkinglevel"
    r"|output_config\.effort|\beffort\s+(?:parameter|level|value|option)"
    r"|\bthinking\s+(?:mode|type|budget|level|config)"
    r"|\b(?:adaptive|extended)\s+thinking\b"
)

_WEAK_REASONING_ERROR_RE = re.compile(r"\b(?:reasoning|thinking|effort)\b")

_SCHEMA_ERROR_RE = re.compile(
    r"response_format|json_schema|text\.format|output_config\.format|output_format"
    r"|response_schema|responseschema|structured_output|structured\s+output"
    r"|\bschema\b|\bgrammar\b"
)


def extract_protocol_error_info(exc: Exception) -> tuple[str, str, str]:
    """从各家 SDK 协议异常提取归一化的 (param, code, text)。"""
    from grpc.aio import AioRpcError

    raw_param = getattr(exc, "param", None)
    param = raw_param.strip().lower() if isinstance(raw_param, str) else ""

    raw_code = getattr(exc, "code", None)
    code = raw_code.strip().lower() if isinstance(raw_code, str) else ""

    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error_obj = body.get("error")
        if isinstance(error_obj, dict):
            if not param and isinstance(error_obj.get("param"), str):
                param = error_obj["param"].strip().lower()
            if not code and isinstance(error_obj.get("code"), str):
                code = error_obj["code"].strip().lower()
        if not param and isinstance(body.get("detail"), list):
            for item in body["detail"]:
                if isinstance(item, dict) and isinstance(item.get("loc"), list):
                    parts = [str(part).strip().lower() for part in item["loc"] if isinstance(part, str)]
                    if parts and parts[0] == "body":
                        parts = parts[1:]
                    if parts:
                        param = ".".join(parts)
                        break

    text_parts: list[str] = []
    if isinstance(exc, AioRpcError):
        details = exc.details()
        if isinstance(details, str) and details:
            text_parts.append(details)
    else:
        message = getattr(exc, "message", None)
        if isinstance(message, str) and message:
            text_parts.append(message)
        if isinstance(body, (dict, list)):
            text_parts.append(json.dumps(body, ensure_ascii=False))
    if not text_parts:
        text_parts.append(str(exc))
    return param, code, " ".join(text_parts).lower()


def is_reasoning_param_rejection(exc: Exception) -> bool:
    """判断协议错误是否由上游拒绝推理强度/思考参数触发。"""
    param, _, text = extract_protocol_error_info(exc)
    if param.startswith(_REASONING_PARAM_PREFIXES):
        return True
    if param.startswith(_SCHEMA_PARAM_PREFIXES):
        return False
    if _STRONG_REASONING_ERROR_RE.search(text):
        return True
    return bool(_WEAK_REASONING_ERROR_RE.search(text) and not _SCHEMA_ERROR_RE.search(text))


def is_native_schema_rejection(exc: Exception, *, has_reasoning_effort: bool, allow_coded_generic: bool = True) -> bool:
    """判断 400/422 或 INVALID_ARGUMENT 是否属于原生结构化 schema 不兼容（可安全降级到 prompt JSON）。

    当本次请求显式下发了推理强度时，对无明确字段指向的错误必须看到 schema/format 证据才降级，
    避免把上游拒绝 ``effort`` / ``thinking`` 误判为 schema 不兼容并静默掩盖。
    """
    param, code, text = extract_protocol_error_info(exc)
    if code == "invalid_json_schema":
        return True
    if param:
        if param.startswith(_SCHEMA_PARAM_PREFIXES):
            return True
        if param.startswith(_REASONING_PARAM_PREFIXES):
            return False
        if param == "output_config":
            return not has_reasoning_effort or (
                not is_reasoning_param_rejection(exc) and bool(_SCHEMA_ERROR_RE.search(text))
            )
        return False
    if is_reasoning_param_rejection(exc):
        return False
    if has_reasoning_effort:
        if "output_config" in text and not _SCHEMA_ERROR_RE.search(text):
            return False
        return bool(_SCHEMA_ERROR_RE.search(text))
    return allow_coded_generic or not code or bool(_SCHEMA_ERROR_RE.search(text))


@dataclass(frozen=True)
class TextDelta:
    text: str
    thinking: bool = False


type StreamDriver = Callable[[TextGenerationRequest], AsyncGenerator[TextDelta | TextGenerationResult]]


@dataclass(frozen=True)
class WaitLimits:
    idle: float = 180
    total: float = 900


CONNECT_TIMEOUT = 15
DEFAULT_WAIT_LIMITS = WaitLimits()


def _transport_failure(exc: Exception) -> tuple[bool, bool]:
    from grpc.aio import AioRpcError

    candidate: BaseException | None = exc
    seen = set()
    while candidate is not None and id(candidate) not in seen:
        seen.add(id(candidate))
        if isinstance(candidate, (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout, httpx2.ProxyError)):
            return True, False
        if isinstance(candidate, httpx2.TimeoutException):
            return False, True
        status = candidate.response.status_code if isinstance(candidate, httpx2.HTTPStatusError) else None
        if status is None:
            for attr in ("status_code", "code"):
                value = getattr(candidate, attr, None)
                if isinstance(value, int) and not isinstance(value, bool):
                    status = value
                    break
        if isinstance(status, int) and not isinstance(status, bool):
            return is_retryable_http_status(status), False
        if isinstance(candidate, AioRpcError):
            return grok_should_retry(candidate), False
        candidate = candidate.__cause__
    return False, isinstance(exc, TimeoutError)


class _Execution:
    def __init__(self, request: TextGenerationRequest, driver: StreamDriver, model: str, limits: WaitLimits) -> None:
        self.request = request
        self.driver = driver
        self.model = model
        self.limits = limits
        self.clock = resolve_clock(None)
        self.started = self.clock.monotonic()
        self.deadline = self.started + limits.total
        self.first_text: float | None = None
        self.last_delta: float | None = None
        self.output_tokens: int | None = None
        self.characters = 0
        self.retries = 0
        self.fallback = False
        self.truncated = False
        self.received = False
        self.task = _text_task.get()

    def report(self, progress: TextProgress) -> None:
        if self.request.on_progress:
            self.request.on_progress(progress)
        if self.task and self.task.on_progress:
            self.task.on_progress(replace(progress, characters=self.task.characters))

    def complete(self, result: TextGenerationResult) -> TextGenerationResult:
        if self.request.on_usage:
            for tokens in result.request_tokens():
                self.request.on_usage(tokens)
        if result.output_tokens is not None:
            self.output_tokens = (self.output_tokens or 0) + result.output_tokens
        self.truncated = result.truncated
        schema = self.request.response_schema
        if result.truncated and schema is not None:
            raise TextOutputTruncatedError(
                provider=result.provider, model=result.model, output_tokens=result.output_tokens
            )
        result.text = strip_leading_think_block(result.text)
        if schema is not None:
            result.text = strip_json_code_fence(result.text)
        return result

    async def consume(self, wire: TextGenerationRequest, attempt: int) -> TextGenerationResult:
        self.received = False
        counter = StreamingBodyCounter()
        self.report(TextProgress("waiting", self.model, self.characters, attempt=attempt))
        now = self.clock.monotonic()
        idle_deadline = now + self.limits.idle
        async with aclosing(self.driver(wire)) as events:
            while True:
                deadline = min(self.deadline, idle_deadline)
                if now >= self.deadline:
                    raise TextWaitTimeout()
                async with asyncio.timeout(deadline - now):
                    event = await anext(events, None)
                if event is None:
                    raise RuntimeError("Text stream closed without a terminal event")
                self.received = True
                now = self.clock.monotonic()
                if isinstance(event, TextGenerationResult):
                    result = self.complete(event)
                    if now >= deadline:
                        raise TextWaitTimeout()
                    return result
                if now >= deadline:
                    raise TextWaitTimeout()
                if not event.text:
                    continue
                self.last_delta = now
                body, thinking = ("", True) if event.thinking else counter.consume(event.text)
                if body:
                    if self.first_text is None:
                        self.first_text = now
                    if self.request.on_body:
                        try:
                            await self.request.on_body(body)
                        except TimeoutError as exc:
                            # 本地写入失败不能按供应商终态迟到处理。
                            raise RuntimeError("Local text body processing timed out") from exc
                        # 本地提交结算后再开始空闲等待，整次生成的截止时间不顺延。
                        now = self.clock.monotonic()
                    self.characters += len(body)
                    if self.task:
                        self.task.characters += len(body)
                if body or thinking:
                    self.report(TextProgress("receiving", self.model, self.characters, thinking, attempt))
                idle_deadline = now + self.limits.idle

    async def once(self, wire: TextGenerationRequest) -> TextGenerationResult:
        for attempt in range(1, 4):
            if self.clock.monotonic() >= self.deadline:
                raise TextWaitTimeout()
            try:
                return await self.consume(wire, attempt)
            except Exception as exc:
                retryable, timeout = _transport_failure(exc)
                if self.received or not retryable or attempt == 3:
                    if timeout:
                        raise TextWaitTimeout() from exc
                    raise
                self.retries += 1
                self.report(
                    TextProgress("retrying", self.model, self.characters, attempt=attempt + 1, error=type(exc).__name__)
                )
                await self.clock.sleep(min(2**attempt, max(0, self.deadline - self.clock.monotonic())))
        raise AssertionError("unreachable")

    async def generate(self, provider: str, strict: bool) -> TextGenerationResult:
        request = self.request
        if request.response_schema is None:
            return await self.once(request)
        native = None
        if request.snapshot is None or request.snapshot.effective.get("structured_output") is not False:
            with suppress(NativeSchemaRejected):
                native = await self.once(request)
            if native is not None:
                reason = structured_fallback_reason(native.text, request.response_schema, strict=strict)
                if reason is None:
                    return native
                logger.warning("Native schema validation failed: %s characters=%d", reason, len(native.text))
        self.fallback = True
        result = await prompt_json_fallback(request, self.once, provider=provider, model=self.model)
        if native is not None:
            merge_billed_usage(result, native)
        return result


async def execute_stream(
    request: TextGenerationRequest,
    driver: StreamDriver,
    *,
    provider: str,
    protocol: str,
    model: str,
    strict: bool = False,
    limits: WaitLimits = DEFAULT_WAIT_LIMITS,
) -> TextGenerationResult:
    run = _Execution(request, driver, model, limits)
    failure = None
    try:
        async with asyncio.timeout(limits.total):
            result = await run.generate(provider, strict)
            if run.clock.monotonic() >= run.deadline:
                raise TextWaitTimeout()
            return result
    except TimeoutError as exc:
        failure = TextWaitTimeout.code
        raise TextWaitTimeout() from exc
    except BaseException as exc:
        failure = TextWaitTimeout.code if isinstance(exc, TextWaitTimeout) else type(exc).__name__
        raise
    finally:
        now = run.clock.monotonic()
        logger.info(
            "text_generation %s",
            json.dumps(
                {
                    "task_id": run.task.task_id if run.task else None,
                    "task_type": run.task.task_type if run.task else request.task_type,
                    "provider": request.snapshot.provider_id if request.snapshot else provider,
                    "protocol": protocol,
                    "model": model,
                    "input_chars": len(request.prompt) + len(request.system_prompt or ""),
                    "streaming": True,
                    "first_text_seconds": None if run.first_text is None else run.first_text - run.started,
                    "tail_seconds": None if run.last_delta is None else now - run.last_delta,
                    "elapsed_seconds": now - run.started,
                    "received_chars": run.characters,
                    "retries": run.retries,
                    "fallback": run.fallback,
                    "output_tokens": run.output_tokens,
                    "end_reason": "truncated" if run.truncated else ("failed" if failure else "completed"),
                    "failure_code": failure,
                },
                ensure_ascii=False,
            ),
        )
