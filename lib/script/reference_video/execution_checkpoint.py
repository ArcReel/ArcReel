"""Immutable execution facts and task-local provider media for submitted video jobs."""

import asyncio
import contextlib
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar, Literal, Self, cast

from pydantic import BaseModel, ConfigDict

from arcreel_market_core.video_backend_contract import VideoAudioMode
from lib.artifacts.artifact_manifest import ArtifactBasisDescriptor
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.db.engine import AsyncSessionFactory
from lib.generation.spec import ExecutionScope, GenerationSpec
from lib.infra.async_thread import EventLoopBridge, run_noninterruptible_async, run_noninterruptible_sync
from lib.infra.content_digest import canonical_json, canonical_json_digest, sha256_file_with_size
from lib.infra.json_io import atomic_write_json, load_json
from lib.infra.path_safety import safe_join
from lib.infra.schema_guards import is_bool, is_int, is_shape, is_str
from lib.material.formal_objects import (
    AcquiredFreezeRef,
    release_task_freeze_references,
)
from lib.material.frozen_images import (
    FreezeProtectionSession,
    FrozenImageDescriptor,
    active_freeze_protection_session,
    bind_freeze_protection_session,
    format_freeze_holder_key,
    inspect_image_source_sync,
    normalized_image_extension,
    try_acquire_remote_freeze_sync,
)
from lib.material.storage import ObjectLocator
from lib.material.work_files import hold_work_file_leases

logger = logging.getLogger(__name__)

ProviderMediaRole = Literal["reference_image", "reference_audio", "start_image", "end_image"]
ReferenceGenerationType = Literal["i2v", "r2v"]

_SCHEMA_VERSION = 7
_DRAFT_UPGRADE_SCHEMA_VERSION = 8
_AUDIO_TRACK_SCHEMA_VERSION = 6
_PROVIDER_ASSET_SCHEMA_VERSION = 5
_NO_NARRATION_SCHEMA_VERSION = 4
_NARRATION_CURRENCY_SCHEMA_VERSION = 3
_VISUAL_BASIS_SCHEMA_VERSION = 2
_LEGACY_SCHEMA_VERSION = 1
CURRENCY_CHECKPOINT_SCHEMA_VERSIONS = frozenset(
    {
        _NARRATION_CURRENCY_SCHEMA_VERSION,
        _NO_NARRATION_SCHEMA_VERSION,
        _PROVIDER_ASSET_SCHEMA_VERSION,
        _AUDIO_TRACK_SCHEMA_VERSION,
        _SCHEMA_VERSION,
    }
)
_SUPPORTED_SCHEMA_VERSIONS = frozenset(
    {
        _LEGACY_SCHEMA_VERSION,
        _VISUAL_BASIS_SCHEMA_VERSION,
        _NARRATION_CURRENCY_SCHEMA_VERSION,
        _NO_NARRATION_SCHEMA_VERSION,
        _PROVIDER_ASSET_SCHEMA_VERSION,
        _AUDIO_TRACK_SCHEMA_VERSION,
        _SCHEMA_VERSION,
    }
)
_PROVIDER_ASSET_URI_PREFIX = "asset://"

_CHECKPOINT_KIND = "reference_video_submit"
_STORYBOARD_CHECKPOINT_KIND = "storyboard_video_submit"
_DRAFT_UPGRADE_CHECKPOINT_KIND = "draft_video_upgrade"
_STAGING_MANIFEST_VERSION = 2
_LEGACY_STAGING_MANIFEST_VERSION = 1
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HEX_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_BASIS_DIGEST_RE = re.compile(r"^(?:sha256-v1:)?[0-9a-f]{64}$")


class ReferenceExecutionIdentityError(ValueError):
    """A submitted video task cannot be matched to its immutable execution identity."""

    code = "execution_identity_unrecoverable"

    def __init__(self, detail: str) -> None:
        self.params: dict[str, object] = {"detail": detail}
        super().__init__(detail)


class VideoResumeState(StrEnum):
    """Exhaustive checkpoint/job states for a claimed video task."""

    NO_CHECKPOINT_NO_JOB = "no_checkpoint_no_job"
    CHECKPOINT_WITHOUT_JOB = "checkpoint_without_job"
    READY = "ready"
    IDENTITY_UNRECOVERABLE = "identity_unrecoverable"


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _require_task_id(task_id: object) -> None:
    if not is_str(task_id) or not _TASK_ID_RE.fullmatch(str(task_id)):
        raise ValueError("task_id contains unsafe path characters")


def _require_nonempty_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _require_optional_string(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _require_nonempty_string(value, field)


def _require_digest(value: object, field: str, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not _HEX_DIGEST_RE.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase sha256 digest")
    return value


def _require_basis_digest(value: object, field: str, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not _BASIS_DIGEST_RE.fullmatch(value):
        raise ValueError(f"{field} must be a supported basis digest")
    return value


def _require_relative_locator(value: object, field: str, *, allow_empty: bool = False) -> str:
    if allow_empty and value == "":
        return ""
    locator = _require_nonempty_string(value, field)
    path = PurePosixPath(locator)
    if (
        path.is_absolute()
        or any(part in ("", ".", "..") for part in path.parts)
        or "\\" in locator
        or path.as_posix() != locator
    ):
        raise ValueError(f"{field} must be a canonical project-relative POSIX path")
    return locator


def _require_exact_keys(value: dict[str, Any], expected: frozenset[str], description: str) -> None:
    unexpected = set(value) - expected
    missing = expected - set(value)
    if unexpected:
        raise ValueError(f"unexpected {description} fields: {sorted(unexpected)}")
    if missing:
        raise ValueError(f"missing {description} fields: {sorted(missing)}")


@dataclass(frozen=True, slots=True)
class ProviderMediaInput:
    """One local file that will actually be attached to the provider request."""

    path: Path
    role: ProviderMediaRole
    logical_type: str
    logical_name: str
    kind: str
    target_index: int | None = None

    def __post_init__(self) -> None:
        if self.role not in ("reference_image", "reference_audio", "start_image", "end_image"):
            raise ValueError(f"unsupported provider media role: {self.role!r}")
        _require_nonempty_string(self.logical_type, "logical_type")
        _require_nonempty_string(self.logical_name, "logical_name")
        _require_nonempty_string(self.kind, "kind")
        if self.target_index is not None and not is_int(self.target_index, minimum=0):
            raise ValueError("target_index must be a non-negative integer or null")
        if self.role != "reference_audio" and self.target_index is not None:
            raise ValueError(f"{self.role} cannot have target_index")


def speaker_audio_inputs(
    speakers: Sequence[str],
    paths: Mapping[str, Path],
    image_indices: Sequence[int | None] | None = None,
) -> tuple[ProviderMediaInput, ...]:
    """按提示词的音频编号挂线。只有逐图绑定的端点才传入参考图下标。"""
    targets = image_indices if image_indices is not None else [None] * len(speakers)
    return tuple(
        ProviderMediaInput(
            path=paths[name],
            role="reference_audio",
            logical_type="speaker",
            logical_name=name,
            kind="voice_reference",
            target_index=target,
        )
        for name, target in zip(speakers, targets, strict=True)
        if image_indices is None or target is not None
    )


@dataclass(frozen=True, slots=True)
class StagedProviderMedia:
    """Immutable frozen provider media: either a task-local copy or a protected remote formal object."""

    index: int
    role: ProviderMediaRole
    logical_type: str
    logical_name: str
    kind: str
    source_locator: str
    staged_locator: str | None
    sha256: str
    size_bytes: int
    target_index: int | None = None
    content_version_id: str | None = None
    storage: ObjectLocator | None = None

    _LEGACY_FIELDS = frozenset(
        {
            "index",
            "role",
            "logical_type",
            "logical_name",
            "kind",
            "source_locator",
            "staged_locator",
            "sha256",
            "size_bytes",
            "target_index",
        }
    )
    _FIELDS = _LEGACY_FIELDS | {"content_version_id", "storage"}

    def __post_init__(self) -> None:
        if not is_int(self.index, minimum=0):
            raise ValueError("media index must be a non-negative integer")
        if self.role not in ("reference_image", "reference_audio", "start_image", "end_image"):
            raise ValueError(f"unsupported provider media role: {self.role!r}")
        _require_nonempty_string(self.logical_type, "logical_type")
        _require_nonempty_string(self.logical_name, "logical_name")
        _require_nonempty_string(self.kind, "kind")
        _require_relative_locator(self.source_locator, "source_locator")
        if self.staged_locator is not None:
            _require_relative_locator(self.staged_locator, "staged_locator")
        _require_digest(self.sha256, "sha256")
        if not is_int(self.size_bytes, minimum=0):
            raise ValueError("size_bytes must be a non-negative integer")
        if self.target_index is not None and not is_int(self.target_index, minimum=0):
            raise ValueError("target_index must be a non-negative integer or null")
        if self.role != "reference_audio" and self.target_index is not None:
            raise ValueError(f"{self.role} cannot have target_index")
        _require_optional_string(self.content_version_id, "content_version_id")
        if self.storage is not None:
            if not is_shape(self.storage, ObjectLocator):
                raise ValueError("provider media storage must be an ObjectLocator or null")
            if self.role == "reference_audio":
                raise ValueError("reference_audio cannot use remote object storage locator")
            if self.staged_locator is not None:
                raise ValueError("remote provider media descriptor cannot also carry staged_locator")
            if self.content_version_id is None:
                raise ValueError("remote provider media descriptor requires content_version_id")
        elif self.staged_locator is None:
            raise ValueError("local provider media requires staged_locator")

    def to_dict(self, *, include_remote_identity: bool = True) -> dict[str, object]:
        payload: dict[str, object] = {
            "index": self.index,
            "role": self.role,
            "logical_type": self.logical_type,
            "logical_name": self.logical_name,
            "kind": self.kind,
            "source_locator": self.source_locator,
            "staged_locator": self.staged_locator,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "target_index": self.target_index,
        }
        if include_remote_identity:
            payload["content_version_id"] = self.content_version_id
            payload["storage"] = self.storage.to_record() if self.storage is not None else None
        return payload

    def to_frozen_image_descriptor(self, project_path: Path) -> FrozenImageDescriptor:
        if self.role == "reference_audio":
            raise ValueError("reference_audio is not an image descriptor")
        source_path = project_path / self.source_locator
        local_path = (project_path / self.staged_locator) if self.staged_locator is not None else None
        handle_path = local_path if local_path is not None else source_path
        return FrozenImageDescriptor(
            handle_path=handle_path,
            source_path=source_path,
            content_digest=self.sha256,
            extension=normalized_image_extension(None, source_path),
            size_bytes=self.size_bytes,
            content_version_id=self.content_version_id,
            formal_locator=self.storage,
            local_path=local_path,
        )

    @classmethod
    def from_dict(cls, value: object, *, include_remote_identity: bool = True) -> StagedProviderMedia:
        if not isinstance(value, dict):
            raise ValueError("provider media entry must be an object")
        raw = cast(dict[str, Any], value)
        expected = cls._FIELDS if include_remote_identity else cls._LEGACY_FIELDS
        _require_exact_keys(raw, expected, "provider media")
        storage: ObjectLocator | None = None
        if include_remote_identity and raw["storage"] is not None:
            storage = ObjectLocator.from_strict_record(raw["storage"])
        return cls(
            index=raw["index"],
            role=raw["role"],
            logical_type=raw["logical_type"],
            logical_name=raw["logical_name"],
            kind=raw["kind"],
            source_locator=raw["source_locator"],
            staged_locator=raw["staged_locator"],
            sha256=raw["sha256"],
            size_bytes=raw["size_bytes"],
            target_index=raw["target_index"],
            content_version_id=raw["content_version_id"] if include_remote_identity else None,
            storage=storage,
        )


@dataclass(frozen=True, slots=True)
class ProviderAssetReference:
    """一张以供应商素材引用发出的参考图：``media_index`` 指向检查点 ``media`` 中的那一项。

    暂存副本照常保存并记录摘要，素材引用只改变这张图片的传输形式；``content_version_id`` 是发出的字节对应的
    内容版本，``asset_uri`` 是实际放进请求的引用。
    """

    media_index: int
    content_version_id: str
    asset_uri: str

    _FIELDS = frozenset({"media_index", "content_version_id", "asset_uri"})

    def __post_init__(self) -> None:
        if not is_int(self.media_index, minimum=0):
            raise ValueError("provider asset media_index must be a non-negative integer")
        _require_nonempty_string(self.content_version_id, "content_version_id")
        _require_nonempty_string(self.asset_uri, "asset_uri")
        if not self.asset_uri.startswith(_PROVIDER_ASSET_URI_PREFIX) or self.asset_uri == _PROVIDER_ASSET_URI_PREFIX:
            raise ValueError("provider asset reference must be an asset:// URI")

    def to_dict(self) -> dict[str, object]:
        return {
            "media_index": self.media_index,
            "content_version_id": self.content_version_id,
            "asset_uri": self.asset_uri,
        }

    @classmethod
    def from_dict(cls, value: object) -> ProviderAssetReference:
        if not isinstance(value, dict):
            raise ValueError("provider asset reference must be an object")
        raw = cast(dict[str, Any], value)
        _require_exact_keys(raw, cls._FIELDS, "provider asset reference")
        return cls(
            media_index=raw["media_index"],
            content_version_id=raw["content_version_id"],
            asset_uri=raw["asset_uri"],
        )


def _is_junction(path: Path) -> bool:
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction is not None and isjunction(path))


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or _is_junction(path)


def _lexical_staging_root(project_path: Path, task_id: str) -> Path:
    _require_task_id(task_id)
    return project_path.resolve() / ".arcreel" / "tasks" / task_id / "provider_media"


def _staging_root(project_path: Path, task_id: str) -> Path:
    final_dir = _lexical_staging_root(project_path, task_id)
    cursor = project_path.resolve()
    for part in (".arcreel", "tasks", task_id, "provider_media"):
        cursor = cursor / part
        if _is_link_or_junction(cursor):
            raise ValueError("provider media staging cannot traverse a symlink or junction")
    return final_dir


def _media_plan(
    project_path: Path,
    task_id: str,
    inputs: tuple[ProviderMediaInput, ...],
) -> tuple[tuple[StagedProviderMedia, ...], list[AcquiredFreezeRef]]:
    staging_prefix = PurePosixPath(".arcreel", "tasks", task_id, "provider_media")
    active_session = active_freeze_protection_session()
    planned: list[StagedProviderMedia] = []
    acquired_refs: list[AcquiredFreezeRef] = []
    project_root = project_path.resolve()
    try:
        for index, item in enumerate(inputs):
            source = safe_join(project_path, item.path, require_file=(item.role == "reference_audio"))
            source_locator = source.relative_to(project_root).as_posix()
            suffix = source.suffix.lower() or ".bin"
            filename = f"{index:03d}-{item.role}{suffix}"

            if item.role != "reference_audio":
                initial = inspect_image_source_sync(source)
                acquired = try_acquire_remote_freeze_sync(initial, session=active_session)
                if acquired is not None:
                    acquired_refs.append(acquired)
                    planned.append(
                        StagedProviderMedia(
                            index=index,
                            role=item.role,
                            logical_type=item.logical_type,
                            logical_name=item.logical_name,
                            kind=item.kind,
                            source_locator=source_locator,
                            staged_locator=None,
                            sha256=initial.expected_digest,
                            size_bytes=(
                                initial.local_size_bytes
                                if initial.local_size_bytes is not None
                                else acquired.size_bytes
                            ),
                            target_index=item.target_index,
                            content_version_id=initial.remote_content_version_id,
                            storage=initial.remote_locator,
                        )
                    )
                    continue
                source = safe_join(project_path, item.path, require_file=True)
                digest = initial.expected_digest
                size = initial.local_size_bytes if initial.local_size_bytes is not None else source.stat().st_size
                content_version_id = (
                    initial.remote_content_version_id
                    if initial.remote_digest is not None and initial.remote_digest == digest
                    else None
                )
            else:
                digest, size = sha256_file_with_size(source)
                content_version_id = None

            planned.append(
                StagedProviderMedia(
                    index=index,
                    role=item.role,
                    logical_type=item.logical_type,
                    logical_name=item.logical_name,
                    kind=item.kind,
                    source_locator=source_locator,
                    staged_locator=(staging_prefix / filename).as_posix(),
                    sha256=digest,
                    size_bytes=size,
                    target_index=item.target_index,
                    content_version_id=content_version_id,
                    storage=None,
                )
            )
    except BaseException:
        if active_session is not None:
            for ref in acquired_refs:
                active_session.release_sync(ref)
        raise
    return tuple(planned), acquired_refs


def _load_staging_manifest(path: Path) -> tuple[StagedProviderMedia, ...]:
    raw = load_json(path / "manifest.json")
    if not isinstance(raw, dict):
        raise ValueError("immutable provider media staging manifest must be an object")
    _require_exact_keys(cast(dict[str, Any], raw), frozenset({"schema_version", "media"}), "staging manifest")
    version = raw["schema_version"]
    if version not in (_LEGACY_STAGING_MANIFEST_VERSION, _STAGING_MANIFEST_VERSION) or not isinstance(
        raw["media"], list
    ):
        raise ValueError("immutable provider media staging manifest is invalid")
    include_remote = version >= _STAGING_MANIFEST_VERSION
    return tuple(StagedProviderMedia.from_dict(item, include_remote_identity=include_remote) for item in raw["media"])


def _verify_staged_files(project_path: Path, records: tuple[StagedProviderMedia, ...]) -> None:
    for item in records:
        if item.staged_locator is None:
            continue
        staged = safe_join(project_path, item.staged_locator, require_file=True)
        digest, size = sha256_file_with_size(staged)
        if digest != item.sha256 or size != item.size_bytes:
            raise ValueError("immutable provider media staging bytes do not match the manifest")


def stage_provider_media(
    project_path: Path,
    task_id: str,
    inputs: tuple[ProviderMediaInput, ...],
) -> tuple[StagedProviderMedia, ...]:
    """Atomically freeze provider-bound media: local copies on disk, remote formal objects by protected locator."""

    _require_task_id(task_id)
    if not is_shape(inputs, tuple):
        raise TypeError("provider media inputs must be a tuple")
    with hold_work_file_leases(safe_join(project_path, item.path) for item in inputs if item.role != "reference_audio"):
        return _stage_leased_media(project_path, task_id, inputs)


def _stage_leased_media(
    project_path: Path, task_id: str, inputs: tuple[ProviderMediaInput, ...]
) -> tuple[StagedProviderMedia, ...]:
    active_session = active_freeze_protection_session()
    planned, acquired_refs = _media_plan(project_path, task_id, inputs)
    if not planned:
        return ()

    temporary_dir: Path | None = None
    published = False
    try:
        final_dir = _staging_root(project_path, task_id)
        if os.path.lexists(final_dir):
            if not final_dir.is_dir():
                raise ValueError("immutable provider media staging is not a directory")
            existing = _load_staging_manifest(final_dir)
            if existing != planned:
                raise ValueError("immutable provider media staging conflicts with current execution inputs")
            _verify_staged_files(project_path, existing)
            return existing

        task_dir = final_dir.parent
        task_dir.mkdir(parents=True, exist_ok=True)
        temporary_dir = Path(tempfile.mkdtemp(prefix=".provider_media.", dir=task_dir))
        for item in planned:
            if item.staged_locator is None:
                continue
            source = safe_join(project_path, item.source_locator, require_file=True)
            destination = temporary_dir / Path(item.staged_locator).name
            shutil.copyfile(source, destination)
            digest, size = sha256_file_with_size(destination)
            if digest != item.sha256 or size != item.size_bytes:
                raise OSError("provider media changed while staging")
        atomic_write_json(
            temporary_dir / "manifest.json",
            {"schema_version": _STAGING_MANIFEST_VERSION, "media": [item.to_dict() for item in planned]},
        )
        try:
            os.rename(temporary_dir, final_dir)
            published = True
        except OSError as exc:
            if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY} or not final_dir.is_dir():
                raise
            existing = _load_staging_manifest(final_dir)
            if existing != planned:
                raise ValueError("immutable provider media staging conflicts with a concurrent publisher") from exc
            _verify_staged_files(project_path, existing)
            return existing
        return planned
    except BaseException:
        if active_session is not None:
            for ref in acquired_refs:
                active_session.release_sync(ref)
        raise
    finally:
        if temporary_dir is not None:
            if not published:
                shutil.rmtree(temporary_dir, ignore_errors=True)
            with contextlib.suppress(OSError):
                temporary_dir.parent.rmdir()


async def stage_provider_media_for_task(
    project_path: Path,
    task_id: str,
    inputs: tuple[ProviderMediaInput, ...],
    *,
    stage: Callable[[Path, str, tuple[ProviderMediaInput, ...]], tuple[StagedProviderMedia, ...]] | None = None,
    session_factory: AsyncSessionFactory | None = None,
) -> tuple[StagedProviderMedia, ...]:
    """Freeze provider media for one task without eagerly downloading evicted remote formal objects.

    Local media is atomically copied to task-local staging; remote formal images acquire a short-lived
    ``task:<task_id>`` + ``freeze:`` formal object reference so they stay protected even if deleted or replaced.
    """
    session = FreezeProtectionSession(
        holder_key=format_freeze_holder_key(task_id),
        bridge=EventLoopBridge.capture(),
        session_factory=session_factory,
    )
    with bind_freeze_protection_session(session):
        return await _stage_provider_media(project_path, task_id, inputs, stage=stage, session=session)


async def _stage_provider_media(
    project_path: Path,
    task_id: str,
    inputs: tuple[ProviderMediaInput, ...],
    *,
    stage: Callable[[Path, str, tuple[ProviderMediaInput, ...]], tuple[StagedProviderMedia, ...]] | None,
    session: FreezeProtectionSession,
) -> tuple[StagedProviderMedia, ...]:
    async def _await_uninterruptibly(task: asyncio.Task[Any]) -> Any:
        while True:
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.done():
                    return task.result()

    staging_task = asyncio.create_task(asyncio.to_thread(stage or stage_provider_media, project_path, task_id, inputs))
    try:
        return await asyncio.shield(staging_task)
    except BaseException:
        published = False
        try:
            await _await_uninterruptibly(staging_task)
            published = True
        except BaseException:
            logger.debug("provider media staging failed while draining cancellation task_id=%s", task_id, exc_info=True)
        if published:
            cleanup_task = asyncio.create_task(asyncio.to_thread(cleanup_staged_provider_media, project_path, task_id))
            try:
                await _await_uninterruptibly(cleanup_task)
            except Exception:
                logger.warning("provider media cancellation cleanup failed task_id=%s", task_id, exc_info=True)
        try:
            await run_noninterruptible_async(session.release_all())
        except Exception:
            logger.warning("provider media freeze ref cleanup failed task_id=%s", task_id, exc_info=True)
        raise


def cleanup_staged_provider_media(project_path: Path, task_id: str) -> None:
    """Delete only one task's provider-media staging directory."""

    final_dir = _lexical_staging_root(project_path, task_id)
    cursor = project_path.resolve()
    for part in (".arcreel", "tasks", task_id):
        cursor = cursor / part
        if _is_link_or_junction(cursor):
            return
    if final_dir.is_symlink():
        final_dir.unlink(missing_ok=True)
    elif _is_junction(final_dir):
        # Windows directory junctions are directory reparse points: remove the entry with rmdir so neither
        # pathlib.unlink nor recursive deletion can follow or reject the linked directory.
        # Idempotent cleanup can race with another remover of the same junction entry.
        with contextlib.suppress(FileNotFoundError):
            final_dir.rmdir()
    elif os.path.lexists(final_dir):
        if final_dir.is_dir():
            shutil.rmtree(final_dir)
        else:
            final_dir.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        final_dir.parent.rmdir()


async def cleanup_staged_provider_media_async(
    project_path: Path,
    task_id: str,
    *,
    release_remote: bool = True,
    session_factory: AsyncSessionFactory | None = None,
) -> None:
    """清理任务本地暂存目录，并释放该任务持有的远端正式对象执行冻结保护引用。"""
    try:
        await run_noninterruptible_sync(cleanup_staged_provider_media, project_path, task_id)
    finally:
        if release_remote:
            try:
                await run_noninterruptible_async(
                    release_task_freeze_references(format_freeze_holder_key(task_id), session_factory=session_factory)
                )
            except Exception:
                logger.warning("释放视频任务冻结保护引用失败 task_id=%s", task_id, exc_info=True)


def staged_media_path(project_path: Path, item: StagedProviderMedia) -> Path:
    """返回传给生成器的句柄路径：本地暂存件指向暂存文件，远端正式对象指向规范来源路径。"""
    if item.staged_locator is not None:
        return safe_join(project_path, item.staged_locator, require_file=True)
    return safe_join(project_path, item.source_locator)


def staged_source_paths(project_path: Path, media: Sequence[StagedProviderMedia]) -> dict[str, Path]:
    """冻结句柄路径 → 来源路径，供使用记录与错误提示还原为作者认识的来源名。"""
    mapping: dict[str, Path] = {}
    for item in media:
        source = project_path / item.source_locator
        handle = (project_path / item.staged_locator) if item.staged_locator is not None else source
        mapping[str(handle)] = source
    return mapping


def staged_frozen_images(project_path: Path, media: Sequence[StagedProviderMedia]) -> dict[Path, FrozenImageDescriptor]:
    """将冻结媒体列表中的全部图片项投影为 ``MediaGenerator`` 消费的 ``FrozenImageDescriptor`` 映射。"""
    descriptors: dict[Path, FrozenImageDescriptor] = {}
    for item in media:
        if item.role == "reference_audio":
            continue
        descriptor = item.to_frozen_image_descriptor(project_path)
        descriptors[descriptor.handle_path] = descriptor
    return descriptors


@dataclass(frozen=True, slots=True)
class _VideoSubmissionCheckpoint:
    """Strict, versioned identity shared by both video execution routes."""

    CHECKPOINT_KIND: ClassVar[str]
    ARTIFACT_VISUAL_BASIS_KIND: ClassVar[str]

    schema_version: int
    kind: str
    task_id: str
    project_name: str
    script_file: str
    unit_id: str
    generation_type: ReferenceGenerationType
    provider_id: str
    provider_model_id: str
    backend_model_id: str
    endpoint_guard: str | None
    prompt: str
    prompt_sha256: str
    duration_seconds: int
    aspect_ratio: str
    resolution: str | None
    generate_audio: bool
    service_tier: str
    seed: int | None
    visual_basis_digest: str
    legacy_artifact_visual_basis: ArtifactBasisDescriptor | None
    artifact_currency: VideoArtifactCurrencyFacts | None
    legacy_narration: dict[str, Any] | None
    media: tuple[StagedProviderMedia, ...]
    reference_audio_targets: tuple[int, ...] | None
    provider_asset_references: tuple[ProviderAssetReference, ...]
    request_digest: str
    audio_track: VideoAudioMode | None = None

    _LEGACY_FIELDS = frozenset(
        {
            "schema_version",
            "kind",
            "task_id",
            "project_name",
            "script_file",
            "unit_id",
            "capability",
            "provider_id",
            "provider_model_id",
            "backend_model_id",
            "endpoint_guard",
            "prompt",
            "prompt_sha256",
            "duration_seconds",
            "aspect_ratio",
            "resolution",
            "generate_audio",
            "service_tier",
            "seed",
            "visual_basis_digest",
            "narration",
            "media",
            "reference_audio_targets",
            "request_digest",
        }
    )
    _VISUAL_BASIS_FIELDS = _LEGACY_FIELDS | {"artifact_visual_basis"}
    _NARRATION_CURRENCY_FIELDS = _LEGACY_FIELDS | {"artifact_currency"}
    _NO_NARRATION_FIELDS = _NARRATION_CURRENCY_FIELDS - {"narration"}
    _PROVIDER_ASSET_FIELDS = _NO_NARRATION_FIELDS | {"provider_asset_references"}
    _FIELDS = _PROVIDER_ASSET_FIELDS | {"audio_track"}

    @property
    def artifact_visual_basis(self) -> ArtifactBasisDescriptor | None:
        if self.artifact_currency is not None:
            return self.artifact_currency.visual_descriptor
        return self.legacy_artifact_visual_basis

    def __post_init__(self) -> None:
        if (
            not is_int(self.schema_version)
            or self.schema_version not in _SUPPORTED_SCHEMA_VERSIONS
            or self.kind != self.CHECKPOINT_KIND
        ):
            raise ValueError("unsupported video submission checkpoint version or kind")
        _require_task_id(self.task_id)
        _require_nonempty_string(self.project_name, "project_name")
        _require_relative_locator(self.script_file, "script_file")
        _require_nonempty_string(self.unit_id, "unit_id")
        if self.generation_type not in ("i2v", "r2v"):
            raise ValueError(f"unsupported video generation type: {self.generation_type!r}")
        _require_nonempty_string(self.provider_id, "provider_id")
        _require_nonempty_string(self.provider_model_id, "provider_model_id")
        _require_nonempty_string(self.backend_model_id, "backend_model_id")
        _require_optional_string(self.endpoint_guard, "endpoint_guard")
        _require_nonempty_string(self.prompt, "prompt")
        _require_digest(self.prompt_sha256, "prompt_sha256")
        if self.prompt_sha256 != _sha256_bytes(self.prompt.encode("utf-8")):
            raise ValueError("prompt_sha256 does not match prompt")
        if not is_int(self.duration_seconds, minimum=1):
            raise ValueError("duration_seconds must be a positive integer")
        _require_nonempty_string(self.aspect_ratio, "aspect_ratio")
        _require_optional_string(self.resolution, "resolution")
        if not is_bool(self.generate_audio):
            raise ValueError("generate_audio must be a boolean")
        if self.audio_track is not None and type(self.audio_track) is not VideoAudioMode:
            raise ValueError("audio_track must be a video audio mode or null")
        if self.schema_version < _AUDIO_TRACK_SCHEMA_VERSION and self.audio_track is not None:
            raise ValueError("older checkpoint cannot carry audio_track")
        _require_nonempty_string(self.service_tier, "service_tier")
        if self.seed is not None and not is_int(self.seed):
            raise ValueError("seed must be an integer or null")
        _require_basis_digest(self.visual_basis_digest, "visual_basis_digest")
        if self.schema_version == _VISUAL_BASIS_SCHEMA_VERSION:
            if not isinstance(self.legacy_artifact_visual_basis, ArtifactBasisDescriptor):
                raise ValueError("artifact_visual_basis must be a strict artifact basis descriptor")
            if self.legacy_artifact_visual_basis.kind != self.ARTIFACT_VISUAL_BASIS_KIND:
                raise ValueError("artifact_visual_basis kind does not match checkpoint kind")
        elif self.legacy_artifact_visual_basis is not None:
            raise ValueError("checkpoint schema cannot carry a legacy artifact_visual_basis")
        if self.schema_version in CURRENCY_CHECKPOINT_SCHEMA_VERSIONS:
            if not isinstance(self.artifact_currency, VideoArtifactCurrencyFacts):
                raise ValueError("currency checkpoint requires complete artifact currency facts")
            if self.artifact_currency.request_duration_seconds != self.duration_seconds:
                raise ValueError("artifact currency request duration does not match checkpoint request")
            if self.artifact_currency.visual_basis.kind != self.ARTIFACT_VISUAL_BASIS_KIND:
                raise ValueError("artifact currency visual kind does not match checkpoint kind")
        elif self.artifact_currency is not None:
            raise ValueError("older checkpoint cannot carry complete artifact currency facts")
        if self.schema_version >= _NO_NARRATION_SCHEMA_VERSION:
            if self.legacy_narration is not None:
                raise ValueError("current checkpoint schema does not record narration delivery")
        elif not isinstance(self.legacy_narration, dict):
            raise ValueError("older checkpoint requires its recorded narration facts")
        self._validate_provider_asset_references()
        if tuple(item.index for item in self.media) != tuple(range(len(self.media))):
            raise ValueError("provider media indexes must be contiguous and ordered")
        expected_prefix = f".arcreel/tasks/{self.task_id}/provider_media/"
        for item in self.media:
            if item.staged_locator is not None and not item.staged_locator.startswith(expected_prefix):
                raise ValueError("staged_locator does not belong to this task")
            if self.schema_version < _SCHEMA_VERSION and (
                item.staged_locator is None or item.storage is not None or item.content_version_id is not None
            ):
                raise ValueError("older checkpoint requires locally staged provider media")
        if self.kind == _CHECKPOINT_KIND:
            if any(item.role not in ("reference_image", "reference_audio") for item in self.media):
                raise ValueError("reference checkpoint contains storyboard media")
            audio = tuple(item for item in self.media if item.role == "reference_audio")
            image_count = sum(item.role == "reference_image" for item in self.media)
            if self.reference_audio_targets is None:
                if any(item.target_index is not None for item in audio):
                    raise ValueError("media target_index requires reference_audio_targets")
            else:
                if any(not is_int(target, minimum=0) for target in self.reference_audio_targets):
                    raise ValueError("reference_audio_targets must contain non-negative integers")
                if tuple(item.target_index for item in audio) != self.reference_audio_targets:
                    raise ValueError("reference_audio_targets do not match staged audio identities")
                if any(target >= image_count for target in self.reference_audio_targets):
                    raise ValueError("reference audio target_index must address a staged reference image")
        else:
            roles = tuple(item.role for item in self.media)
            if roles.count("start_image") != 1 or roles.count("end_image") > 1:
                raise ValueError("storyboard checkpoint requires one start image and at most one end image")
            if "reference_image" in roles:
                raise ValueError("storyboard checkpoint contains reference images")
            if self.reference_audio_targets is not None or any(item.target_index is not None for item in self.media):
                raise ValueError("storyboard checkpoint cannot have reference_audio_targets")
        _require_digest(self.request_digest, "request_digest")
        if self.request_digest != canonical_json_digest(self._request_digest_payload()):
            raise ValueError("request_digest does not match checkpoint request")

    def _validate_provider_asset_references(self) -> None:
        refs = self.provider_asset_references
        if self.schema_version < _PROVIDER_ASSET_SCHEMA_VERSION:
            if refs:
                raise ValueError("older checkpoint cannot carry provider asset references")
            return
        indexes = tuple(ref.media_index for ref in refs)
        if indexes != tuple(sorted(set(indexes))):
            raise ValueError("provider asset references must be unique and ordered by media_index")
        for index in indexes:
            if index >= len(self.media) or self.media[index].role != "reference_image":
                raise ValueError("provider asset reference must address a staged reference image")

    def _request_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "kind": self.kind,
            "task_id": self.task_id,
            "project_name": self.project_name,
            "script_file": self.script_file,
            "unit_id": self.unit_id,
            "capability": self.generation_type,
            "provider_id": self.provider_id,
            "provider_model_id": self.provider_model_id,
            "backend_model_id": self.backend_model_id,
            "endpoint_guard": self.endpoint_guard,
            "prompt": self.prompt,
            "prompt_sha256": self.prompt_sha256,
            "duration_seconds": self.duration_seconds,
            "aspect_ratio": self.aspect_ratio,
            "resolution": self.resolution,
            "generate_audio": self.generate_audio,
            "service_tier": self.service_tier,
            "seed": self.seed,
            "visual_basis_digest": self.visual_basis_digest,
            "media": [
                item.to_dict(include_remote_identity=self.schema_version >= _SCHEMA_VERSION) for item in self.media
            ],
            "reference_audio_targets": (
                list(self.reference_audio_targets) if self.reference_audio_targets is not None else None
            ),
        }
        if self.legacy_narration is not None:
            payload["narration"] = self.legacy_narration
        if self.schema_version >= _AUDIO_TRACK_SCHEMA_VERSION:
            payload["audio_track"] = self.audio_track.value if self.audio_track is not None else None
        if self.schema_version >= _PROVIDER_ASSET_SCHEMA_VERSION:
            payload["provider_asset_references"] = [ref.to_dict() for ref in self.provider_asset_references]
        if self.schema_version == _VISUAL_BASIS_SCHEMA_VERSION:
            assert self.legacy_artifact_visual_basis is not None
            payload["artifact_visual_basis"] = self.legacy_artifact_visual_basis.to_dict()
        elif self.schema_version in CURRENCY_CHECKPOINT_SCHEMA_VERSIONS:
            assert self.artifact_currency is not None
            payload["artifact_currency"] = self.artifact_currency.to_dict()
        return payload

    def _request_digest_payload(self) -> dict[str, object]:
        """Return the frozen provider-request facts this checkpoint hashes."""

        payload = self._request_payload()
        if self.schema_version == _VISUAL_BASIS_SCHEMA_VERSION:
            payload.pop("artifact_visual_basis", None)
        return payload

    def to_dict(self) -> dict[str, object]:
        return {**self._request_payload(), "request_digest": self.request_digest}

    def to_json(self) -> str:
        return canonical_json(self.to_dict())

    @classmethod
    def create(
        cls,
        *,
        task_id: str,
        project_name: str,
        script_file: str,
        unit_id: str,
        generation_type: ReferenceGenerationType,
        provider_id: str,
        provider_model_id: str,
        backend_model_id: str,
        endpoint_guard: str | None,
        prompt: str,
        duration_seconds: int,
        aspect_ratio: str,
        resolution: str | None,
        generate_audio: bool,
        service_tier: str,
        seed: int | None,
        visual_basis_digest: str,
        artifact_currency: VideoArtifactCurrencyFacts,
        media: tuple[StagedProviderMedia, ...],
        reference_audio_targets: tuple[int, ...] | None,
        provider_asset_references: tuple[ProviderAssetReference, ...] = (),
        audio_track: VideoAudioMode | None = None,
    ) -> Self:
        prompt_sha256 = _sha256_bytes(prompt.encode("utf-8"))
        values: dict[str, object] = {
            "schema_version": _SCHEMA_VERSION,
            "kind": cls.CHECKPOINT_KIND,
            "task_id": task_id,
            "project_name": project_name,
            "script_file": script_file,
            "unit_id": unit_id,
            "capability": generation_type,
            "provider_id": provider_id,
            "provider_model_id": provider_model_id,
            "backend_model_id": backend_model_id,
            "endpoint_guard": endpoint_guard,
            "prompt": prompt,
            "prompt_sha256": prompt_sha256,
            "duration_seconds": duration_seconds,
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
            "generate_audio": generate_audio,
            "audio_track": audio_track.value if audio_track is not None else None,
            "service_tier": service_tier,
            "seed": seed,
            "visual_basis_digest": visual_basis_digest,
            "artifact_currency": artifact_currency.to_dict(),
            "media": [item.to_dict() for item in media],
            "reference_audio_targets": list(reference_audio_targets) if reference_audio_targets is not None else None,
            "provider_asset_references": [ref.to_dict() for ref in provider_asset_references],
        }
        request_digest = canonical_json_digest(values)
        return cls(
            schema_version=_SCHEMA_VERSION,
            kind=cls.CHECKPOINT_KIND,
            task_id=task_id,
            project_name=project_name,
            script_file=script_file,
            unit_id=unit_id,
            generation_type=generation_type,
            provider_id=provider_id,
            provider_model_id=provider_model_id,
            backend_model_id=backend_model_id,
            endpoint_guard=endpoint_guard,
            prompt=prompt,
            prompt_sha256=prompt_sha256,
            duration_seconds=duration_seconds,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            generate_audio=generate_audio,
            audio_track=audio_track,
            service_tier=service_tier,
            seed=seed,
            visual_basis_digest=visual_basis_digest,
            legacy_artifact_visual_basis=None,
            artifact_currency=artifact_currency,
            legacy_narration=None,
            media=media,
            reference_audio_targets=reference_audio_targets,
            provider_asset_references=provider_asset_references,
            request_digest=request_digest,
        )

    @classmethod
    def from_dict(cls, value: object) -> Self:
        if not isinstance(value, dict):
            raise ValueError("execution checkpoint must be a JSON object")
        raw = dict(cast(dict[str, Any], value))
        schema_version = raw.get("schema_version")
        if type(schema_version) is not int or schema_version not in _SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError("unsupported video submission checkpoint version or kind")
        raw.pop("api_call_id", None)
        _require_exact_keys(
            raw,
            (
                cls._LEGACY_FIELDS
                if schema_version == _LEGACY_SCHEMA_VERSION
                else cls._VISUAL_BASIS_FIELDS
                if schema_version == _VISUAL_BASIS_SCHEMA_VERSION
                else cls._NARRATION_CURRENCY_FIELDS
                if schema_version == _NARRATION_CURRENCY_SCHEMA_VERSION
                else cls._NO_NARRATION_FIELDS
                if schema_version == _NO_NARRATION_SCHEMA_VERSION
                else cls._PROVIDER_ASSET_FIELDS
                if schema_version == _PROVIDER_ASSET_SCHEMA_VERSION
                else cls._FIELDS
            ),
            "checkpoint",
        )
        targets = raw["reference_audio_targets"]
        if targets is not None and not isinstance(targets, list):
            raise ValueError("reference_audio_targets must be an array or null")
        media = raw["media"]
        if not isinstance(media, list):
            raise ValueError("checkpoint media must be an array")
        asset_refs = raw.get("provider_asset_references", [])
        if not isinstance(asset_refs, list):
            raise ValueError("provider_asset_references must be an array")
        return cls(
            schema_version=raw["schema_version"],
            kind=raw["kind"],
            task_id=raw["task_id"],
            project_name=raw["project_name"],
            script_file=raw["script_file"],
            unit_id=raw["unit_id"],
            generation_type=raw["capability"],
            provider_id=raw["provider_id"],
            provider_model_id=raw["provider_model_id"],
            backend_model_id=raw["backend_model_id"],
            endpoint_guard=raw["endpoint_guard"],
            prompt=raw["prompt"],
            prompt_sha256=raw["prompt_sha256"],
            duration_seconds=raw["duration_seconds"],
            aspect_ratio=raw["aspect_ratio"],
            resolution=raw["resolution"],
            generate_audio=raw["generate_audio"],
            audio_track=VideoAudioMode(raw["audio_track"]) if raw.get("audio_track") is not None else None,
            service_tier=raw["service_tier"],
            seed=raw["seed"],
            visual_basis_digest=raw["visual_basis_digest"],
            legacy_artifact_visual_basis=(
                ArtifactBasisDescriptor.from_dict(raw["artifact_visual_basis"])
                if schema_version == _VISUAL_BASIS_SCHEMA_VERSION
                else None
            ),
            artifact_currency=(
                VideoArtifactCurrencyFacts.from_dict(raw["artifact_currency"])
                if schema_version in CURRENCY_CHECKPOINT_SCHEMA_VERSIONS
                else None
            ),
            legacy_narration=raw.get("narration"),
            media=tuple(
                StagedProviderMedia.from_dict(item, include_remote_identity=schema_version >= _SCHEMA_VERSION)
                for item in media
            ),
            reference_audio_targets=tuple(targets) if targets is not None else None,
            provider_asset_references=tuple(ProviderAssetReference.from_dict(item) for item in asset_refs),
            request_digest=raw["request_digest"],
        )

    @classmethod
    def from_json(cls, value: object) -> Self:
        if isinstance(value, dict):
            return cls.from_dict(value)
        if not isinstance(value, str) or not value:
            raise ValueError("execution checkpoint must be a non-empty JSON string")
        try:
            decoded = json.loads(value)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError("execution checkpoint is not valid JSON") from exc
        return cls.from_dict(decoded)


class ReferenceSubmissionCheckpoint(_VideoSubmissionCheckpoint):
    """Immutable submit identity for a reference-video unit."""

    __slots__ = ()
    CHECKPOINT_KIND = _CHECKPOINT_KIND
    ARTIFACT_VISUAL_BASIS_KIND = "artifact-visual/video-reference"


class StoryboardSubmissionCheckpoint(_VideoSubmissionCheckpoint):
    """Immutable submit identity for a storyboard-video unit."""

    __slots__ = ()
    CHECKPOINT_KIND = _STORYBOARD_CHECKPOINT_KIND
    ARTIFACT_VISUAL_BASIS_KIND = "artifact-visual/video-storyboard"


class FreeVideoSubmissionCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["free_video_submit"] = "free_video_submit"
    task_id: str
    scope_kind: ExecutionScope
    project_name: str | None
    script_file: None = None
    provider_id: str
    provider_model_id: str
    endpoint_guard: str
    spec: GenerationSpec

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @classmethod
    def load(cls, task: dict[str, Any]) -> Self:
        cp = cls.model_validate(task["execution_checkpoint_json"])
        _require_task_id(cp.task_id)
        if (
            task.get("task_type") != "free_video"
            or cp.spec.task_type != "free_video"
            or cp.spec.media_type != "video"
            or cp.spec.provider_id != cp.provider_id
            or cp.spec.model_id != cp.provider_model_id
            or cp.scope_kind != cp.spec.scope_kind
            or cp.project_name != cp.spec.project_name
            or any(
                task.get(k) != getattr(cp, k)
                for k in ("task_id", "project_name", "scope_kind", "script_file", "provider_id")
            )
        ):
            raise ValueError("free video checkpoint identity mismatch")
        return cp


def free_staging_path(task: dict[str, Any]) -> Path:
    from lib.project.project_manager import get_project_manager

    _require_task_id(task["task_id"])
    manager = get_project_manager()
    if task["scope_kind"] == "global":
        root = manager.data_root / "runtime" / "global-video-staging"
    else:
        root = manager.get_project_path(task["project_name"]) / ".arcreel" / "video_staging"
    return safe_join(root, task["task_id"])


FormalVideoSubmissionCheckpoint = ReferenceSubmissionCheckpoint | StoryboardSubmissionCheckpoint


@dataclass(frozen=True, slots=True)
class DraftUpgradeSubmissionCheckpoint:
    """样片转高清正片的不可变提交断点（ADR 0011 / ADR 0030）。"""

    CHECKPOINT_KIND: ClassVar[str] = _DRAFT_UPGRADE_CHECKPOINT_KIND

    schema_version: int
    kind: str
    task_id: str
    project_name: str
    script_file: str
    unit_id: str
    resource_type: Literal["videos", "reference_videos"]
    provider_id: str
    endpoint_key: str
    provider_model_id: str
    backend_model_id: str
    endpoint_guard: str | None
    source_version: int
    source_content_version_id: str | None
    provider_draft_id: str
    target_resolution: str
    duration_seconds: int
    aspect_ratio: str
    generate_audio: bool
    service_tier: str
    prompt: str
    artifact_currency: VideoArtifactCurrencyFacts | None
    request_digest: str
    audio_track: VideoAudioMode | None = None

    _FIELDS = frozenset(
        {
            "schema_version",
            "kind",
            "task_id",
            "project_name",
            "script_file",
            "unit_id",
            "resource_type",
            "provider_id",
            "endpoint_key",
            "provider_model_id",
            "backend_model_id",
            "endpoint_guard",
            "source_version",
            "source_content_version_id",
            "provider_draft_id",
            "target_resolution",
            "duration_seconds",
            "aspect_ratio",
            "generate_audio",
            "service_tier",
            "prompt",
            "artifact_currency",
            "audio_track",
            "request_digest",
        }
    )

    @property
    def media(self) -> tuple[StagedProviderMedia, ...]:
        return ()

    def __post_init__(self) -> None:
        if self.schema_version != _DRAFT_UPGRADE_SCHEMA_VERSION or self.kind != self.CHECKPOINT_KIND:
            raise ValueError("unsupported draft upgrade checkpoint version or kind")
        _require_task_id(self.task_id)
        _require_nonempty_string(self.project_name, "project_name")
        _require_relative_locator(self.script_file, "script_file")
        _require_nonempty_string(self.unit_id, "unit_id")
        if self.resource_type not in ("videos", "reference_videos"):
            raise ValueError(f"unsupported draft upgrade resource_type: {self.resource_type!r}")
        _require_nonempty_string(self.provider_id, "provider_id")
        _require_nonempty_string(self.endpoint_key, "endpoint_key")
        _require_nonempty_string(self.provider_model_id, "provider_model_id")
        _require_nonempty_string(self.backend_model_id, "backend_model_id")
        _require_optional_string(self.endpoint_guard, "endpoint_guard")
        if not is_int(self.source_version, minimum=1):
            raise ValueError("source_version must be a positive integer")
        _require_optional_string(self.source_content_version_id, "source_content_version_id")
        _require_nonempty_string(self.provider_draft_id, "provider_draft_id")
        _require_nonempty_string(self.target_resolution, "target_resolution")
        if not is_int(self.duration_seconds, minimum=1):
            raise ValueError("duration_seconds must be a positive integer")
        _require_nonempty_string(self.aspect_ratio, "aspect_ratio")
        if not is_bool(self.generate_audio):
            raise ValueError("generate_audio must be a boolean")
        _require_nonempty_string(self.service_tier, "service_tier")
        if self.audio_track is not None and type(self.audio_track) is not VideoAudioMode:
            raise ValueError("audio_track must be a video audio mode or null")
        _require_digest(self.request_digest, "request_digest")
        if self.request_digest != self._computed_digest():
            raise ValueError("draft upgrade checkpoint request_digest does not match checkpoint contents")

    def _digest_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "kind": self.kind,
            "task_id": self.task_id,
            "project_name": self.project_name,
            "script_file": self.script_file,
            "unit_id": self.unit_id,
            "resource_type": self.resource_type,
            "provider_id": self.provider_id,
            "endpoint_key": self.endpoint_key,
            "provider_model_id": self.provider_model_id,
            "backend_model_id": self.backend_model_id,
            "endpoint_guard": self.endpoint_guard,
            "source_version": self.source_version,
            "source_content_version_id": self.source_content_version_id,
            "provider_draft_id": self.provider_draft_id,
            "target_resolution": self.target_resolution,
            "duration_seconds": self.duration_seconds,
            "aspect_ratio": self.aspect_ratio,
            "generate_audio": self.generate_audio,
            "service_tier": self.service_tier,
            "prompt": self.prompt,
            "artifact_currency": self.artifact_currency.to_dict() if self.artifact_currency is not None else None,
            "audio_track": self.audio_track.value if self.audio_track is not None else None,
        }

    def _computed_digest(self) -> str:
        return canonical_json_digest(self._digest_payload())

    @classmethod
    def create(
        cls,
        *,
        task_id: str,
        project_name: str,
        script_file: str,
        unit_id: str,
        resource_type: Literal["videos", "reference_videos"],
        provider_id: str,
        endpoint_key: str,
        provider_model_id: str,
        backend_model_id: str,
        endpoint_guard: str | None,
        source_version: int,
        source_content_version_id: str | None,
        provider_draft_id: str,
        target_resolution: str,
        duration_seconds: int,
        aspect_ratio: str,
        generate_audio: bool,
        service_tier: str = "default",
        prompt: str = "",
        artifact_currency: VideoArtifactCurrencyFacts | None = None,
        audio_track: VideoAudioMode | None = None,
    ) -> Self:
        payload = {
            "schema_version": _DRAFT_UPGRADE_SCHEMA_VERSION,
            "kind": cls.CHECKPOINT_KIND,
            "task_id": task_id,
            "project_name": project_name,
            "script_file": script_file,
            "unit_id": unit_id,
            "resource_type": resource_type,
            "provider_id": provider_id,
            "endpoint_key": endpoint_key,
            "provider_model_id": provider_model_id,
            "backend_model_id": backend_model_id,
            "endpoint_guard": endpoint_guard,
            "source_version": source_version,
            "source_content_version_id": source_content_version_id,
            "provider_draft_id": provider_draft_id,
            "target_resolution": target_resolution.strip().lower(),
            "duration_seconds": duration_seconds,
            "aspect_ratio": aspect_ratio,
            "generate_audio": generate_audio,
            "service_tier": service_tier,
            "prompt": prompt,
            "artifact_currency": artifact_currency.to_dict() if artifact_currency is not None else None,
            "audio_track": audio_track.value if audio_track is not None else None,
        }
        return cls(
            schema_version=_DRAFT_UPGRADE_SCHEMA_VERSION,
            kind=cls.CHECKPOINT_KIND,
            task_id=task_id,
            project_name=project_name,
            script_file=script_file,
            unit_id=unit_id,
            resource_type=resource_type,
            provider_id=provider_id,
            endpoint_key=endpoint_key,
            provider_model_id=provider_model_id,
            backend_model_id=backend_model_id,
            endpoint_guard=endpoint_guard,
            source_version=source_version,
            source_content_version_id=source_content_version_id,
            provider_draft_id=provider_draft_id,
            target_resolution=target_resolution.strip().lower(),
            duration_seconds=duration_seconds,
            aspect_ratio=aspect_ratio,
            generate_audio=generate_audio,
            service_tier=service_tier,
            prompt=prompt,
            artifact_currency=artifact_currency,
            audio_track=audio_track,
            request_digest=canonical_json_digest(payload),
        )

    def to_dict(self) -> dict[str, Any]:
        return {**self._digest_payload(), "request_digest": self.request_digest}

    @classmethod
    def from_dict(cls, raw: object) -> Self:
        if not isinstance(raw, dict):
            raise ValueError("draft upgrade checkpoint must be a JSON object")
        if frozenset(raw.keys()) != cls._FIELDS:
            raise ValueError("draft upgrade checkpoint keys mismatch")
        raw_currency = raw["artifact_currency"]
        currency = VideoArtifactCurrencyFacts.from_dict(raw_currency) if raw_currency is not None else None
        raw_audio = raw["audio_track"]
        audio_track = VideoAudioMode(raw_audio) if raw_audio is not None else None
        return cls(
            schema_version=raw["schema_version"],
            kind=raw["kind"],
            task_id=raw["task_id"],
            project_name=raw["project_name"],
            script_file=raw["script_file"],
            unit_id=raw["unit_id"],
            resource_type=raw["resource_type"],
            provider_id=raw["provider_id"],
            endpoint_key=raw["endpoint_key"],
            provider_model_id=raw["provider_model_id"],
            backend_model_id=raw["backend_model_id"],
            endpoint_guard=raw["endpoint_guard"],
            source_version=raw["source_version"],
            source_content_version_id=raw["source_content_version_id"],
            provider_draft_id=raw["provider_draft_id"],
            target_resolution=raw["target_resolution"],
            duration_seconds=raw["duration_seconds"],
            aspect_ratio=raw["aspect_ratio"],
            generate_audio=raw["generate_audio"],
            service_tier=raw["service_tier"],
            prompt=raw["prompt"],
            artifact_currency=currency,
            audio_track=audio_track,
            request_digest=raw["request_digest"],
        )


def draft_upgrade_checkpoint_version_metadata(checkpoint: DraftUpgradeSubmissionCheckpoint) -> dict[str, object]:
    """正常转正片与续跑转正片共用的版本元数据。"""
    from lib.artifacts.video_draft import VIDEO_STAGE_METADATA_KEY, build_upgraded_stage_metadata

    metadata: dict[str, object] = {
        "execution_checkpoint_schema_version": checkpoint.schema_version,
        "execution_task_id": checkpoint.task_id,
        "execution_script_file": checkpoint.script_file,
        "execution_request_digest": checkpoint.request_digest,
        "execution_provider_id": checkpoint.provider_id,
        "execution_provider_model_id": checkpoint.provider_model_id,
        "execution_backend_model_id": checkpoint.backend_model_id,
        "execution_endpoint_guard": checkpoint.endpoint_guard,
        "execution_duration_seconds": checkpoint.duration_seconds,
        "execution_aspect_ratio": checkpoint.aspect_ratio,
        "execution_resolution": checkpoint.target_resolution,
        "execution_generate_audio": checkpoint.generate_audio,
        "execution_service_tier": checkpoint.service_tier,
        VIDEO_STAGE_METADATA_KEY: build_upgraded_stage_metadata(
            source_version=checkpoint.source_version,
            source_content_version_id=checkpoint.source_content_version_id,
            provider_draft_id=checkpoint.provider_draft_id,
            target_resolution=checkpoint.target_resolution,
        ).model_dump(mode="json"),
    }
    if checkpoint.artifact_currency is not None:
        metadata["artifact_video_currency"] = checkpoint.artifact_currency.to_dict()
    return metadata


VideoSubmissionCheckpoint = (
    FormalVideoSubmissionCheckpoint | DraftUpgradeSubmissionCheckpoint | FreeVideoSubmissionCheckpoint
)


def checkpoint_version_metadata(checkpoint: FormalVideoSubmissionCheckpoint) -> dict[str, object]:
    """Source facts shared by normal and resumed paid-version registration."""

    metadata: dict[str, object] = {
        "execution_checkpoint_schema_version": checkpoint.schema_version,
        "execution_task_id": checkpoint.task_id,
        "execution_script_file": checkpoint.script_file,
        "execution_request_digest": checkpoint.request_digest,
        "execution_capability": checkpoint.generation_type,
        "execution_provider_id": checkpoint.provider_id,
        "execution_provider_model_id": checkpoint.provider_model_id,
        "execution_backend_model_id": checkpoint.backend_model_id,
        "execution_endpoint_guard": checkpoint.endpoint_guard,
        "execution_prompt_sha256": checkpoint.prompt_sha256,
        "execution_duration_seconds": checkpoint.duration_seconds,
        "execution_aspect_ratio": checkpoint.aspect_ratio,
        "execution_resolution": checkpoint.resolution,
        "execution_generate_audio": checkpoint.generate_audio,
        "execution_service_tier": checkpoint.service_tier,
        "execution_seed": checkpoint.seed,
        "execution_visual_basis_digest": checkpoint.visual_basis_digest,
        "execution_provider_media": [
            item.to_dict(include_remote_identity=checkpoint.schema_version >= _SCHEMA_VERSION)
            for item in checkpoint.media
        ],
        "execution_reference_audio_targets": (
            list(checkpoint.reference_audio_targets) if checkpoint.reference_audio_targets is not None else None
        ),
    }
    if checkpoint.provider_asset_references:
        metadata["execution_provider_asset_references"] = [
            ref.to_dict() for ref in checkpoint.provider_asset_references
        ]
    if checkpoint.schema_version == _VISUAL_BASIS_SCHEMA_VERSION:
        assert checkpoint.legacy_artifact_visual_basis is not None
        metadata["artifact_visual_basis"] = checkpoint.legacy_artifact_visual_basis.to_dict()
    elif checkpoint.artifact_currency is not None:
        metadata["artifact_video_currency"] = checkpoint.artifact_currency.to_dict()
    return metadata


def load_task_video_checkpoint(task: dict[str, Any]) -> VideoSubmissionCheckpoint:
    """Strictly parse a video checkpoint and bind it to its owning task-row coordinates."""

    raw = task.get("execution_checkpoint_json")
    if not isinstance(raw, dict):
        raise ValueError("execution checkpoint must be a JSON object")
    kind = raw.get("kind")
    if kind == "free_video_submit":
        return FreeVideoSubmissionCheckpoint.load(task)
    if kind == _DRAFT_UPGRADE_CHECKPOINT_KIND:
        upgrade_cp = DraftUpgradeSubmissionCheckpoint.from_dict(raw)
        expected_task_type = "reference_video" if upgrade_cp.resource_type == "reference_videos" else "video"
        row_task_type = task.get("task_type")
        if row_task_type is not None and row_task_type != expected_task_type:
            raise ReferenceExecutionIdentityError(
                f"checkpoint kind={upgrade_cp.kind!r} does not match task type {row_task_type!r}"
            )
        for field, frozen, row_value in (
            ("task_id", upgrade_cp.task_id, task.get("task_id")),
            ("project_name", upgrade_cp.project_name, task.get("project_name")),
            ("script_file", upgrade_cp.script_file, task.get("script_file")),
            ("unit_id", upgrade_cp.unit_id, str(task.get("resource_id"))),
        ):
            if frozen != row_value:
                raise ReferenceExecutionIdentityError(
                    f"checkpoint {field}={frozen!r} does not match task row {row_value!r}"
                )
        return upgrade_cp
    checkpoint_type: type[ReferenceSubmissionCheckpoint] | type[StoryboardSubmissionCheckpoint]
    if kind == _CHECKPOINT_KIND:
        checkpoint_type = ReferenceSubmissionCheckpoint
        expected_task_type = "reference_video"
    elif kind == _STORYBOARD_CHECKPOINT_KIND:
        checkpoint_type = StoryboardSubmissionCheckpoint
        expected_task_type = "video"
    else:
        raise ValueError("unsupported video submission checkpoint kind")
    checkpoint = checkpoint_type.from_dict(raw)
    row_task_type = task.get("task_type")
    if row_task_type is not None and row_task_type != expected_task_type:
        raise ReferenceExecutionIdentityError(
            f"checkpoint kind={checkpoint.kind!r} does not match task type {row_task_type!r}"
        )
    expected = (
        ("task_id", checkpoint.task_id, task.get("task_id")),
        ("project_name", checkpoint.project_name, task.get("project_name")),
        ("script_file", checkpoint.script_file, task.get("script_file")),
        ("unit_id", checkpoint.unit_id, str(task.get("resource_id"))),
    )
    for field, frozen, row_value in expected:
        if frozen != row_value:
            raise ReferenceExecutionIdentityError(
                f"checkpoint {field}={frozen!r} does not match task row {row_value!r}"
            )
    return checkpoint


def classify_video_resume_state(
    task: dict[str, Any],
) -> tuple[VideoResumeState, VideoSubmissionCheckpoint | None]:
    """Classify all checkpoint/job combinations without consulting mutable project intent."""

    raw_checkpoint = task.get("execution_checkpoint_json")
    has_checkpoint_attempt = raw_checkpoint not in (None, "")
    has_job = bool(task.get("provider_job_id"))
    if not has_job:
        state = (
            VideoResumeState.CHECKPOINT_WITHOUT_JOB if has_checkpoint_attempt else VideoResumeState.NO_CHECKPOINT_NO_JOB
        )
        return state, None
    if not has_checkpoint_attempt:
        return VideoResumeState.IDENTITY_UNRECOVERABLE, None
    try:
        checkpoint = load_task_video_checkpoint(task)
    except TypeError, ValueError, IndexError:
        return VideoResumeState.IDENTITY_UNRECOVERABLE, None
    return VideoResumeState.READY, checkpoint


__all__ = [
    "CURRENCY_CHECKPOINT_SCHEMA_VERSIONS",
    "DraftUpgradeSubmissionCheckpoint",
    "FormalVideoSubmissionCheckpoint",
    "FreeVideoSubmissionCheckpoint",
    "ProviderAssetReference",
    "ProviderMediaInput",
    "ReferenceExecutionIdentityError",
    "ReferenceSubmissionCheckpoint",
    "StagedProviderMedia",
    "StoryboardSubmissionCheckpoint",
    "VideoResumeState",
    "VideoSubmissionCheckpoint",
    "checkpoint_version_metadata",
    "classify_video_resume_state",
    "cleanup_staged_provider_media",
    "cleanup_staged_provider_media_async",
    "draft_upgrade_checkpoint_version_metadata",
    "free_staging_path",
    "load_task_video_checkpoint",
    "stage_provider_media",
    "stage_provider_media_for_task",
    "staged_frozen_images",
    "staged_media_path",
    "staged_source_paths",
]
