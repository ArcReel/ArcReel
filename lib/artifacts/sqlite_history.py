"""项目内的记录级版本历史。数据库的存在表示项目已显式选择该后端。"""

import json
import os
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, suppress
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lib.artifacts.manifest_types import LOCK_FILENAME, MANIFEST_FILENAME
from lib.infra.content_digest import CONTENT_DIGEST_RE
from lib.infra.project_write_journal import HISTORY_DB_RELATIVE_PATH
from lib.material.storage import (
    MediaLocator,
    ObjectLocator,
    new_content_version_id,
    normalize_media_extension,
    normalize_project_media_path,
)
from lib.project.asset_types import normalize_asset_name
from lib.project.resource_paths import END_FRAME_RESOURCE_TYPE, resource_of_path, resource_relative_path
from lib.script.item_ids import ITEM_ID_LETTERS, item_id_number

type Identity = tuple[str, str]
type History = dict[str, dict[str, Any]]

_rollback_local = threading.local()
_read_session_local = threading.local()
_SCHEMA_CACHE_GUARD = threading.Lock()
_SCHEMA_CACHE_MAX = 512
_MEDIA_LOCATOR_READY: dict[tuple[int, ...], bool] = {}
_RESERVED_MEDIA_ROOTS = frozenset({"versions", ".trash"})
_RESERVED_MEDIA_FILES = frozenset({"project.json", MANIFEST_FILENAME, LOCK_FILENAME, ".project.json.lock"})

_MEDIA_LOCATOR_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS undo_media_locator("
    "path TEXT PRIMARY KEY, content_id TEXT, digest TEXT, extension TEXT, storage TEXT, updated_at TEXT)",
    "CREATE TABLE IF NOT EXISTS media_locator ("
    "path TEXT PRIMARY KEY, content_id TEXT NOT NULL, digest TEXT NOT NULL, "
    "extension TEXT NOT NULL, storage TEXT, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS media_locator_by_content ON media_locator(content_id)",
    "CREATE INDEX IF NOT EXISTS media_locator_remote ON media_locator(path) WHERE storage IS NOT NULL",
)

_SCHEMA = """
CREATE TABLE history_bucket(kind TEXT PRIMARY KEY);
CREATE TABLE history_state(revision BLOB NOT NULL);
INSERT INTO history_state VALUES (randomblob(16));
CREATE TABLE staged_file(path TEXT PRIMARY KEY);
CREATE TABLE undo_file(path TEXT PRIMARY KEY, backup TEXT);
CREATE TABLE undo_resource(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, normalized TEXT, attributes TEXT);
CREATE TABLE undo_version(resource INTEGER,number INTEGER,position INTEGER,payload TEXT,PRIMARY KEY(resource,number));
CREATE TABLE undo_media_locator(
    path TEXT PRIMARY KEY, content_id TEXT, digest TEXT, extension TEXT, storage TEXT, updated_at TEXT
);
CREATE TABLE resource (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, name TEXT NOT NULL, normalized TEXT NOT NULL,
    attributes TEXT NOT NULL, current_version GENERATED ALWAYS AS (json_extract(attributes,'$.current_version')), UNIQUE(kind, name)
);
CREATE INDEX equivalent_name ON resource(kind,normalized);
CREATE TABLE version_record (
    resource INTEGER NOT NULL REFERENCES resource ON DELETE CASCADE,
    number INTEGER NOT NULL, position INTEGER NOT NULL, payload TEXT NOT NULL,
    file TEXT GENERATED ALWAYS AS (json_extract(payload, '$.file')) VIRTUAL,
    content_id TEXT GENERATED ALWAYS AS (json_extract(payload, '$.content_version_id')) VIRTUAL,
    PRIMARY KEY(resource, number)
);
CREATE INDEX by_file ON version_record(file);
CREATE INDEX by_content ON version_record(content_id);
CREATE INDEX remote_records ON version_record(resource,position) WHERE json_type(payload,'$.storage')='object';
CREATE INDEX by_position ON version_record(resource, position);
CREATE TABLE media_locator (
    path TEXT PRIMARY KEY,
    content_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    extension TEXT NOT NULL,
    storage TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX media_locator_by_content ON media_locator(content_id);
CREATE INDEX media_locator_remote ON media_locator(path) WHERE storage IS NOT NULL;
"""


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _db_file_key(path: Path) -> tuple[int, ...] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    birthtime = getattr(st, "st_birthtime_ns", None)
    return (st.st_dev, st.st_ino, birthtime) if isinstance(birthtime, int) else (st.st_dev, st.st_ino)


def _evict_media_locator_cache(file_key: tuple[int, ...] | None) -> None:
    if file_key is None:
        return
    with _SCHEMA_CACHE_GUARD:
        _MEDIA_LOCATOR_READY.pop(file_key, None)


def _mark_media_locator_ready(file_key: tuple[int, ...] | None) -> None:
    if file_key is None:
        return
    with _SCHEMA_CACHE_GUARD:
        if file_key not in _MEDIA_LOCATOR_READY and len(_MEDIA_LOCATOR_READY) >= _SCHEMA_CACHE_MAX:
            _MEDIA_LOCATOR_READY.pop(next(iter(_MEDIA_LOCATOR_READY)))
        _MEDIA_LOCATOR_READY[file_key] = True


def _has_media_locator_table(db: sqlite3.Connection, file_key: tuple[int, ...] | None = None) -> bool:
    if file_key is not None:
        with _SCHEMA_CACHE_GUARD:
            if _MEDIA_LOCATOR_READY.get(file_key):
                return True
    return _has_table(db, "media_locator")


def _apply_common_pragmas(db: sqlite3.Connection) -> None:
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA cache_size=-16000")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA mmap_size=67108864")


def _prefix_upper_bound(prefix: str) -> str | None:
    chars = list(prefix)
    while chars:
        code = ord(chars[-1])
        if code < 0x10FFFF:
            next_code = code + 1
            if 0xD800 <= next_code <= 0xDFFF:
                next_code = 0xE000
            chars[-1] = chr(next_code)
            return "".join(chars)
        chars.pop()
    return None


def ensure_media_locator_tables(db: sqlite3.Connection, *, file_key: tuple[int, ...] | None = None) -> bool:
    """在当前事务内幂等补建 ``media_locator`` 与 ``undo_media_locator`` 表及索引。

    不使用 ``executescript``，避免隐式提交外层 ``BEGIN IMMEDIATE`` 事务。
    仅在两表已存在时直接登记缓存；新建表须待外层事务提交后再由调用方标记就绪，防止回滚污染缓存。
    """
    if file_key is not None:
        with _SCHEMA_CACHE_GUARD:
            if _MEDIA_LOCATOR_READY.get(file_key):
                return False
    if _has_table(db, "media_locator") and _has_table(db, "undo_media_locator"):
        _mark_media_locator_ready(file_key)
        return False
    for statement in _MEDIA_LOCATOR_DDL:
        db.execute(statement)
    return True


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_digest(digest: str) -> str:
    normalized = digest.strip().lower()
    if not CONTENT_DIGEST_RE.fullmatch(normalized):
        raise ValueError(f"invalid sha256 digest: {digest!r}")
    return normalized


def _row_to_media_locator(row: tuple[Any, ...]) -> MediaLocator:
    path, content_id, digest, extension, storage_json, updated_at = row
    stored = ObjectLocator.from_record(json.loads(storage_json)) if isinstance(storage_json, str) else None
    return MediaLocator(
        path=path,
        content_id=content_id,
        digest=digest,
        extension=extension,
        stored=stored,
        updated_at=updated_at,
    )


def _assert_unversioned_media_path(db: sqlite3.Connection, relative_path: str) -> str:
    normalized = normalize_project_media_path(relative_path)
    first_segment = normalized.split("/", 1)[0]
    if first_segment in _RESERVED_MEDIA_ROOTS or normalized in _RESERVED_MEDIA_FILES:
        raise ValueError(f"reserved path cannot be stored in media_locator: {normalized}")
    if db.execute("SELECT 1 FROM version_record WHERE file=? LIMIT 1", (normalized,)).fetchone() is not None:
        raise ValueError(f"path is managed by version history: {normalized}")
    matched = resource_of_path(normalized)
    if matched is not None:
        kind, name = matched
        if kind != END_FRAME_RESOURCE_TYPE:
            raise ValueError(f"versioned resource path cannot be stored in media_locator: {normalized}")
        if (
            db.execute(
                "SELECT 1 FROM resource r JOIN version_record v ON v.resource=r.id WHERE r.kind=? AND r.name=? LIMIT 1",
                (kind, name),
            ).fetchone()
            is not None
        ):
            raise ValueError(f"path is managed by version history: {normalized}")
    return normalized


def _assert_version_not_in_media_locator(
    db: sqlite3.Connection,
    key: Identity,
    records: Iterable[Mapping[str, Any]],
    *,
    file_key: tuple[int, ...] | None = None,
) -> None:
    if not _has_media_locator_table(db, file_key):
        return
    candidates: set[str] = set()
    with suppress(ValueError):
        candidates.add(resource_relative_path(key[0], key[1]))
    for record in records:
        file_rel = record.get("file")
        if isinstance(file_rel, str) and file_rel:
            candidates.add(file_rel)
    for candidate in candidates:
        try:
            hit = db.execute("SELECT 1 FROM media_locator WHERE path=? LIMIT 1", (candidate,)).fetchone()
        except sqlite3.OperationalError:
            _evict_media_locator_cache(file_key)
            if not _has_table(db, "media_locator"):
                return
            raise
        if hit is not None:
            raise ValueError(f"path is managed by media_locator: {candidate}")


class ResourceBatch(dict):
    """Only identities participating in this mutation, with their original values."""

    def __init__(self, data: History):
        super().__init__(data)
        self.original = deepcopy(data)


@dataclass
class _RollbackFrame:
    resources: dict[Identity, dict[str, Any] | None] = field(default_factory=dict)
    media_locators: dict[str, MediaLocator | None] = field(default_factory=dict)

    def has_changes(self) -> bool:
        return bool(self.resources or self.media_locators)


@dataclass
class _ReadSession:
    conn: sqlite3.Connection | None = None
    file_id: tuple[int, ...] | None = None
    depth: int = 0
    in_use: bool = False


def _read_sessions() -> dict[Path, _ReadSession]:
    sessions = getattr(_read_session_local, "sessions", None)
    if sessions is None:
        sessions = {}
        _read_session_local.sessions = sessions
    return sessions


def _rollback_stacks() -> dict[Path, list[_RollbackFrame]]:
    stacks = getattr(_rollback_local, "stacks", None)
    if stacks is None:
        stacks = {}
        _rollback_local.stacks = stacks
    return stacks


class SQLiteHistory:
    def __init__(self, project: Path):
        self.project = Path(project)
        self.path = self.project / HISTORY_DB_RELATIVE_PATH

    def is_enabled(self) -> bool:
        return self.path.is_file()

    def _root_key(self) -> Path:
        return self.project.resolve(strict=False)

    def _check_symlinks(self) -> None:
        if self.path.parent.is_symlink() or self.path.is_symlink():
            raise ValueError("unexpected history database symlink")

    def _open_read_connection(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True, timeout=30.0)
        try:
            _apply_common_pragmas(db)
            db.execute("PRAGMA query_only=ON")
        except BaseException:
            with suppress(sqlite3.Error):
                db.close()
            raise
        return db

    @contextmanager
    def read_session(self) -> Generator[None]:
        """在当前线程内复用只读连接，退出最外层作用域时立即关闭，不残留文件句柄。"""
        root_key = self._root_key()
        sessions = _read_sessions()
        session = sessions.get(root_key)
        if session is None:
            session = _ReadSession()
            sessions[root_key] = session
        session.depth += 1
        try:
            yield
        finally:
            session.depth -= 1
            if session.depth == 0:
                sessions.pop(root_key, None)
                if session.conn is not None:
                    with suppress(sqlite3.Error):
                        session.conn.close()
                    session.conn = None
                    session.file_id = None

    @contextmanager
    def _read_connection(self) -> Generator[sqlite3.Connection]:
        self._check_symlinks()
        session = _read_sessions().get(self._root_key())
        if session is not None and not session.in_use:
            current_id = _db_file_key(self.path)
            if session.conn is not None and (current_id is None or session.file_id != current_id):
                with suppress(sqlite3.Error):
                    session.conn.close()
                session.conn = None
                session.file_id = None
            if session.conn is None:
                session.conn = self._open_read_connection()
                session.file_id = current_id
            conn = session.conn
            session.in_use = True
            try:
                conn.execute("BEGIN")
                yield conn
            except sqlite3.Error:
                session.conn = None
                session.file_id = None
                with suppress(sqlite3.Error):
                    conn.close()
                raise
            finally:
                if session.conn is not None and session.conn.in_transaction:
                    with suppress(sqlite3.Error):
                        session.conn.rollback()
                session.in_use = False
            return
        with closing(self._open_read_connection()) as db:
            db.execute("BEGIN")
            try:
                yield db
            finally:
                if db.in_transaction:
                    db.rollback()

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection]:
        self._check_symlinks()
        from lib.artifacts.formal_write import project_metadata_lock
        from lib.material.work_files import invalidate_batch_remote_work_file_digests

        with project_metadata_lock(self.project):
            file_key = _db_file_key(self.path)
            with closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True, timeout=30.0)) as db:
                try:
                    with db:
                        _apply_common_pragmas(db)
                        db.execute("PRAGMA foreign_keys=ON")
                        db.execute("BEGIN IMMEDIATE")
                        # 调用方可显式回滚建表事务，交给下次连接确认两表已提交后再缓存。
                        ensure_media_locator_tables(db, file_key=file_key)
                        yield db
                finally:
                    invalidate_batch_remote_work_file_digests(self.project)

    def upgrade_schema(self) -> bool:
        """幂等补齐既有项目 SQLite 元数据库的新表（如 ``media_locator``），返回是否实际执行了建表。"""
        if not self.is_enabled():
            return False
        self._check_symlinks()
        from lib.artifacts.formal_write import project_metadata_lock

        with project_metadata_lock(self.project):
            file_key = _db_file_key(self.path)
            with (
                closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True, timeout=30.0)) as db,
                db,
            ):
                _apply_common_pragmas(db)
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE")
                created = ensure_media_locator_tables(db, file_key=file_key)
            if created:
                _mark_media_locator_ready(file_key)
            return created

    @contextmanager
    def rollback_scope(self) -> Generator[None]:
        """Record touched identities' pre-scope states and restore them on in-process failure."""

        if not self.is_enabled():
            yield
            return
        stacks = _rollback_stacks()
        root_key = self._root_key()
        stack = stacks.setdefault(root_key, [])
        frame = _RollbackFrame()
        stack.append(frame)
        try:
            try:
                yield
            finally:
                stack.pop()
                if not stack:
                    stacks.pop(root_key, None)
        except BaseException:
            if frame.has_changes():
                self._restore_scope(frame)
            raise

    def _capture_for_scopes(self, db: sqlite3.Connection, keys: Iterable[Identity]) -> None:
        stack = _rollback_stacks().get(self._root_key())
        if not stack:
            return
        for key in keys:
            missing = [frame for frame in stack if key not in frame.resources]
            if not missing:
                continue
            snapshot = self._fetch_resource(db, key)
            for frame in missing:
                frame.resources[key] = deepcopy(snapshot)

    def _capture_media_for_scopes(self, db: sqlite3.Connection, paths: Iterable[str]) -> None:
        stack = _rollback_stacks().get(self._root_key())
        if not stack:
            return
        for path in paths:
            missing = [frame for frame in stack if path not in frame.media_locators]
            if not missing:
                continue
            snapshot = self._fetch_media_locator(db, path)
            for frame in missing:
                frame.media_locators[path] = snapshot

    def _restore_scope(self, frame: _RollbackFrame) -> None:
        with self.connection() as db:
            self._journal_changes(db)
            db.execute("UPDATE history_state SET revision=randomblob(16)")
            # 同一路径可能在两个表间转移，先释放新占用，再恢复原归属。
            for deleting in (True, False):
                for key, before in frame.resources.items():
                    if (before is None) != deleting:
                        continue
                    current = self._fetch_resource(db, key)
                    if current != before:
                        self._update(db, key, current, before)
                for path, before in frame.media_locators.items():
                    if (before is None) != deleting:
                        continue
                    current = self._fetch_media_locator(db, path)
                    if current != before:
                        self._write_media_locator_row(db, path, before)

    @staticmethod
    def _fetch_media_locator(
        db: sqlite3.Connection, path: str, *, file_key: tuple[int, ...] | None = None
    ) -> MediaLocator | None:
        if not _has_media_locator_table(db, file_key):
            return None
        try:
            row = db.execute(
                "SELECT path,content_id,digest,extension,storage,updated_at FROM media_locator WHERE path=?",
                (path,),
            ).fetchone()
        except sqlite3.OperationalError:
            _evict_media_locator_cache(file_key)
            if not _has_table(db, "media_locator"):
                return None
            raise
        return _row_to_media_locator(row) if row is not None else None

    @staticmethod
    def _write_media_locator_row(db: sqlite3.Connection, path: str, locator: MediaLocator | None) -> None:
        if locator is None:
            db.execute("DELETE FROM media_locator WHERE path=?", (path,))
            return
        storage_json = json.dumps(locator.stored.to_record()) if locator.stored is not None else None
        updated_at = locator.updated_at or _utc_now_iso()
        db.execute(
            "INSERT INTO media_locator(path,content_id,digest,extension,storage,updated_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET "
            "content_id=excluded.content_id, digest=excluded.digest, extension=excluded.extension, "
            "storage=excluded.storage, updated_at=excluded.updated_at",
            (locator.path, locator.content_id, locator.digest, locator.extension, storage_json, updated_at),
        )

    @staticmethod
    def read_exchange(path: Path) -> History:
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"missing version history: {path.name}")
        records = json.loads(path.read_bytes())
        if not isinstance(records, dict):
            raise ValueError(f"invalid version history: {path.name}")
        for kind, bucket in records.items():
            if not isinstance(bucket, dict):
                raise ValueError(f"invalid version history bucket: {kind}")
            for name, resource in bucket.items():
                versions = resource.get("versions") if isinstance(resource, dict) else None
                if not isinstance(versions, list):
                    raise ValueError(f"invalid version history: {kind}/{name}")
                current = resource.get("current_version")
                if current is not None and (type(current) is not int or current < 0):
                    raise ValueError(f"invalid current version: {kind}/{name}")
                numbers = set()
                for record in versions:
                    number = record.get("version") if isinstance(record, dict) else None
                    if type(number) is not int or number < 1 or number in numbers:
                        raise ValueError(f"invalid version number: {kind}/{name}")
                    numbers.add(number)
        return records

    def create(self, records: History) -> None:
        if self.path.parent.is_symlink():
            raise ValueError("unexpected history directory symlink")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".history-build-")
        os.close(fd)
        try:
            with closing(sqlite3.connect(temp)) as db:
                db.execute("PRAGMA journal_mode=DELETE")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("PRAGMA foreign_keys=ON")
                with db:
                    db.executescript("BEGIN;\n" + _SCHEMA)
                    for kind, bucket in records.items():
                        db.execute("INSERT INTO history_bucket VALUES (?)", (kind,))
                        for name, history in bucket.items():
                            self._update(db, (kind, name), None, history)
                    round_tripped = dict(self._logical_buckets(db))
                    if list(round_tripped) != list(records):
                        raise ValueError("SQLite version history bucket order did not round-trip")
                    for kind, expected in records.items():
                        actual = round_tripped[kind]
                        if list(actual) != list(expected) or actual != expected:
                            raise ValueError(f"SQLite version history did not round-trip: {kind}")
                if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
                    raise sqlite3.OperationalError("could not enable WAL for history database")
                if Path(temp + "-wal").exists():
                    busy, frames, checkpointed = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    if busy or frames != checkpointed:
                        raise sqlite3.OperationalError("incomplete history database checkpoint")
            with closing(sqlite3.connect(Path(temp).as_uri() + "?immutable=1", uri=True)) as main:
                if not _has_table(main, "undo_file") or main.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise sqlite3.DatabaseError("invalid standalone history database")
            os.link(temp, self.path)
            _evict_media_locator_cache(_db_file_key(self.path))
            session = _read_sessions().get(self._root_key())
            if session is not None and session.conn is not None and not session.in_use:
                with suppress(sqlite3.Error):
                    session.conn.close()
                session.conn = None
                session.file_id = None
        finally:
            for suffix in ("-wal", "-shm", "-journal", ""):
                Path(temp + suffix).unlink(missing_ok=True)

    @staticmethod
    def _kinds(db: sqlite3.Connection) -> Iterator[str]:
        known = set()
        if _has_table(db, "history_bucket"):
            for (kind,) in db.execute("SELECT kind FROM history_bucket ORDER BY rowid"):
                known.add(kind)
                yield kind
        for (kind,) in db.execute("SELECT kind FROM resource GROUP BY kind ORDER BY min(id)"):
            if kind not in known:
                yield kind

    @classmethod
    def _iter_resource_entries(cls, db: sqlite3.Connection) -> Iterator[tuple[str, str, dict[str, Any]]]:
        current_id: int | None = None
        current_kind = ""
        current_name = ""
        current_attrs: dict[str, Any] | None = None
        for rid, kind, name, attrs_json, payload in db.execute(
            "SELECT r.id,r.kind,r.name,r.attributes,v.payload FROM resource r "
            "LEFT JOIN version_record v ON v.resource=r.id ORDER BY r.id,v.position"
        ):
            if rid != current_id:
                if current_attrs is not None:
                    yield current_kind, current_name, current_attrs
                current_id = rid
                current_kind = kind
                current_name = name
                parsed_attrs: dict[str, Any] = json.loads(attrs_json)
                parsed_attrs["versions"] = []
                current_attrs = parsed_attrs
            if payload is not None and current_attrs is not None:
                current_attrs["versions"].append(json.loads(payload))
        if current_attrs is not None:
            yield current_kind, current_name, current_attrs

    @classmethod
    def _logical_buckets(cls, db: sqlite3.Connection):
        kinds = list(cls._kinds(db))
        buckets: dict[str, dict[str, dict[str, Any]]] = {kind: {} for kind in kinds}
        for kind, name, attrs in cls._iter_resource_entries(db):
            buckets.setdefault(kind, {})[name] = attrs
        for kind in kinds:
            yield kind, buckets[kind]

    def iter_resources(self) -> Iterator[History]:
        with self._read_connection() as db:
            for kind, name, attrs in self._iter_resource_entries(db):
                yield {kind: {name: attrs}}

    def snapshot(self) -> History:
        with self._read_connection() as db:
            return dict(self._logical_buckets(db))

    def backup_to(self, target: SQLiteHistory) -> None:
        with self._read_connection() as source, closing(sqlite3.connect(target.path)) as destination:
            source.backup(destination)

    def export_json(self, path: Path, transform: Callable[[History], History] | None = None) -> None:
        with self._read_connection() as db, path.open("w", encoding="utf-8") as output:
            output.write("{")
            separator = ""
            for kind, bucket in self._logical_buckets(db):
                header = separator + json.dumps(kind) + ":{"
                opened = False
                for name, info in bucket.items():
                    if transform is not None:
                        info = transform({kind: {name: info}}).get(kind, {}).get(name)
                    if info is None:
                        continue
                    output.write("," if opened else header)
                    opened = True
                    output.write(json.dumps(name) + ":")
                    json.dump(info, output, ensure_ascii=False)
                if not opened:
                    if transform is not None and kind not in transform({kind: {}}):
                        continue
                    output.write(header)
                output.write("}")
                separator = ","
            output.write("}")

    def revision(self) -> bytes:
        with self._read_connection() as db:
            return db.execute("SELECT revision FROM history_state").fetchone()[0]

    def resource_keys(self, kind: str | None = None) -> Iterator[Identity]:
        with self._read_connection() as db:
            if kind is None:
                yield from db.execute("SELECT kind,name FROM resource ORDER BY id")
            else:
                yield from db.execute("SELECT kind,name FROM resource WHERE kind=? ORDER BY id", (kind,))

    def episode_resource_names(self, episode: int, kinds: Iterable[str]) -> Iterator[str]:
        letters = "".join(sorted(set(ITEM_ID_LETTERS.values())))
        direct = f"E{episode}[{letters}]*"
        padded = f"E0*{episode}[{letters}]*"
        with self._read_connection() as db:
            for kind in kinds:
                for (name,) in db.execute(
                    "SELECT name FROM resource WHERE kind=? AND (name GLOB ? OR name GLOB ?)",
                    (kind, direct, padded),
                ):
                    if item_id_number(name, episode) is not None:
                        yield name

    def equivalent_keys(self, kind: str, *names: str) -> Iterator[Identity]:
        with self._read_connection() as db:
            for name in dict.fromkeys(map(normalize_asset_name, names)):
                yield from db.execute(
                    "SELECT kind,name FROM resource WHERE kind=? AND normalized=? ORDER BY id", (kind, name)
                )

    def rows(self, *, remote_only: bool = False):
        condition = "WHERE json_type(payload,'$.storage')='object'" if remote_only else ""
        with self._read_connection() as db:
            for kind, name, current, payload in db.execute(
                "SELECT kind,name,json_extract(attributes,'$.current_version'),payload FROM resource "
                f"JOIN version_record ON resource.id=version_record.resource {condition} ORDER BY resource.id,position"
            ):
                yield kind, name, current, json.loads(payload)

    def lookup(self, *, file: str | None = None, content_id: str | None = None) -> list[Identity]:
        field, value = ("file", file) if file is not None else ("content_id", content_id)
        with self._read_connection() as db:
            return list(
                db.execute(
                    f"SELECT DISTINCT kind,name FROM version_record JOIN resource "
                    f"ON resource.id=version_record.resource WHERE {field}=?",
                    (value,),
                )
            )

    def lookup_remote_work_files(
        self,
        queries: Sequence[tuple[str, tuple[Identity, ...]]],
    ) -> list[tuple[MediaLocator | None, list[tuple[int, int, int, str, str, object, dict[str, Any]]]]]:
        """按路径定向检索远端工作文件候选，复用 ``media_locator(path)``、``by_file`` 与 ``resource(kind,name)`` 索引。"""
        if not queries:
            return []
        file_key = _db_file_key(self.path)
        results: list[tuple[MediaLocator | None, list[tuple[int, int, int, str, str, object, dict[str, Any]]]]] = []
        with self._read_connection() as db:
            for relative, formal_keys in queries:
                locator = self._fetch_media_locator(db, relative, file_key=file_key)
                candidates: list[tuple[int, int, int, str, str, object, dict[str, Any]]] = []
                for rid, position, kind, name, current, payload in db.execute(
                    "SELECT r.id,v.position,r.kind,r.name,json_extract(r.attributes,'$.current_version'),v.payload "
                    "FROM version_record v "
                    "JOIN resource r ON r.id=v.resource "
                    "WHERE v.file=? AND json_type(v.payload,'$.storage')='object' "
                    "ORDER BY r.id,v.position",
                    (relative,),
                ):
                    candidates.append((rid, position, 0, kind, name, current, json.loads(payload)))
                if locator is None and formal_keys:
                    for kind, name in formal_keys:
                        for rid, position, r_kind, r_name, current, payload in db.execute(
                            "SELECT r.id,v.position,r.kind,r.name,"
                            "json_extract(r.attributes,'$.current_version'),v.payload "
                            "FROM resource r "
                            "JOIN version_record v ON v.resource=r.id AND v.number=r.current_version "
                            "WHERE r.kind=? AND r.name=? AND json_type(v.payload,'$.storage')='object' "
                            "ORDER BY r.id,v.position",
                            (kind, name),
                        ):
                            candidates.append((rid, position, 1, r_kind, r_name, current, json.loads(payload)))
                results.append((locator, candidates))
        return results

    @staticmethod
    def _fetch_resource(db: sqlite3.Connection, key: Identity) -> dict[str, Any] | None:
        row = db.execute("SELECT id,attributes FROM resource WHERE kind=? AND name=?", key).fetchone()
        if row is None:
            return None
        attrs = json.loads(row[1])
        attrs["versions"] = [
            json.loads(payload)
            for (payload,) in db.execute(
                "SELECT payload FROM version_record WHERE resource=? ORDER BY position", (row[0],)
            )
        ]
        return attrs

    @staticmethod
    def _resource_batch(rows: sqlite3.Cursor) -> ResourceBatch:
        data: History = {}
        for kind, name, attrs_json, payload in rows:
            bucket = data.setdefault(kind, {})
            entry = bucket.get(name)
            if entry is None:
                entry = json.loads(attrs_json)
                entry["versions"] = []
                bucket[name] = entry
            if payload is not None:
                entry["versions"].append(json.loads(payload))
        return ResourceBatch(data)

    def resources(self, keys: Iterable[Identity]) -> ResourceBatch:
        wanted = list(dict.fromkeys(keys))
        if not wanted:
            return ResourceBatch({})
        with self._read_connection() as db:
            rows = db.execute(
                "WITH wanted(ord,kind,name) AS (SELECT key,value->>0,value->>1 FROM json_each(?)) "
                "SELECT r.kind,r.name,r.attributes,v.payload FROM wanted w "
                "JOIN resource r ON r.kind=w.kind AND r.name=w.name "
                "LEFT JOIN version_record v ON v.resource=r.id "
                "ORDER BY w.ord,v.position",
                (json.dumps(wanted),),
            )
            return self._resource_batch(rows)

    def resources_by_equivalent(self, keys: Iterable[Identity]) -> ResourceBatch:
        wanted = list(dict.fromkeys((kind, normalize_asset_name(name)) for kind, name in keys))
        if not wanted:
            return ResourceBatch({})
        with self._read_connection() as db:
            rows = db.execute(
                "WITH wanted(ord,kind,name) AS (SELECT key,value->>0,value->>1 FROM json_each(?)) "
                "SELECT r.kind,r.name,r.attributes,v.payload FROM wanted w "
                "JOIN resource r ON r.kind=w.kind AND r.normalized=w.name "
                "LEFT JOIN version_record v ON v.resource=r.id "
                "ORDER BY w.ord,r.id,v.position",
                (json.dumps(wanted),),
            )
            return self._resource_batch(rows)

    def selected_equivalents(self, keys: Iterable[Identity]) -> dict[Identity, History]:
        wanted = {(kind, normalize_asset_name(name)) for kind, name in keys}
        result: dict[Identity, History] = {key: {} for key in wanted}
        if not wanted:
            return result
        with self._read_connection() as db:
            rows = db.execute(
                "WITH wanted(kind,name) AS (SELECT value->>0,value->>1 FROM json_each(?)) "
                "SELECT r.kind,r.normalized,r.name,r.current_version,v.payload FROM wanted w "
                "JOIN resource r ON r.kind=w.kind AND r.normalized=w.name "
                "LEFT JOIN version_record v ON v.resource=r.id AND v.number=r.current_version ORDER BY r.id",
                (json.dumps(list(wanted)),),
            )
            for kind, normalized, name, current, payload in rows:
                result[kind, normalized].setdefault(kind, {})[name] = {
                    "current_version": current,
                    "versions": [json.loads(payload)] if payload is not None else [],
                }
        return result

    def selected_resources(self, keys: Iterable[Identity], *, proof_version: int | None = None) -> History:
        wanted = list(dict.fromkeys(keys))
        if not wanted:
            return {}
        result: History = {}
        with self._read_connection() as db:
            if proof_version is None:
                rows = db.execute(
                    "WITH wanted(ord,kind,name) AS (SELECT key,value->>0,value->>1 FROM json_each(?)) "
                    "SELECT r.kind,r.name,r.current_version,v.payload FROM wanted w "
                    "JOIN resource r ON r.kind=w.kind AND r.name=w.name "
                    "LEFT JOIN version_record v ON v.resource=r.id AND v.number=r.current_version "
                    "ORDER BY w.ord,v.position",
                    (json.dumps(wanted),),
                )
            else:
                rows = db.execute(
                    "WITH wanted(ord,kind,name) AS (SELECT key,value->>0,value->>1 FROM json_each(?)) "
                    "SELECT r.kind,r.name,r.current_version,v.payload FROM wanted w "
                    "JOIN resource r ON r.kind=w.kind AND r.name=w.name "
                    "LEFT JOIN version_record v ON v.resource=r.id AND v.number IN (r.current_version, ?) "
                    "ORDER BY w.ord,v.position",
                    (json.dumps(wanted), proof_version),
                )
            for kind, name, current, payload in rows:
                history = result.setdefault(kind, {}).setdefault(name, {"current_version": current, "versions": []})
                if payload is not None:
                    history["versions"].append(json.loads(payload))
        return result

    def allocation(self, key: Identity) -> tuple[int, int]:
        with self._read_connection() as db:
            row = db.execute(
                "SELECT current_version,(SELECT max(number) FROM version_record WHERE resource=r.id) "
                "FROM resource r WHERE kind=? AND name=?",
                key,
            ).fetchone()
            if row is None:
                return 0, 1
            return row[0] if type(row[0]) is int else 0, (row[1] or 0) + 1

    def current_record(self, key: Identity) -> dict | None:
        with self._read_connection() as db:
            row = db.execute(
                "SELECT payload FROM resource r JOIN version_record v ON v.resource=r.id "
                "AND v.number=r.current_version WHERE r.kind=? AND r.name=?",
                key,
            ).fetchone()
            return json.loads(row[0]) if row else None

    def current_records(self, keys: Iterable[Identity]) -> dict[Identity, dict[str, Any]]:
        wanted = list(dict.fromkeys(keys))
        if not wanted:
            return {}
        result: dict[Identity, dict[str, Any]] = {}
        with self._read_connection() as db:
            rows = db.execute(
                "WITH wanted(kind,name) AS (SELECT value->>0,value->>1 FROM json_each(?)) "
                "SELECT r.kind,r.name,v.payload FROM wanted w "
                "JOIN resource r ON r.kind=w.kind AND r.name=w.name "
                "JOIN version_record v ON v.resource=r.id AND v.number=r.current_version",
                (json.dumps(wanted),),
            )
            for kind, name, payload in rows:
                result[kind, name] = json.loads(payload)
        return result

    def append_selected(self, key: Identity, record: dict) -> None:
        file_key = _db_file_key(self.path)
        with self.connection() as db:
            _assert_version_not_in_media_locator(db, key, (record,), file_key=file_key)
            self._capture_for_scopes(db, (key,))
            self._journal_changes(db)
            db.execute("UPDATE history_state SET revision=randomblob(16)")
            number = record["version"]
            (rid,) = db.execute(
                "INSERT INTO resource(kind,name,normalized,attributes) VALUES (?,?,?,json_object('current_version',?)) "
                "ON CONFLICT(kind,name) DO UPDATE SET attributes=json_set(attributes,'$.current_version',?) "
                "RETURNING id",
                (*key, normalize_asset_name(key[1]), number, number),
            ).fetchone()
            db.execute(
                "INSERT INTO version_record(resource,number,position,payload) "
                "SELECT ?,?,coalesce(max(position),-1)+1,? FROM version_record WHERE resource=?",
                (rid, number, json.dumps(record), rid),
            )

    def _journal_changes(self, db: sqlite3.Connection) -> None:
        from lib.infra.project_write_journal import active_journal

        journal = active_journal(self.project)
        if journal is None:
            return
        journal.begin()
        for table, undo, keys, values in (
            ("resource", "undo_resource", ("id",), ("kind", "name", "normalized", "attributes")),
            ("version_record", "undo_version", ("resource", "number"), ("position", "payload")),
            (
                "media_locator",
                "undo_media_locator",
                ("path",),
                ("content_id", "digest", "extension", "storage", "updated_at"),
            ),
        ):
            for event in ("INSERT", "UPDATE", "DELETE"):
                prefix = "NEW" if event == "INSERT" else "OLD"
                fields = [f"{prefix}.{k}" for k in keys]
                fields += ["NULL" if event == "INSERT" else f"OLD.{v}" for v in values]
                timing = "AFTER" if event == "INSERT" else "BEFORE"
                db.execute(
                    f"CREATE TEMP TRIGGER IF NOT EXISTS log_{table}_{event} {timing} {event} ON {table} BEGIN "
                    f"INSERT INTO {undo} VALUES ({','.join(fields)}) ON CONFLICT DO NOTHING; END"
                )

    def save(self, batch: ResourceBatch, *, durable_snapshots: list[Path] | None = None) -> None:
        changed = [
            ((kind, name), old.get(name), new.get(name))
            for kind in dict.fromkeys((*batch.original, *batch))
            for old, new in ((batch.original.get(kind, {}), batch.get(kind, {})),)
            for name in dict.fromkeys((*old, *new))
            if old.get(name) != new.get(name)
        ]
        file_key = _db_file_key(self.path)
        with self.connection() as db:
            if durable_snapshots is None:
                self._capture_for_scopes(db, (key for key, _old, _new in changed))
                self._journal_changes(db)
            else:
                root_key = self._root_key()
                db.executemany(
                    "DELETE FROM undo_file WHERE path=?",
                    (
                        ((p.parent.resolve(strict=False) / p.name).relative_to(root_key).as_posix(),)
                        for p in durable_snapshots
                    ),
                )
            db.execute("UPDATE history_state SET revision=randomblob(16)")
            for key, old_val, new_val in changed:
                self._update(db, key, old_val, new_val, file_key=file_key)
        batch.original = deepcopy(dict(batch))

    @staticmethod
    def _update(
        db: sqlite3.Connection,
        key: Identity,
        old: Mapping | None,
        new: Mapping | None,
        *,
        file_key: tuple[int, ...] | None = None,
    ) -> None:
        if new is None:
            db.execute("DELETE FROM resource WHERE kind=? AND name=?", key)
            return
        _assert_version_not_in_media_locator(db, key, new.get("versions", ()), file_key=file_key)
        attrs = json.dumps({k: v for k, v in new.items() if k != "versions"})
        (rid,) = db.execute(
            "INSERT INTO resource(kind,name,normalized,attributes) VALUES (?,?,?,?) "
            "ON CONFLICT(kind,name) DO UPDATE SET attributes=excluded.attributes RETURNING id",
            (*key, normalize_asset_name(key[1]), attrs),
        ).fetchone()
        previous = {r["version"]: (i, r) for i, r in enumerate((old or {}).get("versions", []))}
        for i, record in enumerate(new.get("versions", [])):
            num = record["version"]
            if previous.pop(num, None) != (i, record):
                db.execute(
                    "INSERT INTO version_record(resource,number,position,payload) VALUES (?,?,?,?) ON CONFLICT(resource,number) DO UPDATE SET position=excluded.position,payload=excluded.payload",
                    (rid, num, i, json.dumps(record)),
                )
        db.executemany("DELETE FROM version_record WHERE resource=? AND number=?", ((rid, n) for n in previous))

    def validate_unversioned_media_path(self, relative_path: str) -> str:
        """校验 ``relative_path`` 规范且未由版本历史表管理（不写入）。"""
        normalized = normalize_project_media_path(relative_path)
        if not self.is_enabled():
            first_segment = normalized.split("/", 1)[0]
            if first_segment in _RESERVED_MEDIA_ROOTS or normalized in _RESERVED_MEDIA_FILES:
                raise ValueError(f"reserved path cannot be stored in media_locator: {normalized}")
            matched = resource_of_path(normalized)
            if matched is not None and matched[0] != END_FRAME_RESOURCE_TYPE:
                raise ValueError(f"versioned resource path cannot be stored in media_locator: {normalized}")
            return normalized
        with self._read_connection() as db:
            return _assert_unversioned_media_path(db, normalized)

    def get_media_locator(self, relative_path: str) -> MediaLocator | None:
        if not self.is_enabled():
            return None
        normalized = normalize_project_media_path(relative_path)
        file_key = _db_file_key(self.path)
        with self._read_connection() as db:
            return self._fetch_media_locator(db, normalized, file_key=file_key)

    def list_media_locators(self, *, remote_only: bool = False, prefix: str | None = None) -> list[MediaLocator]:
        clauses: list[str] = []
        params: list[str] = []
        if remote_only:
            clauses.append("storage IS NOT NULL")
        if prefix:
            upper = _prefix_upper_bound(prefix)
            if upper is not None:
                clauses.append("path >= ? AND path < ?")
                params.extend((prefix, upper))
            else:
                clauses.append("path >= ?")
                params.append(prefix)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return self._query_media_locators(where, tuple(params))

    def _query_media_locators(self, where: str, params: tuple[str, ...]) -> list[MediaLocator]:
        if not self.is_enabled():
            return []
        file_key = _db_file_key(self.path)
        with self._read_connection() as db:
            if not _has_media_locator_table(db, file_key):
                return []
            try:
                rows = db.execute(
                    f"SELECT path,content_id,digest,extension,storage,updated_at FROM media_locator{where} ORDER BY path",
                    params,
                ).fetchall()
            except sqlite3.OperationalError:
                _evict_media_locator_cache(file_key)
                if not _has_table(db, "media_locator"):
                    return []
                raise
            return [_row_to_media_locator(row) for row in rows]

    def put_media_locator(
        self,
        relative_path: str,
        *,
        digest: str,
        extension: str,
        stored: ObjectLocator | None = None,
        content_id: str | None = None,
        updated_at: str | None = None,
    ) -> MediaLocator:
        """写入或替换项目无版本媒体存储定位。

        默认每次写入/替换都分配独立 ``content_id`` 以区分同路径前后两份图片；
        仅恢复或显式沿用身份时才传入 ``content_id``。
        """
        normalized_digest = _normalize_digest(digest)
        normalized_ext = normalize_media_extension(extension)
        resolved_content_id = content_id if content_id is not None else new_content_version_id()
        if not resolved_content_id.strip():
            raise ValueError("content_id must be a non-empty string")
        resolved_updated_at = updated_at or _utc_now_iso()
        with self.connection() as db:
            normalized_path = _assert_unversioned_media_path(db, relative_path)
            locator = MediaLocator(
                path=normalized_path,
                content_id=resolved_content_id,
                digest=normalized_digest,
                extension=normalized_ext,
                stored=stored,
                updated_at=resolved_updated_at,
            )
            self._capture_media_for_scopes(db, (normalized_path,))
            self._journal_changes(db)
            db.execute("UPDATE history_state SET revision=randomblob(16)")
            self._write_media_locator_row(db, normalized_path, locator)
            return locator

    def delete_media_locator(self, relative_path: str) -> MediaLocator | None:
        if not self.is_enabled():
            return None
        normalized_path = normalize_project_media_path(relative_path)
        with self.connection() as db:
            existing = self._fetch_media_locator(db, normalized_path)
            if existing is None:
                return None
            self._capture_media_for_scopes(db, (normalized_path,))
            self._journal_changes(db)
            db.execute("UPDATE history_state SET revision=randomblob(16)")
            db.execute("DELETE FROM media_locator WHERE path=?", (normalized_path,))
            return existing

    def move_media_locator(self, old_relative_path: str, new_relative_path: str) -> MediaLocator | None:
        if not self.is_enabled():
            return None
        old_path = normalize_project_media_path(old_relative_path)
        new_path = normalize_project_media_path(new_relative_path)
        with self.connection() as db:
            existing = self._fetch_media_locator(db, old_path)
            if existing is None:
                return None
            if old_path == new_path:
                return existing
            _assert_unversioned_media_path(db, new_path)
            if self._fetch_media_locator(db, new_path) is not None:
                raise FileExistsError(new_path)
            moved = replace(existing, path=new_path, updated_at=_utc_now_iso())
            self._capture_media_for_scopes(db, (old_path, new_path))
            self._journal_changes(db)
            db.execute("UPDATE history_state SET revision=randomblob(16)")
            db.execute("DELETE FROM media_locator WHERE path=?", (old_path,))
            self._write_media_locator_row(db, new_path, moved)
            return moved

    def clear_media_locator_storage(
        self,
        relative_path: str,
        *,
        expected_content_id: str,
        expected_locator: ObjectLocator,
        expected_digest: str,
    ) -> bool:
        """在锁内复核身份、旧定位与摘要一致后，清除 ``storage`` 转为永久本地定位。"""
        if not self.is_enabled():
            return False
        normalized_path = normalize_project_media_path(relative_path)
        with self.connection() as db:
            existing = self._fetch_media_locator(db, normalized_path)
            if (
                existing is None
                or existing.content_id != expected_content_id
                or existing.stored != expected_locator
                or existing.digest != expected_digest
            ):
                return False
            updated = replace(existing, stored=None, updated_at=_utc_now_iso())
            self._capture_media_for_scopes(db, (normalized_path,))
            self._journal_changes(db)
            db.execute("UPDATE history_state SET revision=randomblob(16)")
            self._write_media_locator_row(db, normalized_path, updated)
            return True


def restore_history(db: sqlite3.Connection) -> None:
    db.execute("UPDATE history_state SET revision=randomblob(16)")
    db.execute("DELETE FROM resource WHERE id IN (SELECT id FROM undo_resource WHERE attributes IS NULL)")
    db.execute(
        "INSERT INTO resource(id,kind,name,normalized,attributes) SELECT id,kind,name,normalized,attributes FROM undo_resource "
        "WHERE attributes IS NOT NULL ON CONFLICT(id) DO UPDATE SET attributes=excluded.attributes"
    )
    db.execute(
        "DELETE FROM version_record WHERE (resource,number) IN "
        "(SELECT resource,number FROM undo_version WHERE payload IS NULL)"
    )
    db.execute(
        "INSERT INTO version_record(resource,number,position,payload) "
        "SELECT resource,number,position,payload FROM undo_version WHERE payload IS NOT NULL "
        "ON CONFLICT(resource,number) DO UPDATE SET position=excluded.position,payload=excluded.payload"
    )
    if _has_table(db, "undo_media_locator") and _has_table(db, "media_locator"):
        db.execute(
            "DELETE FROM media_locator WHERE path IN (SELECT path FROM undo_media_locator WHERE content_id IS NULL)"
        )
        db.execute(
            "INSERT INTO media_locator(path,content_id,digest,extension,storage,updated_at) "
            "SELECT path,content_id,digest,extension,storage,updated_at FROM undo_media_locator "
            "WHERE content_id IS NOT NULL "
            "ON CONFLICT(path) DO UPDATE SET "
            "content_id=excluded.content_id, digest=excluded.digest, extension=excluded.extension, "
            "storage=excluded.storage, updated_at=excluded.updated_at"
        )
