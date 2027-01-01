import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from server.app import ResponseCompressionMiddleware
from server.http.i18n import get_locale


@pytest.fixture
def client():
    async def response(scope, receive, send):
        locale = get_locale(Request(scope))
        await JSONResponse({"locale": locale, "body": "x" * 512})(scope, receive, send)

    return TestClient(ResponseCompressionMiddleware(response))


@pytest.mark.parametrize(
    ("header", "encoding"),
    [
        ("gzip;q=0, *;q=1", None),
        ("notgzip", None),
        ("GZip;q=0.8", "gzip"),
        ("gzip;q=0.3, identity;q=1", None),
        ("br, gzip", "gzip"),
    ],
)
def test_encoding_quality(client, header, encoding):
    response = client.get("/", headers={"Accept-Encoding": header})
    assert response.headers.get("content-encoding") == encoding
    assert response.json()["body"] == "x" * 512


@pytest.mark.parametrize(
    ("header", "locale"),
    [
        ("en;q=0, zh;q=1", "zh"),
        ("zh;q=0.2, EN-US;q=0.8", "en"),
        ("ru;q=0.5, vi;q=0.5", "ru"),
        ("zh;q=0, *;q=1", "en"),
    ],
)
def test_language_quality(client, header, locale):
    assert client.get("/", headers={"Accept-Language": header}).json()["locale"] == locale
