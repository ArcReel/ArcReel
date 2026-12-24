"""Unit tests for structured task-failure encoding/rendering."""

import json

import pytest
from sqlalchemy.exc import StatementError

from lib.generation.generation_result import GenerationAction, problem_from_task_failure
from lib.generation.task_failure import bound_reason, encode_failure, parse_failure, render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import MESSAGES
from lib.i18n import _ as translate_message
from server.services.tasks.task_localization import localize_task
from tests.factories import make_display_names


def _translator(locale: str):
    def translate(key: str, **kwargs):
        return translate_message(key, locale=locale, **kwargs)

    return translate


class TestBoundReason:
    def test_shrinks_longest_string_param_of_structured_reason(self):
        reason = encode_failure("resume_expired_detail", detail="x" * 1900)
        bounded = bound_reason(reason, 500)
        assert len(bounded) <= 500
        rendered = render_failure(bounded, _translator("en"), make_display_names("en"))
        assert rendered is not None
        assert "[" not in rendered

    @pytest.mark.parametrize("locale", ["zh", "en", "vi"])
    @pytest.mark.parametrize("name_length", [120, 5000])
    def test_bounded_generation_gaps_keep_each_cause_machine_readable(self, locale, name_length):
        gaps = [{"code": "script_prompt_pending", "asset_type": None, "name": "E1S1"}]
        gaps.extend(
            {
                "code": "reference_asset_missing",
                "asset_type": "character",
                "name": f"Character-{index}-" + "x" * name_length,
            }
            for index in range(30)
        )
        gaps.append({"code": "asset_original_missing", "asset_type": "product", "name": "Product"})
        reason = encode_failure("script_prompt_pending", segment_id="E1S1", missing_text="x" * 500, gaps=gaps)

        bounded = bound_reason(reason, 2000)

        assert len(bounded) <= 2000
        parsed = parse_failure(bounded)
        assert parsed is not None
        kept = parsed[1]["gaps"]
        assert isinstance(kept, list)
        assert {gap["code"] for gap in kept} == {gap["code"] for gap in gaps}
        assert len(kept) + parsed[1]["gaps_omitted"] == len(gaps)
        rendered = render_failure(bounded, _translator(locale), make_display_names(locale))
        assert rendered is not None
        assert "Character-0-" in rendered
        assert "Product" in rendered
        assert str(parsed[1]["gaps_omitted"]) in rendered


class TestPassthrough:
    @pytest.mark.parametrize("wrapper", ["none", "cause", "context", "cycle"])
    @pytest.mark.parametrize("locale", ["zh", "en", "vi", "ru"])
    def test_database_error_renders_generic_message_without_sql(self, locale, wrapper):
        exc = StatementError("database failed", "INSERT INTO api_calls VALUES (:secret)", {"secret": "private"}, None)
        if wrapper != "none":
            outer = RuntimeError(str(exc))
            if wrapper == "context":
                outer.__context__ = exc
            else:
                outer.__cause__ = exc
            if wrapper == "cycle":
                exc.__cause__ = outer
            exc = outer
        encoded = encode_task_failure_message(exc)
        assert encoded == "[internal_server_error]"
        assert render_failure(encoded, _translator(locale), make_display_names(locale)) == translate_message(
            "internal_server_error", locale=locale
        )


def _aio_rpc_error(code, details: str):
    import grpc

    return grpc.aio.AioRpcError(
        code=code,
        initial_metadata=grpc.aio.Metadata(),
        trailing_metadata=grpc.aio.Metadata(),
        details=details,
        debug_error_string=f"UNKNOWN:Error received from peer {details}",
    )


def test_grpc_invalid_argument_encodes_as_provider_rejection():
    """xAI 走 gRPC：确定性拒绝按 HTTP 等价状态码结构化落库，不落 AioRpcError 的调试表示。"""
    import grpc

    exc = _aio_rpc_error(grpc.StatusCode.INVALID_ARGUMENT, "`reference_images` is not supported for this model.")

    stored = encode_task_failure_message(exc)

    assert "AioRpcError" not in stored
    assert json.loads(stored.split("] ", 1)[1]) == {
        "provider_reason": "`reference_images` is not supported for this model.",
        "status": 400,
    }
    for locale in ("zh", "en", "vi"):
        rendered = render_failure(stored, _translator(locale), make_display_names(locale))
        assert rendered == MESSAGES[locale]["task_fail_provider_rejected"].format(status=400)


def test_grpc_unauthenticated_drops_details():
    """认证失败的详情可能回显凭证，与 HTTP 401 同口径只落状态码。"""
    import grpc

    stored = encode_task_failure_message(_aio_rpc_error(grpc.StatusCode.UNAUTHENTICATED, "bad key xai-SECRET"))

    assert json.loads(stored.split("] ", 1)[1]) == {"status": 401}
    assert "SECRET" not in stored


@pytest.mark.parametrize(
    ("status", "action"),
    [(400, "fix_input"), (401, "configure_provider"), (403, "configure_provider"), (422, "fix_input")],
)
def test_provider_rejection_action_uses_response_status(status, action):
    problem = problem_from_task_failure(encode_failure("provider_rejected", status=status))
    assert problem.code == "provider_rejected"
    assert problem.action == action


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("sample failed https://example.test/render?private=HIDDEN", "generation_task_failed"),
        (
            '[comfyui_execution_error] {"node":"sample","detail":"Bearer HIDDEN","token":["HIDDEN"]}',
            "comfyui_execution_error",
        ),
        (
            'generation_problem:{"code":"sample_error","action":"fix_input","detail":"sample failed password=HIDDEN","params":{"password":["HIDDEN"]}}',
            "sample_error",
        ),
        (
            "[cascade_blocked_dependency] "
            + json.dumps(
                {
                    "dependency_task_id": "sample",
                    "reason": '[comfyui_upload_failed] {"detail":"sample","password":["HIDDEN"]}',
                }
            ),
            "cascade_blocked_dependency",
        ),
    ],
)
def test_task_and_agent_hide_secrets_in_legacy_failures(message, code):
    localized = localize_task({"error_message": message}, _translator("en"), make_display_names("en"))
    problem = problem_from_task_failure(message)
    assert problem.code == code
    if code == "sample_error":
        assert problem.action == GenerationAction.FIX_INPUT
    for text in (json.dumps(localized), problem.model_dump_json(), encode_task_failure_message(RuntimeError(message))):
        assert "sample" in text
        assert "HIDDEN" not in text


def test_legacy_duration_near_recursion_limit_still_renders():
    # JSON 解码与参数清洗的可用栈深不同，临界值随请求调用栈变化。
    for depth in range(920, 977):
        value = "[" * depth + '"password=HIDDEN"' + "]" * depth
        message = '[video_duration_invalid] {"duration":' + value + "}"
        task = localize_task({"error_message": message}, _translator("en"), make_display_names("en"))
        assert task["error_message"]
        assert "HIDDEN" not in task["error_message"]
