"""供应商产物下载的统一入口：出站目的地校验与有上限的响应体读取。

产物地址来自供应商响应，按不可信输入处理。两道约束：

- 目的地：每次请求（含每一跳重定向）发出前解析目标主机，拒绝非 ``http`` / ``https`` 协议，
  以及落在链路本地与云元数据地址上的目标（含 IPv4 映射的 IPv6 写法）。云元数据地址除链路本地段内的
  以外，另含 ``100.100.100.200`` 与 ``192.0.0.192`` 两个单地址。环回与私网地址放行——
  自建 ComfyUI / Ollama 这类服务合法地位于其中。
- 体积：响应体按媒体类型分档设总字节上限，超限即中止；落盘走同目录 ``.part`` 再原子改名，
  中止时不留残片。错误响应的响应体只读前一段，供状态错误携带诊断。

位于 backend 各子包之外的共用层：视频 / 图片 / 音频 backend 与自定义供应商运行时共用本模块。
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx2

from lib.backends.transport_layer import TransportLayer, layer_async_client
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.infra.httpx_shared import default_ssl_context
from lib.infra.retry import NonRetryableError

Resolver = Callable[[str, int], Awaitable[Iterable[str]]]

VIDEO_ARTIFACT_MAX_BYTES = 2 * 1024 * 1024 * 1024
IMAGE_ARTIFACT_MAX_BYTES = 256 * 1024 * 1024
AUDIO_ARTIFACT_MAX_BYTES = 256 * 1024 * 1024
ARTIFACT_MAX_BYTES_BY_MEDIA_TYPE: dict[str, int] = {
    "video": VIDEO_ARTIFACT_MAX_BYTES,
    "image": IMAGE_ARTIFACT_MAX_BYTES,
    "audio": AUDIO_ARTIFACT_MAX_BYTES,
}

DNS_RESOLVE_TIMEOUT_SECONDS = 10.0
_DNS_POOL = ThreadPoolExecutor(thread_name_prefix="destination-dns")

ERROR_BODY_MAX_BYTES = 64 * 1024

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_REJECTED_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fd00:ec2::254/128"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("192.0.0.192/32"),
)

_WRITE_BUFFER_BYTES = 8 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024

_TRANSFER_HEADERS = frozenset({"content-encoding", "content-length", "transfer-encoding"})


class ArtifactDestinationRejectedError(NonRetryableError):
    """产物请求的目标协议或地址不在允许范围内。"""


class ArtifactTooLargeError(NonRetryableError):
    """产物响应体超过该媒体类型的总字节上限。"""


async def resolve_host(host: str, port: int) -> list[str]:
    """用事件循环的异步 ``getaddrinfo`` 解析主机，返回全部地址文本。"""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _is_rejected_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in network for network in _REJECTED_NETWORKS)


def _check_addresses(host: str, addresses: Iterable[str]) -> None:
    if any(_is_rejected_address(address) for address in addresses):
        raise ArtifactDestinationRejectedError(f"artifact host resolves to a disallowed address: {host}")


def _destination_to_resolve(url: httpx2.URL) -> tuple[str, int] | None:
    if url.scheme not in _ALLOWED_SCHEMES:
        raise ArtifactDestinationRejectedError(f"artifact URL scheme is not allowed: {url.scheme or '(none)'}")
    host = url.host
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host, url.port or (443 if url.scheme == "https" else 80)
    _check_addresses(host, [str(address)])
    return None


async def check_destination(
    url: httpx2.URL,
    *,
    resolver: Resolver = resolve_host,
    resolve_timeout: float = DNS_RESOLVE_TIMEOUT_SECONDS,
) -> None:
    """校验目标协议与地址。DNS 失败或超时交给传输层处理，以支持由代理解析主机名的部署。"""
    if destination := _destination_to_resolve(url):
        host, port = destination
        try:
            async with asyncio.timeout(resolve_timeout):
                addresses = await resolver(host, port)
        except OSError:
            return
        _check_addresses(host, addresses)


def _resolve_host_sync(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def check_destination_sync(
    url: httpx2.URL,
    *,
    resolver: Callable[[str, int], Iterable[str]] = _resolve_host_sync,
    resolve_timeout: float = DNS_RESOLVE_TIMEOUT_SECONDS,
) -> None:
    """工作线程使用的同步目的地校验，与异步入口共用地址规则和 DNS 超时策略。"""
    if destination := _destination_to_resolve(url):
        host, port = destination
        lookup = _DNS_POOL.submit(resolver, host, port)
        try:
            addresses = lookup.result(timeout=resolve_timeout)
        except OSError:
            lookup.cancel()
            return
        _check_addresses(host, addresses)


def artifact_http_client(
    *,
    resolver: Resolver = resolve_host,
    resolve_timeout: float = DNS_RESOLVE_TIMEOUT_SECONDS,
    transport_layer: TransportLayer | None = None,
    **kwargs: Any,
) -> httpx2.AsyncClient:
    """构造对每次请求（含每一跳重定向）先做目的地校验的 ``httpx2.AsyncClient``。

    ``transport_layer`` 叠在校验之上（见 :func:`layer_async_client`），校验的是它改写后的请求。
    其余关键字参数原样交给 ``httpx2.AsyncClient``。
    """

    async def guard(request: httpx2.Request) -> None:
        await check_destination(request.url, resolver=resolver, resolve_timeout=resolve_timeout)

    client_kwargs = dict(kwargs)
    if "verify" not in client_kwargs and "cert" not in client_kwargs and "transport" not in client_kwargs:
        client_kwargs["verify"] = default_ssl_context(trust_env=bool(client_kwargs.get("trust_env", True)))
    return layer_async_client(httpx2.AsyncClient(event_hooks={"request": [guard]}, **client_kwargs), transport_layer)


def _declared_length(response: httpx2.Response) -> int | None:
    try:
        return int(response.headers["Content-Length"])
    except (KeyError, ValueError):
        return None


def _too_large(max_bytes: int) -> ArtifactTooLargeError:
    return ArtifactTooLargeError(f"artifact response exceeds the {max_bytes}-byte limit")


async def _capped_chunks(response: httpx2.Response, max_bytes: int) -> AsyncIterator[bytes]:
    """逐块产出响应体，累计超过 ``max_bytes`` 抛 :class:`ArtifactTooLargeError`。

    ``Content-Length`` 声明超限时在读取前拒绝；是否超限以实际读到的字节数为准。
    """
    declared = _declared_length(response)
    if declared is not None and declared > max_bytes:
        raise _too_large(max_bytes)
    received = 0
    async for chunk in response.aiter_bytes(chunk_size=_CHUNK_BYTES):
        received += len(chunk)
        if received > max_bytes:
            raise _too_large(max_bytes)
        yield chunk


async def read_body_capped(response: httpx2.Response, *, max_bytes: int) -> bytes:
    """把流式响应的响应体读进内存，超过 ``max_bytes`` 抛 :class:`ArtifactTooLargeError`。"""
    return b"".join([chunk async for chunk in _capped_chunks(response, max_bytes)])


async def stream_body_to_file(response: httpx2.Response, output_path: Path, *, max_bytes: int) -> None:
    """把流式响应的响应体写入 ``output_path``，超过 ``max_bytes`` 即中止。

    先写同目录 ``.part``、成功后原子改名；任何失败（含超限与取消）都删掉 ``.part``，产物路径上
    不会留下截断的文件。攒够 8 MiB 再一次放进线程落盘：既不为每个分片调度一次线程池任务，
    也不把整段产物留在内存里。分片写入走 ``run_sync_transaction``：取消时等线程写完再传出，
    下方 ``.part`` 清理与调用方对产物路径的清理不会与仍在运行的线程交错；这一段在调用方的墙钟预算
    （``asyncio.timeout``）之内，不能吞掉取消。改名走 ``run_noninterruptible_sync``，见下方注释。
    """
    chunks = _capped_chunks(response, max_bytes)
    first = await anext(chunks, b"")
    await asyncio.to_thread(output_path.parent.mkdir, parents=True, exist_ok=True)
    partial_path = output_path.with_name(f"{output_path.name}.part")
    try:
        with open(partial_path, "wb") as handle:  # noqa: ASYNC230 -- 只在此取句柄，实际写入均卸载到下方线程
            buffered: list[bytes] = [first]
            buffered_bytes = len(first)

            async def flush() -> None:
                nonlocal buffered, buffered_bytes
                if not buffered:
                    return
                payload = b"".join(buffered)
                buffered = []
                buffered_bytes = 0
                await run_sync_transaction(handle.write, payload)

            async for chunk in chunks:
                buffered.append(chunk)
                buffered_bytes += len(chunk)
                if buffered_bytes >= _WRITE_BUFFER_BYTES:
                    await flush()
            await flush()
        await run_noninterruptible_sync(os.replace, partial_path, output_path)
    except BaseException:
        await asyncio.to_thread(partial_path.unlink, True)  # hard-delete: temp -- 下载中断留下的 .partial 文件
        raise


async def buffered_error_response(
    response: httpx2.Response, *, max_bytes: int = ERROR_BODY_MAX_BYTES
) -> httpx2.Response:
    """把流式错误响应换成一个已读完的副本，响应体只保留前 ``max_bytes`` 字节。

    状态码、响应头（去掉传输形态相关的几项）与请求原样保留，重试谓词与 ``Retry-After``
    照常可用；``response.text`` 在副本上可直接读取。
    """
    chunks: list[bytes] = []
    received = 0
    async for chunk in response.aiter_bytes(chunk_size=_CHUNK_BYTES):
        chunks.append(chunk[: max_bytes - received])
        received += len(chunk)
        if received >= max_bytes:
            break
    headers = [(name, value) for name, value in response.headers.multi_items() if name.lower() not in _TRANSFER_HEADERS]
    return httpx2.Response(
        response.status_code,
        headers=headers,
        content=b"".join(chunks),
        request=response.request,
    )
