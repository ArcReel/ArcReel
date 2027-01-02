"""Filesystem-backed project artifact manifest storage and safe artifact inspection."""

import contextlib
import ctypes
import ctypes.wintypes as wintypes
import errno
import os
import secrets
import stat
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import BinaryIO, cast

import portalocker

from lib.artifacts.legacy_history_index import LegacyHistoryIndex
from lib.artifacts.manifest_read_cache import (
    MANIFEST_SETTLED_AGE_NS,
    ManifestCacheSlot,
    ManifestFileIdentity,
    ParsedManifest,
    get_manifest_read_cache,
)
from lib.artifacts.manifest_types import (
    LOCK_FILENAME,
    LOCK_TIMEOUT_SECONDS,
    MANIFEST_FILENAME,
    O_NOFOLLOW,
    ArtifactBlocker,
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactManifestSnapshot,
    ArtifactObservation,
    ArtifactRegistrationError,
    RuntimeFileReplacedError,
    assert_unique_artifact_paths,
    encode_optional_entries,
    encode_target_entries,
    normalize_artifact_path,
    parse_manifest,
    same_entry_records,
    serialize_manifest,
)
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.infra.content_digest import cached_file_digest, digest_stream, remember_file_digest
from lib.infra.project_write_journal import has_sqlite_history, track_write
from lib.material.work_files import (
    absent_work_file_digest,
    batch_remote_work_file_digests,
    invalidate_batch_remote_work_file_digests,
)


def _binary_open_flag() -> int:
    """文件 fd 一律按二进制打开的标志位；POSIX 无此标志，取 0。

    Windows 的 C 运行时缺省文本模式会折叠 CRLF、遇 0x1A 停读，经 fd 算出的内容摘要会与
    按字节读同一文件的摘要不一致。
    """

    return getattr(os, "O_BINARY", 0)


MANIFEST_OPEN_RACE_RETRIES = 3
"""Extra lock-free open attempts when a writer replaces the Manifest between identity checks."""

MANIFEST_REPLACE_RETRY_DELAYS_SECONDS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.4)
"""Waits between Manifest replace or removal attempts refused with ``PermissionError``."""


def _retry_while_held_open(operation: Callable[[], None], sleep: Callable[[float], None]) -> None:
    """Run one Manifest replace or removal, retrying briefly while the target is held open.

    Readers open the Manifest without the lock.  On Windows a reader's open
    handle (opened without delete sharing) makes replacing or removing the file
    fail with a sharing violation, surfaced as ``PermissionError``, until the
    reader closes it a moment later.  Exhausted retries re-raise the last error.
    """

    for delay in MANIFEST_REPLACE_RETRY_DELAYS_SECONDS:
        try:
            operation()
            return
        except PermissionError:
            sleep(delay)
    operation()


_SCANDIR_SUPPORTS_FD = os.scandir in os.supports_fd
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


class _ScandirFallbackSentinel:
    """Marker for a directory entry that must fall back to direct ``openat`` inspection."""


_SCANDIR_FALLBACK = _ScandirFallbackSentinel()


@dataclass(slots=True)
class _DirSnapshot:
    """Point-in-time confined ``os.scandir`` metadata snapshot for one open directory fd."""

    entries: dict[str, os.stat_result | _ScandirFallbackSentinel]
    folded_names: frozenset[str] | None = None


@dataclass(slots=True)
class _BatchInspectContext:
    """Per-batch confined POSIX directory descriptors and point-in-time scandir snapshots."""

    dir_fds: dict[tuple[str, ...], int | None]
    dir_snapshots: dict[tuple[str, ...], _DirSnapshot | None]
    scandir_enabled: bool
    euid: int | None
    effective_gids: frozenset[int] | None = None

    def resolve_effective_gids(self) -> frozenset[int] | None:
        """Lazily fetch effective + supplementary GIDs (avoiding macOS ``getgroups`` when owner matches)."""
        if self.effective_gids is None:
            self.effective_gids = _current_posix_gids()
        return self.effective_gids

    def close(self) -> None:
        self.dir_snapshots.clear()
        for fd in self.dir_fds.values():
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
        self.dir_fds.clear()

    def invalidate_snapshots(self) -> None:
        """Drop cached directory snapshots and negative parent lookups after a write boundary."""
        self.dir_snapshots.clear()
        missing_parents = [parts for parts, fd in self.dir_fds.items() if fd is None]
        for parts in missing_parents:
            del self.dir_fds[parts]


def _current_posix_euid() -> int | None:
    """Return effective UID on POSIX, or ``None`` when unavailable."""
    if sys.platform == "win32":
        return None
    try:
        return os.geteuid()
    except AttributeError, OSError:
        return None


def _current_posix_gids() -> frozenset[int] | None:
    """Return effective + supplementary GIDs on POSIX, or ``None`` when unavailable."""
    if sys.platform == "win32":
        return None
    try:
        return frozenset(os.getgroups()) | {os.getegid()}
    except AttributeError, OSError:
        return None


def _posix_stat_proven_readable(
    file_stat: os.stat_result,
    euid: int | None,
    effective_gids: frozenset[int] | Callable[[], frozenset[int] | None] | None,
) -> bool:
    """Return ``True`` only when POSIX mode bits prove the current non-root user can read the file.

    Falls back (returns ``False``) for ``euid == 0`` (where POSIX mode bits do not govern
    readability reliably, e.g. dropped container capabilities or immutable flags) and whenever
    the applicable owner/group/other read bit is not set.
    """
    if euid is None or euid == 0:
        return False
    mode = file_stat.st_mode
    if file_stat.st_uid == euid:
        return bool(mode & stat.S_IRUSR)
    gids = effective_gids if effective_gids is None or isinstance(effective_gids, frozenset) else effective_gids()
    if gids is None:
        return False
    if file_stat.st_gid in gids:
        return bool(mode & stat.S_IRGRP)
    return bool(mode & stat.S_IROTH)


def _fold_entry_name(name: str) -> str:
    if name.isascii():
        return name.casefold()
    return unicodedata.normalize("NFC", name).casefold()


def _has_folded_alias(snapshot: _DirSnapshot, filename: str) -> bool:
    """Check whether a directory snapshot contains a case/Unicode-folded alias for ``filename``.

    On case-insensitive or Unicode-normalizing filesystems (e.g. macOS APFS/HFS+ or bind mounts),
    a miss by exact name may still resolve via ``openat``; falling back preserves kernel semantics.
    """
    if snapshot.folded_names is None:
        snapshot.folded_names = frozenset(_fold_entry_name(name) for name in snapshot.entries)
    return _fold_entry_name(filename) in snapshot.folded_names


def _scan_confined_directory_fd(parent_fd: int) -> _DirSnapshot | None:
    """Populate a confined ``os.scandir`` metadata snapshot from an already-opened directory fd.

    Python's ``os.scandir(fd)`` duplicates ``fd`` internally for ``fdopendir`` and closes its
    duplicate on exit without taking ownership of ``parent_fd``.  Non-regular entries
    (symlinks, directories, FIFOs, special files) and entries whose ``stat`` fails are recorded
    as fallback sentinels so direct ``openat`` produces byte-identical blocker codes and messages.
    """
    with contextlib.suppress(OSError):
        os.lseek(parent_fd, 0, os.SEEK_SET)
    entries: dict[str, os.stat_result | _ScandirFallbackSentinel] = {}
    try:
        with os.scandir(parent_fd) as scandir_it:
            for entry in scandir_it:
                try:
                    if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                        entries[entry.name] = _SCANDIR_FALLBACK
                        continue
                    entries[entry.name] = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError:
                    entries[entry.name] = _SCANDIR_FALLBACK
    except OSError:
        return None
    return _DirSnapshot(entries=entries)


class ProjectArtifactManifestAdapter:
    """Safe project-directory adapter backed by a versioned JSON manifest."""

    def __init__(
        self,
        project_dir: Path,
        *,
        nofollow_supported: bool = True,
        legacy_history: LegacyHistoryIndex | None = None,
        clock_ns: Callable[[], int] = time.time_ns,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._legacy_history = legacy_history
        self._nofollow_supported = nofollow_supported
        self._clock_ns = clock_ns
        self._sleep = sleep
        root_fd: int | None = None
        windows_handle: int | None = None
        try:
            initial_stat = project_dir.stat(follow_symlinks=False)
            if _is_linkish(project_dir):
                raise ArtifactManifestError(f"project directory is a symlink or junction: {project_dir}")
            if not stat.S_ISDIR(initial_stat.st_mode):
                raise ArtifactManifestError(f"project path is not a directory: {project_dir}")
            initial_identity = (initial_stat.st_dev, initial_stat.st_ino)
            opened_identity: tuple[int, int] | None = None
            if os.name == "posix":
                root_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | self._nofollow_flag
                root_fd = os.open(project_dir, root_flags)
                opened_stat = os.fstat(root_fd)
                opened_identity = (opened_stat.st_dev, opened_stat.st_ino)
            elif os.name == "nt":
                windows_handle = _open_windows_directory_handle(project_dir)
            resolved = project_dir.resolve(strict=True)
            current_stat = project_dir.stat(follow_symlinks=False)
            resolved_stat = resolved.stat(follow_symlinks=False)
        except OSError as exc:
            raise ArtifactManifestError(f"project directory is unavailable: {project_dir}") from exc
        finally:
            if root_fd is not None:
                os.close(root_fd)
            if windows_handle is not None:
                _close_windows_handle(windows_handle)
        current_identity = (current_stat.st_dev, current_stat.st_ino)
        resolved_identity = (resolved_stat.st_dev, resolved_stat.st_ino)
        if (
            _is_linkish(project_dir)
            or not stat.S_ISDIR(current_stat.st_mode)
            or not stat.S_ISDIR(resolved_stat.st_mode)
            or current_identity != initial_identity
            or resolved_identity != initial_identity
            or (opened_identity is not None and opened_identity != initial_identity)
        ):
            raise ArtifactManifestError(f"project directory changed during adapter initialization: {project_dir}")
        self._project_dir = resolved
        self._project_identity = initial_identity
        self._batch_context: _BatchInspectContext | None = None

    @contextlib.contextmanager
    def batch_inspect(self) -> Generator[None]:
        """在单次只读快照内复用 POSIX ``O_NOFOLLOW`` 目录描述符、目录元数据快照、SQLite 只读连接与远端工作文件摘要表。

        每个目录描述符均从已核验身份的项目根以 ``O_NOFOLLOW | O_DIRECTORY`` 打开，
        保持对项目根的约束；presence-only 检查在支持 ``os.scandir(fd)`` 且能证明当前非 root 用户可读时
        复用受约束目录描述符上的单次 ``os.scandir`` 元数据快照，遇到符号链接、非普通文件、权限不足、
        root 用户、大小写/Unicode 别名或 ``scandir`` 异常时一律回退到直接 ``openat(O_NOFOLLOW)`` 路径。
        不支持 ``O_NOFOLLOW`` 或非 POSIX 平台自动回退为逐件路径，但仍共享 SQLite 只读连接与远端工作文件摘要缓存。
        """
        with (
            SQLiteHistory(self._project_dir).read_session(),
            batch_remote_work_file_digests(self._project_dir, history=self._legacy_history),
        ):
            if os.name != "posix" or not self._nofollow_flag or self._batch_context is not None:
                yield
                return
            directory_flags = os.O_RDONLY | _O_DIRECTORY | self._nofollow_flag
            try:
                root_fd = os.open(self._project_dir, directory_flags)
            except OSError:
                yield
                return
            try:
                self._assert_open_project_root_identity(root_fd)
            except ArtifactManifestError:
                with contextlib.suppress(OSError):
                    os.close(root_fd)
                yield
                return
            except BaseException:
                with contextlib.suppress(OSError):
                    os.close(root_fd)
                raise
            scandir_enabled = _SCANDIR_SUPPORTS_FD
            euid: int | None = None
            if scandir_enabled:
                euid = _current_posix_euid()
                if euid is None or euid == 0:
                    scandir_enabled = False
            batch = _BatchInspectContext(
                dir_fds={(): root_fd},
                dir_snapshots={},
                scandir_enabled=scandir_enabled,
                euid=euid,
            )
            self._batch_context = batch
            try:
                yield
            finally:
                self._batch_context = None
                batch.close()

    def _resolve_batch_parent_fd(
        self,
        batch: _BatchInspectContext,
        normalized: str,
        parent_parts: tuple[str, ...],
        directory_flags: int,
    ) -> tuple[int | None, ArtifactObservation | None]:
        dir_fds = batch.dir_fds
        if parent_parts in dir_fds:
            fd = dir_fds[parent_parts]
            if fd is None:
                return None, ArtifactObservation(artifact_path=normalized, present=False)
            return fd, None
        current_fd = dir_fds[()]
        assert current_fd is not None
        prefix: tuple[str, ...] = ()
        for part in parent_parts:
            prefix = (*prefix, part)
            if prefix in dir_fds:
                cached = dir_fds[prefix]
                if cached is None:
                    dir_fds[parent_parts] = None
                    return None, ArtifactObservation(artifact_path=normalized, present=False)
                current_fd = cached
                continue
            try:
                next_fd = os.open(part, directory_flags, dir_fd=current_fd)
            except FileNotFoundError:
                dir_fds[prefix] = None
                dir_fds[parent_parts] = None
                return None, ArtifactObservation(artifact_path=normalized, present=False)
            except OSError as exc:
                return None, self._artifact_blocked(
                    normalized,
                    "artifact_symlink" if exc.errno in {errno.ELOOP, errno.ENOTDIR} else "artifact_unreadable",
                    f"artifact parent cannot be opened safely: {normalized}: {exc}",
                )
            dir_fds[prefix] = next_fd
            current_fd = next_fd
        return current_fd, None

    @staticmethod
    def _get_batch_dir_snapshot(
        batch: _BatchInspectContext,
        parent_parts: tuple[str, ...],
        parent_fd: int,
    ) -> _DirSnapshot | None:
        if not batch.scandir_enabled:
            return None
        if parent_parts in batch.dir_snapshots:
            return batch.dir_snapshots[parent_parts]
        snapshot = _scan_confined_directory_fd(parent_fd)
        batch.dir_snapshots[parent_parts] = snapshot
        return snapshot

    def _try_batch_scandir_inspect(
        self,
        batch: _BatchInspectContext,
        normalized: str,
        parent_parts: tuple[str, ...],
        parent_fd: int,
        filename: str,
    ) -> ArtifactObservation | None:
        """Fast presence-only inspection via confined ``os.scandir(parent_fd)`` metadata snapshot.

        Returns an ``ArtifactObservation`` when the target is proven absent or proven to be a
        readable regular file; returns ``None`` to fall back to the direct ``openat(O_NOFOLLOW)``
        path for symlinks, non-regular files, unreadable/ambiguous permission modes, root users,
        case/Unicode aliases, or scandir failures.
        """
        snapshot = self._get_batch_dir_snapshot(batch, parent_parts, parent_fd)
        if snapshot is None:
            return None
        entry = snapshot.entries.get(filename)
        if entry is None:
            if _has_folded_alias(snapshot, filename):
                return None
            return ArtifactObservation(artifact_path=normalized, present=False)
        if isinstance(entry, _ScandirFallbackSentinel):
            return None
        if not stat.S_ISREG(entry.st_mode) or entry.st_size < 0:
            return None
        if not _posix_stat_proven_readable(entry, batch.euid, batch.resolve_effective_gids):
            return None
        return ArtifactObservation(
            artifact_path=normalized,
            present=True,
            file_stat=entry,
        )

    @property
    def _nofollow_flag(self) -> int:
        """`O_NOFOLLOW` 的实际取值：不支持（平台缺失或注入声明不支持）时为 0，回退到身份校验路径。"""
        return O_NOFOLLOW if self._nofollow_supported else 0

    def inspect_artifact(self, artifact_path: str) -> ArtifactObservation:
        return self._inspect_artifact(artifact_path, include_content_digest=False)

    def inspect_artifact_content(
        self,
        artifact_path: str,
        *,
        chunk_observer: Callable[[bytes], None] | None = None,
    ) -> ArtifactObservation:
        """Inspect and hash one artifact through the same confined file handle.

        ``chunk_observer`` sees every chunk as it is hashed, so callers can derive
        a second digest from the same read without buffering the artifact.
        """

        return self._inspect_artifact(artifact_path, include_content_digest=True, chunk_observer=chunk_observer)

    def inspect_artifact_snapshot(self, artifact_path: str) -> ArtifactObservation:
        """Read and hash one artifact from the same confined file descriptor."""

        return self._inspect_artifact(
            artifact_path,
            include_content_digest=True,
            include_content_bytes=True,
        )

    def _inspect_artifact(
        self,
        artifact_path: str,
        *,
        include_content_digest: bool,
        include_content_bytes: bool = False,
        chunk_observer: Callable[[bytes], None] | None = None,
    ) -> ArtifactObservation:
        try:
            normalized = normalize_artifact_path(artifact_path)
        except ValueError as exc:
            blocker = ArtifactBlocker(code="artifact_path_invalid", path=str(artifact_path), detail=str(exc))
            return ArtifactObservation(artifact_path=str(artifact_path), present=False, blocker=blocker)
        inspect = self._inspect_artifact_posix if os.name == "posix" else self._inspect_artifact_portable
        observation = inspect(
            normalized,
            include_content_digest=include_content_digest,
            include_content_bytes=include_content_bytes,
            chunk_observer=chunk_observer,
        )
        if observation.present or observation.blocker is not None or include_content_bytes or chunk_observer:
            return observation
        return self._absent_work_file(normalized, include_content_digest=include_content_digest) or observation

    def _absent_work_file(self, normalized: str, *, include_content_digest: bool) -> ArtifactObservation | None:
        """缓存已清理的远端内容版本工作文件：正式素材仍在对象存储，按版本记录的摘要视为在场。

        需要实际字节的读取方先经 ``lib.material.work_files.local_work_files`` 取回；这里只回答在场与内容身份。
        没有 stat：图片类产物不记内容事实。
        """
        digest = absent_work_file_digest(self._project_dir, normalized, history=self._legacy_history)
        if digest is None:
            return None
        return ArtifactObservation(
            artifact_path=normalized,
            present=True,
            content_digest=digest if include_content_digest else None,
        )

    def _read_open_artifact(
        self,
        normalized: str,
        fd: int,
        opened_stat: os.stat_result,
        *,
        include_content_digest: bool,
        include_content_bytes: bool,
        chunk_observer: Callable[[bytes], None] | None = None,
    ) -> tuple[str | None, bytes | None, ArtifactObservation | None]:
        if not include_content_digest:
            os.read(fd, 1)
            return None, None, None

        reusable = chunk_observer is None and not include_content_bytes
        if reusable and (cached := cached_file_digest(opened_stat)) is not None:
            return cached, None, None

        def _read(size: int) -> bytes:
            chunk = os.read(fd, size)
            if chunk_observer is not None and chunk:
                chunk_observer(chunk)
            return chunk

        hexdigest, _size, content = digest_stream(_read, collect_content=include_content_bytes)
        completed_stat = os.fstat(fd)
        opened_version = (opened_stat.st_size, opened_stat.st_mtime_ns, opened_stat.st_ctime_ns)
        completed_version = (completed_stat.st_size, completed_stat.st_mtime_ns, completed_stat.st_ctime_ns)
        if completed_version != opened_version:
            return (
                None,
                None,
                self._artifact_blocked(
                    normalized,
                    "artifact_unreadable",
                    f"artifact changed while its content digest was being read: {normalized}",
                ),
            )
        if reusable:
            remember_file_digest(opened_stat, hexdigest)
        return hexdigest, content, None

    def _inspect_artifact_posix(
        self,
        normalized: str,
        *,
        include_content_digest: bool = False,
        include_content_bytes: bool = False,
        chunk_observer: Callable[[bytes], None] | None = None,
    ) -> ArtifactObservation:
        parts = tuple(normalized.split("/"))
        directory_flags = os.O_RDONLY | _O_DIRECTORY | self._nofollow_flag
        batch = self._batch_context
        parent_parts = parts[:-1]
        filename = parts[-1]
        if batch is not None and self._nofollow_flag:
            parent_fd, parent_result = self._resolve_batch_parent_fd(batch, normalized, parent_parts, directory_flags)
            if parent_result is not None:
                return parent_result
            assert parent_fd is not None
            if not include_content_digest and not include_content_bytes and chunk_observer is None:
                fast_observation = self._try_batch_scandir_inspect(batch, normalized, parent_parts, parent_fd, filename)
                if fast_observation is not None:
                    return fast_observation
        else:
            parent_fd = None
        file_flags = os.O_RDONLY | self._nofollow_flag | _O_NONBLOCK | _binary_open_flag()
        with contextlib.ExitStack() as stack:
            if parent_fd is not None:
                directory_fd = parent_fd
                cursor = self._project_dir.joinpath(*parent_parts) if parent_parts else self._project_dir
            else:
                if not self._nofollow_flag and _is_linkish(self._project_dir):
                    return self._artifact_blocked(
                        normalized,
                        "artifact_symlink",
                        f"project directory is a symlink or junction: {self._project_dir}",
                    )
                try:
                    root_fd = os.open(self._project_dir, directory_flags)
                except OSError as exc:
                    return self._artifact_blocked(
                        normalized,
                        "artifact_unreadable",
                        f"project directory is unreadable: {exc}",
                    )
                stack.callback(os.close, root_fd)
                try:
                    self._assert_open_project_root_identity(root_fd)
                except ArtifactManifestError as exc:
                    return self._artifact_blocked(normalized, "artifact_unreadable", str(exc))
                directory_fd = root_fd
                cursor = self._project_dir
                for part in parts[:-1]:
                    cursor /= part
                    expected_parent_identity: tuple[int, int] | None = None
                    if not self._nofollow_flag and _is_linkish(cursor):
                        return self._artifact_blocked(
                            normalized,
                            "artifact_symlink",
                            f"artifact path contains a symlink or junction: {normalized}",
                        )
                    if not self._nofollow_flag:
                        try:
                            parent_stat = cursor.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            return ArtifactObservation(artifact_path=normalized, present=False)
                        except OSError as exc:
                            return self._artifact_blocked(
                                normalized,
                                "artifact_unreadable",
                                f"artifact parent cannot be inspected safely: {normalized}: {exc}",
                            )
                        expected_parent_identity = (parent_stat.st_dev, parent_stat.st_ino)
                    try:
                        next_fd = os.open(part, directory_flags, dir_fd=directory_fd)
                    except FileNotFoundError:
                        return ArtifactObservation(artifact_path=normalized, present=False)
                    except OSError as exc:
                        return self._artifact_blocked(
                            normalized,
                            "artifact_symlink" if exc.errno in {errno.ELOOP, errno.ENOTDIR} else "artifact_unreadable",
                            f"artifact parent cannot be opened safely: {normalized}: {exc}",
                        )
                    stack.callback(os.close, next_fd)
                    if expected_parent_identity is not None:
                        try:
                            opened_parent_stat = os.fstat(next_fd)
                            current_parent_stat = cursor.stat(follow_symlinks=False)
                        except OSError as exc:
                            return self._artifact_blocked(
                                normalized,
                                "artifact_unreadable",
                                f"artifact parent changed while it was being opened: {normalized}: {exc}",
                            )
                        if (
                            _is_linkish(cursor)
                            or not stat.S_ISDIR(opened_parent_stat.st_mode)
                            or (opened_parent_stat.st_dev, opened_parent_stat.st_ino) != expected_parent_identity
                            or (current_parent_stat.st_dev, current_parent_stat.st_ino) != expected_parent_identity
                        ):
                            return self._artifact_blocked(
                                normalized,
                                "artifact_symlink",
                                f"artifact parent changed while it was being opened: {normalized}",
                            )
                    directory_fd = next_fd
            final_path = cursor / parts[-1]
            expected_file_identity: tuple[int, int] | None = None
            if not self._nofollow_flag and _is_linkish(final_path):
                return self._artifact_blocked(
                    normalized,
                    "artifact_symlink",
                    f"artifact path contains a symlink or junction: {normalized}",
                )
            if not self._nofollow_flag:
                try:
                    file_stat = final_path.stat(follow_symlinks=False)
                except FileNotFoundError:
                    return ArtifactObservation(artifact_path=normalized, present=False)
                except OSError as exc:
                    return self._artifact_blocked(
                        normalized,
                        "artifact_unreadable",
                        f"artifact cannot be inspected safely: {normalized}: {exc}",
                    )
                expected_file_identity = (file_stat.st_dev, file_stat.st_ino)
            try:
                fd = os.open(parts[-1], file_flags, dir_fd=directory_fd)
            except FileNotFoundError:
                return ArtifactObservation(artifact_path=normalized, present=False)
            except OSError as exc:
                return self._artifact_blocked(
                    normalized,
                    "artifact_symlink" if exc.errno == errno.ELOOP else "artifact_unreadable",
                    f"artifact cannot be opened safely: {normalized}: {exc}",
                )
            stack.callback(os.close, fd)
            try:
                opened_file_stat = os.fstat(fd)
                if not stat.S_ISREG(opened_file_stat.st_mode):
                    return self._artifact_blocked(
                        normalized,
                        "artifact_not_regular_file",
                        f"artifact path is not a regular file: {normalized}",
                    )
                content_digest, content_bytes, content_blocker = self._read_open_artifact(
                    normalized,
                    fd,
                    opened_file_stat,
                    include_content_digest=include_content_digest,
                    include_content_bytes=include_content_bytes,
                    chunk_observer=chunk_observer,
                )
                if content_blocker is not None:
                    return content_blocker
                current_file_stat = os.stat(parts[-1], dir_fd=directory_fd, follow_symlinks=False)
                opened_identity = (opened_file_stat.st_dev, opened_file_stat.st_ino)
                if (
                    stat.S_ISLNK(current_file_stat.st_mode)
                    or (current_file_stat.st_dev, current_file_stat.st_ino) != opened_identity
                    or (expected_file_identity is not None and opened_identity != expected_file_identity)
                ):
                    return self._artifact_blocked(
                        normalized,
                        "artifact_symlink",
                        f"artifact changed while it was being opened: {normalized}",
                    )
            except OSError as exc:
                return self._artifact_blocked(
                    normalized,
                    "artifact_unreadable",
                    f"artifact is unreadable: {normalized}: {exc}",
                )
        return ArtifactObservation(
            artifact_path=normalized,
            present=True,
            content_digest=content_digest,
            content_bytes=content_bytes,
            file_stat=opened_file_stat,
        )

    def _inspect_artifact_portable(
        self,
        normalized: str,
        *,
        include_content_digest: bool = False,
        include_content_bytes: bool = False,
        chunk_observer: Callable[[bytes], None] | None = None,
    ) -> ArtifactObservation:
        if _is_linkish(self._project_dir):
            return self._artifact_blocked(
                normalized,
                "artifact_symlink",
                f"project directory is a symlink or junction: {self._project_dir}",
            )
        try:
            with self._guard_portable_project_root():
                return self._inspect_artifact_portable_guarded(
                    normalized,
                    include_content_digest=include_content_digest,
                    include_content_bytes=include_content_bytes,
                    chunk_observer=chunk_observer,
                )
        except ArtifactManifestError as exc:
            return self._artifact_blocked(normalized, "artifact_unreadable", str(exc))

    def _inspect_artifact_portable_guarded(
        self,
        normalized: str,
        *,
        include_content_digest: bool = False,
        include_content_bytes: bool = False,
        chunk_observer: Callable[[bytes], None] | None = None,
    ) -> ArtifactObservation:
        path = self._project_dir.joinpath(*PurePosixPath(normalized).parts)
        cursor = self._project_dir
        checked_components: list[tuple[Path, tuple[int, int], int]] = []
        for part in PurePosixPath(normalized).parts:
            cursor = cursor / part
            if _is_linkish(cursor):
                return self._artifact_blocked(
                    normalized,
                    "artifact_symlink",
                    f"artifact path contains a symlink or junction: {normalized}",
                )
            try:
                component_stat = cursor.stat(follow_symlinks=False)
            except FileNotFoundError:
                return ArtifactObservation(artifact_path=normalized, present=False)
            except OSError as exc:
                return self._artifact_blocked(
                    normalized,
                    "artifact_unreadable",
                    f"artifact path cannot be inspected safely: {normalized}: {exc}",
                )
            checked_components.append((cursor, (component_stat.st_dev, component_stat.st_ino), component_stat.st_mode))
        if not stat.S_ISREG(checked_components[-1][2]):
            return self._artifact_blocked(
                normalized,
                "artifact_not_regular_file",
                f"artifact path is not a regular file: {normalized}",
            )
        flags = os.O_RDONLY | self._nofollow_flag | _binary_open_flag()
        try:
            fd = os.open(path, flags)
            try:
                opened_stat = os.fstat(fd)
                if not stat.S_ISREG(opened_stat.st_mode):
                    return self._artifact_blocked(
                        normalized,
                        "artifact_not_regular_file",
                        f"artifact path is not a regular file: {normalized}",
                    )
                content_digest, content_bytes, content_blocker = self._read_open_artifact(
                    normalized,
                    fd,
                    opened_stat,
                    include_content_digest=include_content_digest,
                    include_content_bytes=include_content_bytes,
                    chunk_observer=chunk_observer,
                )
                if content_blocker is not None:
                    return content_blocker
                if (opened_stat.st_dev, opened_stat.st_ino) != checked_components[-1][1]:
                    return self._artifact_blocked(
                        normalized,
                        "artifact_symlink",
                        f"artifact path changed while it was being inspected: {normalized}",
                    )
                for checked_path, expected_identity, _ in checked_components:
                    if _is_linkish(checked_path):
                        return self._artifact_blocked(
                            normalized,
                            "artifact_symlink",
                            f"artifact path contains a symlink or junction: {normalized}",
                        )
                    current_stat = checked_path.stat(follow_symlinks=False)
                    if (current_stat.st_dev, current_stat.st_ino) != expected_identity:
                        return self._artifact_blocked(
                            normalized,
                            "artifact_symlink",
                            f"artifact path changed while it was being inspected: {normalized}",
                        )
            finally:
                os.close(fd)
        except OSError as exc:
            return self._artifact_blocked(
                normalized,
                "artifact_unreadable",
                f"artifact is unreadable: {normalized}: {exc}",
            )
        return ArtifactObservation(
            artifact_path=normalized,
            present=True,
            content_digest=content_digest,
            content_bytes=content_bytes,
            file_stat=opened_stat,
        )

    @staticmethod
    def _artifact_blocked(normalized: str, code: str, detail: str) -> ArtifactObservation:
        return ArtifactObservation(
            artifact_path=normalized,
            present=False,
            blocker=ArtifactBlocker(code=code, path=normalized, detail=detail),
        )

    def get_entry(self, key: ArtifactKey) -> ArtifactManifestEntry | None:
        read = self._load_readonly()
        return None if read is None else read[0].entries.get(key.encode())

    def snapshot_entries(self) -> Mapping[ArtifactKey, ArtifactManifestEntry]:
        read = self._load_readonly()
        return {} if read is None else dict(read[0].decoded())

    def read_snapshot(self) -> ArtifactManifestSnapshot:
        """Read one complete Manifest version for a whole request's comparisons."""

        read = self._load_readonly()
        if read is None:
            return ArtifactManifestSnapshot(entries=MappingProxyType({}), file_stat=None)
        return ArtifactManifestSnapshot(entries=read[0].decoded(), file_stat=read[1])

    def _load_readonly(self) -> tuple[ParsedManifest, os.stat_result] | None:
        """Read one complete Manifest version without the lock or any runtime state.

        Every writer publishes a whole Manifest through temp file, fsync and atomic
        replace, so one descriptor always reads one complete version.  Readers
        therefore never wait on, or time out behind, a writer holding the lock.
        A tampered lock file (symlink, junction, FIFO) still refuses the read.
        """

        with self._opened_project_root() as root_fd:
            self._runtime_file_identity(self._project_dir / LOCK_FILENAME, "manifest lock")
            return self._load_cached(root_fd)

    def put_entry(self, key: ArtifactKey, entry: ArtifactManifestEntry) -> bool:
        with self._locked() as root_fd:
            entries, original_bytes = self._load_unlocked(root_fd)
            encoded = key.encode()
            current = entries.get(encoded)
            cache = get_manifest_read_cache()
            if (
                current is not None
                and original_bytes is not None
                and cache.is_canonical_bytes(self._project_identity, original_bytes)
                and same_entry_records({encoded: current}, {encoded: entry})
            ):
                return False
            entries[encoded] = entry
            new_bytes = serialize_manifest(entries)
            if original_bytes == new_bytes:
                cache.mark_canonical_bytes(self._project_identity, new_bytes)
                return False
            self._atomic_replace(new_bytes, root_fd)
            cache.mark_canonical_bytes(self._project_identity, new_bytes)
            return True

    def repair_path_conflicted_entries_atomically(
        self,
        repair: Callable[
            [Mapping[ArtifactKey, ArtifactManifestEntry]],
            Mapping[ArtifactKey, ArtifactManifestEntry],
        ],
    ) -> bool:
        """Repair only duplicate path ownership while holding the Manifest lock.

        The recovery view retains every other schema check. General reads stay
        strict, and the transformed whole snapshot must satisfy normal write
        invariants before one atomic replacement.
        """

        with self._locked() as root_fd:
            current, _original_bytes = self._load_unlocked(root_fd, validate_path_ownership=False)
            try:
                assert_unique_artifact_paths(current)
            except ArtifactManifestError:
                pass
            else:
                raise ArtifactManifestError("artifact manifest became readable during recovery; retry the operation")
            decoded = {ArtifactKey.decode(encoded): entry for encoded, entry in current.items()}
            replacement = encode_target_entries(repair(decoded))
            new_bytes = serialize_manifest(replacement)
            self._atomic_replace(new_bytes, root_fd)
            return True

    def delete_entry(self, key: ArtifactKey) -> bool:
        with self._locked() as root_fd:
            entries, _ = self._load_unlocked(root_fd)
            if entries.pop(key.encode(), None) is None:
                return False
            if not entries:
                self._remove_manifest_unlocked(root_fd)
                return True
            self._atomic_replace(serialize_manifest(entries), root_fd)
            return True

    def replace_entries_if_matches_atomically(
        self,
        *,
        expected: Mapping[ArtifactKey, ArtifactManifestEntry | None],
        replacements: Mapping[ArtifactKey, ArtifactManifestEntry | None],
    ) -> bool:
        """Compare-and-swap claims while preserving unrelated Manifest entries."""

        encoded_expected = encode_optional_entries(expected)
        encoded_replacements = encode_optional_entries(replacements)
        with self._locked() as root_fd:
            entries, original_bytes = self._load_unlocked(root_fd)
            if any(entries.get(key) != entry for key, entry in encoded_expected.items()):
                return False
            for key, entry in encoded_replacements.items():
                if entry is None:
                    entries.pop(key, None)
                else:
                    entries[key] = entry
            if not entries:
                self._remove_manifest_unlocked(root_fd)
                return original_bytes is not None
            new_bytes = serialize_manifest(entries)
            if original_bytes == new_bytes:
                return False
            self._atomic_replace(new_bytes, root_fd)
            return True

    def replace_snapshot_if_matches_atomically(
        self,
        *,
        expected: Mapping[ArtifactKey, ArtifactManifestEntry],
        replacement: Mapping[ArtifactKey, ArtifactManifestEntry],
    ) -> bool:
        """Compare and replace the complete Manifest state under one lock."""

        encoded_expected = encode_target_entries(expected)
        encoded_replacement = encode_target_entries(replacement)
        new_bytes = serialize_manifest(encoded_replacement)
        with self._locked() as root_fd:
            current, _ = self._load_unlocked(root_fd)
            if current != encoded_expected:
                return False
            if same_entry_records(current, encoded_replacement):
                return True
            if not encoded_replacement:
                self._remove_manifest_unlocked(root_fd)
                return True
            self._atomic_replace(new_bytes, root_fd)
            return True

    def replace_entries_atomically(
        self,
        entries: Mapping[ArtifactKey, ArtifactManifestEntry],
    ) -> bool:
        """Replace the entire manifest through one lock and one atomic rename.

        Activation plans are complete target states.  Persisting them entry by
        entry would expose a partly activated project after interruption, so the
        storage boundary accepts and serializes the full set at once.
        """

        encoded = encode_target_entries(entries)
        new_bytes = serialize_manifest(encoded)
        with self._locked() as root_fd:
            # An enclosing read batch may have observed remote versions or directory snapshots before we acquired the lock.
            invalidate_batch_remote_work_file_digests(self._project_dir)
            enclosing_batch = self._batch_context
            self._batch_context = None
            try:
                with self.batch_inspect():
                    for entry in encoded.values():
                        observation = self.inspect_artifact(entry.artifact_path)
                        if observation.blocker is not None:
                            raise ArtifactRegistrationError(observation.blocker.detail)
                        if not observation.present:
                            raise ArtifactRegistrationError(f"artifact is not present: {entry.artifact_path}")
            finally:
                if enclosing_batch is not None:
                    enclosing_batch.invalidate_snapshots()
                self._batch_context = enclosing_batch
            _current, original_bytes = self._load_unlocked(root_fd)
            if original_bytes == new_bytes:
                return False
            self._atomic_replace(new_bytes, root_fd)
            return True

    @contextmanager
    def _opened_project_root(self) -> Generator[int | None]:
        """Yield an identity-checked project root descriptor (POSIX) or ``None`` inside the portable guard."""

        if os.name != "posix":
            with self._guard_portable_project_root():
                yield None
            return
        root_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | self._nofollow_flag
        if not self._nofollow_flag and _is_linkish(self._project_dir):
            raise ArtifactManifestError(f"project directory is a symlink or junction: {self._project_dir}")
        try:
            root_fd = os.open(self._project_dir, root_flags)
        except OSError as exc:
            raise ArtifactManifestError(
                f"project directory cannot be opened safely: {self._project_dir}: {exc}"
            ) from exc
        try:
            self._assert_open_project_root_identity(root_fd)
            yield root_fd
        finally:
            os.close(root_fd)

    @contextmanager
    def _locked(self) -> Generator[int | None]:
        from lib.artifacts.formal_write import project_metadata_lock

        project_lock = (
            project_metadata_lock(self._project_dir)
            if has_sqlite_history(self._project_dir)
            else contextlib.nullcontext()
        )
        with project_lock, self._manifest_lock() as root_fd:
            yield root_fd

    @contextmanager
    def _manifest_lock(self) -> Generator[int | None]:
        lock_path = self._project_dir / LOCK_FILENAME
        with self._opened_project_root() as root_fd:
            checked_lock_identity: tuple[int, int] | None = None
            if root_fd is None or not self._nofollow_flag:
                checked_lock_identity = self._runtime_file_identity(lock_path, "manifest lock")
            flags = os.O_WRONLY | self._nofollow_flag | getattr(os, "O_NONBLOCK", 0)
            try:
                if root_fd is not None:
                    try:
                        fd = os.open(LOCK_FILENAME, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=root_fd)
                    except FileExistsError:
                        fd = os.open(LOCK_FILENAME, flags, dir_fd=root_fd)
                else:
                    fd = os.open(lock_path, flags | os.O_CREAT, 0o600)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise ArtifactManifestError(f"manifest lock is a symlink: {lock_path}") from exc
                raise ArtifactManifestError(f"cannot open manifest lock: {lock_path}: {exc}") from exc
            try:
                if root_fd is None or not self._nofollow_flag:
                    self._assert_open_runtime_file_identity(
                        lock_path,
                        fd,
                        checked_lock_identity,
                        "manifest lock",
                    )
                elif not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ArtifactManifestError(f"manifest lock is not a regular file: {lock_path}")
                handle = os.fdopen(fd, "wb")
            except BaseException:
                with contextlib.suppress(OSError):
                    os.close(fd)
                raise
            deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
            try:
                while True:
                    try:
                        portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
                        break
                    except (portalocker.AlreadyLocked, portalocker.LockException) as exc:
                        if time.monotonic() >= deadline:
                            raise ArtifactManifestError(f"timed out acquiring manifest lock: {lock_path}") from exc
                        time.sleep(0.05)
                try:
                    yield root_fd
                finally:
                    portalocker.unlock(handle)
            finally:
                handle.close()

    @contextmanager
    def _guard_portable_project_root(self) -> Generator[None]:
        windows_handle = _open_windows_directory_handle(self._project_dir) if os.name == "nt" else None
        try:
            self._assert_portable_project_root_identity()
            yield
            self._assert_portable_project_root_identity()
        finally:
            if windows_handle is not None:
                _close_windows_handle(windows_handle)

    def _assert_portable_project_root_identity(self) -> None:
        if _is_linkish(self._project_dir):
            raise ArtifactManifestError(f"project directory is a symlink or junction: {self._project_dir}")
        try:
            root_stat = self._project_dir.stat(follow_symlinks=False)
        except OSError as exc:
            raise ArtifactManifestError(f"project directory is unavailable: {self._project_dir}: {exc}") from exc
        if not stat.S_ISDIR(root_stat.st_mode) or (root_stat.st_dev, root_stat.st_ino) != self._project_identity:
            raise ArtifactManifestError(f"project directory changed after adapter initialization: {self._project_dir}")

    def _assert_open_project_root_identity(self, root_fd: int) -> None:
        try:
            root_stat = os.fstat(root_fd)
        except OSError as exc:
            raise ArtifactManifestError(f"opened project directory is unavailable: {self._project_dir}: {exc}") from exc
        if not stat.S_ISDIR(root_stat.st_mode) or (root_stat.st_dev, root_stat.st_ino) != self._project_identity:
            raise ArtifactManifestError(f"project directory changed after adapter initialization: {self._project_dir}")

    @staticmethod
    def _runtime_file_identity(path: Path, label: str) -> tuple[int, int] | None:
        if _is_linkish(path):
            raise ArtifactManifestError(f"{label} is a symlink or junction: {path}")
        try:
            file_stat = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ArtifactManifestError(f"{label} is unavailable: {path}: {exc}") from exc
        if not stat.S_ISREG(file_stat.st_mode):
            raise ArtifactManifestError(f"{label} is not a regular file: {path}")
        return file_stat.st_dev, file_stat.st_ino

    def _assert_open_runtime_file_identity(
        self,
        path: Path,
        fd: int,
        expected_identity: tuple[int, int] | None,
        label: str,
    ) -> None:
        try:
            opened_stat = os.fstat(fd)
        except OSError as exc:
            raise ArtifactManifestError(f"opened {label} is unavailable: {path}: {exc}") from exc
        current_identity = self._runtime_file_identity(path, label)
        opened_identity = (opened_stat.st_dev, opened_stat.st_ino)
        if not stat.S_ISREG(opened_stat.st_mode):
            raise ArtifactManifestError(f"{label} changed while it was being opened: {path}")
        if (
            current_identity is None
            or current_identity != opened_identity
            or (expected_identity is not None and current_identity != expected_identity)
        ):
            raise RuntimeFileReplacedError(f"{label} changed while it was being opened: {path}")

    def _open_manifest(self, root_fd: int | None) -> BinaryIO | None:
        """Open the manifest after the same no-follow and identity checks; ``None`` when absent."""

        path = self._project_dir / MANIFEST_FILENAME
        checked_manifest_identity: tuple[int, int] | None = None
        if root_fd is None or not self._nofollow_flag:
            checked_manifest_identity = self._runtime_file_identity(path, "artifact manifest")
            if checked_manifest_identity is None:
                return None
        flags = os.O_RDONLY | self._nofollow_flag | getattr(os, "O_NONBLOCK", 0) | _binary_open_flag()
        try:
            fd = os.open(MANIFEST_FILENAME, flags, dir_fd=root_fd) if root_fd is not None else os.open(path, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ArtifactManifestError(f"artifact manifest is a symlink: {path}") from exc
            raise ArtifactManifestError(f"cannot open artifact manifest: {path}: {exc}") from exc
        try:
            if root_fd is None or not self._nofollow_flag:
                self._assert_open_runtime_file_identity(
                    path,
                    fd,
                    checked_manifest_identity,
                    "artifact manifest",
                )
            elif not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ArtifactManifestError(f"artifact manifest is not a regular file: {path}")
            return os.fdopen(fd, "rb")
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise

    def _open_manifest_racing_writers(self, root_fd: int | None) -> BinaryIO | None:
        """Open for a lock-free read, retrying when a writer replaces the Manifest mid-open.

        Without ``O_NOFOLLOW`` (Windows) the open is bracketed by identity checks, and a
        writer's atomic replace landing between them looks like a swap.  Each retry
        repeats every check on the file it actually opens.
        """

        for _ in range(MANIFEST_OPEN_RACE_RETRIES):
            try:
                return self._open_manifest(root_fd)
            except RuntimeFileReplacedError:
                continue
        return self._open_manifest(root_fd)

    def _read_open_manifest(self, handle: BinaryIO) -> bytes:
        try:
            return handle.read()
        except OSError as exc:
            raise ArtifactManifestError(
                f"cannot read artifact manifest: {self._project_dir / MANIFEST_FILENAME}: {exc}"
            ) from exc

    def _load_unlocked(
        self,
        root_fd: int | None,
        *,
        validate_path_ownership: bool = True,
    ) -> tuple[dict[str, ArtifactManifestEntry], bytes | None]:
        handle = self._open_manifest(root_fd)
        if handle is None:
            return {}, None
        with handle:
            raw = self._read_open_manifest(handle)
        slot = get_manifest_read_cache().get(self._project_identity)
        if slot is not None and slot.parsed.raw == raw:
            return dict(slot.parsed.entries), raw
        return parse_manifest(raw, validate_path_ownership=validate_path_ownership), raw

    def _load_cached(self, root_fd: int | None) -> tuple[ParsedManifest, os.stat_result] | None:
        """Read-only load that parses each Manifest version once per process.

        Opening and every safety check still happen on each call; the cache key is
        the identity of the descriptor actually opened.  Unsettled files are read in
        full and reuse a parse only on byte equality, and a file whose identity
        changes during the read is never cached.
        """

        handle = self._open_manifest_racing_writers(root_fd)
        if handle is None:
            get_manifest_read_cache().discard(self._project_identity)
            return None
        with handle:
            identity = ManifestFileIdentity.of(self._fstat_open_manifest(handle))
            with get_manifest_read_cache().read_lock(identity) if identity is not None else contextlib.nullcontext():
                return self._read_cached_handle(handle)

    def _read_cached_handle(self, handle: BinaryIO) -> tuple[ParsedManifest, os.stat_result]:
        file_stat = self._fstat_open_manifest(handle)
        identity = ManifestFileIdentity.of(file_stat)
        slot = None if identity is None else get_manifest_read_cache().get(self._project_identity)
        if slot is not None and slot.settled and slot.identity == identity:
            return slot.parsed, file_stat
        raw = self._read_open_manifest(handle)
        file_stat = self._fstat_open_manifest(handle)
        if identity is not None and ManifestFileIdentity.of(file_stat) != identity:
            identity = None
        if slot is not None and slot.parsed.raw == raw:
            parsed = slot.parsed
        else:
            parsed = ParsedManifest(raw, parse_manifest(raw))
        if identity is not None:
            settled = self._clock_ns() - identity.last_change_ns > MANIFEST_SETTLED_AGE_NS
            get_manifest_read_cache().put(self._project_identity, ManifestCacheSlot(identity, settled, parsed))
        return parsed, file_stat

    def _fstat_open_manifest(self, handle: BinaryIO) -> os.stat_result:
        try:
            return os.fstat(handle.fileno())
        except OSError as exc:
            raise ArtifactManifestError(
                f"opened artifact manifest is unavailable: {self._project_dir / MANIFEST_FILENAME}: {exc}"
            ) from exc

    def _remove_manifest_unlocked(self, root_fd: int | None) -> None:
        track_write(self._project_dir / MANIFEST_FILENAME)

        def unlink() -> None:
            if root_fd is None:
                (self._project_dir / MANIFEST_FILENAME).unlink()
            else:
                os.unlink(MANIFEST_FILENAME, dir_fd=root_fd)

        try:
            _retry_while_held_open(unlink, self._sleep)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ArtifactManifestError(f"cannot remove empty artifact manifest: {exc}") from exc

    def _atomic_replace(self, content: bytes, root_fd: int | None) -> None:
        track_write(self._project_dir / MANIFEST_FILENAME)
        if root_fd is None:
            fd, tmp_name = tempfile.mkstemp(
                prefix=f"{MANIFEST_FILENAME}.",
                suffix=".tmp",
                dir=self._project_dir,
            )
        else:
            fd, tmp_name = _create_temporary_file(root_fd, nofollow_flag=self._nofollow_flag)
        try:
            handle = os.fdopen(fd, "wb")
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            with contextlib.suppress(OSError):
                _unlink_temporary_file(tmp_name, root_fd)
            raise
        try:
            with handle:
                if os.name == "posix":
                    os.fchmod(handle.fileno(), 0o600)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            if root_fd is None:
                _retry_while_held_open(lambda: os.replace(tmp_name, self._project_dir / MANIFEST_FILENAME), self._sleep)
            else:
                _retry_while_held_open(
                    lambda: os.replace(tmp_name, MANIFEST_FILENAME, src_dir_fd=root_fd, dst_dir_fd=root_fd),
                    self._sleep,
                )
        except OSError as exc:
            with contextlib.suppress(OSError):
                _unlink_temporary_file(tmp_name, root_fd)
            raise ArtifactManifestError(f"cannot replace artifact manifest: {exc}") from exc
        except BaseException:
            with contextlib.suppress(OSError):
                _unlink_temporary_file(tmp_name, root_fd)
            raise


def _is_linkish(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _open_windows_directory_handle(path: Path) -> int:
    if sys.platform != "win32":
        raise RuntimeError("Windows directory handles are only supported on Windows")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        str(path),
        0,
        0x00000001 | 0x00000002,
        None,
        3,
        0x02000000 | 0x00200000,
        None,
    )
    if handle == wintypes.HANDLE(-1).value:
        error_code = ctypes.get_last_error()
        raise ArtifactManifestError(f"project directory cannot be held safely: {path}: winerror {error_code}")
    return cast(int, handle)


def _close_windows_handle(handle: int) -> None:
    if sys.platform != "win32":
        raise RuntimeError("Windows directory handles are only supported on Windows")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    close_handle(handle)


def _create_temporary_file(root_fd: int, *, nofollow_flag: int) -> tuple[int, str]:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | nofollow_flag
    for _ in range(100):
        tmp_name = f"{MANIFEST_FILENAME}.{secrets.token_hex(8)}.tmp"
        try:
            return os.open(tmp_name, flags, 0o600, dir_fd=root_fd), tmp_name
        except FileExistsError:
            continue
        except OSError as exc:
            raise ArtifactManifestError(f"cannot create temporary artifact manifest: {exc}") from exc
    raise ArtifactManifestError("cannot allocate a unique temporary artifact manifest")


def _unlink_temporary_file(tmp_name: str, root_fd: int | None) -> None:
    if root_fd is None:
        os.unlink(tmp_name)
    else:
        os.unlink(tmp_name, dir_fd=root_fd)
