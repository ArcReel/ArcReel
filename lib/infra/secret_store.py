"""Server-side authenticated encryption store for sensitive MCP and OAuth secrets."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import secrets
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from lib.infra.data_root_layout import DataRootLayout

ENCRYPTED_VALUE_PREFIX = "enc:v1:"
SECRET_ENCRYPTION_KEY_ENV = "ARCREEL_SECRET_ENCRYPTION_KEY"

_KEY_LOCK = threading.Lock()


class SecretStoreDecryptionError(RuntimeError):
    """Raised when an encrypted secret cannot be verified or decrypted."""


def _normalize_fernet_key(raw: str | bytes) -> bytes:
    raw_bytes = raw.encode("utf-8") if isinstance(raw, str) else raw
    stripped = raw_bytes.strip()
    try:
        decoded = base64.urlsafe_b64decode(stripped)
        if len(decoded) == 32:
            Fernet(stripped)
            return stripped
    except Exception:
        pass
    digest = hashlib.sha256(stripped).digest()
    return base64.urlsafe_b64encode(digest)


def _load_or_create_key_file(path: Path) -> bytes:
    with _KEY_LOCK:
        if path.is_file():
            content = path.read_bytes().strip()
            if content:
                return _normalize_fernet_key(content)
        path.parent.mkdir(parents=True, exist_ok=True)
        generated = Fernet.generate_key()
        tmp_path = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(tmp_path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(generated)
                handle.flush()
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, path)
            with contextlib.suppress(OSError):
                os.chmod(path, 0o600)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)  # hard-delete: rollback -- 密钥文件原子落盘失败时清理临时文件
            raise
        return generated


class SecretStore:
    """Authenticated symmetric encryption backed by a 0600 runtime key or explicit env key."""

    def __init__(self, data_root: Path | None = None, *, master_key: str | bytes | None = None) -> None:
        self._data_root = data_root
        self._explicit_master_key = master_key

    def _fernet(self) -> Fernet:
        if self._explicit_master_key is not None:
            return Fernet(_normalize_fernet_key(self._explicit_master_key))
        env_key = os.environ.get(SECRET_ENCRYPTION_KEY_ENV, "").strip()
        if env_key:
            return Fernet(_normalize_fernet_key(env_key))
        layout = DataRootLayout(self._data_root) if self._data_root is not None else DataRootLayout.current()
        return Fernet(_load_or_create_key_file(layout.secret_store_key_path))

    @staticmethod
    def is_encrypted(value: str | None) -> bool:
        return isinstance(value, str) and value.startswith(ENCRYPTED_VALUE_PREFIX)

    def encrypt(self, plaintext: str) -> str:
        if self.is_encrypted(plaintext):
            return plaintext
        token = self._fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
        return f"{ENCRYPTED_VALUE_PREFIX}{token}"

    def decrypt(self, stored: str) -> str:
        if not self.is_encrypted(stored):
            raise SecretStoreDecryptionError("Stored value is not in encrypted SecretStore format")
        token = stored[len(ENCRYPTED_VALUE_PREFIX) :].encode("ascii")
        try:
            return self._fernet().decrypt(token).decode("utf-8")
        except InvalidToken as exc:
            raise SecretStoreDecryptionError("Failed to decrypt stored secret") from exc

    def encrypt_mapping(self, values: dict[str, str]) -> dict[str, str]:
        return {str(k): self.encrypt(str(v)) for k, v in values.items() if str(k).strip()}

    def decrypt_mapping(self, values: dict[str, str] | None) -> dict[str, str]:
        if not values:
            return {}
        return {str(k): self.decrypt(str(v)) for k, v in values.items()}


__all__ = [
    "ENCRYPTED_VALUE_PREFIX",
    "SECRET_ENCRYPTION_KEY_ENV",
    "SecretStore",
    "SecretStoreDecryptionError",
]
