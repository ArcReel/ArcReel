"""共享 httpx2 AsyncClient 单例与进程级默认 SSLContext 缓存。

由 server/app.py 的 lifespan 在启动时初始化、关闭时释放，避免每次外部请求
都新建客户端、损失连接池复用。调用方使用 `get_http_client()` 获取共享实例，
需要独立客户端时通过 `default_ssl_context()` 复用已构建的默认证书上下文，避免
在事件循环线程重复扫描系统 CA 路径。
"""

from __future__ import annotations

import asyncio
import os
import ssl
from functools import cache

import httpx2

_client: httpx2.AsyncClient | None = None


@cache
def _cached_ssl_context(cafile: str | None, capath: str | None) -> ssl.SSLContext:
    if cafile or capath:
        return ssl.create_default_context(cafile=cafile, capath=capath)
    return httpx2.create_ssl_context(trust_env=False)


def default_ssl_context(*, trust_env: bool = True, combine_env_ca: bool = False) -> ssl.SSLContext:
    """返回进程内复用的默认 ``SSLContext``，保持 ``httpx2`` 证书环境变量语义。

    ``combine_env_ca=True`` 时同时传递 ``SSL_CERT_FILE`` 与 ``SSL_CERT_DIR``，与 ``google-genai`` 一致。
    """
    if trust_env:
        cafile = os.environ.get("SSL_CERT_FILE") or None
        capath = (os.environ.get("SSL_CERT_DIR") or None) if (combine_env_ca or not cafile) else None
        return _cached_ssl_context(cafile, capath)
    return _cached_ssl_context(None, None)


def get_http_client() -> httpx2.AsyncClient:
    if _client is None:
        raise RuntimeError("httpx2 client not initialized; call startup_http_client() first")
    return _client


async def startup_http_client(timeout: float = 5.0) -> None:  # noqa: ASYNC109 -- httpx2.AsyncClient 的 I/O 超时配置，非 async 取消 deadline
    global _client
    if _client is None:
        ssl_context = await asyncio.to_thread(default_ssl_context)
        _client = httpx2.AsyncClient(timeout=timeout, verify=ssl_context)


async def shutdown_http_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
