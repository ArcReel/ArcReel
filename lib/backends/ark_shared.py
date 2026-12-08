"""火山方舟的基础地址、鉴权与生成请求客户端。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import httpx2

from lib.backends.artifact_download_guard import artifact_http_client
from lib.backends.transport_layer import TransportLayer

ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
ARK_TASKS_PATH = "/contents/generations/tasks"
ARK_JSON_HEADERS: dict[str, str] = {"Content-Type": "application/json"}


def resolve_ark_api_key(api_key: str | None = None) -> str:
    if api_key is None or not api_key.strip():
        raise ValueError("请到系统配置页填写 Ark API Key")
    return api_key.strip()


def ark_base_url(configured: str | None = None) -> str:
    """归一化用户填入的 base_url：strip + 去尾斜杠，缺省回落 ARK_BASE_URL。

    不像 dashscope/minimax/agnes 那样按已知后缀做 host 派生再重建——ark 的 backend 会传入
    非标准变体路径（如 ark-agent-plan 用的 /api/plan/v3），按后缀重建会把这类路径拼坏，
    所以只做保守的空白/尾斜杠归一化，不改写路径结构。
    """
    base = (configured or "").strip()
    return base.rstrip("/") if base else ARK_BASE_URL


def ark_auth_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def encode_ark_json_body(payload: Mapping[str, Any]) -> bytes:
    """将含内联 base64 素材的请求体预编码为 UTF-8 JSON 字节，供工作线程调用并在提交重试间复用。"""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def ark_http_client(base_url: str, api_key: str, transport_layer: TransportLayer | None) -> httpx2.AsyncClient:
    return artifact_http_client(
        base_url=base_url,
        headers=ark_auth_headers(api_key),
        timeout=httpx2.Timeout(600.0, connect=60.0),
        follow_redirects=True,
        transport_layer=transport_layer,
    )
