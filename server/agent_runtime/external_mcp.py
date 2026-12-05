"""外部 MCP server 接入：把部署方声明的 MCP 端点接进 Agent 会话。

为什么存在：有些机器信号（音频解码体检、语音转写）要重依赖和长算力，塞进
ArcReel 内核会同时撞上依赖清单与 ADR 0134 的「Agent 能力边界」。改由外部 MCP
server 提供后，内核只多一条 `mcpServers` 条目和一条 `mcp__<name>__*` 白名单——
SDK 底下的 CLI 本来就支持 http transport。

配置形态（`ARCREEL_EXTERNAL_MCP_SERVERS`，JSON 数组）::

    [{"name": "freevideo",
      "url": "http://172.22.48.1:8788/mcp",
      "headers": {"Authorization": "Bearer sk-..."}}]

解析失败一律记 error 日志并按「没有外部 server」处理：一处配置笔误不该把
所有新会话打死，而静默降级到半个 server 会让工具名与白名单对不上，所以整份
配置要么全收要么全弃。
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

ENV_KEY = "ARCREEL_EXTERNAL_MCP_SERVERS"

_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_RESERVED_NAMES = frozenset({"arcreel"})


class ExternalMcpConfigError(ValueError):
    """外部 MCP server 配置不合法。"""


@dataclass(frozen=True)
class ExternalMcpServer:
    """一个外部 MCP server 的接入配置。"""

    name: str
    url: str
    headers: Mapping[str, str]

    @property
    def allowed_tool_pattern(self) -> str:
        """该 server 全部工具在 allowed_tools 里的通配名。"""
        return f"mcp__{self.name}__*"

    def sdk_config(self) -> dict[str, Any]:
        """转成 SDK `mcp_servers` 的值形态（http transport）。"""
        config: dict[str, Any] = {"type": "http", "url": self.url}
        if self.headers:
            config["headers"] = dict(self.headers)
        return config


def _parse_one(index: int, item: Any) -> ExternalMcpServer:
    where = f"第 {index + 1} 项"
    if not isinstance(item, Mapping):
        raise ExternalMcpConfigError(f"{where}必须是对象，得到 {type(item).__name__}")

    name = item.get("name")
    if not isinstance(name, str) or not _NAME_PATTERN.match(name):
        raise ExternalMcpConfigError(f"{where}的 name 必须是 1~32 位小写字母开头的 [a-z0-9_-] 串，得到 {name!r}")
    if name in _RESERVED_NAMES:
        raise ExternalMcpConfigError(f"{where}的 name {name!r} 与内嵌 server 撞名，请换一个")

    transport = item.get("type", "http")
    if transport != "http":
        raise ExternalMcpConfigError(f'{where}的 type 目前只支持 "http"，得到 {transport!r}')

    url = item.get("url")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise ExternalMcpConfigError(f"{where}的 url 必须是 http(s) 地址，得到 {url!r}")

    raw_headers = item.get("headers")
    if raw_headers is None:
        raw_headers = {}
    if not isinstance(raw_headers, Mapping):
        raise ExternalMcpConfigError(f"{where}的 headers 必须是对象")
    headers: dict[str, str] = {}
    for key, value in raw_headers.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ExternalMcpConfigError(f"{where}的 headers 只接受字符串键值，{key!r} -> {value!r}")
        headers[key] = value

    return ExternalMcpServer(name=name, url=url, headers=headers)


def parse_external_mcp_servers(raw: str | None) -> list[ExternalMcpServer]:
    """把 JSON 配置解析成 server 列表；空值返回空列表，不合法抛 :class:`ExternalMcpConfigError`。"""
    if raw is None or not raw.strip():
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ExternalMcpConfigError(f"{ENV_KEY} 不是合法 JSON：{exc}") from exc
    if not isinstance(payload, list):
        raise ExternalMcpConfigError(f"{ENV_KEY} 必须是 JSON 数组，得到 {type(payload).__name__}")

    servers = [_parse_one(index, item) for index, item in enumerate(payload)]
    seen: set[str] = set()
    for server in servers:
        if server.name in seen:
            raise ExternalMcpConfigError(f"{ENV_KEY} 里 name {server.name!r} 重复")
        seen.add(server.name)
    return servers


def load_external_mcp_servers(environ: Mapping[str, str] | None = None) -> list[ExternalMcpServer]:
    """按进程环境读取外部 MCP server 配置；不合法时记 error 并返回空列表。"""
    source = os.environ if environ is None else environ
    raw = source.get(ENV_KEY)
    try:
        return parse_external_mcp_servers(raw)
    except ExternalMcpConfigError as exc:
        logger.error("外部 MCP server 配置被忽略：%s", exc)
        return []


def merge_mcp_servers(base: Mapping[str, Any], servers: Sequence[ExternalMcpServer]) -> dict[str, Any]:
    """把外部 server 合并进 `mcp_servers`；撞名时内嵌 server 优先并记 error。"""
    merged: dict[str, Any] = dict(base)
    for server in servers:
        if server.name in merged:
            logger.error("外部 MCP server %r 与已有 server 撞名，已跳过", server.name)
            continue
        merged[server.name] = server.sdk_config()
    return merged
