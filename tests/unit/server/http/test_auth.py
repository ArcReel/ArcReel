"""
认证核心模块测试

测试 server.http.auth 中的密码生成、JWT token、凭据校验等功能。
"""

import os
import time
from unittest.mock import patch

import pytest

import server.http.auth as auth_module


def _simulate_restart() -> None:
    """进程重启：用全新的 AuthRuntimeState 替换进程内缓存，数据目录与 .env 保留。"""
    auth_module.set_auth_runtime(auth_module.AuthRuntimeState())


class TestTokenSecretPersistence:
    """未设置 AUTH_TOKEN_SECRET 时签名密钥落在数据目录，重启后沿用。"""

    @pytest.mark.parametrize("unset", ["missing", "empty"])
    def test_token_survives_restart_without_configured_secret(self, monkeypatch, unset):
        if unset == "missing":
            monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
        else:
            monkeypatch.setenv("AUTH_TOKEN_SECRET", "")
        token = auth_module.create_token("admin")

        _simulate_restart()

        payload = auth_module.verify_token(token)
        assert payload is not None
        assert payload["sub"] == "admin"

    def test_persisted_secret_file_is_owner_only(self, monkeypatch):
        from lib.infra.data_root_layout import DataRootLayout

        monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
        auth_module.ensure_token_secret()

        secret_path = DataRootLayout.current().auth_token_secret_path
        assert secret_path.read_text(encoding="utf-8").strip() == auth_module.get_token_secret()
        if os.name == "posix":
            assert secret_path.stat().st_mode & 0o777 == 0o600

    def test_existing_secret_file_is_reused(self, monkeypatch):
        from lib.infra.data_root_layout import DataRootLayout

        monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
        secret_path = DataRootLayout.current().auth_token_secret_path
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        secret_path.write_text("previously-persisted-secret\n", encoding="utf-8")

        assert auth_module.get_token_secret() == "previously-persisted-secret"

    def test_configured_secret_wins_over_persisted_file(self, monkeypatch):
        monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
        token_signed_with_persisted = auth_module.create_token("admin")

        _simulate_restart()
        monkeypatch.setenv("AUTH_TOKEN_SECRET", "explicit-secret-that-is-at-least-32-bytes")

        assert auth_module.get_token_secret() == "explicit-secret-that-is-at-least-32-bytes"
        assert auth_module.verify_token(token_signed_with_persisted) is None

    def test_unwritable_data_dir_falls_back_to_process_secret(self, monkeypatch, tmp_path, caplog):
        """数据目录写不进密钥时不阻断启动，退回进程内随机密钥（重启后需重新登录）。"""
        from lib.infra.app_data_dir import bind_app_data_dir

        monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
        data_root = tmp_path / "data-root"
        data_root.mkdir()
        (data_root / "runtime").write_text("", encoding="utf-8")
        monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))

        with bind_app_data_dir(data_root), caplog.at_level("WARNING", logger=auth_module.__name__):
            secret = auth_module.get_token_secret()
            same_secret = auth_module.get_token_secret()

        assert secret
        assert same_secret == secret
        assert any("AUTH_TOKEN_SECRET" in r.getMessage() for r in caplog.records)
        assert all(secret not in r.getMessage() for r in caplog.records)


class TestCreateAndVerifyToken:
    def test_create_and_verify_token(self):
        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": "test-secret-key-that-is-at-least-32-bytes"}):
            token = auth_module.create_token("admin")
            payload = auth_module.verify_token(token)
            assert payload is not None
            assert payload["sub"] == "admin"
            assert "iat" in payload
            assert "exp" in payload

    def test_create_token_accepts_a_shorter_expiry(self):
        """内嵌 Agent 可签发短时效会话 JWT，不改变网页登录默认时效。"""
        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": "test-secret-key-that-is-at-least-32-bytes"}):
            token = auth_module.create_token("embedded-agent", expiry_seconds=900)
            payload = auth_module.verify_token(token)

        assert payload is not None
        assert payload["exp"] - payload["iat"] == 900

    def test_verify_token_invalid(self):
        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": "test-secret-key-that-is-at-least-32-bytes"}):
            result = auth_module.verify_token("this-is-not-a-valid-jwt")
            assert result is None

    def test_verify_token_expired(self):
        import jwt

        secret = "test-secret-key-that-is-at-least-32-bytes"
        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": secret}):
            payload = {
                "sub": "admin",
                "iat": time.time() - 3600,
                "exp": time.time() - 1,
            }
            expired_token = jwt.encode(payload, secret, algorithm="HS256")
            result = auth_module.verify_token(expired_token)
            assert result is None

    @pytest.mark.parametrize("purpose", ["download", "other"])
    def test_verify_token_rejects_purpose_bound_token(self, purpose):
        """带 purpose 声明的 token（任意取值）不被会话校验接受"""
        import jwt

        secret = "test-secret-key-that-is-at-least-32-bytes"
        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": secret}):
            payload = {"sub": "admin", "purpose": purpose, "iat": time.time(), "exp": time.time() + 300}
            token = jwt.encode(payload, secret, algorithm="HS256")
            assert auth_module.verify_token(token) is None


class TestEnsureAuthPassword:
    @pytest.fixture(autouse=True)
    def _auth_environment(self):
        with patch.dict(os.environ, AUTH_ENABLED="true"):
            os.environ.pop("AUTH_PASSWORD", None)
            yield

    def test_existing_password_returned(self, tmp_path):
        os.environ["AUTH_PASSWORD"] = "existing-pwd"
        env_file = tmp_path / ".env"
        assert auth_module.ensure_auth_password(env_path=str(env_file)) == "existing-pwd"
        assert not env_file.exists()

    @pytest.mark.parametrize(
        ("initial", "expected"),
        [
            ("SOME_VAR=hello\nAUTH_PASSWORD=\nOTHER=world\n", "SOME_VAR=hello\nAUTH_PASSWORD={}\nOTHER=world\n"),
            ("SOME_VAR=hello\n", "SOME_VAR=hello\nAUTH_PASSWORD={}\n"),
            (None, "AUTH_PASSWORD={}\n"),
        ],
        ids=["replace", "append", "create"],
    )
    def test_generated_password_is_persisted(self, tmp_path, initial, expected):
        env_file = tmp_path / ".env"
        if initial is not None:
            env_file.write_text(initial, encoding="utf-8")
            env_file.chmod(0o644)
        password = auth_module.ensure_auth_password(env_path=str(env_file))
        assert len(password) == 16
        assert password.isalnum()
        assert os.environ["AUTH_PASSWORD"] == password
        assert env_file.read_text(encoding="utf-8") == expected.format(password)
        if os.name == "posix":
            assert env_file.stat().st_mode & 0o777 == 0o600

    def test_missing_parent_does_not_block_startup(self, tmp_path):
        env_file = tmp_path / "nonexistent" / ".env"
        password = auth_module.ensure_auth_password(env_path=str(env_file))
        assert len(password) == 16
        assert password.isalnum()
        assert os.environ["AUTH_PASSWORD"] == password

    def test_env_file_non_utf8_does_not_block_startup(self, tmp_path):
        """历史 .env 用 cp936 / ANSI 等本地编码时，``read_text(encoding="utf-8")``
        会抛 ``UnicodeDecodeError``。该函数被 server lifespan 启动期调用，必须捕获
        并降级（不持久化、保留进程内密码），否则服务无法启动。
        """
        env_file = tmp_path / ".env"
        env_file.write_bytes("# 注释\nAUTH_PASSWORD=old\n".encode("cp936"))
        password = auth_module.ensure_auth_password(env_path=str(env_file))
        assert len(password) == 16
        assert password.isalnum()
        assert os.environ["AUTH_PASSWORD"] == password
        assert env_file.read_bytes() == "# 注释\nAUTH_PASSWORD=old\n".encode("cp936")


class TestPasswordAcrossRestarts:
    """Docker 重启不重建容器时，compose 注入的 AUTH_PASSWORD 一直是空串。"""

    def _restart(self, env_file, monkeypatch) -> str:
        from lib.infra.env_init import load_env_file

        _simulate_restart()
        monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
        monkeypatch.setenv("AUTH_ENABLED", "true")
        monkeypatch.setenv("AUTH_USERNAME", "")
        monkeypatch.setenv("AUTH_PASSWORD", "")
        load_env_file(env_file)
        return auth_module.ensure_auth_password(env_path=str(env_file))

    def test_password_edited_in_env_file_is_kept(self, tmp_path, monkeypatch):
        env_file = tmp_path / ".env"
        env_file.write_text("AUTH_USERNAME=admin\nAUTH_PASSWORD=my-new-pass\n", encoding="utf-8")

        assert self._restart(env_file, monkeypatch) == "my-new-pass"
        assert env_file.read_text(encoding="utf-8") == "AUTH_USERNAME=admin\nAUTH_PASSWORD=my-new-pass\n"
        assert auth_module.check_credentials("admin", "my-new-pass") is True

    def test_generated_once_on_first_start_then_stable(self, tmp_path, monkeypatch):
        env_file = tmp_path / ".env"
        env_file.write_text("AUTH_USERNAME=admin\nAUTH_PASSWORD=\n", encoding="utf-8")

        generated = self._restart(env_file, monkeypatch)
        assert len(generated) == 16
        written = env_file.read_text(encoding="utf-8")
        assert f"AUTH_PASSWORD={generated}" in written

        assert self._restart(env_file, monkeypatch) == generated
        assert self._restart(env_file, monkeypatch) == generated
        assert env_file.read_text(encoding="utf-8") == written


class TestDownloadToken:
    def test_create_and_verify_download_token(self):
        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": "test-secret-key-that-is-at-least-32-bytes"}):
            token = auth_module.create_download_token("admin", "my-project")
            payload = auth_module.verify_download_token(token, "my-project")
            assert payload["sub"] == "admin"
            assert payload["project"] == "my-project"
            assert payload["purpose"] == "download"

    def test_verify_download_token_wrong_project(self):
        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": "test-secret-key-that-is-at-least-32-bytes"}):
            token = auth_module.create_download_token("admin", "project-a")
            with pytest.raises(ValueError, match="project 不匹配"):
                auth_module.verify_download_token(token, "project-b")

    def test_verify_download_token_expired(self):
        import jwt

        secret = "test-secret-key-that-is-at-least-32-bytes"
        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": secret}):
            payload = {
                "sub": "admin",
                "project": "demo",
                "purpose": "download",
                "iat": time.time() - 600,
                "exp": time.time() - 1,
            }
            expired_token = jwt.encode(payload, secret, algorithm="HS256")
            with pytest.raises(jwt.ExpiredSignatureError):
                auth_module.verify_download_token(expired_token, "demo")

    def test_verify_download_token_wrong_purpose(self):
        import jwt

        secret = "test-secret-key-that-is-at-least-32-bytes"
        with patch.dict(os.environ, {"AUTH_TOKEN_SECRET": secret}):
            payload = {
                "sub": "admin",
                "project": "demo",
                "purpose": "other",
                "iat": time.time(),
                "exp": time.time() + 300,
            }
            token = jwt.encode(payload, secret, algorithm="HS256")
            with pytest.raises(ValueError, match="purpose 不匹配"):
                auth_module.verify_download_token(token, "demo")


def test_render_redemption_cannot_resume_after_expiry_and_cleanup(monkeypatch):
    """首个请求验签后暂停，另一请求先兑换。过期回收后恢复的请求不能再次拿到文件。"""
    from datetime import UTC, datetime

    import jwt
    import time_machine

    from lib.artifacts.manifest_types import StoryboardFormat
    from server.http.render_downloads import BoardDownload, consume_render_token, issue_render_token

    target = BoardDownload(kind=StoryboardFormat.PDF, version=1, revision=1)
    decode = jwt.decode
    with time_machine.travel(datetime.now(UTC), tick=False) as clock:
        grant = issue_render_token("demo", "tl-1", target, "zh")

        def pause_after_verification(*args, **kwargs):
            payload = decode(*args, **kwargs)
            monkeypatch.setattr(jwt, "decode", decode)
            assert consume_render_token(grant, "demo", "tl-1", target) == "zh"
            _simulate_restart()
            with pytest.raises(jwt.InvalidTokenError):
                consume_render_token(grant, "demo", "tl-1", target)
            clock.shift(301)
            retry = issue_render_token("demo", "tl-1", target, "zh")
            assert consume_render_token(retry, "demo", "tl-1", target) == "zh"
            return payload

        monkeypatch.setattr(jwt, "decode", pause_after_verification)
        with pytest.raises(jwt.InvalidTokenError):
            consume_render_token(grant, "demo", "tl-1", target)
