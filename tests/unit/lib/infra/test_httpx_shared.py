from __future__ import annotations

import ssl
from pathlib import Path

import pytest

from lib.infra import httpx_shared


def test_default_ssl_context_returns_fresh_contexts_and_respects_trust_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    ctx_a = httpx_shared.default_ssl_context()
    ctx_b = httpx_shared.default_ssl_context()
    assert isinstance(ctx_a, ssl.SSLContext)
    assert isinstance(ctx_b, ssl.SSLContext)
    assert ctx_a is not ctx_b

    recorded: list[tuple[str | None, str | None, bool]] = []

    def fake_create_default_context(
        *, cafile: str | None = None, capath: str | None = None, cadata: str | None = None
    ) -> ssl.SSLContext:
        recorded.append((cafile, capath, cadata is not None))
        return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    cert_dir = tmp_path / "certs"
    cert_dir.mkdir()
    cert_file = tmp_path / "ca.pem"
    cert_file.write_text("")
    monkeypatch.setattr(httpx_shared.ssl, "create_default_context", fake_create_default_context)
    monkeypatch.setenv("SSL_CERT_DIR", str(cert_dir))
    assert isinstance(httpx_shared.default_ssl_context(trust_env=True), ssl.SSLContext)
    assert recorded == [(None, str(cert_dir), False)]

    recorded.clear()
    assert isinstance(httpx_shared.default_ssl_context(trust_env=False), ssl.SSLContext)
    assert all(cafile is None and capath != str(cert_dir) for cafile, capath, _ in recorded)

    recorded.clear()
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_file))
    file_first_ctx = httpx_shared.default_ssl_context(trust_env=True)
    combined_ctx = httpx_shared.default_ssl_context(trust_env=True, combine_env_ca=True)
    assert file_first_ctx is not combined_ctx
    assert recorded == [
        (str(cert_file), None, False),
        (str(cert_file), str(cert_dir), False),
    ]


def test_linux_default_ssl_context_caches_ca_scan_but_isolates_contexts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.setattr(httpx_shared.platform, "system", lambda: "Linux")
    httpx_shared._linux_default_ca.cache_clear()
    try:
        ctx_a = httpx_shared.default_ssl_context(trust_env=False)
        ctx_b = httpx_shared.default_ssl_context(trust_env=False)
        assert isinstance(ctx_a, ssl.SSLContext)
        assert isinstance(ctx_b, ssl.SSLContext)
        assert ctx_a is not ctx_b
        assert httpx_shared._linux_default_ca.cache_info().misses == 1
        assert httpx_shared._linux_default_ca.cache_info().hits == 1
    finally:
        httpx_shared._linux_default_ca.cache_clear()
