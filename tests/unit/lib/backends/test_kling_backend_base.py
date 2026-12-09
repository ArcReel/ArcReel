"""KlingBackendBase behavioral tests: JWT/bearer auth headers and poll error redaction."""

import httpx2
import jwt
import pytest

from lib.backends.image_backends.kling import KlingImageBackend
from lib.backends.video_backends.kling import KlingVideoBackend
from tests.http_capture import capture_http

_SECRET = "s" * 40


class TestDualModeAuthViaBase:
    def test_jwt_mode_signs_bearer_token(self):
        backend = KlingImageBackend(auth_mode="jwt", access_key="ak-1", secret_key=_SECRET)
        headers = backend._headers()
        token = headers["Authorization"].removeprefix("Bearer ")
        claims = jwt.decode(token, _SECRET, algorithms=["HS256"], options={"verify_exp": False})
        assert claims["iss"] == "ak-1"

    def test_bearer_mode_uses_static_key(self):
        backend = KlingVideoBackend(auth_mode="bearer", api_key="static-key")
        assert backend._headers()["Authorization"] == "Bearer static-key"

    def test_unknown_auth_mode_raises_from_base(self):
        with pytest.raises(ValueError, match=r"未知 Kling auth_mode"):
            KlingImageBackend(auth_mode="oauth", api_key="k")


class TestPollErrorRedaction:
    async def test_poll_4xx_message_drops_query_credentials(self):
        backend = KlingVideoBackend(auth_mode="bearer", api_key="static-key", base_url="https://kling.example/v1")
        with capture_http() as router:
            router.get(url__regex=r"^https://kling\.example/v1/tasks/job-1").mock(
                return_value=httpx2.Response(403, json={"message": "forbidden"})
            )
            async with httpx2.AsyncClient(params={"api_key": "SECRETKEY"}) as client:
                with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                    await backend._poll_query(client, "tasks/job-1")

        assert "SECRETKEY" not in str(excinfo.value)
        assert excinfo.value.response.status_code == 403
