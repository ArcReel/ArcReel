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
