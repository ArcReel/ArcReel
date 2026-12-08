from __future__ import annotations

import ssl
from pathlib import Path

import pytest

from lib.infra import httpx_shared


def test_default_ssl_context_reuses_cached_context_and_respects_trust_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    default_ctx = httpx_shared.default_ssl_context()
    assert isinstance(default_ctx, ssl.SSLContext)
    assert httpx_shared.default_ssl_context() is default_ctx
    assert httpx_shared.default_ssl_context(trust_env=False) is default_ctx

    cert_dir = tmp_path / "certs"
    cert_dir.mkdir()
    monkeypatch.setenv("SSL_CERT_DIR", str(cert_dir))
    env_ctx = httpx_shared.default_ssl_context(trust_env=True)
    assert isinstance(env_ctx, ssl.SSLContext)
    assert env_ctx is not default_ctx
    assert httpx_shared.default_ssl_context(trust_env=True) is env_ctx
    assert httpx_shared.default_ssl_context(trust_env=False) is default_ctx

    recorded: list[tuple[str | None, str | None]] = []

    def fake_create_default_context(*, cafile: str | None = None, capath: str | None = None) -> ssl.SSLContext:
        recorded.append((cafile, capath))
        return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    cert_file = tmp_path / "ca.pem"
    cert_file.write_text("")
    monkeypatch.setattr(httpx_shared.ssl, "create_default_context", fake_create_default_context)
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_file))
    file_first_ctx = httpx_shared.default_ssl_context(trust_env=True)
    combined_ctx = httpx_shared.default_ssl_context(trust_env=True, combine_env_ca=True)
    assert file_first_ctx is not combined_ctx
    assert recorded == [(str(cert_file), None), (str(cert_file), str(cert_dir))]
