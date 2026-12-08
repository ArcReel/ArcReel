"""共享 httpx2 AsyncClient 单例与独立的默认 SSLContext 工厂。

由 server/app.py 的 lifespan 在启动时初始化、关闭时释放，避免每次外部请求
都新建客户端、损失连接池复用。调用方使用 `get_http_client()` 获取共享实例；
需要独立客户端时通过 `default_ssl_context()` 构造各自独立的默认证书上下文：
在 Linux 上缓存进程级 CA 路径/PEM 数据（避免每次建客户端都扫描文件系统），
但每次调用仍返回全新的 ``SSLContext`` 实例，避免跨线程建连并发修改 ALPN 状态。
"""

from __future__ import annotations

import asyncio
import os
import platform
import re
import ssl
from functools import cache
from pathlib import Path

import httpx2

_client: httpx2.AsyncClient | None = None

_LINUX_CA_FILE_CANDIDATES = (
    "/etc/ssl/cert.pem",
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
    "/etc/pki/tls/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/ssl/ca-bundle.pem",
)
_HASHED_CA_PATTERN = re.compile(r"[0-9a-fA-F]{8}\.\d")


@cache
def _linux_default_ca() -> tuple[str | None, str | None]:
    paths = ssl.get_default_verify_paths()
    cafile = paths.openssl_cafile if os.path.isfile(paths.openssl_cafile) else None
    capath = paths.openssl_capath if os.path.isdir(paths.openssl_capath) else None
    if capath and not cafile and not any(_HASHED_CA_PATTERN.fullmatch(name) for name in os.listdir(capath)):
        capath = None
    if not cafile and not capath:
        cafile = next(filter(os.path.isfile, _LINUX_CA_FILE_CANDIDATES), None)
    cadata = Path(cafile).read_text(encoding="ascii", errors="ignore") if cafile else None
    return cadata, capath


def _build_linux_default_ssl_context() -> ssl.SSLContext:
    cadata, capath = _linux_default_ca()
    if cadata or capath:
        return ssl.create_default_context(capath=capath, cadata=cadata)
    return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def default_ssl_context(*, trust_env: bool = True, combine_env_ca: bool = False) -> ssl.SSLContext:
    """构造独立的默认 ``SSLContext``，保持 ``httpx2`` 证书环境变量语义。

    ``combine_env_ca=True`` 时同时传递 ``SSL_CERT_FILE`` 与 ``SSL_CERT_DIR``，与 ``google-genai`` 一致。
    """
    if trust_env:
        cafile = os.environ.get("SSL_CERT_FILE") or None
        capath = (os.environ.get("SSL_CERT_DIR") or None) if (combine_env_ca or not cafile) else None
        if cafile or capath:
            return ssl.create_default_context(cafile=cafile, capath=capath)
    if platform.system() in ("Windows", "Darwin"):
        return httpx2.create_ssl_context(trust_env=False)
    return _build_linux_default_ssl_context()


def get_http_client() -> httpx2.AsyncClient:
    if _client is None:
        raise RuntimeError("httpx2 client not initialized; call startup_http_client() first")
    return _client


async def startup_http_client(timeout: float = 5.0) -> None:  # noqa: ASYNC109 -- httpx2.AsyncClient 的 I/O 超时配置，非 async 取消 deadline
    global _client
    if _client is None:
        if platform.system() not in ("Windows", "Darwin"):
            await asyncio.to_thread(_linux_default_ca)
        _client = httpx2.AsyncClient(timeout=timeout, verify=default_ssl_context())


async def shutdown_http_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
