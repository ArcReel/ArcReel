"""JSON 端点的 HTTP 条件请求与 ETag 支持（RFC 9110 §13.1.2）。

高频率轮询接口（项目列表、资产图状态、任务轮询）每次都可能返回数百 KB 未变化的 JSON。
这里为这类只读 JSON 响应统一计算内容 ETag 并附带 ``Cache-Control: no-cache``：
- 浏览器和 HTTP 客户端每次都会向服务端再验证（绝不读过期缓存），内容未变时收到
  ``304 Not Modified`` 与 0 字节响应体；
- 未带 ``If-None-Match`` 的调用方照常收到 ``200 OK`` 与完整 JSON。
"""

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from fastapi import Request, Response
from fastapi.encoders import jsonable_encoder

DEFAULT_VARY: tuple[str, ...] = ("Accept-Language", "Authorization")
NO_CACHE_CONTROL = "no-cache"


def compute_json_etag(body: bytes) -> str:
    """按序列化后的 UTF-8 JSON 字节生成强 ETag（BLAKE2b-128）。"""
    digest = hashlib.blake2b(body, digest_size=16).hexdigest()
    return f'"{digest}"'


def _strip_weak_prefix(tag: str) -> str:
    stripped = tag.strip()
    if stripped.startswith(("W/", "w/")):
        return stripped[2:].strip()
    return stripped


def etag_matches(request: Request, etag: str) -> bool:
    """按 RFC 9110 §13.1.2 弱比对规则检查请求头 ``If-None-Match`` 是否命中 *etag*。"""
    if request.method not in ("GET", "HEAD"):
        return False
    header = request.headers.get("if-none-match")
    if not header:
        return False
    target = _strip_weak_prefix(etag)
    for raw_candidate in header.split(","):
        candidate = raw_candidate.strip()
        if candidate == "*":
            return True
        if _strip_weak_prefix(candidate) == target:
            return True
    return False


def _conditional_headers(etag: str, vary: Sequence[str]) -> dict[str, str]:
    headers = {
        "ETag": etag,
        "Cache-Control": NO_CACHE_CONTROL,
    }
    if vary:
        headers["Vary"] = ", ".join(vary)
    return headers


def encode_json_bytes(payload: Any) -> bytes:
    """把 JSON 兼容负载序列化为紧凑 UTF-8 字节（与 Starlette JSONResponse 同口径）。"""
    try:
        rendered = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except TypeError:
        rendered = json.dumps(jsonable_encoder(payload), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return rendered.encode("utf-8")


def json_etag_response(
    request: Request,
    payload: Any,
    *,
    etag: str | None = None,
    body: bytes | None = None,
    vary: Sequence[str] = DEFAULT_VARY,
) -> Response:
    """构造带 ``ETag`` 与 ``Cache-Control: no-cache`` 的 JSON 响应；命中 ``If-None-Match`` 返回 304。"""
    if etag is not None and etag_matches(request, etag):
        return Response(status_code=304, headers=_conditional_headers(etag, vary))
    raw_body = encode_json_bytes(payload) if body is None else body
    resolved_etag = compute_json_etag(raw_body) if etag is None else etag
    headers = _conditional_headers(resolved_etag, vary)
    if etag is None and etag_matches(request, resolved_etag):
        return Response(status_code=304, headers=headers)
    return Response(content=raw_body, media_type="application/json", headers=headers)


__all__ = [
    "DEFAULT_VARY",
    "NO_CACHE_CONTROL",
    "compute_json_etag",
    "encode_json_bytes",
    "etag_matches",
    "json_etag_response",
]
