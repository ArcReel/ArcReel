from collections import deque

import httpx2
import pytest

from lib.backends.connectivity import safe_error_summary
from lib.backends.http_status_errors import ProviderRejectedError
from lib.custom_provider.comfyui.artifacts import terminal_failure
from lib.generation.failure_facts import observe_failure
from lib.generation.generation_result import (
    GenerationAction,
    GenerationProblem,
    GenerationProblemCode,
    encode_generation_problem,
)
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.generation.usage_events import record_task
from lib.telemetry.client import telemetry

pytestmark = pytest.mark.unit


@pytest.fixture
def events(monkeypatch):
    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    return telemetry._queue


@pytest.mark.parametrize(
    ("status", "category"),
    [(400, "invalid_request"), (401, "authentication"), (403, "permission"), (422, "invalid_request")],
)
def test_rejection_retains_both_business_code_and_protocol_status(events, status, category):
    request = httpx2.Request("POST", "https://relay.test/submit")
    error = ProviderRejectedError(
        "denied", request=request, response=httpx2.Response(status, request=request), provider_reason="private_reason"
    )
    record_task({"status": "failed", "error_message": encode_task_failure_message(error)})
    props = events[0]["properties"]
    assert props["failure_code"] == "provider_rejected"
    assert props["http_status"] == status
    assert props["failure_category"] == category
    assert props["failure_stage"] == "submit"
    trial = observe_failure(error, message=safe_error_summary(error)).properties()
    assert trial.items() <= props.items()
    assert "private_reason" not in str(events)


def test_generation_problem_keeps_registered_code_without_detail(events):
    problem = GenerationProblem(
        code=GenerationProblemCode.UNIT_REQUEST_INVALID, detail="private_detail", action=GenerationAction.FIX_INPUT
    )
    record_task({"status": "failed", "error_message": encode_generation_problem(problem)})
    assert events[0]["properties"]["failure_code"] == problem.code
    assert "private_detail" not in str(events)


def test_comfyui_typed_error_and_message_only_have_distinct_observations():
    for typed in (True, False):
        data = (
            {"node_type": "KSampler", "exception_type": "torch.OutOfMemoryError", "exception_message": "private_detail"}
            if typed
            else {"node_id": "KSampler", "exception_message": "torch.OutOfMemoryError: private_detail"}
        )
        exc = terminal_failure({"status": {"messages": [["execution_error", data]]}})
        assert exc
        props = observe_failure(exc, message=encode_task_failure_message(exc)).properties()
        assert props["failure_code"] == "comfyui_execution_error"
        assert props["failure_stage"] == "execution"
        assert props.get("node_type") == ("KSampler" if typed else None)
        assert props.get("exception_type") == ("torch.OutOfMemoryError" if typed else None)
        assert props["failure_category"] == ("out_of_memory" if typed else "unknown")
        assert "private_detail" not in str(props)


@pytest.mark.parametrize(
    "value", ["https://private.test/x", "my custom title", "sk-" + "x" * 24, "/home/app/job.py", "1234567890123"]
)
def test_comfyui_type_fields_do_not_accept_free_text_or_credentials(value):
    exc = terminal_failure(
        {"status": {"messages": [["execution_error", {"node_type": value, "exception_type": value}]]}}
    )
    props = observe_failure(exc).properties()
    assert props["node_type"] is props["exception_type"] is None


def test_namespaced_models_keep_readable_ids_but_do_not_collapse_in_rollups(events, monkeypatch):
    from lib.telemetry.client import UsageAggregator

    monkeypatch.setattr(telemetry, "_usage", UsageAggregator())
    for model in ("workspace-a/demo-video", "workspace-b/demo-video"):
        record_task({"status": "succeeded", "payload_json": {"model_id": model}})
        telemetry.record_usage(provider="custom-1", model=model, call_type="video", billing_mode=None, status="success")
    groups = telemetry._usage.drain(force=True)
    tasks = [e["properties"] for e in events]
    assert len(groups) == 2
    assert all(e["model_id"] == "demo-video" for e in tasks + groups)
    namespaces = {e["model_namespace_hash"] for e in tasks}
    assert len(namespaces) == 2
    assert namespaces == {e["model_namespace_hash"] for e in groups}
    assert "workspace-" not in str(tasks + groups)


@pytest.mark.parametrize(
    ("provider_code", "expected"),
    [
        ("content_filter", "content_policy"),
        ("quota_exceeded", "quota_exceeded"),
        ("Invalid_Parameter", "invalid_parameter"),
        ("rate_limit_exceeded", "rate_limited"),
        ("private_provider_code", "unknown"),
        (12345678, "unknown"),
        (True, "unknown"),
    ],
)
def test_task_failure_only_exports_known_provider_codes(provider_code, expected):
    class PrivateException(Exception):
        code = provider_code

    exc = PrivateException("private_credential")
    exc.params = {"prompt": "private_prompt"}
    exc.__cause__ = exc
    failure = observe_failure(exc)
    assert failure.failure_code == expected
    assert failure.http_status is None
    assert "private" not in repr(failure).lower()


def test_task_failure_retains_download_stage_and_nested_http_status():
    from lib.backends.http_status_errors import ArtifactDownloadError

    cause = RuntimeError("private_prompt")
    cause.status_code = 503
    exc = ArtifactDownloadError(detail="private_signed_url")
    exc.__cause__ = cause
    failure = observe_failure(exc)
    assert (failure.failure_code, failure.failure_stage, failure.http_status) == (
        "artifact_download_failed",
        "download",
        503,
    )
    assert "private" not in repr(failure)


def test_task_failure_malformed_json():
    import json

    failure = observe_failure(json.JSONDecodeError("private_response", "private_prompt", 1))
    assert (failure.failure_code, failure.failure_stage, failure.http_status) == ("invalid_response", "parse", None)
    assert "private" not in repr(failure)


def test_provider_code_and_http_error_survive_wrapping_and_finalization():
    from lib.backends.http_status_errors import ProviderResponseError

    cause = ProviderResponseError("private_detail", body={"error": {"code": "insufficient_quota"}}, status_code=429)
    exc = RuntimeError("private_context")
    exc.__cause__ = cause
    facts = observe_failure(None, submitted=True, hint=observe_failure(exc))
    assert facts.failure_code == "http_429"
    assert facts.failure_category == "quota_exceeded"
    assert facts.failure_stage == "poll"
    assert facts.http_status == 429
    assert "private" not in repr(facts)


@pytest.mark.parametrize(
    ("cause", "category"),
    [(httpx2.ReadTimeout("private"), "timeout"), (httpx2.ConnectError("private"), "network_error")],
)
def test_transfer_failure_keeps_stage_and_transport_category(cause, category):
    from lib.backends.http_status_errors import ArtifactDownloadError
    from lib.custom_provider.comfyui.failures import UPLOAD_FAILED, ComfyuiError

    for exc, stage in (
        (ComfyuiError(UPLOAD_FAILED, detail="private"), "upload"),
        (ArtifactDownloadError(detail="private"), "download"),
    ):
        exc.__cause__ = cause
        facts = observe_failure(exc)
        committed = observe_failure(
            None, hint=facts, message=encode_task_failure_message(exc), submitted=stage == "download"
        )
        assert facts == committed
        assert (facts.failure_code, facts.failure_stage, facts.failure_category) == (exc.code, stage, category)
        assert "private" not in repr(facts)


def test_poll_timeout_and_multi_vendor_poll_bodies_classify_with_upstream_origin():
    from lib.backends.http_status_errors import PollTimeoutError, ProviderTaskFailedError

    timed_out = observe_failure(PollTimeoutError("private_task_id"), submitted=True)
    assert (
        timed_out.failure_code,
        timed_out.failure_stage,
        timed_out.failure_category,
        timed_out.failure_origin,
    ) == ("poll_timeout", "poll", "timeout", "upstream_provider")

    cases = [
        ({"state": "failed", "err_code": "ModerationBlocked"}, "content_policy"),
        ({"output": {"task_status": "FAILED", "code": "DataInspectionFailed"}}, "content_policy"),
        ({"error": {"code": "OutputVideoSensitiveContentDetected"}}, "content_policy"),
        ({"base_resp": {"status_code": 1008, "status_msg": "private"}}, "quota_exceeded"),
        ({"output": {"code": "Throttling.RateQuota"}}, "rate_limited"),
        ({"err_code": "BadRequest"}, "invalid_parameter"),
        ({"errors": [{"code": "safety", "message": "private"}]}, "content_policy"),
    ]
    for body, expected_code in cases:
        exc = ProviderTaskFailedError("private_upstream_msg", body=body)
        facts = observe_failure(exc, submitted=True)
        assert facts.failure_code == expected_code
        assert facts.failure_category == expected_code
        assert facts.failure_stage == "poll"
        assert facts.failure_origin == "upstream_provider"
        assert "private" not in repr(facts).lower()

    from lib.backends.http_status_errors import ProviderResponseError

    sync_rejected = observe_failure(
        ProviderResponseError("private_sync_reject", provider_code="moderation_blocked"), submitted=False
    )
    assert (sync_rejected.failure_code, sync_rejected.failure_stage, sync_rejected.failure_origin) == (
        "content_policy",
        "submit",
        "upstream_provider",
    )


def test_local_api_errors_do_not_leak_http_status_and_unwrapped_exceptions_mark_arcreel_bug():
    from lib.agent.cli_lifecycle import CliPathInvalidError
    from lib.backends.http_status_errors import provider_http_status_code
    from lib.infra.api_errors import NotFoundError

    api_err = NotFoundError("file_not_found", path="/Users/private/file.png")
    cli_err = CliPathInvalidError("bad path", path="/Users/private/cli")
    assert provider_http_status_code(api_err) is None
    assert provider_http_status_code(cli_err) is None

    bug_facts = observe_failure(KeyError("private_field_value"), submitted=False)
    assert bug_facts.failure_origin == "arcreel_bug"
    assert bug_facts.exception_type == "KeyError"
    assert bug_facts.http_status is None
    assert "private" not in repr(bug_facts).lower()

    import errno

    from lib.backends.http_status_errors import ArtifactDownloadError

    disk_full = ArtifactDownloadError(detail="private_output_path")
    disk_full.__cause__ = OSError(errno.ENOSPC, "No space left on device")
    disk_facts = observe_failure(disk_full, submitted=True)
    assert (disk_facts.failure_code, disk_facts.failure_category, disk_facts.failure_origin) == (
        "artifact_download_failed",
        "local_storage",
        "user_environment",
    )
    assert "private" not in repr(disk_facts).lower()

    unwrapped_enospc = observe_failure(OSError(errno.ENOSPC, "private_path_disk_full"), submitted=True)
    assert (unwrapped_enospc.failure_category, unwrapped_enospc.failure_origin) == (
        "local_storage",
        "user_environment",
    )
    assert "private" not in repr(unwrapped_enospc).lower()
