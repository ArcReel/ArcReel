import httpx2
import pytest

from lib.telemetry.normalize import (
    classify_transport_error,
    normalize_mcp_client_name,
    normalize_mcp_error_code,
    normalize_mcp_error_detail,
    normalize_model_id,
    normalize_provider_host,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://user:pass@us-api.relay-hub.ai:8443/v1?k=secret#frag", "relay-hub.ai"),
        ("https://A.公司.com.cn./", "xn--55qx5d.com.cn"),
        ("https://a.proxy.co.uk", "proxy.co.uk"),
        ("https://co.uk", "invalid"),
        ("https://com.cn", "invalid"),
        ("https://127.0.0.1", "loopback"),
        ("http://[::1]:123", "loopback"),
        ("http://2130706433", "loopback"),
        ("http://0x7f000001", "loopback"),
        ("http://0177.0.0.1", "loopback"),
        ("https://192.168.2.1", "private_ip"),
        ("http://[fe80::1]", "private_ip"),
        ("https://8.8.8.8", "public_ip"),
        ("https://localhost", "local_or_intranet"),
        ("http://host.docker.internal", "local_or_intranet"),
        ("https://printer.lan", "local_or_intranet"),
        ("https://person.tail.ts.net", "local_or_intranet"),
        ("https://corp.openai.azure.com", "paas:openai.azure.com"),
        ("https://alice.workers.dev", "paas:workers.dev"),
        ("https://dashscope.aliyuncs.com", "official:dashscope"),
        ("https://coding.dashscope.aliyuncs.com/v1", "official:dashscope"),
        ("https://ws-4199.cn-beijing.maas.aliyuncs.com/api/v1", "official:dashscope"),
        ("https://my-proxy.aliyuncs.com/v1", "aliyuncs.com"),
        ("https://apihub.agnes-ai.cn/v1", "official:agnes"),
        ("https://agnes-ai.cn/v1", "official:agnes"),
        ("https://apihub.agnes-ai.com/v1", "official:agnes"),
        ("https://ark.cn-beijing.volces.com", "official:ark"),
        ("https://us-east1-aiplatform.googleapis.com", "official:google"),
        ("https://api.arc-reel.com", "api.arc-reel.com"),
        ("https://fake-arc-reel.com", "fake-arc-reel.com"),
        ("https://api.openai.com.example.org", "example.org"),
        ("http://[bad", "invalid"),
        ("missing.scheme", "invalid"),
        (None, "unset"),
    ],
)
def test_host_reduces_to_provider_or_network_class(url, expected):
    assert normalize_provider_host(url) == expected


def test_catalog_binding_takes_priority_over_deployment_id():
    from dataclasses import replace

    from lib.catalog import query

    ref = "google/gemini-2.5-flash"
    assert normalize_model_id("gemini-2.5-flash") == (ref, True)
    assert normalize_model_id("claude-opus-4-6[1m]") == ("anthropic/claude-opus-4-6", True)
    assert normalize_model_id("ep-20250101", entry_binding=ref) == (ref, True)
    assert normalize_provider_host(None, builtin_provider_id="openai") == "official:openai"

    base = query.find_entry("gemini-2.5-flash")
    assert base is not None
    user_entry = replace(base, maker="private-org", name="ft:personal", aliases=())
    query.install_user_entries([user_entry], created=[user_entry.key])
    try:
        assert normalize_model_id("ft:personal", entry_binding="private-org/ft:personal") == ("custom_redacted", False)
        assert normalize_model_id("private-org/ft:personal") == ("custom_redacted", False)
    finally:
        query.install_user_entries(())


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("sora-2-vip-15s", "sora-2-vip-15s"),
        ("mask-rcnn", "mask-rcnn"),
        ("task-helper", "task-helper"),
        ("MyOrg/Model:v2", "model:v2"),
        ("alice/my-finetune", "my-finetune"),
    ],
)
def test_compact_model_names_survive_without_org_prefix(model, expected):
    assert normalize_model_id(model) == (expected, False)


@pytest.mark.parametrize(
    "model",
    [
        "ep-20250101",
        "org/ep-20250101",
        "FT:personal",
        "alice/ft:personal",
        "sk-" + "x" * 20,
        "arc-" + "a" * 32,
        "foo/sk-" + "b" * 17,
        "org/user/model",
        "/models/checkpoint",
        "~/.model",
        "http://private",
        "192.0.2.23",
        "org/2001:db8::1",
        "a@b",
        "a b",
        "abc12345678901",
        "路径",
    ],
)
def test_redacts_private_model_names(model):
    assert normalize_model_id(model) == ("custom_redacted", False)


def test_classify_transport_error_uses_structured_status_and_exception_types():
    req = httpx2.Request("POST", "https://relay.example.com/v1")

    def status_err(code: int) -> httpx2.HTTPStatusError:
        return httpx2.HTTPStatusError("err", request=req, response=httpx2.Response(code, request=req))

    assert classify_transport_error(status_err(401)) == "http_401"
    assert classify_transport_error(status_err(402)) == "http_402"
    assert classify_transport_error(status_err(403)) == "http_403"
    assert classify_transport_error(status_err(429)) == "http_429"
    assert classify_transport_error(status_err(400)) == "http_4xx"
    assert classify_transport_error(status_err(502)) == "http_5xx"
    assert classify_transport_error(status_err(504)) == "timeout"
    assert classify_transport_error(httpx2.ReadTimeout("slow", request=req)) == "timeout"
    assert classify_transport_error(httpx2.ConnectError("down", request=req)) == "network_error"
    assert classify_transport_error(httpx2.ProxyError("proxy down", request=req)) == "network_error"

    wrapped = RuntimeError("outer")
    wrapped.__cause__ = status_err(503)
    assert classify_transport_error(wrapped) == "http_5xx"
    assert classify_transport_error(ValueError("HTTP 429 rate limited text")) is None


@pytest.mark.parametrize(
    ("client_name", "vendor_client", "user_agent", "expected"),
    [
        ("claude-code", None, None, "claude-code"),
        ("Claude Code", None, None, "claude-code"),
        ("cursor-vscode", None, None, "cursor"),
        ("codex-mcp-client", None, None, "codex"),
        ("antigravity-client", None, None, "antigravity"),
        ("muse", None, None, "muse"),
        ("muse-custom-connector", None, None, "muse"),
        ("codex-arcreel", None, None, "codex"),
        ("workbuddy", None, None, "workbuddy"),
        ("WorkBuddy Agent", None, None, "workbuddy"),
        ("dsh-mcp-client", None, None, "dsh"),
        ("MCP", None, None, "unknown"),
        ("mcp", "192.0.2.23", None, "custom_client"),
        ("mcp", None, "192.0.2.23/1.0", "unknown"),
        ("mcp/1.0", "workbuddy-agent", "Cursor/2", "workbuddy"),
        ("python-httpx", "mcp", "Cursor/2", "cursor"),
        (None, "curl", None, "unknown"),
        ("Cherry Studio 1.4.2", None, None, "cherry-studio"),
        ("openclaw/0.9.1", None, None, "openclaw"),
        ("my-agent/2.0", None, None, "my-agent"),
        ("/Users/alice/agent", None, None, "custom_client"),
        ("alice@example.com", None, None, "custom_client"),
        ("client-abcdef123456", None, None, "custom_client"),
        ("中文客户端", None, None, "custom_client"),
        (None, "claude-code", "undici", "claude-code"),
        (None, None, "Cursor/0.48.0 Electron/32", "cursor"),
        (None, None, "python-httpx/0.28.1", "unknown"),
        (None, None, "undici", "unknown"),
        (None, None, "Mozilla/5.0 (Macintosh)", "unknown"),
        (None, None, None, "unknown"),
    ],
)
def test_normalize_mcp_client_name(client_name, vendor_client, user_agent, expected):
    assert normalize_mcp_client_name(client_name, vendor_client=vendor_client, user_agent=user_agent) == expected


def test_decision_catalog_binding_replaces_private_deployment_id(monkeypatch):
    from lib.catalog.user_entries import new_entry
    from tests.catalog_support import catalog_of, install_catalog

    entry = new_entry(maker="sample", name="inspector", media_type="decision")
    install_catalog(monkeypatch, catalog_of((entry,), {}))
    assert normalize_model_id("ep-private", entry_binding="sample/inspector") == ("sample/inspector", True)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("  ", None),
        (" revision_conflict ", "revision_conflict"),
        ("x-2_" + "z" * 60, "x-2_" + "z" * 60),
        ("x" * 65, "tool_error"),
        ("sk-" + "z" * 16, "tool_error"),
        ("id_12345678901", "tool_error"),
        ("error_deadbeefabcd", "tool_error"),
        ("1bad", "tool_error"),
        ("Bad input", "tool_error"),
        ("/tmp/private.json", "tool_error"),
    ],
)
def test_normalize_mcp_error_code(value, expected):
    assert normalize_mcp_error_code(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (" ", None),
        ("root:extra_forbidden", "root:extra_forbidden"),
        ("items.shot_1.id:missing", "items.shot_1.id:missing"),
        ("x" * 31 + ":" + "z" * 48, "x" * 31 + ":" + "z" * 48),
        ("x" * 32 + ":" + "z" * 48, None),
        ("root:" + "z" * 49, None),
        ("one.two.three.four:missing", None),
        ("root:1bad", None),
        ("root:bad-type", None),
        ("sk-" + "z" * 16 + ":missing", None),
        ("deadbeefabcd:missing", None),
        ("script:/tmp/private.json", None),
        ("arbitrary message", None),
    ],
)
def test_normalize_mcp_error_detail(value, expected):
    assert normalize_mcp_error_detail(value) == expected
