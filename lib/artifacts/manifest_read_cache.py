"""Explicit lifecycle container for parsed Artifact Manifest read caching."""

import hashlib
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
from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container, set_runtime_container

MANIFEST_READ_CACHE_PROJECT_LIMIT = 256
"""Maximum number of projects whose latest parsed Manifest may stay cached in process."""

MANIFEST_READ_CACHE_MAX_BYTES = 16 * 1024 * 1024
"""Approximate in-memory byte budget for cached parsed Manifest snapshots (16 MiB).

Bounded alongside ``MANIFEST_READ_CACHE_PROJECT_LIMIT`` so large accounts with
hundreds of big projects cannot pin hundreds of MiB of heap indefinitely.
"""

MANIFEST_SETTLED_AGE_NS = 2_000_000_000
"""Age a Manifest change must have when read before its file identity alone proves it unchanged.

Longer than common timestamp granularity (FAT: 2 s), so any later change gets a new
identity; a younger file may still be rewritten in place within the same tick.
"""

type RawBytesFingerprint = tuple[int, bytes]

_PARSED_MANIFEST_BASE_BYTES = 256
_ENTRY_OVERHEAD_BYTES = 320
_CONTENT_FACTS_OVERHEAD_BYTES = 224


def manifest_raw_fingerprint(raw: bytes) -> RawBytesFingerprint:
    """Compact 32-byte BLAKE2b fingerprint paired with raw byte length for equality checks."""
    return len(raw), hashlib.blake2b(raw, digest_size=32).digest()


def _estimate_decoded_manifest_bytes(decoded: Mapping[ArtifactKey, ArtifactManifestEntry]) -> int:
    """Approximate Python heap retained by one decoded Manifest snapshot."""
    total = _PARSED_MANIFEST_BASE_BYTES
    for entry in decoded.values():
        total += _ENTRY_OVERHEAD_BYTES + len(entry.artifact_path) + len(entry.basis_digest)
        if entry.content is not None:
            total += _CONTENT_FACTS_OVERHEAD_BYTES
    return total


class ManifestFileIdentity(NamedTuple):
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


class ParsedManifest:
    """Immutable compact snapshot of one Manifest version.

    Retains a 32-byte BLAKE2b fingerprint of the raw JSON bytes instead of the
    raw bytes themselves, and keeps a single decoded ``ArtifactKey`` mapping
    rather than duplicating encoded and decoded dictionaries simultaneously.
    """

    __slots__ = ("_decoded", "estimated_bytes", "raw_digest", "raw_size")

    def __init__(self, raw: bytes, entries: Mapping[str, ArtifactManifestEntry]) -> None:
        decoded = {ArtifactKey.decode(encoded): entry for encoded, entry in entries.items()}
        self._init_decoded(raw, decoded)

    @classmethod
    def from_decoded(cls, raw: bytes, decoded: dict[ArtifactKey, ArtifactManifestEntry]) -> Self:
        instance = cls.__new__(cls)
        instance._init_decoded(raw, decoded)
        return instance

    def _init_decoded(self, raw: bytes, decoded: dict[ArtifactKey, ArtifactManifestEntry]) -> None:
        self.raw_size, self.raw_digest = manifest_raw_fingerprint(raw)
        self._decoded: Mapping[ArtifactKey, ArtifactManifestEntry] = MappingProxyType(decoded)
        self.estimated_bytes = _estimate_decoded_manifest_bytes(decoded)

    def matches_raw(self, raw: bytes) -> bool:
        return len(raw) == self.raw_size and hashlib.blake2b(raw, digest_size=32).digest() == self.raw_digest

    def get(self, key: ArtifactKey) -> ArtifactManifestEntry | None:
        return self._decoded.get(key)

    def decoded(self) -> Mapping[ArtifactKey, ArtifactManifestEntry]:
        return self._decoded

    def encoded_entries(self) -> dict[str, ArtifactManifestEntry]:
        return {key.encode(): entry for key, entry in self._decoded.items()}


@dataclass(frozen=True, slots=True)
class ManifestCacheSlot:
    identity: ManifestFileIdentity
    settled: bool
    parsed: ParsedManifest


class ManifestReadCache:
    """Thread-safe count- and byte-bounded LRU of the latest parsed Manifest per project."""

    def __init__(
        self,
        limit: int = MANIFEST_READ_CACHE_PROJECT_LIMIT,
        *,
        max_bytes: int = MANIFEST_READ_CACHE_MAX_BYTES,
    ) -> None:
        if limit < 0:
            raise ValueError(f"ManifestReadCache limit must be non-negative, got {limit}")
        if max_bytes < 0:
            raise ValueError(f"ManifestReadCache max_bytes must be non-negative, got {max_bytes}")
        self._read_locks: WeakValueDictionary[ManifestFileIdentity, threading.Lock] = WeakValueDictionary()
        self._limit = limit
        self._max_bytes = max_bytes
        self._total_bytes = 0
        self._slots: OrderedDict[tuple[int, int], ManifestCacheSlot] = OrderedDict()
        self._canonical_digests: OrderedDict[tuple[int, int], RawBytesFingerprint] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    def read_lock(self, identity: ManifestFileIdentity) -> threading.Lock:
        with self._lock:
            return self._read_locks.setdefault(identity, threading.Lock())

    def get(self, project: tuple[int, int]) -> ManifestCacheSlot | None:
        with self._lock:
            slot = self._slots.get(project)
            if slot is not None:
                self._slots.move_to_end(project)
            return slot

    def put(self, project: tuple[int, int], slot: ManifestCacheSlot) -> None:
        entry_bytes = slot.parsed.estimated_bytes
        with self._lock:
            previous = self._slots.pop(project, None)
            if previous is not None:
                self._total_bytes -= previous.parsed.estimated_bytes
            if self._limit == 0 or entry_bytes > self._max_bytes:
                return
            self._slots[project] = slot
            self._slots.move_to_end(project)
            self._total_bytes += entry_bytes
            while len(self._slots) > self._limit or self._total_bytes > self._max_bytes:
                _, evicted = self._slots.popitem(last=False)
                self._total_bytes -= evicted.parsed.estimated_bytes

    def is_canonical_bytes(self, project: tuple[int, int], raw: bytes) -> bool:
        fingerprint = manifest_raw_fingerprint(raw)
        with self._lock:
            cached = self._canonical_digests.get(project)
            if cached is not None and cached == fingerprint:
                self._canonical_digests.move_to_end(project)
                return True
            return False

    def mark_canonical_bytes(self, project: tuple[int, int], raw: bytes) -> None:
        if self._limit == 0:
            return
        fingerprint = manifest_raw_fingerprint(raw)
        with self._lock:
            self._canonical_digests[project] = fingerprint
            self._canonical_digests.move_to_end(project)
            while len(self._canonical_digests) > self._limit:
                self._canonical_digests.popitem(last=False)

    def discard(self, project: tuple[int, int]) -> None:
        with self._lock:
            previous = self._slots.pop(project, None)
            if previous is not None:
                self._total_bytes -= previous.parsed.estimated_bytes
            self._canonical_digests.pop(project, None)

    def clear(self) -> None:
        with self._lock:
            self._slots.clear()
            self._total_bytes = 0
            self._canonical_digests.clear()


_MANIFEST_READ_CACHE_SLOT = "manifest_read_cache"


def _default_manifest_read_cache() -> ManifestReadCache:
    return ManifestReadCache(MANIFEST_READ_CACHE_PROJECT_LIMIT, max_bytes=MANIFEST_READ_CACHE_MAX_BYTES)


def get_manifest_read_cache() -> ManifestReadCache:
    """Return the currently bound ManifestReadCache lifecycle container."""
    return get_runtime_container(_MANIFEST_READ_CACHE_SLOT, _default_manifest_read_cache)


def set_manifest_read_cache(cache: ManifestReadCache) -> ManifestReadCache:
    """Install *cache* as the active ManifestReadCache in the current runtime context and return the previous one."""
    return set_runtime_container(_MANIFEST_READ_CACHE_SLOT, cache, _default_manifest_read_cache)


@contextmanager
def bind_manifest_read_cache(cache: ManifestReadCache | None = None) -> Generator[ManifestReadCache]:
    """Bind an explicit ManifestReadCache in this execution context, restoring the previous binding on exit."""
    bound = cache if cache is not None else _default_manifest_read_cache()
    with bind_runtime_containers({_MANIFEST_READ_CACHE_SLOT: bound}):
        yield bound
