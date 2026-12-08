"""外部图片 URL 预签名查询串与公网回源 token 脱敏回归测试（HTTP/S3 SDK DEBUG 日志、错误摘要、Agent 输出）。"""

from __future__ import annotations

import logging

import httpx2
import pytest

from lib.infra.logging_config import _install_httpx_url_redaction
from lib.infra.logging_utils import format_kwargs_for_log, redact_diagnostic_text, sanitize_diagnostic_payload
from server.agent_toolset.declaration import Exempt, ToolDeclaration
from server.agent_toolset.envelope import encode_outcome
from server.media_tools.context import tool_error
from server.tool_runtime import ToolOutcome

_SAMPLE_SIG = "sig-fixture-s3-987654321"
_SAMPLE_RELAY_VAL = "val-fixture-relay-abcdef123456"
_PRESIGNED = (
    f"https://bucket.s3.example.com/arcreel-materials/sha256/ab/cd.png"
    f"?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIAFIXTURE/20261129/us-east-1/s3/aws4_request"
    f"&X-Amz-Signature={_SAMPLE_SIG}&X-Amz-Security-Token=SESSION-FIXTURE"
)
_RELAY_URL = f"https://arcreel.example.com/api/v1/external-image-relay/{'a' * 32}.png?token={_SAMPLE_RELAY_VAL}"


def test_redact_diagnostic_text_and_format_kwargs_strip_presigned_and_relay_tokens():
    text = f"fetch failed for {_PRESIGNED} and {_RELAY_URL}"
    cleaned = redact_diagnostic_text(text)
    assert _SAMPLE_SIG not in cleaned
    assert "AKIAFIXTURE" not in cleaned
    assert "SESSION-FIXTURE" not in cleaned
    assert _SAMPLE_RELAY_VAL not in cleaned
    assert "https://bucket.s3.example.com/arcreel-materials/sha256/ab/cd.png?<redacted>" in cleaned
    assert f"https://arcreel.example.com/api/v1/external-image-relay/{'a' * 32}.png?<redacted>" in cleaned

    payload = sanitize_diagnostic_payload({"presigned": _PRESIGNED, "relay": _RELAY_URL, "errors": {_RELAY_URL: "bad"}})
    assert _SAMPLE_SIG not in str(payload)
    assert _SAMPLE_RELAY_VAL not in str(payload)
    assert f"https://arcreel.example.com/api/v1/external-image-relay/{'a' * 32}.png?<redacted>" in payload["errors"]

    logged = format_kwargs_for_log({"image_url": _PRESIGNED, "fallback_url": _RELAY_URL})
    assert _SAMPLE_SIG not in logged
    assert _SAMPLE_RELAY_VAL not in logged


class _CaptureHandler(logging.Handler):
    def __init__(self, sink: list[str]) -> None:
        super().__init__()
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        self._sink.append(record.getMessage())


def test_http_and_s3_sdk_debug_loggers_redact_presigned_and_relay_tokens():
    _install_httpx_url_redaction()

    for logger_name in ("httpx", "httpcore", "httpx2", "httpcore2", "urllib3", "boto3", "botocore", "s3transfer"):
        sdk_logger = logging.getLogger(logger_name)
        records: list[str] = []
        handler = _CaptureHandler(records)
        prev_level = sdk_logger.level
        prev_propagate = sdk_logger.propagate
        sdk_logger.setLevel(logging.DEBUG)
        sdk_logger.propagate = False
        sdk_logger.addHandler(handler)
        try:
            sdk_logger.debug("HTTP Request: GET %s", httpx2.URL(_PRESIGNED))
            sdk_logger.debug("raw url=%s relay=%s", _PRESIGNED, _RELAY_URL)
            sdk_logger.debug(
                "send_request_headers target=%r headers=%s",
                f"/api/v1/external-image-relay/{'a' * 32}.png?token={_SAMPLE_RELAY_VAL}".encode(),
                {
                    "Authorization": "AWS4-HMAC-SHA256 Credential=AKIAFIXTURE/20261129/s3/aws4_request, Signature=deadbeef"
                },
            )
        finally:
            sdk_logger.removeHandler(handler)
            sdk_logger.setLevel(prev_level)
            sdk_logger.propagate = prev_propagate

        joined = "\n".join(records)
        assert _SAMPLE_SIG not in joined, f"{logger_name} leaked S3 presigned signature"
        assert _SAMPLE_RELAY_VAL not in joined, f"{logger_name} leaked public relay token"
        assert "SESSION-FIXTURE" not in joined, f"{logger_name} leaked security token"


def test_agent_tool_error_and_envelope_redact_presigned_and_relay_tokens():
    outcome = tool_error(
        "upload_to_provider_asset_library",
        RuntimeError(f"upstream rejected {_PRESIGNED} and {_RELAY_URL}"),
        log=[f"tried {_RELAY_URL}"],
    )
    assert outcome.problem is not None
    assert _SAMPLE_SIG not in outcome.problem.detail
    assert _SAMPLE_RELAY_VAL not in outcome.problem.detail

    decl = ToolDeclaration(
        name="dummy_tool",
        description="dummy",
        request_model=object,
        migration=Exempt("test"),
        domain_key="result",
        handler=lambda *_args, **_kwargs: None,
    )
    envelope = encode_outcome(decl, ToolOutcome(value={"url": _PRESIGNED, "relay": _RELAY_URL}))
    joined = "\n".join(envelope.texts)
    assert _SAMPLE_SIG not in joined
    assert _SAMPLE_RELAY_VAL not in joined
    assert _SAMPLE_SIG not in str(envelope.structured)
    assert _SAMPLE_RELAY_VAL not in str(envelope.structured)


def test_default_log_formatter_redacts_urls_inside_exception_tracebacks():
    from lib.infra.logging_config import _default_log_formatter

    formatter = _default_log_formatter()
    formatted: list[str] = []

    class _FmtCapture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            formatted.append(self.format(record))

    test_logger = logging.getLogger("tests.external_image_redaction.traceback")
    handler = _FmtCapture()
    handler.setFormatter(formatter)
    test_logger.setLevel(logging.ERROR)
    test_logger.propagate = False
    test_logger.addHandler(handler)
    try:
        try:
            raise RuntimeError(f"upstream failed fetching {_PRESIGNED} and {_RELAY_URL}")
        except RuntimeError:
            test_logger.exception("provider request crashed")
    finally:
        test_logger.removeHandler(handler)

    joined = "\n".join(formatted)
    assert "RuntimeError" in joined
    assert _SAMPLE_SIG not in joined
    assert _SAMPLE_RELAY_VAL not in joined
    assert "SESSION-FIXTURE" not in joined


def test_root_handler_redacts_sdk_child_records(monkeypatch):
    import io

    from botocore.awsrequest import AWSPreparedRequest

    from lib.infra.logging_config import _HANDLER_ATTR, setup_logging

    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    setup_logging(level="DEBUG", file=False)
    stream = io.StringIO()
    handler = next(h for h in root.handlers if getattr(h, _HANDLER_ATTR, False))
    handler.setStream(stream)
    endpoint = logging.getLogger("botocore.endpoint")
    auth = logging.getLogger("botocore.auth")
    prepared = AWSPreparedRequest(
        "GET",
        _PRESIGNED,
        {"Authorization": b"AWS4-HMAC-SHA256 Credential=AKIAFIXTURE, Signature=sig-fixture-234"},
        None,
        False,
    )
    endpoint.warning("Sending %s", prepared)
    for heading in ("Signature", "StringToSign", "CanonicalRequest"):
        auth.warning(heading + ":\n%s", _SAMPLE_SIG)
    output = stream.getvalue()
    assert "AWSPreparedRequest" in output
    assert "Signature: <redacted>" in output
    assert all(sample not in output for sample in (_SAMPLE_SIG, "AKIAFIXTURE", "sig-fixture-234"))


async def test_ledger_failure_redacts_urls_in_error_message_and_params(tmp_path):
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from lib.backends.providers import CallPurpose
    from lib.billing.ledger import Ledger
    from lib.custom_provider.declarative_backend import DeclarativeRuntimeError
    from lib.db.base import Base
    from lib.db.models.api_call import ApiCall

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ledger.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    ledger = Ledger(session_factory=sessions, publish_change=lambda *_a, **_kw: None)

    try:
        with pytest.raises(DeclarativeRuntimeError):
            async with ledger.record(
                project_name="",
                call_type="video",
                model="m",
                provider="p",
                purpose=CallPurpose.ENDPOINT_TRIAL,
            ):
                raise DeclarativeRuntimeError(
                    "declarative_job_failed",
                    detail=f"provider rejected {_PRESIGNED} and {_RELAY_URL}",
                )

        async with sessions() as session:
            row = (await session.scalars(select(ApiCall))).one()
            assert row.error_message is not None
            assert _SAMPLE_SIG not in row.error_message
            assert _SAMPLE_RELAY_VAL not in row.error_message
            assert row.error_params is not None
            assert _SAMPLE_SIG not in str(row.error_params)
            assert _SAMPLE_RELAY_VAL not in str(row.error_params)
    finally:
        await engine.dispose()
