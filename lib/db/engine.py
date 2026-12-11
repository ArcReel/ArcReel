"""Async engine, lazy lifecycle, and single-point runtime database binding."""

import asyncio
import contextlib
import logging
import os
import threading
import warnings
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote

from sqlalchemy import URL, event, make_url
from sqlalchemy.exc import OperationalError, SAWarning, SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

logging.getLogger("sqlalchemy.pool.impl").setLevel(logging.CRITICAL)

logger = logging.getLogger(__name__)

_SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm")
_LEGACY_SQLITE_DB_NAME = ".arcreel.db"

type AsyncSessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
type DefaultDatabaseAccessGuard = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class RuntimeDatabaseBinding:
    """Explicit runtime database binding (engine and/or session factory).

    A bound engine is caller-owned: :func:`close_db` and normal :func:`dispose_pool`
    never close or dispose it. When ``engine`` is supplied without ``session_factory``,
    a sessionmaker bound to ``engine`` (``expire_on_commit=False``) is derived automatically.
    """

    engine: AsyncEngine | None = None
    session_factory: AsyncSessionFactory | None = None

    def __post_init__(self) -> None:
        if self.engine is None and self.session_factory is None:
            raise ValueError("RuntimeDatabaseBinding requires at least one of engine or session_factory")
        if self.session_factory is None and self.engine is not None:
            object.__setattr__(
                self,
                "session_factory",
                async_sessionmaker(self.engine, expire_on_commit=False),
            )


_state_lock = threading.RLock()
_owned_engine: AsyncEngine | None = None
_owned_session_factory: async_sessionmaker[AsyncSession] | None = None
_binding: RuntimeDatabaseBinding | None = None
_default_access_guard: DefaultDatabaseAccessGuard | None = None
_fork_hook_registered = False


def _adopt_legacy_sqlite_db(db_path: Path, legacy: Path) -> None:
    """数据根里只有旧名默认库 ``legacy`` 时，连同 ``-wal`` / ``-shm`` 改名为 ``db_path``。

    ``-wal`` / ``-shm`` 先改、主文件最后改：旧主文件还在就说明没搬完，中途崩溃后下次
    解析时接着搬，WAL 不会留在旧文件名下。新旧主文件都在时不动，只记告警。
    """
    if not legacy.exists():
        return
    if db_path.exists():
        logger.warning("默认数据库 %s 已存在，旧库 %s 保持原位未启用", db_path, legacy)
        return
    for suffix in _SQLITE_SIDECAR_SUFFIXES:
        with contextlib.suppress(FileNotFoundError):
            legacy.with_name(legacy.name + suffix).replace(db_path.with_name(db_path.name + suffix))
    with contextlib.suppress(FileNotFoundError):
        legacy.rename(db_path)
    logger.info("默认数据库文件 %s 已改名为 %s", legacy, db_path)


@dataclass(frozen=True, slots=True)
class SqliteTarget:
    """Effective SQLite target resolved via SQLAlchemy's dialect URI semantics."""

    path: Path | None
    is_memory: bool = False
    wal_path: Path | None = None


def resolve_sqlite_target(url: str | URL) -> SqliteTarget | None:
    """Resolve *url* into an effective SQLite file/memory target, or ``None`` for non-SQLite URLs."""
    parsed = make_url(url) if isinstance(url, str) else url
    if not parsed.drivername.startswith("sqlite"):
        return None

    dialect = parsed.get_dialect()()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SAWarning)
        cargs, cparams = dialect.create_connect_args(parsed)

    raw_target = str(cargs[0]) if cargs else ""
    uri_mode = bool(cparams.get("uri"))

    if uri_mode and raw_target.startswith("file:"):
        body = raw_target[5:].split("#", 1)[0]
        path_part, _, query_part = body.partition("?")
        query_params = parse_qs(query_part, keep_blank_values=True)
        if "memory" in query_params.get("mode", ()) or path_part in ("", ":memory:"):
            return SqliteTarget(path=None, is_memory=True)
        if path_part.startswith("//"):
            _, _, after_host = path_part[2:].partition("/")
            path_part = "/" + after_host
        decoded = unquote(path_part)
        if decoded in ("", ":memory:"):
            return SqliteTarget(path=None, is_memory=True)
        return SqliteTarget(path=Path(decoded), is_memory=False)

    if raw_target in ("", ":memory:"):
        return SqliteTarget(path=None, is_memory=True)
    return SqliteTarget(path=Path(raw_target), is_memory=False)


def extract_sqlite_file_path(url: str | URL) -> Path | None:
    """Return the on-disk SQLite file path for *url*, or ``None`` for non-SQLite or in-memory URLs."""
    target = resolve_sqlite_target(url)
    if target is None or target.is_memory:
        return None
    return target.path


def peek_sqlite_target_without_adoption(url: str | URL | None = None) -> SqliteTarget | None:
    """Resolve the active SQLite target without renaming legacy ``.arcreel.db``."""
    if url is not None:
        return resolve_sqlite_target(url)
    env_url = os.environ.get("DATABASE_URL", "").strip()
    if env_url:
        return resolve_sqlite_target(env_url)
    from lib.infra.data_root_layout import DataRootLayout

    layout = DataRootLayout.current()
    db_path = layout.sqlite_db_path
    if db_path.exists():
        return SqliteTarget(path=db_path)
    legacy = layout.root / _LEGACY_SQLITE_DB_NAME
    if legacy.exists():
        legacy_wal = legacy.with_name(legacy.name + "-wal")
        adopted_wal = db_path.with_name(db_path.name + "-wal")
        effective_wal = legacy_wal if legacy_wal.exists() else (adopted_wal if adopted_wal.exists() else None)
        return SqliteTarget(path=legacy, wal_path=effective_wal)
    return SqliteTarget(path=db_path)


def peek_sqlite_file_path_without_adoption(url: str | URL | None = None) -> Path | None:
    """Return the active SQLite file path without renaming legacy ``.arcreel.db``."""
    target = peek_sqlite_target_without_adoption(url)
    if target is None or target.is_memory:
        return None
    return target.path


def get_database_url() -> str:
    """Resolve DATABASE_URL from environment or default to SQLite.

    默认 SQLite 路径解析时顺带把旧布局的库文件改名过来；应用、alembic 与脚本都经过这里，
    不会有一方先在新文件名下建出空库。显式设置 ``DATABASE_URL`` 时不改名。
    """
    url = os.environ.get("DATABASE_URL", "").strip()
    if url:
        return url
    from lib.infra.data_root_layout import DataRootLayout

    layout = DataRootLayout.current()
    db_path = layout.sqlite_db_path
    _adopt_legacy_sqlite_db(db_path, layout.root / _LEGACY_SQLITE_DB_NAME)
    return f"sqlite+aiosqlite:///{db_path}"


def is_sqlite_backend() -> bool:
    """Check whether the configured backend is SQLite."""
    return get_database_url().startswith("sqlite")


def register_sqlite_functions(dbapi_conn) -> None:
    """SQLite 内置 lower 只折叠 ASCII；搜索普通 Unicode 字母与 PostgreSQL 一致。

    不模拟 PostgreSQL locale 的特殊折叠（如希腊尾 sigma、土耳其 İ）。
    """
    dbapi_conn.create_function(
        "lower", 1, lambda value: str(value).lower() if value is not None else None, deterministic=True
    )


def _create_engine() -> AsyncEngine:
    url = get_database_url()
    _is_sqlite = url.startswith("sqlite")

    connect_args = {}
    kwargs = {}
    if _is_sqlite:
        connect_args["timeout"] = 30
    else:
        kwargs.update(pool_size=10, max_overflow=20, pool_recycle=3600)

    engine = create_async_engine(
        url,
        echo=False,
        pool_pre_ping=True,
        connect_args=connect_args,
        **kwargs,
    )

    if _is_sqlite:

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_conn, connection_record):
            register_sqlite_functions(dbapi_conn)
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def _before_fork() -> None:
    _state_lock.acquire()


def _after_in_parent() -> None:
    _state_lock.release()


def _after_in_child() -> None:
    global _state_lock
    _state_lock = threading.RLock()
    dispose_pool(close=False)


def _ensure_fork_hook() -> None:
    global _fork_hook_registered
    if _fork_hook_registered or not hasattr(os, "register_at_fork"):
        return
    os.register_at_fork(
        before=_before_fork,
        after_in_parent=_after_in_parent,
        after_in_child=_after_in_child,
    )
    _fork_hook_registered = True


def _ensure_owned_database() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    global _owned_engine, _owned_session_factory
    with _state_lock:
        if _owned_engine is None or _owned_session_factory is None:
            _ensure_fork_hook()
            engine = _create_engine()
            _owned_engine = engine
            _owned_session_factory = async_sessionmaker(engine, expire_on_commit=False)
        return _owned_engine, _owned_session_factory


def check_default_database_access(caller: str = "get_async_engine") -> None:
    """Invoke the installed default database access guard when no runtime binding is active."""
    with _state_lock:
        if _binding is not None and _binding.engine is not None:
            return
        guard = _default_access_guard
    if guard is not None:
        guard(caller)


def get_async_engine() -> AsyncEngine:
    """Return the active async engine (bound runtime engine, or lazily created default)."""
    with _state_lock:
        if _binding is not None and _binding.engine is not None:
            return _binding.engine
        guard = _default_access_guard
    if guard is not None:
        guard("get_async_engine")
    engine, _ = _ensure_owned_database()
    return engine


def get_async_session_factory() -> AsyncSessionFactory:
    """Return the active session factory (bound runtime factory, or lazily created default)."""
    with _state_lock:
        if _binding is not None and _binding.session_factory is not None:
            return _binding.session_factory
        guard = _default_access_guard
    if guard is not None:
        guard("async_session_factory")
    _, factory = _ensure_owned_database()
    return factory


def set_runtime_database(binding: RuntimeDatabaseBinding | None) -> RuntimeDatabaseBinding | None:
    """Install *binding* as the active runtime database target and return the previous one."""
    global _binding
    with _state_lock:
        if binding is not None and binding.engine is not None:
            _ensure_fork_hook()
        previous = _binding
        _binding = binding
        return previous


def get_runtime_database_binding() -> RuntimeDatabaseBinding | None:
    """Return the active runtime binding without triggering lazy engine creation."""
    with _state_lock:
        return _binding


@contextlib.contextmanager
def bind_runtime_database(
    *,
    engine: AsyncEngine | None = None,
    session_factory: AsyncSessionFactory | None = None,
) -> Generator[RuntimeDatabaseBinding]:
    """Bind the process-wide runtime database target for the duration of the block.

    Supports nesting and restores the previous binding on exit. Stored at module
    level (not ``ContextVar``) so bare ``ThreadPoolExecutor.submit()`` calls and
    synchronous wrappers observe the same binding.
    """
    binding = RuntimeDatabaseBinding(engine=engine, session_factory=session_factory)
    previous = set_runtime_database(binding)
    try:
        yield binding
    finally:
        set_runtime_database(previous)


def set_default_database_access_guard(
    guard: DefaultDatabaseAccessGuard | None,
) -> DefaultDatabaseAccessGuard | None:
    """Install a guard invoked before accessing the unbound default engine or session factory.

    Returns the previous guard. Does not intercept direct :func:`get_database_url`
    or :func:`is_sqlite_backend` calls.
    """
    global _default_access_guard
    with _state_lock:
        previous = _default_access_guard
        _default_access_guard = guard
        return previous


def runtime_session_identity() -> int:
    """Return an identity token for the currently active session target without initializing the DB."""
    with _state_lock:
        if _binding is not None and _binding.session_factory is not None:
            return id(_binding.session_factory)
        if _owned_session_factory is not None:
            return id(_owned_session_factory)
        return id(async_session_factory)


class _RuntimeSessionFactory:
    """Module-level delegating entry point for opening an AsyncSession."""

    def __call__(self) -> AbstractAsyncContextManager[AsyncSession]:
        return get_async_session_factory()()


class _SafeSessionContext:
    """Async context manager wrapping an async session context with safe close."""

    def __init__(self, session_ctx: AbstractAsyncContextManager[AsyncSession]):
        self._session_ctx = session_ctx

    async def __aenter__(self) -> AsyncSession:
        return await self._session_ctx.__aenter__()

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        with contextlib.suppress(OperationalError, asyncio.CancelledError):
            return await self._session_ctx.__aexit__(exc_type, exc_val, exc_tb)
        return False


class _SafeSessionFactory:
    """A session factory whose context manager suppresses close() errors.

    When SSE clients disconnect, Starlette cancels the response task.
    aiosqlite connections that are mid-flight at that point raise
    ``OperationalError: no active connection`` during the implicit
    rollback inside ``AsyncSession.close()``.  This is harmless — the
    connection was going to be discarded anyway — so we swallow it.

    Usage is identical to ``async_session_factory``::

        async with safe_session_factory() as session:
            ...
    """

    def __call__(self) -> _SafeSessionContext:
        return _SafeSessionContext(get_async_session_factory()())


async_session_factory: AsyncSessionFactory = _RuntimeSessionFactory()
safe_session_factory: AsyncSessionFactory = _SafeSessionFactory()


def dispose_pool(*, close: bool = True) -> None:
    """Dispose the connection pool of an already-created engine.

    ``asyncio.run()`` creates a new event loop each time, while the lazily created
    default engine persists across runs. Stale pool connections may hold Futures
    bound to a now-closed loop, causing "Future attached to a different loop".
    Call this before ``asyncio.run()`` in sync wrappers.

    Never triggers lazy engine creation when uninitialized. Normal ``close=True``
    disposes only the module-owned default engine, preserving caller ownership of
    any engine bound via :func:`bind_runtime_database`. Post-fork child cleanup
    (``close=False``) drops inherited pooled references on any existing owned or
    bound engine without closing the parent's connections.
    """
    with _state_lock:
        owned = _owned_engine
        bound = _binding.engine if _binding is not None else None
    if owned is not None:
        owned.sync_engine.dispose(close=close)
    if not close and bound is not None and bound is not owned:
        bound.sync_engine.dispose(close=False)


async def close_db() -> None:
    """Dispose the lazily created default engine on shutdown.

    Only disposes an already-created default engine; never triggers lazy engine
    creation when uninitialized, and never disposes a caller-owned engine bound
    via :func:`bind_runtime_database`.

    aiosqlite connections may already be dead when SSE tasks were cancelled,
    so we tolerate errors during pool cleanup.
    """
    global _owned_engine, _owned_session_factory
    with _state_lock:
        engine = _owned_engine
        _owned_engine = None
        _owned_session_factory = None
    if engine is None:
        return
    try:
        await engine.dispose()
    except (SQLAlchemyError, OSError, RuntimeError) as exc:
        logger.debug("ignoring database engine dispose error during shutdown: %s", exc)


async def get_async_session() -> AsyncGenerator[AsyncSession]:
    """FastAPI Depends generator for per-request AsyncSession."""
    async with async_session_factory() as session:
        yield session


__all__ = [
    "AsyncSessionFactory",
    "DefaultDatabaseAccessGuard",
    "RuntimeDatabaseBinding",
    "SqliteTarget",
    "async_session_factory",
    "bind_runtime_database",
    "check_default_database_access",
    "close_db",
    "dispose_pool",
    "extract_sqlite_file_path",
    "get_async_engine",
    "get_async_session",
    "get_async_session_factory",
    "get_database_url",
    "get_runtime_database_binding",
    "is_sqlite_backend",
    "peek_sqlite_file_path_without_adoption",
    "peek_sqlite_target_without_adoption",
    "register_sqlite_functions",
    "resolve_sqlite_target",
    "runtime_session_identity",
    "safe_session_factory",
    "set_default_database_access_guard",
    "set_runtime_database",
]
