"""AUTH_ENABLED kill-switch behavior tests."""

import os
from unittest.mock import patch

import pytest

import server.http.auth as auth_module


@pytest.fixture(autouse=True)
def isolated_auth_env():
    """Bind a fresh auth runtime per test so env tweaks take effect cleanly."""
    with auth_module.bind_auth_runtime():
        yield


class TestIsAuthEnabled:
    """``is_auth_enabled()`` 解析 AUTH_ENABLED env 值。"""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (None, True),
            ("true", True),
            ("True", True),
            ("TRUE", True),
            ("1", True),
            ("yes", True),
            ("anything-else", True),
            ("false", False),
            ("False", False),
            ("FALSE", False),
            ("0", False),
            ("no", False),
            ("off", False),
            ("", True),
            ("  ", True),
            ("  false  ", False),
        ],
    )
    def test_env_value_resolution(self, raw, expected):
        env = os.environ.copy()
        env.pop("AUTH_ENABLED", None)
        if raw is not None:
            env["AUTH_ENABLED"] = raw
        with patch.dict(os.environ, env, clear=True):
            assert auth_module.is_auth_enabled() is expected


class TestEnsureAuthPasswordKillSwitch:
    def test_disabled_returns_empty_and_does_not_touch_env(self, tmp_path):
        env_file = tmp_path / ".env"
        env = os.environ.copy()
        env["AUTH_ENABLED"] = "false"
        env.pop("AUTH_PASSWORD", None)
        with patch.dict(os.environ, env, clear=True):
            result = auth_module.ensure_auth_password(env_path=str(env_file))
            assert result == ""
            assert not env_file.exists()
            assert "AUTH_PASSWORD" not in os.environ


class TestCheckCredentialsKillSwitch:
    def test_disabled_returns_true_for_any_input(self):
        with patch.dict(os.environ, {"AUTH_ENABLED": "false"}):
            assert auth_module.check_credentials("anyone", "anything") is True
            assert auth_module.check_credentials("", "") is True


class TestVerifyDownloadTokenKillSwitch:
    def test_disabled_returns_fake_payload_without_verifying(self):
        with patch.dict(os.environ, {"AUTH_ENABLED": "false"}):
            payload = auth_module.verify_download_token("invalid-garbage", "myproject")
        assert payload["project"] == "myproject"
        assert payload["purpose"] == "download"
        assert payload["sub"] == "local"


class TestGetCurrentUserKillSwitch:
    @pytest.mark.parametrize("token", [None, "anything-goes"])
    async def test_disabled_returns_anonymous_admin(self, token):
        with patch.dict(os.environ, {"AUTH_ENABLED": "false"}):
            user = await auth_module.get_current_user(token=token)
        assert user.role == "admin"
        assert user.sub == "local"


class TestLoginRouteKillSwitch:
    def test_disabled_login_succeeds_with_any_password(self):
        """端到端：AUTH_ENABLED=false 时 /auth/token 接受任意凭据。"""
        from fastapi.testclient import TestClient

        from server.app import app

        env = {"AUTH_ENABLED": "false"}
        with patch.dict(os.environ, env):
            response = TestClient(app).post(
                "/api/v1/auth/token",
                data={"username": "anyone", "password": "wrong"},
            )
        assert response.status_code == 200
        body = response.json()
        assert body["token_type"] == "bearer"
        assert body["access_token"]


class TestWarnIfAuthDisabled:
    def test_disabled_logs_warning(self, caplog):
        with patch.dict(os.environ, {"AUTH_ENABLED": "false"}), caplog.at_level("WARNING", logger="server.http.auth"):
            auth_module.warn_if_auth_disabled()
        records = [r for r in caplog.records if r.name == "server.http.auth" and "AUTH_ENABLED" in r.getMessage()]
        assert len(records) == 1
        assert records[0].levelname == "WARNING"

    def test_enabled_logs_nothing(self, caplog):
        with patch.dict(os.environ, {"AUTH_ENABLED": "true"}), caplog.at_level("DEBUG", logger="server.http.auth"):
            auth_module.warn_if_auth_disabled()
        assert not [r for r in caplog.records if "AUTH_ENABLED" in r.getMessage()]
