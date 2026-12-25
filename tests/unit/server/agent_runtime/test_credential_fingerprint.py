"""Unit tests for memoized scrypt credential fingerprinting."""

import pytest

from lib.agent.pricing import UpstreamApiBinding
from lib.agent.protocols import BillingMode
from server.agent_runtime.session_models import (
    _credential_fingerprint,
    credential_fingerprint_async,
    same_credential_fingerprint,
)


def _binding(
    *,
    api_key: str = "sk-secret-token-value",
    base_url: str = "https://api.example.com/v1",
    billing_mode: BillingMode = "metered",
) -> UpstreamApiBinding:
    return UpstreamApiBinding(
        provider_id="anthropic",
        credential_type="builtin",
        credential_id=1,
        wire_protocol="anthropic_messages",
        base_url=base_url,
        api_key=api_key,
        billing_mode=billing_mode,
        state_namespace="cred-b-1",
    )


@pytest.mark.asyncio
async def test_credential_fingerprint_deterministic_and_async_equivalent() -> None:
    binding = _binding()
    fp1 = _credential_fingerprint(binding)
    fp2 = _credential_fingerprint(binding)
    fp_async = await credential_fingerprint_async(binding)

    assert fp1 is not None
    assert fp1 == fp2 == fp_async
    assert len(fp1) == 128
    assert all(ch in "0123456789abcdef" for ch in fp1)
    assert same_credential_fingerprint(fp1, fp_async) is True


@pytest.mark.asyncio
async def test_credential_fingerprint_handles_none() -> None:
    assert _credential_fingerprint(None) is None
    assert await credential_fingerprint_async(None) is None
    assert same_credential_fingerprint(None, None) is True
    assert same_credential_fingerprint(None, _credential_fingerprint(_binding())) is False


def test_credential_fingerprint_sensitive_to_changes_and_non_plaintext() -> None:
    base = _binding()
    fp_base = _credential_fingerprint(base)
    fp_key = _credential_fingerprint(_binding(api_key="sk-rotated-token-value"))
    fp_url = _credential_fingerprint(_binding(base_url="https://proxy.example.com/v1"))
    fp_billing = _credential_fingerprint(_binding(billing_mode="subscription"))

    assert fp_base is not None
    assert len({fp_base, fp_key, fp_url, fp_billing}) == 4
    assert same_credential_fingerprint(fp_base, fp_key) is False
    assert "sk-secret" not in fp_base
    assert "api.example.com" not in fp_base
    assert "metered" not in fp_base
