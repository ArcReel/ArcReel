"""在 httpx2 transport 层捕获序列化后的出站请求。"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from functools import partialmethod
from typing import Any, NamedTuple, Self
from unittest.mock import patch

import httpx2


class HttpCall(NamedTuple):
    request: httpx2.Request


class _Calls(list[HttpCall]):
    @property
    def last(self) -> HttpCall:
        return self[-1]

    @property
    def call_count(self) -> int:
        return len(self)


type _Reply = httpx2.Response | BaseException
type _Handler = Callable[[httpx2.Request], httpx2.Response | Awaitable[httpx2.Response]]


class HttpMockRoute:
    def __init__(self) -> None:
        self.calls = _Calls()
        self._reply: _Reply | _Handler | Iterator[_Reply] = httpx2.Response(200)
        self.is_pass_through = False

    @property
    def called(self) -> bool:
        return bool(self.calls)

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def mock(
        self,
        *,
        return_value: httpx2.Response | None = None,
        side_effect: _Reply | _Handler | Iterable[_Reply] | None = None,
    ) -> Self:
        self.is_pass_through = False
        if side_effect is None:
            self._reply = return_value if return_value is not None else httpx2.Response(200)
        elif isinstance(side_effect, Iterable):
            self._reply = iter(side_effect)
        else:
            self._reply = side_effect
        return self

    def respond(
        self,
        status_code: int = 200,
        *,
        json: Any = None,
        text: str | None = None,
        content: bytes | str | Iterable[bytes] | AsyncIterable[bytes] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Self:
        return self.mock(
            side_effect=lambda request: httpx2.Response(
                status_code,
                request=request,
                json=json,
                text=text,
                content=content,
                headers=headers,
            )
        )

    def pass_through(self) -> Self:
        self.is_pass_through = True
        return self

    def reply(self, request: httpx2.Request) -> httpx2.Response | Awaitable[httpx2.Response]:
        reply = self._reply
        if isinstance(reply, Iterator):
            try:
                reply = next(reply)
            except StopIteration as exc:
                raise AssertionError(f"No more responses for {request.method} {request.url}") from exc
        if isinstance(reply, BaseException):
            raise reply
        return reply(request) if callable(reply) else reply


@dataclass(frozen=True)
class _Match:
    method: str | None
    url: httpx2.URL | None
    params: tuple[tuple[str, str], ...] | None
    host: str | None
    path: str | None
    url__regex: str | re.Pattern[str] | None
    path__regex: str | re.Pattern[str] | None
    url__startswith: str | None
    path__startswith: str | None

    def matches(self, request: httpx2.Request) -> bool:
        url = request.url
        return (
            (self.method is None or self.method == request.method)
            and (self.url is None or self.url == url.copy_with(query=None))
            and (self.params is None or self.params == tuple(sorted(url.params.multi_items())))
            and (self.host is None or self.host == url.host)
            and (self.path is None or self.path == url.path)
            and (self.url__regex is None or re.search(self.url__regex, str(url)) is not None)
            and (self.path__regex is None or re.search(self.path__regex, url.path) is not None)
            and (self.url__startswith is None or str(url).startswith(self.url__startswith))
            and (self.path__startswith is None or url.path.startswith(self.path__startswith))
        )


class HttpMockRouter:
    def __init__(self) -> None:
        self.calls = _Calls()
        self.routes: dict[_Match, HttpMockRoute] = {}

    def route(
        self,
        url: str | httpx2.URL | None = None,
        *,
        method: str | None = None,
        params: dict[str, str] | None = None,
        host: str | None = None,
        path: str | None = None,
        url__regex: str | re.Pattern[str] | None = None,
        path__regex: str | re.Pattern[str] | None = None,
        url__startswith: str | None = None,
        path__startswith: str | None = None,
    ) -> HttpMockRoute:
        target = httpx2.URL(url) if url is not None else None
        query = target.params if target and target.query else None
        if params is not None:
            query = httpx2.QueryParams(query).merge(params)
        match = _Match(
            method.upper() if method else None,
            target.copy_with(query=None) if target else None,
            tuple(sorted(query.multi_items())) if query is not None else None,
            host,
            path,
            url__regex,
            path__regex,
            url__startswith,
            path__startswith,
        )
        return self.routes.setdefault(match, HttpMockRoute())

    get = partialmethod(route, method="GET")
    post = partialmethod(route, method="POST")
    put = partialmethod(route, method="PUT")
    delete = partialmethod(route, method="DELETE")
    head = partialmethod(route, method="HEAD")
    patch = partialmethod(route, method="PATCH")

    def dispatch(self, request: httpx2.Request) -> HttpMockRoute:
        call = HttpCall(request)
        self.calls.append(call)
        for match, route in self.routes.items():
            if match.matches(request):
                route.calls.append(call)
                return route
        raise AssertionError(f"Unmatched outbound request: {request.method} {request.url}")


class _AsyncFromSyncStream(httpx2.AsyncByteStream):
    def __init__(self, stream: httpx2.SyncByteStream) -> None:
        self.stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.stream:
            yield chunk

    async def aclose(self) -> None:
        self.stream.close()


def _transport_response(response: httpx2.Response, request: httpx2.Request, *, asynchronous: bool) -> httpx2.Response:
    stream = response.stream
    if asynchronous and isinstance(stream, httpx2.SyncByteStream) and not isinstance(stream, httpx2.AsyncByteStream):
        stream = _AsyncFromSyncStream(stream)
    try:
        attached = response.request
    except RuntimeError:
        attached = request
    return httpx2.Response(
        response.status_code, headers=response.headers, stream=stream, extensions=response.extensions, request=attached
    )


@contextmanager
def capture_http(*, assert_all_called: bool = False) -> Generator[HttpMockRouter]:
    router = HttpMockRouter()
    send = httpx2.HTTPTransport.handle_request
    async_send = httpx2.AsyncHTTPTransport.handle_async_request

    def handle(transport: httpx2.HTTPTransport, request: httpx2.Request) -> httpx2.Response:
        route = router.dispatch(request)
        if route.is_pass_through:
            return send(transport, request)
        request.read()
        response = route.reply(request)
        if not isinstance(response, httpx2.Response):
            if inspect.iscoroutine(response):
                response.close()
            raise TypeError("A synchronous httpx2 client requires a synchronous response handler")
        return _transport_response(response, request, asynchronous=False)

    async def handle_async(transport: httpx2.AsyncHTTPTransport, request: httpx2.Request) -> httpx2.Response:
        route = router.dispatch(request)
        if route.is_pass_through:
            return await async_send(transport, request)
        await request.aread()
        response = route.reply(request)
        if inspect.isawaitable(response):
            response = await response
        return _transport_response(response, request, asynchronous=True)

    with (
        patch.object(httpx2.HTTPTransport, "handle_request", handle),
        patch.object(httpx2.AsyncHTTPTransport, "handle_async_request", handle_async),
    ):
        yield router
    if assert_all_called:
        missing = [match for match, route in router.routes.items() if not route.called]
        assert not missing, f"Uncalled outbound routes: {missing}"


def request_json(request: httpx2.Request) -> Any:
    """请求体按 JSON 解码。"""
    return json.loads(request.content)


def _parse_multipart(request: httpx2.Request):
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode() + request.content
    )
    assert message.is_multipart(), "期望 multipart 请求体"
    return message


def request_form_fields(request: httpx2.Request) -> dict[str, str]:
    """解码 multipart 请求的文本字段（缺省按 UTF-8 解原始字节），文件部分不计入。"""
    fields: dict[str, str] = {}
    for part in _parse_multipart(request).iter_parts():
        if part.get_filename() is None:
            name = part.get_param("name", header="content-disposition")
            payload = part.get_payload(decode=True)
            assert isinstance(name, str)
            assert isinstance(payload, bytes)
            fields[name] = payload.decode(part.get_content_charset() or "utf-8")
    return fields


def request_form_files(request: httpx2.Request) -> list[tuple[str, str, str, bytes]]:
    """按出现顺序读出 multipart 请求的文件部分：``(字段名, 文件名, Content-Type, 字节内容)``。"""
    files: list[tuple[str, str, str, bytes]] = []
    for part in _parse_multipart(request).iter_parts():
        filename = part.get_filename()
        if filename is not None:
            name = part.get_param("name", header="content-disposition")
            payload = part.get_payload(decode=True)
            assert isinstance(name, str)
            assert isinstance(payload, bytes)
            files.append((name, filename, part.get_content_type(), payload))
    return files


def only_request(route: HttpMockRoute) -> httpx2.Request:
    """断言该路由恰好收到一次请求并返回它。"""
    assert route.call_count == 1, f"期望 1 次请求，实际 {route.call_count} 次"
    return route.calls.last.request


class PathPrefixRewrite:
    """注入调用通道的 transport 层替身：把请求路径开头的 ``old`` 换成 ``new`` 再交给下层，并记下所见的 URL 与关闭次数。"""

    def __init__(self, old: str, new: str) -> None:
        self.old = old
        self.new = new
        self.seen: list[str] = []
        self.closed = 0

    def __call__(self, inner: httpx2.AsyncBaseTransport | httpx2.BaseTransport, /) -> _PathPrefixRewriting:
        return _PathPrefixRewriting(inner, self)


class _PathPrefixRewriting(httpx2.BaseTransport, httpx2.AsyncBaseTransport):
    def __init__(self, inner: httpx2.AsyncBaseTransport | httpx2.BaseTransport, layer: PathPrefixRewrite) -> None:
        self._inner = inner
        self._layer = layer

    def _rewrite(self, request: httpx2.Request) -> None:
        self._layer.seen.append(str(request.url))
        path = request.url.path
        if path.startswith(self._layer.old):
            request.url = request.url.copy_with(path=self._layer.new + path[len(self._layer.old) :])

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        assert isinstance(self._inner, httpx2.BaseTransport)
        self._rewrite(request)
        return self._inner.handle_request(request)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        assert isinstance(self._inner, httpx2.AsyncBaseTransport)
        self._rewrite(request)
        return await self._inner.handle_async_request(request)

    def close(self) -> None:
        assert isinstance(self._inner, httpx2.BaseTransport)
        self._layer.closed += 1
        self._inner.close()

    async def aclose(self) -> None:
        assert isinstance(self._inner, httpx2.AsyncBaseTransport)
        self._layer.closed += 1
        await self._inner.aclose()
