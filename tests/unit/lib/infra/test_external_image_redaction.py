"""外部图片 URL 预签名查询串与公网回源 token 脱敏回归测试（HTTP/S3 SDK DEBUG 日志、错误摘要、Agent 输出）。"""

from __future__ import annotations

import logging

import httpx

from lib.infra.logging_config import _install_httpx_url_redaction
from lib.infra.logging_utils import format_kwargs_for_log, redact_diagnostic_text, sanitize_diagnostic_payload
from server.agent_toolset.declaration import Exempt, ToolDeclaration
from server.agent_toolset.envelope import encode_outcome
from server.media_tools.context import tool_error
from server.tool_runtime import ToolOutcome

_S3_SECRET = "sig-super-secret-s3-987654321"
_RELAY_TOKEN = "tok-super-secret-relay-abcdef123456"
_PRESIGNED = (
    f"https://bucket.s3.example.com/arcreel-materials/sha256/ab/cd.png"
    f"?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIASECRET/20261129/us-east-1/s3/aws4_request"
    f"&X-Amz-Signature={_S3_SECRET}&X-Amz-Security-Token=SESSION-SECRET"
)
_RELAY_URL = f"https://arcreel.example.com/api/v1/external-image-relay/{'a' * 32}.png?token={_RELAY_TOKEN}"


def test_redact_diagnostic_text_and_format_kwargs_strip_presigned_and_relay_tokens():
    text = f"fetch failed for {_PRESIGNED} and {_RELAY_URL}"
    cleaned = redact_diagnostic_text(text)
    assert _S3_SECRET not in cleaned
    assert "AKIASECRET" not in cleaned
    assert "SESSION-SECRET" not in cleaned
    assert _RELAY_TOKEN not in cleaned
    assert "https://bucket.s3.example.com/arcreel-materials/sha256/ab/cd.png?<redacted>" in cleaned
    assert f"https://arcreel.example.com/api/v1/external-image-relay/{'a' * 32}.png?<redacted>" in cleaned

    payload = sanitize_diagnostic_payload({"presigned": _PRESIGNED, "relay": _RELAY_URL})
    assert _S3_SECRET not in str(payload)
    assert _RELAY_TOKEN not in str(payload)

    logged = format_kwargs_for_log({"image_url": _PRESIGNED, "fallback_url": _RELAY_URL})
    assert _S3_SECRET not in logged
    assert _RELAY_TOKEN not in logged


class _CaptureHandler(logging.Handler):
    def __init__(self, sink: list[str]) -> None:
        super().__init__()
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        self._sink.append(record.getMessage())


def test_http_and_s3_sdk_debug_loggers_redact_presigned_and_relay_tokens():
    _install_httpx_url_redaction()

    for logger_name in ("httpx", "httpcore", "urllib3", "boto3", "botocore", "s3transfer"):
        sdk_logger = logging.getLogger(logger_name)
        records: list[str] = []
        handler = _CaptureHandler(records)
        prev_level = sdk_logger.level
        prev_propagate = sdk_logger.propagate
        sdk_logger.setLevel(logging.DEBUG)
        sdk_logger.propagate = False
        sdk_logger.addHandler(handler)
        try:
            sdk_logger.debug("HTTP Request: GET %s", httpx.URL(_PRESIGNED))
            sdk_logger.debug("raw url=%s relay=%s", _PRESIGNED, _RELAY_URL)
            sdk_logger.debug(
                "send_request_headers target=%r headers=%s",
                f"/api/v1/external-image-relay/{'a' * 32}.png?token={_RELAY_TOKEN}".encode(),
                {
                    "Authorization": "AWS4-HMAC-SHA256 Credential=AKIASECRET/20261129/s3/aws4_request, Signature=deadbeef"
                },
            )
        finally:
            sdk_logger.removeHandler(handler)
            sdk_logger.setLevel(prev_level)
            sdk_logger.propagate = prev_propagate

        joined = "\n".join(records)
        assert _S3_SECRET not in joined, f"{logger_name} leaked S3 presigned signature"
        assert _RELAY_TOKEN not in joined, f"{logger_name} leaked public relay token"
        assert "SESSION-SECRET" not in joined, f"{logger_name} leaked security token"


def test_agent_tool_error_and_envelope_redact_presigned_and_relay_tokens():
    outcome = tool_error(
        "upload_to_provider_asset_library",
        RuntimeError(f"upstream rejected {_PRESIGNED} and {_RELAY_URL}"),
        log=[f"tried {_RELAY_URL}"],
    )
    assert outcome.problem is not None
    assert _S3_SECRET not in outcome.problem.detail
    assert _RELAY_TOKEN not in outcome.problem.detail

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
    assert _S3_SECRET not in joined
    assert _RELAY_TOKEN not in joined
    assert _S3_SECRET not in str(envelope.structured)
    assert _RELAY_TOKEN not in str(envelope.structured)
