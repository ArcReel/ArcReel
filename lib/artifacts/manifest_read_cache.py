"""Explicit lifecycle container for parsed Artifact Manifest read caching."""

import os
import threading
from collections import OrderedDict
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from types import MappingProxyType
from typing import NamedTuple, Self
from weakref import WeakValueDictionary

from lib.artifacts.manifest_types import ArtifactKey, ArtifactManifestEntry

MANIFEST_READ_CACHE_PROJECT_LIMIT = 256
"""Projects whose latest parsed Manifest stays cached in process, one snapshot each.

The project list reads every project's Manifest in the same order on each call, so a
limit below the project count evicts every entry before it is reused and the list
reparses all Manifests every time. Keep it well above realistic project counts; a
parsed Manifest costs little memory next to reparsing it.
"""

_MANIFEST_SETTLED_AGE_NS = 2_000_000_000
"""Age a Manifest change must have when read before its file identity alone proves it unchanged.

Longer than common timestamp granularity (FAT: 2 s), so any later change gets a new
identity; a younger file may still be rewritten in place within the same tick.
"""


class _ManifestFileIdentity(NamedTuple):
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int

    @classmethod
    def of(cls, file_stat: os.stat_result) -> Self | None:
        if not file_stat.st_ino:
            return None
        changed_ns = file_stat.st_ctime_ns if os.name == "posix" else 0
        return cls(file_stat.st_dev, file_stat.st_ino, file_stat.st_size, file_stat.st_mtime_ns, changed_ns)

    @property
    def last_change_ns(self) -> int:
        return max(self.modified_ns, self.changed_ns)


class _ParsedManifest:
    """Immutable raw bytes and validated entries of one Manifest version."""

    __slots__ = ("_decoded", "_lock", "entries", "raw")

    def __init__(self, raw: bytes, entries: dict[str, ArtifactManifestEntry]) -> None:
        self._lock = threading.Lock()
        self.raw = raw
        self.entries: Mapping[str, ArtifactManifestEntry] = MappingProxyType(entries)
        self._decoded: Mapping[ArtifactKey, ArtifactManifestEntry] | None = None

    def decoded(self) -> Mapping[ArtifactKey, ArtifactManifestEntry]:
        with self._lock:
            decoded = self._decoded
            if decoded is None:
                decoded = MappingProxyType(
                    {ArtifactKey.decode(encoded): entry for encoded, entry in self.entries.items()}
                )
                self._decoded = decoded
            return decoded


@dataclass(frozen=True, slots=True)
class _ManifestCacheSlot:
    identity: _ManifestFileIdentity
    settled: bool
    parsed: _ParsedManifest


class ManifestReadCache:
    """Thread-safe LRU of the latest parsed Manifest per project directory identity."""

    def __init__(self, limit: int = MANIFEST_READ_CACHE_PROJECT_LIMIT) -> None:
        self._read_locks: WeakValueDictionary[_ManifestFileIdentity, threading.Lock] = WeakValueDictionary()
        self._limit = limit
        self._slots: OrderedDict[tuple[int, int], _ManifestCacheSlot] = OrderedDict()
        self._lock = threading.Lock()

    def read_lock(self, identity: _ManifestFileIdentity) -> threading.Lock:
        with self._lock:
            return self._read_locks.setdefault(identity, threading.Lock())

    def get(self, project: tuple[int, int]) -> _ManifestCacheSlot | None:
        with self._lock:
            slot = self._slots.get(project)
            if slot is not None:
                self._slots.move_to_end(project)
            return slot

    def put(self, project: tuple[int, int], slot: _ManifestCacheSlot) -> None:
        with self._lock:
            self._slots[project] = slot
            self._slots.move_to_end(project)
            while len(self._slots) > self._limit:
                self._slots.popitem(last=False)

    def discard(self, project: tuple[int, int]) -> None:
        with self._lock:
            self._slots.pop(project, None)

    def clear(self) -> None:
        with self._lock:
            self._slots.clear()


_DEFAULT_MANIFEST_READ_CACHE = ManifestReadCache(MANIFEST_READ_CACHE_PROJECT_LIMIT)
_CACHE_BINDING_LOCK = threading.Lock()
_active_manifest_read_cache: ManifestReadCache = _DEFAULT_MANIFEST_READ_CACHE


def get_manifest_read_cache() -> ManifestReadCache:
    """Return the currently bound ManifestReadCache lifecycle container."""
    with _CACHE_BINDING_LOCK:
        return _active_manifest_read_cache


@contextmanager
def bind_manifest_read_cache(cache: ManifestReadCache | None = None) -> Generator[ManifestReadCache]:
    """Bind an explicit ManifestReadCache for the duration of the block, restoring the previous cache on exit."""
    global _active_manifest_read_cache
    bound = cache if cache is not None else ManifestReadCache(MANIFEST_READ_CACHE_PROJECT_LIMIT)
    with _CACHE_BINDING_LOCK:
        previous = _active_manifest_read_cache
        _active_manifest_read_cache = bound
    try:
        yield bound
    finally:
        with _CACHE_BINDING_LOCK:
            _active_manifest_read_cache = previous
