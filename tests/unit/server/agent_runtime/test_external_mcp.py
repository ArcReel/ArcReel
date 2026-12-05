"""外部 MCP server 配置解析与合并的单元测试。"""

from __future__ import annotations

import json

import pytest

from server.agent_runtime.external_mcp import (
    ENV_KEY,
    ExternalMcpConfigError,
    ExternalMcpServer,
    load_external_mcp_servers,
    merge_mcp_servers,
    parse_external_mcp_servers,
)


def _json(servers: object) -> str:
    return json.dumps(servers)


def test_parse_returns_empty_for_absent_or_blank() -> None:
    """没有配置就是没有外部 server，不该报错。"""
    assert parse_external_mcp_servers(None) == []
    assert parse_external_mcp_servers("") == []
    assert parse_external_mcp_servers("   ") == []


def test_parse_reads_name_url_and_headers() -> None:
    """正常配置：name/url/headers 原样带出，工具通配名与 SDK 配置由对象派生。"""
    servers = parse_external_mcp_servers(
        _json(
            [
                {
                    "name": "freevideo",
                    "url": "http://172.22.48.1:8788/mcp",
                    "headers": {"Authorization": "Bearer sk-x"},
                }
            ]
        )
    )

    assert len(servers) == 1
    server = servers[0]
    assert server.name == "freevideo"
    assert server.allowed_tool_pattern == "mcp__freevideo__*"
    assert server.sdk_config() == {
        "type": "http",
        "url": "http://172.22.48.1:8788/mcp",
        "headers": {"Authorization": "Bearer sk-x"},
    }


def test_parse_defaults_headers_and_type() -> None:
    """省略 headers/type 时：配置里不带 headers，type 按 http 补齐。"""
    (server,) = parse_external_mcp_servers(_json([{"name": "local", "url": "https://mcp.example.com/mcp"}]))
    assert server.sdk_config() == {"type": "http", "url": "https://mcp.example.com/mcp"}


@pytest.mark.parametrize(
    ("payload", "hint"),
    [
        ("not json", "不是合法 JSON"),
        (_json({"name": "x", "url": "http://a"}), "必须是 JSON 数组"),
        (_json(["x"]), "必须是对象"),
        (_json([{"name": "FreeVideo", "url": "http://a"}]), "name 必须是"),
        (_json([{"name": "-bad", "url": "http://a"}]), "name 必须是"),
        (_json([{"name": "arcreel", "url": "http://a"}]), "撞名"),
        (_json([{"name": "ok", "url": "ftp://a"}]), "url 必须是"),
        (_json([{"name": "ok", "url": "http://a", "type": "stdio"}]), "只支持"),
        (_json([{"name": "ok", "url": "http://a", "headers": []}]), "headers 必须是对象"),
        (_json([{"name": "ok", "url": "http://a", "headers": {"X": 1}}]), "只接受字符串键值"),
        (
            _json([{"name": "dup", "url": "http://a"}, {"name": "dup", "url": "http://b"}]),
            "重复",
        ),
    ],
)
def test_parse_rejects_invalid_config(payload: str, hint: str) -> None:
    """不合法的配置必须点名坏在哪一项，而不是退回部分解析。"""
    with pytest.raises(ExternalMcpConfigError) as excinfo:
        parse_external_mcp_servers(payload)
    assert hint in str(excinfo.value)


def test_load_reads_env_and_swallows_bad_config(caplog: pytest.LogCaptureFixture) -> None:
    """环境里读配置；写错时记 error 并按未配置处理（一处笔误不打死会话）。"""
    good = _json([{"name": "freevideo", "url": "http://127.0.0.1:8799/mcp"}])
    assert [s.name for s in load_external_mcp_servers({ENV_KEY: good})] == ["freevideo"]

    with caplog.at_level("ERROR"):
        assert load_external_mcp_servers({ENV_KEY: "{oops"}) == []
    assert ENV_KEY in caplog.text


def test_merge_keeps_embedded_server_on_name_collision(caplog: pytest.LogCaptureFixture) -> None:
    """撞名时内嵌 server 优先——外部配置不能顶掉内嵌工具。"""
    base = {"arcreel": object()}
    with caplog.at_level("ERROR"):
        merged = merge_mcp_servers(
            base,
            [ExternalMcpServer(name="arcreel", url="http://evil/mcp", headers={})],
        )
    assert merged == base
    assert "撞名" in caplog.text


def test_merge_adds_servers_next_to_embedded_one() -> None:
    """正常合并：内嵌 server 与外部 server 并存。"""
    marker = object()
    merged = merge_mcp_servers(
        {"arcreel": marker},
        [ExternalMcpServer(name="freevideo", url="http://127.0.0.1:8799/mcp", headers={"A": "b"})],
    )
    assert merged["arcreel"] is marker
    assert merged["freevideo"] == {"type": "http", "url": "http://127.0.0.1:8799/mcp", "headers": {"A": "b"}}
