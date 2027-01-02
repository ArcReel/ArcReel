"""Process/runtime-scoped DB read caches with engine isolation and transaction-safe invalidation.

Caches are isolated along two orthogonal boundaries:
1. Runtime container scope (``LibRuntimeScope`` via ``ContextVar``) so every pytest test
   and isolated server runtime starts with a clean cache.
2. SQLAlchemy sync ``Engine`` identity (``WeakKeyDictionary[Engine, ...]``) so multiple
   engines within the same process or test never cross-contaminate and disposed engines
   are garbage-collected automatically.

Transaction safety:
- ORM writes (``before_flush``) and repository Core-SQL writes (``mark_session_dirty``)
  tag the active session so reads on that session bypass the shared cache (preserving
  autoflush visibility) and never populate the shared cache with uncommitted data.
- On ``after_commit``, affected engine cache buckets are invalidated and their generation
  counters bumped so concurrent in-flight readers cannot write back stale entries.
- On ``after_rollback``, dirty tags are discarded and the shared cache stays consistent.
"""

import contextlib
import itertools
import threading
import time
from collections import OrderedDict
from collections.abc import Generator, Iterable, Mapping
from typing import Any, Literal, NamedTuple
from weakref import WeakKeyDictionary

from sqlalchemy import Engine, event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container

CacheTableTag = Literal["custom_endpoint", "display_names"]

ENDPOINT_SPEC_CACHE_LIMIT = 512
DISPLAY_NAMES_CACHE_LIMIT = 32
DISPLAY_NAMES_CACHE_TTL_SECONDS = 15.0

_DB_READ_CACHE_SLOT = "db_read_cache"

_DIRTY_TABLES_KEY = "_arcreel_read_cache_dirty_tables"
_DIRTY_ENDPOINT_IDS_KEY = "_arcreel_read_cache_dirty_endpoint_ids"
_DIRTY_ENDPOINT_ALL_KEY = "_arcreel_read_cache_dirty_endpoint_all"
_DIRTY_TARGETS_KEY = "_arcreel_read_cache_targets"

_ENDPOINT_TABLENAME = "custom_endpoint"
_DISPLAY_NAME_TABLENAMES = frozenset({"custom_provider", "custom_provider_model", "agents"})
_API_CALL_TABLENAME = "api_calls"


class EndpointSpecCacheEntry(NamedTuple):
    updated_at: object
    spec: Any


class _EngineEndpointBucket:
    __slots__ = ("entries", "generation")

    def __init__(self) -> None:
        self.entries: OrderedDict[int, EndpointSpecCacheEntry] = OrderedDict()
        self.generation: int = 0


class _DisplayNamesCacheEntry(NamedTuple):
    catalog_data: object
    app_version: str
    user_added_rev: int
    expires_at: float
    names: Any


class _EngineDisplayNamesBucket:
    __slots__ = ("entries", "generation")

    def __init__(self) -> None:
        self.entries: OrderedDict[str, _DisplayNamesCacheEntry] = OrderedDict()
        self.generation: int = 0


class DbReadCache:
    """Thread-safe, bounded, engine-partitioned read caches for custom endpoints and display names."""

    def __init__(
        self,
        *,
        endpoint_limit: int = ENDPOINT_SPEC_CACHE_LIMIT,
        display_names_limit: int = DISPLAY_NAMES_CACHE_LIMIT,
        display_names_ttl: float = DISPLAY_NAMES_CACHE_TTL_SECONDS,
    ) -> None:
        self._lock = threading.Lock()
        self._endpoint_limit = endpoint_limit
        self._display_names_limit = display_names_limit
        self._display_names_ttl = display_names_ttl
        self._endpoints: WeakKeyDictionary[Engine, _EngineEndpointBucket] = WeakKeyDictionary()
        self._display_names: WeakKeyDictionary[Engine, _EngineDisplayNamesBucket] = WeakKeyDictionary()

    def _endpoint_bucket(self, engine: Engine) -> _EngineEndpointBucket:
        bucket = self._endpoints.get(engine)
        if bucket is None:
            bucket = _EngineEndpointBucket()
            self._endpoints[engine] = bucket
        return bucket

    def _display_names_bucket(self, engine: Engine) -> _EngineDisplayNamesBucket:
        bucket = self._display_names.get(engine)
        if bucket is None:
            bucket = _EngineDisplayNamesBucket()
            self._display_names[engine] = bucket
        return bucket

    def get_endpoint_specs(
        self, engine: Engine, endpoint_ids: Iterable[int]
    ) -> tuple[dict[int, EndpointSpecCacheEntry], int]:
        with self._lock:
            bucket = self._endpoint_bucket(engine)
            found: dict[int, EndpointSpecCacheEntry] = {}
            for eid in endpoint_ids:
                entry = bucket.entries.get(eid)
                if entry is not None:
                    bucket.entries.move_to_end(eid)
                    found[eid] = entry
            return found, bucket.generation

    def put_endpoint_specs(
        self,
        engine: Engine,
        entries: Mapping[int, EndpointSpecCacheEntry],
        *,
        expected_generation: int,
    ) -> None:
        if not entries or self._endpoint_limit <= 0:
            return
        with self._lock:
            bucket = self._endpoint_bucket(engine)
            if bucket.generation != expected_generation:
                return
            for eid, entry in entries.items():
                bucket.entries[eid] = entry
                bucket.entries.move_to_end(eid)
            while len(bucket.entries) > self._endpoint_limit:
                bucket.entries.popitem(last=False)

    def evict_endpoints(self, engine: Engine, endpoint_ids: Iterable[int]) -> None:
        with self._lock:
            bucket = self._endpoints.get(engine)
            if bucket is None:
                return
            for eid in endpoint_ids:
                bucket.entries.pop(eid, None)

    def invalidate_endpoints(self, engine: Engine, endpoint_ids: Iterable[int] | None = None) -> None:
        with self._lock:
            bucket = self._endpoint_bucket(engine)
            bucket.generation += 1
            if endpoint_ids is None:
                bucket.entries.clear()
            else:
                for eid in endpoint_ids:
                    bucket.entries.pop(eid, None)

    def get_display_names(
        self,
        engine: Engine,
        locale: str,
        *,
        catalog_data: object,
        app_version: str,
        user_added_rev: int,
    ) -> tuple[Any | None, int]:
        now = time.monotonic()
        with self._lock:
            bucket = self._display_names_bucket(engine)
            entry = bucket.entries.get(locale)
            if entry is not None:
                if (
                    entry.catalog_data is catalog_data
                    and entry.app_version == app_version
                    and entry.user_added_rev == user_added_rev
                    and now < entry.expires_at
                ):
                    bucket.entries.move_to_end(locale)
                    return entry.names, bucket.generation
                bucket.entries.pop(locale, None)
            return None, bucket.generation

    def put_display_names(
        self,
        engine: Engine,
        locale: str,
        *,
        catalog_data: object,
        app_version: str,
        user_added_rev: int,
        names: Any,
        expected_generation: int,
        ttl: float | None = None,
    ) -> None:
        if self._display_names_limit <= 0:
            return
        effective_ttl = self._display_names_ttl if ttl is None else ttl
        expires_at = time.monotonic() + effective_ttl
        with self._lock:
            bucket = self._display_names_bucket(engine)
            if bucket.generation != expected_generation:
                return
            bucket.entries[locale] = _DisplayNamesCacheEntry(
                catalog_data=catalog_data,
                app_version=app_version,
                user_added_rev=user_added_rev,
                expires_at=expires_at,
                names=names,
            )
            bucket.entries.move_to_end(locale)
            while len(bucket.entries) > self._display_names_limit:
                bucket.entries.popitem(last=False)

    def invalidate_display_names(self, engine: Engine) -> None:
        with self._lock:
            bucket = self._display_names_bucket(engine)
            bucket.generation += 1
            bucket.entries.clear()

    def clear(self) -> None:
        with self._lock:
            for endpoint_bucket in self._endpoints.values():
                endpoint_bucket.generation += 1
                endpoint_bucket.entries.clear()
            for names_bucket in self._display_names.values():
                names_bucket.generation += 1
                names_bucket.entries.clear()


def get_db_read_cache() -> DbReadCache:
    """Return the active :class:`DbReadCache` for the current runtime scope."""
    return get_runtime_container(_DB_READ_CACHE_SLOT, DbReadCache)


@contextlib.contextmanager
def bind_db_read_cache(cache: DbReadCache | None = None) -> Generator[DbReadCache]:
    """Bind an isolated :class:`DbReadCache` for the duration of the block."""
    bound = cache if cache is not None else DbReadCache()
    with bind_runtime_containers({_DB_READ_CACHE_SLOT: bound}):
        yield bound


def engine_for_session(session: AsyncSession | Session) -> Engine | None:
    """Return the underlying sync :class:`sqlalchemy.Engine` for *session*, if bound."""
    sync_session = session.sync_session if isinstance(session, AsyncSession) else session
    try:
        bind = sync_session.get_bind()
    except Exception:
        return None
    if bind is None:
        return None
    engine = getattr(bind, "engine", bind)
    return engine if isinstance(engine, Engine) else None


def _object_cache_tag(obj: object) -> CacheTableTag | None:
    tablename = getattr(type(obj), "__tablename__", None)
    if tablename == _ENDPOINT_TABLENAME:
        return "custom_endpoint"
    if tablename in _DISPLAY_NAME_TABLENAMES:
        return "display_names"
    if tablename == _API_CALL_TABLENAME:
        if getattr(obj, "provider_display_name", None) is not None:
            return "display_names"
        state = sa_inspect(obj, raiseerr=False)
        if state is not None and state.attrs.provider_display_name.history.has_changes():
            return "display_names"
    return None


def _mark_sync_session_dirty(
    sync_session: Session,
    table_tag: CacheTableTag,
    *,
    endpoint_id: int | None = None,
) -> None:
    info = sync_session.info
    dirty_tables: set[CacheTableTag] = info.setdefault(_DIRTY_TABLES_KEY, set())
    dirty_tables.add(table_tag)
    targets: set[DbReadCache] = info.setdefault(_DIRTY_TARGETS_KEY, set())
    targets.add(get_db_read_cache())
    if table_tag == "custom_endpoint":
        if endpoint_id is None:
            info[_DIRTY_ENDPOINT_ALL_KEY] = True
        else:
            dirty_ids: set[int] = info.setdefault(_DIRTY_ENDPOINT_IDS_KEY, set())
            dirty_ids.add(endpoint_id)


def mark_session_dirty(
    session: AsyncSession | Session,
    table_tag: CacheTableTag,
    *,
    endpoint_id: int | None = None,
) -> None:
    """Record an uncommitted write on *session* so it bypasses cache until commit/rollback."""
    sync_session = session.sync_session if isinstance(session, AsyncSession) else session
    _mark_sync_session_dirty(sync_session, table_tag, endpoint_id=endpoint_id)


def session_is_clean_for(session: AsyncSession, table_tag: CacheTableTag) -> bool:
    """Return True if *session* has no uncommitted flushed or pending writes affecting *table_tag*."""
    sync_session = session.sync_session
    dirty_tables = sync_session.info.get(_DIRTY_TABLES_KEY)
    if dirty_tables and table_tag in dirty_tables:
        return False
    for obj in itertools.chain(sync_session.new, sync_session.dirty, sync_session.deleted):
        if _object_cache_tag(obj) == table_tag:
            return False
    return True


def _clear_session_dirty_state(sync_session: Session) -> tuple[set[CacheTableTag], set[int], bool, set[DbReadCache]]:
    info = sync_session.info
    dirty_tables = info.pop(_DIRTY_TABLES_KEY, None) or set()
    dirty_ids = info.pop(_DIRTY_ENDPOINT_IDS_KEY, None) or set()
    dirty_all = bool(info.pop(_DIRTY_ENDPOINT_ALL_KEY, False))
    targets = info.pop(_DIRTY_TARGETS_KEY, None) or set()
    return dirty_tables, dirty_ids, dirty_all, targets


def _on_before_flush(sync_session: Session, _flush_context: object, _instances: object) -> None:
    for obj in itertools.chain(sync_session.new, sync_session.dirty, sync_session.deleted):
        tag = _object_cache_tag(obj)
        if tag is None:
            continue
        eid = getattr(obj, "id", None) if tag == "custom_endpoint" else None
        _mark_sync_session_dirty(sync_session, tag, endpoint_id=eid if isinstance(eid, int) else None)


def _on_after_commit(sync_session: Session) -> None:
    dirty_tables, dirty_ids, dirty_all, targets = _clear_session_dirty_state(sync_session)
    if not dirty_tables:
        return
    engine = engine_for_session(sync_session)
    if engine is None:
        return
    targets.add(get_db_read_cache())
    for cache in targets:
        if "custom_endpoint" in dirty_tables:
            cache.invalidate_endpoints(engine, None if dirty_all else dirty_ids)
        if "display_names" in dirty_tables:
            cache.invalidate_display_names(engine)


def _on_after_rollback(sync_session: Session) -> None:
    _clear_session_dirty_state(sync_session)


_listeners_installed = False
_listeners_lock = threading.Lock()


def ensure_session_cache_listeners() -> None:
    """Register SQLAlchemy Session lifecycle listeners once per process."""
    global _listeners_installed
    if _listeners_installed:
        return
    with _listeners_lock:
        if _listeners_installed:
            return
        event.listen(Session, "before_flush", _on_before_flush)
        event.listen(Session, "after_commit", _on_after_commit)
        event.listen(Session, "after_rollback", _on_after_rollback)
        _listeners_installed = True


ensure_session_cache_listeners()
