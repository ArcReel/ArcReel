"""
认证核心模块

提供密码生成、JWT token 创建/验证、凭据校验等功能。
同时支持 API Key 认证（`arc-` 前缀的 Bearer token）。

凭证只经 ``Authorization`` header 传递，不接受 query param 形态的会话凭证。
浏览器原生请求（``<img>`` / ``<video>`` src 与原生下载导航）带不了该 header：
- 导出下载端点使用短时效下载 token（项目归档 ``purpose=download``、剪辑文件 ``purpose=render``）
- 静态媒体文件不要求认证
SSE 由前端以 fetch 带 header 消费，与普通受保护端点走同一依赖（见 ADR 0028）。
"""

import asyncio
import contextlib
import hashlib
import logging
import os
import secrets
import string
import threading
import time
from collections import OrderedDict
from collections.abc import Generator
from datetime import UTC
from pathlib import Path
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from pwdlib import PasswordHash
from pydantic import BaseModel, ConfigDict

from lib import PROJECT_ROOT
from lib.infra.api_errors import ApiError
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container, set_runtime_container

logger = logging.getLogger(__name__)


class CurrentUserInfo(BaseModel):
    """Current authenticated user info."""

    id: str
    sub: str
    role: str = "admin"

    model_config = ConfigDict(frozen=True)


TOKEN_EXPIRY_SECONDS = 7 * 24 * 3600

_ANONYMOUS_USER_SUB = "local"

_AUTH_DISABLED_VALUES = frozenset({"false", "0", "no", "off"})


def is_auth_enabled() -> bool:
    """``AUTH_ENABLED`` env 解析。默认 ``true``，保持现有部署行为；空值也按默认。

    ``false`` / ``0`` / ``no`` / ``off`` 一律视为关闭（不区分大小写）。
    """
    return os.environ.get("AUTH_ENABLED", "true").strip().lower() not in _AUTH_DISABLED_VALUES


def warn_if_auth_disabled() -> None:
    """认证关闭时输出一条 WARNING，提示全部管理接口无需认证。"""
    if is_auth_enabled():
        return
    logger.warning(
        "AUTH_ENABLED=false：全部管理接口无需认证即可访问。"
        "该模式仅适用于受独立网络边界保护的本机环境，远程部署请保持认证开启"
    )


def _anonymous_user() -> CurrentUserInfo:
    """关闭认证时返回的固定匿名用户。"""
    from lib.db.base import DEFAULT_USER_ID

    return CurrentUserInfo(id=DEFAULT_USER_ID, sub=_ANONYMOUS_USER_SUB, role="admin")


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token")
oauth2_scheme_optional = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token", auto_error=False)

_password_hash = PasswordHash.recommended()


def generate_password(length: int = 16) -> str:
    """生成随机字母数字密码"""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def get_token_secret() -> str:
    """获取 JWT 签名密钥

    显式设置的非空 ``AUTH_TOKEN_SECRET`` 优先；未设置时使用数据目录里持久化的密钥，
    首次使用时生成，重启后沿用，已登录会话不因重启失效。
    """
    return get_auth_runtime().token_secret()


def ensure_token_secret() -> None:
    """启动时预先解析签名密钥，请求路径上不再读写密钥文件。"""
    get_token_secret()


def _load_or_create_persisted_token_secret(path: Path | None = None) -> str:
    """读取数据目录里的签名密钥，不存在则生成并以 0600 写入。

    读写失败时退回进程内随机密钥，不阻断启动；此时重启后已登录会话失效。
    """
    secret_path = path if path is not None else DataRootLayout.current().auth_token_secret_path
    try:
        existing = secret_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        existing = ""
    except OSError:
        logger.warning(
            "无法读取 JWT 签名密钥文件 %s，本次启动改用临时密钥；请修复后重启或设置 AUTH_TOKEN_SECRET", secret_path
        )
        return secrets.token_hex(32)

    if existing:
        return existing

    secret = secrets.token_hex(32)
    try:
        _write_owner_only(secret_path, secret)
    except OSError:
        logger.warning(
            "无法写入 JWT 签名密钥文件 %s，本次启动改用临时密钥，重启后需重新登录；请检查数据目录权限或设置 AUTH_TOKEN_SECRET",
            secret_path,
        )
        return secret
    logger.info("未设置 AUTH_TOKEN_SECRET，已生成 JWT 签名密钥并保存到 %s", secret_path)
    return secret


def _write_owner_only(path: Path, content: str) -> None:
    """先写同目录临时文件（创建即 0600）再换入，中途失败不留下半个密钥文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def create_token(username: str, *, expiry_seconds: int = TOKEN_EXPIRY_SECONDS) -> str:
    """创建 JWT token

    Args:
        username: 用户名
        expiry_seconds: token 有效秒数；网页登录沿用 7 天，内嵌 Agent 使用短时效。

    Returns:
        JWT token 字符串
    """
    now = time.time()
    payload = {
        "sub": username,
        "iat": now,
        "exp": now + expiry_seconds,
    }
    return jwt.encode(payload, get_token_secret(), algorithm="HS256")


def verify_token(token: str) -> dict | None:
    """验证会话 JWT token

    带 ``purpose`` 声明的 token（如下载 token）只供对应端点自行校验，不作为会话凭据。

    Args:
        token: JWT token 字符串

    Returns:
        成功返回 payload dict，失败返回 None
    """
    try:
        payload = jwt.decode(token, get_token_secret(), algorithms=["HS256"])
    except jwt.InvalidTokenError, jwt.ExpiredSignatureError:
        return None
    if "purpose" in payload:
        return None
    return payload


DOWNLOAD_TOKEN_EXPIRY_SECONDS = 300


def create_download_token(username: str, project_name: str) -> str:
    """签发短时效下载 token，用于浏览器原生下载认证"""
    now = time.time()
    payload = {
        "sub": username,
        "project": project_name,
        "purpose": "download",
        "iat": now,
        "exp": now + DOWNLOAD_TOKEN_EXPIRY_SECONDS,
    }
    return jwt.encode(payload, get_token_secret(), algorithm="HS256")


def verify_download_token(token: str, project_name: str) -> dict:
    """验证下载 token

    Returns:
        成功返回 payload dict

    Raises:
        jwt.ExpiredSignatureError: token 已过期
        jwt.InvalidTokenError: token 无效
        ValueError: purpose 或 project 不匹配
    """
    if not is_auth_enabled():
        return {
            "sub": _ANONYMOUS_USER_SUB,
            "project": project_name,
            "purpose": "download",
        }
    payload = jwt.decode(token, get_token_secret(), algorithms=["HS256"])
    if payload.get("purpose") != "download":
        raise ValueError("token purpose 不匹配")
    if payload.get("project") != project_name:
        raise ValueError("token project 不匹配")
    return payload


def _get_password_hash() -> str:
    """获取当前密码的哈希值（按密码值缓存）"""
    return get_auth_runtime().password_hash(os.environ.get("AUTH_PASSWORD", ""))


def check_credentials(username: str, password: str) -> bool:
    """校验用户名密码（使用哈希比对）

    从 AUTH_USERNAME（默认 admin）和 AUTH_PASSWORD 环境变量读取。
    即使用户名不匹配也执行哈希验证，防止时序攻击。

    ``AUTH_ENABLED=false`` 时无条件返回 True。
    """
    if not is_auth_enabled():
        return True
    expected_username = os.environ.get("AUTH_USERNAME", "admin")
    pw_hash = _get_password_hash()
    username_ok = secrets.compare_digest(username, expected_username)
    password_ok = _password_hash.verify(password, pw_hash)
    return username_ok and password_ok


def ensure_auth_password(env_path: str | None = None) -> str:
    """确保 AUTH_PASSWORD 已设置

    如果 AUTH_PASSWORD 环境变量为空，自动生成密码，写入环境变量，
    回写到 .env 文件，并用 logger.warning 输出到控制台。

    ``AUTH_ENABLED=false`` 时整个步骤跳过（不生成、不回写）。

    Args:
        env_path: .env 文件路径，默认为项目根目录的 .env

    Returns:
        当前的 AUTH_PASSWORD 值；关闭认证时返回空串。
    """
    if not is_auth_enabled():
        return ""
    password = os.environ.get("AUTH_PASSWORD")
    if password:
        return password

    password = generate_password()
    os.environ["AUTH_PASSWORD"] = password

    if env_path is None:
        env_path = str(PROJECT_ROOT / ".env")

    env_file = Path(env_path)
    persisted = False
    try:
        if env_file.exists():
            try:
                lines = env_file.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                # 历史 .env 可能用 cp936 / ANSI 等本地编码（早期 Windows 用户写过中文注释/值）；
                # 不强制覆写以免丢失用户内容，仅 log 并跳过自动回写。
                # 进程内 password 已 set 到 os.environ，本次启动仍可用，只是不持久化。
                logger.warning(
                    "无法以 UTF-8 解码 %s，跳过 AUTH_PASSWORD 自动回写；"
                    "请将该文件转存为 UTF-8 后重启以持久化生成的密码",
                    env_path,
                )
                return password
            new_lines = []
            found = False
            for line in lines:
                if not found and line.strip().startswith("AUTH_PASSWORD="):
                    new_lines.append(f"AUTH_PASSWORD={password}")
                    found = True
                else:
                    new_lines.append(line)
            if not found:
                new_lines.append(f"AUTH_PASSWORD={password}")
            new_content = "\n".join(new_lines) + "\n"
            # 使用原地写入（truncate + write）保留 inode，兼容 Docker bind mount
            with open(env_file, "r+", encoding="utf-8") as f:
                f.seek(0)
                f.write(new_content)
                f.truncate()
            persisted = True
        else:
            env_file.write_text(f"AUTH_PASSWORD={password}\n", encoding="utf-8")
            persisted = True
    except OSError:
        logger.warning(
            "无法写入 .env 文件 %s，自动生成的 AUTH_PASSWORD 未落盘；"
            "请在环境变量或可写的 .env 文件中显式设置 AUTH_PASSWORD 后重启",
            env_path,
        )

    if persisted:
        logger.warning("已自动生成认证密码，请查看 .env 文件中的 AUTH_PASSWORD 字段")
    return password


API_KEY_PREFIX = "arc-"
API_KEY_CACHE_TTL = 300
_API_KEY_CACHE_MAX = 512


def hash_api_key(key: str) -> str:
    """计算 API Key 的 SHA-256 哈希。"""
    return hashlib.sha256(key.encode()).hexdigest()


def invalidate_api_key_cache(key_hash: str) -> None:
    """立即清除指定 key_hash 的缓存条目（key 删除时调用）。"""
    get_auth_runtime().invalidate_api_key(key_hash)


def _get_cached_api_key_payload(key_hash: str) -> tuple[bool, dict | None]:
    """从缓存中查找。返回 (命中, payload 或 None)。命中时将条目移至末尾（LRU）。"""
    return get_auth_runtime().get_api_key_payload(key_hash)


def _set_api_key_cache(key_hash: str, payload: dict | None, expires_at_ts: float | None = None) -> None:
    """写入缓存（含 LRU 淘汰）。

    正向缓存（payload 非 None）TTL 以 key 实际过期时间为上界，
    避免 key 过期后仍在缓存中通过验证的安全问题。
    """
    get_auth_runtime().set_api_key_payload(key_hash, payload, expires_at_ts=expires_at_ts)


async def verify_api_key(token: str) -> dict | None:
    """验证 API Key token，返回 payload dict 或 None（失败/过期/不存在）。

    内部先查缓存，缓存未命中再查数据库。
    查库成功后更新 last_used_at（后台异步，不阻塞响应）。
    """
    key_hash = hash_api_key(token)

    hit, cached_payload = _get_cached_api_key_payload(key_hash)
    if hit:
        return cached_payload

    from lib.db import async_session_factory
    from lib.db.repositories.api_key_repository import ApiKeyRepository

    async with async_session_factory() as session, session.begin():
        repo = ApiKeyRepository(session)
        row = await repo.get_by_hash(key_hash)

    if row is None:
        _set_api_key_cache(key_hash, None)
        return None

    expires_at = row.get("expires_at")
    expires_at_monotonic: float | None = None
    if expires_at:
        from datetime import datetime

        try:
            exp_dt = expires_at
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=UTC)
            if datetime.now(UTC) >= exp_dt:
                _set_api_key_cache(key_hash, None)
                return None
            remaining_secs = (exp_dt - datetime.now(UTC)).total_seconds()
            expires_at_monotonic = time.monotonic() + remaining_secs
        except ValueError, TypeError:
            logger.warning("API Key expires_at 值格式无法解析，忽略过期检查: %r", expires_at)

    payload = {"sub": f"apikey:{row['name']}", "via": "apikey"}
    _set_api_key_cache(key_hash, payload, expires_at_ts=expires_at_monotonic)

    async def _touch() -> None:
        try:
            async with async_session_factory() as s, s.begin():
                await ApiKeyRepository(s).touch_last_used(key_hash)
        except Exception:
            logger.exception("更新 API Key last_used_at 失败（非致命）")

    pending = get_auth_runtime().pending_key_touches
    task = asyncio.create_task(_touch())
    pending.add(task)
    task.add_done_callback(pending.discard)

    return payload


def _verify_and_get_payload(token: str) -> dict:
    """同步验证 JWT token 并在失败时抛出 401 异常。（仅用于 JWT 路径）"""
    payload = verify_token(token)
    if payload is None:
        raise HTTPException(
            status_code=401,
            detail="token 无效或已过期",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


async def _verify_and_get_payload_async(token: str) -> dict:
    """异步验证 token，支持 API Key（arc- 前缀）和 JWT 两种模式。"""
    if token.startswith(API_KEY_PREFIX):
        payload = await verify_api_key(token)
        if payload is None:
            raise HTTPException(
                status_code=401,
                detail="API Key 无效、已过期或不存在",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return payload
    return _verify_and_get_payload(token)


def _payload_to_user(payload: dict) -> CurrentUserInfo:
    """Convert a verified JWT/API-key payload to CurrentUserInfo."""
    from lib.db.base import DEFAULT_USER_ID

    sub = payload.get("sub", "")
    return CurrentUserInfo(id=DEFAULT_USER_ID, sub=sub, role="admin")


async def get_current_user(
    token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
) -> CurrentUserInfo:
    """标准认证依赖 — 支持 JWT 和 API Key Bearer token。

    ``AUTH_ENABLED=false`` 时无视 token，直接返回匿名 admin。
    启用时缺 token 抛 401（与旧 oauth2_scheme auto_error 行为等价）。
    """
    if not is_auth_enabled():
        return _anonymous_user()
    return await require_bearer_user(token)


async def require_bearer_user(token: str | None) -> CurrentUserInfo:
    """Verify a bearer even on instances with anonymous workbench access."""
    if not token:
        raise HTTPException(
            status_code=401,
            detail="未认证",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = await _verify_and_get_payload_async(token)
    return _payload_to_user(payload)


CurrentUser = Annotated[CurrentUserInfo, Depends(get_current_user)]

EMBEDDED_AGENT_SUB = "embedded-agent"


async def reject_embedded_agent(user: CurrentUser) -> None:
    """不可恢复的操作只属于创作者：拒绝内嵌 Agent 的令牌，Agent 在沙箱里直接调 HTTP 也绕不过。

    鉴权关闭时所有请求都是同一个匿名用户、调用方不可区分，这道检查随之失效，与其余身份限制相同。
    """
    if user.sub == EMBEDDED_AGENT_SUB:
        raise ApiError("creator_only_operation", status_code=403)


class AuthRuntimeState:
    """Owns process-scoped auth caches (persisted JWT secret per data root, password hash, API key LRU)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._token_secrets_by_path: dict[Path, str] = {}
        self._password_hash_cache: tuple[str, str] | None = None
        self.pending_key_touches: set[asyncio.Task[None]] = set()
        self._api_key_cache: OrderedDict[str, tuple[dict | None, float]] = OrderedDict()

    def token_secret(self) -> str:
        env_secret = os.environ.get("AUTH_TOKEN_SECRET")
        if env_secret:
            return env_secret
        secret_path = DataRootLayout.current().auth_token_secret_path
        with self._lock:
            cached = self._token_secrets_by_path.get(secret_path)
            if cached is not None:
                return cached
            loaded = _load_or_create_persisted_token_secret(secret_path)
            self._token_secrets_by_path[secret_path] = loaded
            return loaded

    def password_hash(self, raw_password: str) -> str:
        with self._lock:
            if self._password_hash_cache is not None and self._password_hash_cache[0] == raw_password:
                return self._password_hash_cache[1]
            hashed = _password_hash.hash(raw_password)
            self._password_hash_cache = (raw_password, hashed)
            return hashed

    def invalidate_api_key(self, key_hash: str) -> None:
        with self._lock:
            self._api_key_cache.pop(key_hash, None)

    def get_api_key_payload(self, key_hash: str) -> tuple[bool, dict | None]:
        with self._lock:
            entry = self._api_key_cache.get(key_hash)
            if entry is None:
                return False, None
            payload, expiry = entry
            if time.monotonic() > expiry:
                self._api_key_cache.pop(key_hash, None)
                return False, None
            self._api_key_cache.move_to_end(key_hash)
            return True, payload

    def set_api_key_payload(self, key_hash: str, payload: dict | None, expires_at_ts: float | None = None) -> None:
        with self._lock:
            if len(self._api_key_cache) >= _API_KEY_CACHE_MAX:
                self._api_key_cache.popitem(last=False)
            ttl = API_KEY_CACHE_TTL
            if payload is not None and expires_at_ts is not None:
                time_to_expiry = expires_at_ts - time.monotonic()
                if time_to_expiry <= 0:
                    self._api_key_cache[key_hash] = (None, time.monotonic() + API_KEY_CACHE_TTL)
                    return
                ttl = min(ttl, time_to_expiry)
            self._api_key_cache[key_hash] = (payload, time.monotonic() + ttl)


_AUTH_RUNTIME_SLOT = "auth"


def get_auth_runtime() -> AuthRuntimeState:
    """Return the active :class:`AuthRuntimeState` container."""
    return get_runtime_container(_AUTH_RUNTIME_SLOT, AuthRuntimeState)


def set_auth_runtime(state: AuthRuntimeState) -> AuthRuntimeState:
    """Install *state* as the active auth runtime and return the previous one."""
    return set_runtime_container(_AUTH_RUNTIME_SLOT, state, AuthRuntimeState)


@contextlib.contextmanager
def bind_auth_runtime(state: AuthRuntimeState | None = None) -> Generator[AuthRuntimeState]:
    """Bind an isolated :class:`AuthRuntimeState` for the duration of the block."""
    next_state = state if state is not None else AuthRuntimeState()
    with bind_runtime_containers({_AUTH_RUNTIME_SLOT: next_state}):
        yield next_state
