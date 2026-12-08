"""实例公网访问地址基础可达性探测（仅向管理员显式填写的地址请求固定验证路径）。

探测通过短时一次性内存 challenge 与 ``GET /api/v1/external-image-relay/ping`` 握手，确认该地址确能路由到当前
ArcReel 实例自身：
- 严禁从入站请求 ``Host`` 推导基址；
- 禁用自动重定向（``follow_redirects=False``）；
- 限制连接/读取超时与最大响应体大小（4 KiB）；
- 返回结果明确区分「实例自测」与「外部供应商公网可达」。
"""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Literal

import httpx2

from lib.infra.httpx_shared import default_ssl_context
from lib.infra.logging_utils import redact_diagnostic_text
from lib.material.external_image_supply import (
    PUBLIC_RELAY_PING_PATH,
    PublicBaseUrlInvalidError,
    normalize_public_base_url,
)

PING_SERVICE_ID = "arcreel-external-image-relay"
PING_TIMEOUT_SECONDS = 10.0
PING_CONNECT_TIMEOUT_SECONDS = 5.0
PING_MAX_BODY_BYTES = 4096
_CHALLENGE_TTL_SECONDS = 30.0

PublicBaseUrlProbeErrorKind = Literal[
    "invalid_url",
    "redirect_blocked",
    "timeout",
    "network",
    "http_error",
    "response_too_large",
    "mismatch",
]


@dataclass(frozen=True)
class PublicBaseUrlProbeResult:
    success: bool
    tested_url: str
    self_check_only: bool = True
    error_kind: PublicBaseUrlProbeErrorKind | None = None
    status_code: int | None = None
    error_code: str = ""
    error_message: str = ""


_ACTIVE_CHALLENGES: dict[str, tuple[str, float]] = {}


def _prune_challenges(now_mono: float) -> None:
    expired = [key for key, (_proof, deadline) in _ACTIVE_CHALLENGES.items() if deadline <= now_mono]
    for key in expired:
        _ACTIVE_CHALLENGES.pop(key, None)


def _issue_ping_challenge_pair() -> tuple[str, str]:
    now_mono = time.monotonic()
    _prune_challenges(now_mono)
    challenge = secrets.token_urlsafe(24)
    proof = secrets.token_hex(32)
    _ACTIVE_CHALLENGES[challenge] = (proof, now_mono + _CHALLENGE_TTL_SECONDS)
    return challenge, proof


def issue_ping_challenge() -> str:
    challenge, _proof = _issue_ping_challenge_pair()
    return challenge


def revoke_ping_challenge(challenge: str) -> None:
    _ACTIVE_CHALLENGES.pop(challenge, None)


def verify_ping_challenge(challenge: str | None) -> str | None:
    """校验一次性 ping challenge，命中时消费并返回服务端私有证明值，否则返回 ``None``。"""
    if not challenge or len(challenge) > 128 or not challenge.isascii():
        return None
    now_mono = time.monotonic()
    _prune_challenges(now_mono)
    matched: tuple[str, str] | None = None
    for active, (proof, deadline) in list(_ACTIVE_CHALLENGES.items()):
        if deadline > now_mono and hmac.compare_digest(active, challenge):
            matched = (active, proof)
    if matched is None:
        return None
    _ACTIVE_CHALLENGES.pop(matched[0], None)
    return matched[1]


async def _fetch_limited(
    url: str,
    *,
    http_client: httpx2.AsyncClient | None,
    max_bytes: int,
) -> tuple[int, bytes, bool, bool]:
    """发起禁止重定向与压缩解码的 GET 请求，按原始传输字节严格限制响应体大小。"""

    async def _stream_once(client: httpx2.AsyncClient) -> tuple[int, bytes, bool, bool]:
        async with client.stream(
            "GET",
            url,
            headers={"Accept-Encoding": "identity"},
            follow_redirects=False,
        ) as response:
            encoding = (response.headers.get("content-encoding") or "").strip().lower()
            if encoding and encoding != "identity":
                return response.status_code, b"", False, True
            chunks: list[bytes] = []
            total = 0
            too_large = False
            async for chunk in response.aiter_raw():
                total += len(chunk)
                if total > max_bytes:
                    too_large = True
                    break
                chunks.append(chunk)
            return response.status_code, b"".join(chunks), too_large, False

    if http_client is not None:
        return await _stream_once(http_client)
    timeout = httpx2.Timeout(PING_TIMEOUT_SECONDS, connect=PING_CONNECT_TIMEOUT_SECONDS)
    async with httpx2.AsyncClient(timeout=timeout, follow_redirects=False, verify=default_ssl_context()) as ephemeral:
        return await _stream_once(ephemeral)


async def probe_public_base_url(
    raw_base_url: str,
    *,
    http_client: httpx2.AsyncClient | None = None,
    timeout_factory: Callable[[float], AbstractAsyncContextManager[object]] = asyncio.timeout,
) -> PublicBaseUrlProbeResult:
    """向管理员显式填写的公网基址发起固定验证路径自测。"""
    try:
        base_url = normalize_public_base_url(raw_base_url)
    except PublicBaseUrlInvalidError:
        return PublicBaseUrlProbeResult(
            success=False,
            tested_url="",
            error_kind="invalid_url",
            error_code="InvalidPublicBaseUrl",
        )

    challenge, expected_proof = _issue_ping_challenge_pair()
    ping_base = f"{base_url}{PUBLIC_RELAY_PING_PATH}"
    ping_url = f"{ping_base}?challenge={challenge}"

    try:
        try:
            async with timeout_factory(PING_TIMEOUT_SECONDS):
                status_code, body, too_large, encoded_rejected = await _fetch_limited(
                    ping_url,
                    http_client=http_client,
                    max_bytes=PING_MAX_BODY_BYTES,
                )
        except TimeoutError as exc:
            return PublicBaseUrlProbeResult(
                success=False,
                tested_url=ping_base,
                error_kind="timeout",
                error_code=type(exc).__name__,
                error_message=redact_diagnostic_text(str(exc)),
            )
        except httpx2.TimeoutException as exc:
            return PublicBaseUrlProbeResult(
                success=False,
                tested_url=ping_base,
                error_kind="timeout",
                error_code=type(exc).__name__,
                error_message=redact_diagnostic_text(str(exc)),
            )
        except httpx2.HTTPError as exc:
            return PublicBaseUrlProbeResult(
                success=False,
                tested_url=ping_base,
                error_kind="network",
                error_code=type(exc).__name__,
                error_message=redact_diagnostic_text(str(exc)),
            )
    finally:
        revoke_ping_challenge(challenge)

    if 300 <= status_code < 400:
        return PublicBaseUrlProbeResult(
            success=False,
            tested_url=ping_base,
            error_kind="redirect_blocked",
            status_code=status_code,
            error_code=f"HTTP_{status_code}",
        )
    if encoded_rejected:
        return PublicBaseUrlProbeResult(
            success=False,
            tested_url=ping_base,
            error_kind="mismatch",
            status_code=status_code,
            error_code="CompressedResponseRejected",
        )
    if too_large:
        return PublicBaseUrlProbeResult(
            success=False,
            tested_url=ping_base,
            error_kind="response_too_large",
            status_code=status_code,
            error_code="ResponseTooLarge",
        )
    if status_code != 200:
        return PublicBaseUrlProbeResult(
            success=False,
            tested_url=ping_base,
            error_kind="http_error",
            status_code=status_code,
            error_code=f"HTTP_{status_code}",
        )

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return PublicBaseUrlProbeResult(
            success=False,
            tested_url=ping_base,
            error_kind="mismatch",
            status_code=status_code,
            error_code="UnexpectedResponse",
        )
    if (
        not isinstance(payload, dict)
        or payload.get("ok") is not True
        or payload.get("service") != PING_SERVICE_ID
        or not isinstance(payload.get("challenge_sha256"), str)
        or not payload["challenge_sha256"].isascii()
        or not hmac.compare_digest(payload["challenge_sha256"], expected_proof)
    ):
        return PublicBaseUrlProbeResult(
            success=False,
            tested_url=ping_base,
            error_kind="mismatch",
            status_code=status_code,
            error_code="InstanceMismatch",
        )

    return PublicBaseUrlProbeResult(
        success=True,
        tested_url=ping_base,
        status_code=status_code,
    )


__all__ = [
    "PING_CONNECT_TIMEOUT_SECONDS",
    "PING_MAX_BODY_BYTES",
    "PING_SERVICE_ID",
    "PING_TIMEOUT_SECONDS",
    "PublicBaseUrlProbeErrorKind",
    "PublicBaseUrlProbeResult",
    "issue_ping_challenge",
    "probe_public_base_url",
    "revoke_ping_challenge",
    "verify_ping_challenge",
]
