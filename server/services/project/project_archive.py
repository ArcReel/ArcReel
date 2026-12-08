import asyncio
import json
import logging
import os
import secrets
import shutil
import stat
import tempfile
import zipfile
from collections.abc import AsyncGenerator, Callable, Generator, Iterator, Mapping
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, NoReturn, Protocol

from arcreel_market_core.validation_messages import MessageRef, ValidationMessage
from lib.agent.profile_manifest import refresh_relocated_skill_projections
from lib.artifacts.artifact_activation import (
    ensure_imported_artifact_target_state,
    snapshot_preserved_artifact_manifest,
    stage_preserved_artifact_claims,
    take_migrated_artifact_claims,
    verified_legacy_json_claims,
)
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ProjectArtifactManifestAdapter,
    decode_artifact_manifest_payload,
    encode_artifact_manifest_payload,
)
from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.rendered_artifact import RENDERS_DIRNAME
from lib.artifacts.sqlite_history import ResourceBatch, SQLiteHistory
from lib.artifacts.version_manager import VersionManager, selected_manual_upload_snapshot
from lib.asset_library.links import (
    UPLOADABLE_RESOURCE_TYPES,
    ArchivedLink,
    LinkHolder,
    adopt_archived_links,
    archivable_links,
)
from lib.catalog import query as catalog
from lib.config.resolver import VideoGenerationType, project_video_backend_ids
from lib.db.engine import AsyncSessionFactory
from lib.episode.episode_ledger import parse_positive_episode_num
from lib.infra.api_errors import BadGatewayError
from lib.infra.async_thread import EventLoopBridge, run_noninterruptible_async
from lib.infra.content_digest import digest_stream, sha256_file
from lib.infra.json_io import load_json
from lib.infra.path_safety import PathTraversalError, safe_join, try_safe_join
from lib.infra.project_write_journal import is_history_database_name
from lib.infra.validation_messages import ValidationResult, default_translate
from lib.material.formal_objects import (
    ObjectContentStorage,
    RemoteSaveFailedError,
    iter_version_records,
    stores_extension_remotely,
    stores_remotely,
)
from lib.material.project_media import commit_unversioned_media_file
from lib.material.storage import (
    CONTENT_DIGEST,
    CONTENT_VERSION_ID,
    STORAGE,
    ObjectLocator,
    new_content_version_id,
    normalize_media_extension,
    normalize_project_media_path,
)
from lib.material.work_files import (
    MaterialFetchFailedError,
    RemoteWorkFile,
    held_work_files,
    locked_remote_work_files,
)
from lib.project import deleted_projects
from lib.project.asset_types import ASSET_SPECS, asset_name_comparison_key, build_asset_entry, normalize_asset_name
from lib.project.data_validator import DataValidator
from lib.project.project_change_hints import emit_project_change_hint
from lib.project.project_manager import ProjectManager, project_names_lock
from lib.project.project_migration_failure import ProjectMigrationError, migration_failure_details
from lib.project.project_migration_report import (
    MigrationAdjustment,
    acknowledge_migration_report,
    extend_migration_report,
    visible_migration_report,
)
from lib.project.project_migrations.backups import is_migration_copy_name
from lib.project.project_migrations.runner import migrate_project_dir
from lib.project.project_schema import (
    CURRENT_PROJECT_SCHEMA_VERSION,
    MIN_SUPPORTED_APP_VERSION,
    MIN_SUPPORTED_PROJECT_SCHEMA_VERSION,
    SQLITE_HISTORY_SCHEMA_VERSION,
    parse_project_schema_version,
    parse_supported_project_schema_version,
    project_schema_is_current,
    project_schema_uses_sqlite_history,
)
from lib.project.resource_paths import (
    CHARACTER_DERIVATIVE_RESOURCE_TYPE,
    END_FRAME_RESOURCE_TYPE,
    resource_extension,
    resource_id_segments,
    resource_of_path,
    resource_relative_path,
)
from lib.script.reference_video.draft_validation import dialogue_speakers
from lib.script.reference_video.duration_migration import migrate_unit_durations
from lib.script.reference_video.text_parser import extract_mentions
from lib.script.script_skeleton import SKELETONS, resolve_declared_kind, resolve_kind_items
from lib.script.source_loader.migration import migrate_project_source_encoding
from server.services.project.project_retirement import RetireProject

FormalCommit = Callable[[str], AbstractContextManager[ObjectContentStorage | None]]


class ProviderAssetLinkArchive(Protocol):
    """归档携带的供应商素材关联在数据库里的读写，供工作线程里的同步导出与导入使用。"""

    def export(self, project_name: str, content_digests: dict[str, str]) -> list[ArchivedLink]:
        """项目里这些内容版本（身份 → 摘要）当前可用的关联。"""
        ...

    def restore(self, links: list[tuple[ArchivedLink, LinkHolder]]) -> int:
        """为导入项目写入核对过的关联并提交，返回写入条数。"""
        ...


@dataclass(frozen=True)
class _LinkArchiveOnLoop:
    bridge: EventLoopBridge
    session_factory: AsyncSessionFactory

    def export(self, project_name: str, content_digests: dict[str, str]) -> list[ArchivedLink]:
        return self.bridge.run(self._export(project_name, content_digests))

    def restore(self, links: list[tuple[ArchivedLink, LinkHolder]]) -> int:
        return self.bridge.run(self._restore(links))

    async def _export(self, project_name: str, content_digests: dict[str, str]) -> list[ArchivedLink]:
        async with self.session_factory() as session:
            return await archivable_links(session, project_name=project_name, content_digests=content_digests)

    async def _restore(self, links: list[tuple[ArchivedLink, LinkHolder]]) -> int:
        async with self.session_factory() as session:
            adopted = await adopt_archived_links(session, links)
            await run_noninterruptible_async(session.commit())
            return len(adopted)


def provider_asset_link_archive_on(
    bridge: EventLoopBridge, session_factory: AsyncSessionFactory
) -> ProviderAssetLinkArchive:
    """给工作线程里的导出与导入用的关联读写：投回 ``bridge`` 的事件循环执行，只能在工作线程里使用。"""
    return _LinkArchiveOnLoop(bridge, session_factory)


logger = logging.getLogger(__name__)

ARCHIVE_MANIFEST_NAME = "arcreel-export.json"
ARCHIVED_LINKS_KEY = "provider_asset_links"
ARCHIVE_FORMAT_VERSION = 2
ARCHIVE_SCRIPT_SCHEMA_VERSION = 2
DEFAULT_IMPORT_FILENAME = "imported-project.zip"
_ARTIFACT_ACTIVATION_ERRORS = (ArtifactManifestError, OSError, UnicodeError, ValueError)
_EXPORT_SNAPSHOT_ATTEMPTS = 3


class CurrentExportVersionRetention(Enum):
    """仅当前版本导出时，一类资源的版本历史在包里保留什么。

    当前内容一律从正式路径导出。保留的版本记录连同它指向的快照一起入包，其余记录与
    快照都不入包，包里的 versions.json 与快照文件因此一一对应。
    """

    NONE = "none"
    """不保留版本历史。"""

    SELECTED = "selected"
    """每个资源保留选中的记录与快照：导入激活凭它独立核验 typed media 的依据，手动上传的视频也凭它认领。"""

    MANUAL_UPLOAD = "manual_upload"
    """保留选中的手动上传记录及快照。分镜图与资产图的规划器凭这两项证据按上传字节判定时效。"""


CURRENT_EXPORT_VERSION_RETENTION: Mapping[str, CurrentExportVersionRetention] = MappingProxyType(
    {
        "storyboards": CurrentExportVersionRetention.MANUAL_UPLOAD,
        END_FRAME_RESOURCE_TYPE: CurrentExportVersionRetention.NONE,
        "grids": CurrentExportVersionRetention.NONE,
        CHARACTER_DERIVATIVE_RESOURCE_TYPE: CurrentExportVersionRetention.MANUAL_UPLOAD,
        "videos": CurrentExportVersionRetention.SELECTED,
        "reference_videos": CurrentExportVersionRetention.SELECTED,
        "audio": CurrentExportVersionRetention.SELECTED,
        **{spec.bucket_key: CurrentExportVersionRetention.MANUAL_UPLOAD for spec in ASSET_SPECS.values()},
    }
)


def _resolve_existing_asset(name: str, candidates: set[str]) -> str:
    """把剧本里的资产名解析为 *candidates* 中等价的真实名字；未命中原样返回。

    导入的剧本与 project.json 可以各自是 NFC/NFD 中的任一形态（登记闸口落 NFC，
    存量归档不迁移），按 ``lib.project.asset_types`` 的比对坐标系解析后才判得准成员关系：
    否则修复期会给已登记的资产补一条视觉同名的占位定义，或对其报 blocking 缺失。
    """
    if name in candidates:
        return name
    canonical = normalize_asset_name(name)
    for candidate in candidates:
        if normalize_asset_name(candidate) == canonical:
            return candidate
    return name


def _failure_location(exc: BaseException) -> str | None:
    """迁移拒绝点名的文件与集，作为诊断的定位。"""
    if not isinstance(exc, ProjectMigrationError) or exc.file is None:
        return None
    return exc.file if exc.episode is None else f"{exc.file} (episode {exc.episode})"


def _take_placeholder_adjustments(diagnostics: ArchiveDiagnostics) -> list[MigrationAdjustment]:
    """把修复期补的资产占位从诊断里取出，作为迁移报告的「已调整」。"""
    adjustments: list[MigrationAdjustment] = []
    kept: list[ArchiveDiagnostic] = []
    for item in diagnostics.auto_fixed:
        asset_type = item.code.removeprefix("placeholder_").removesuffix("_added")
        if asset_type not in ASSET_SPECS or item.code != f"placeholder_{asset_type}_added":
            kept.append(item)
            continue
        adjustments.append(
            MigrationAdjustment(
                code="placeholder_asset_added",
                params={"asset_type": asset_type, "name": str(item.message.params.get("name", ""))},
            )
        )
    diagnostics.auto_fixed = kept
    return adjustments


@dataclass(frozen=True)
class ArchiveMember:
    info: zipfile.ZipInfo
    parts: tuple[str, ...]
    is_dir: bool


@dataclass(frozen=True)
class ArchiveDiagnostic:
    """一条归档诊断。``message`` 是 locale-neutral 的结构化消息，渲染发生在消费边界。"""

    code: str
    message: ValidationMessage
    location: str | None = None

    def to_payload(self, translate: Callable[..., str] | None = None) -> dict[str, Any]:
        payload = {
            "code": self.code,
            "message": self.message.render(translate or default_translate),
        }
        if self.location:
            payload["location"] = self.location
        return payload


@dataclass
class ArchiveDiagnostics:
    blocking: list[ArchiveDiagnostic] = field(default_factory=list)
    auto_fixed: list[ArchiveDiagnostic] = field(default_factory=list)
    warnings: list[ArchiveDiagnostic] = field(default_factory=list)
    _seen: set[tuple[str, str, str, str | None]] = field(
        default_factory=set,
        init=False,
        repr=False,
    )

    def add(
        self,
        bucket: str,
        code: str,
        message: ValidationMessage,
        *,
        location: str | None = None,
    ) -> None:
        key = (bucket, code, message.render(default_translate), location)
        if key in self._seen:
            return
        self._seen.add(key)
        getattr(self, bucket).append(
            ArchiveDiagnostic(
                code=code,
                message=message,
                location=location,
            )
        )

    def extend_validation(self, validation: ValidationResult) -> None:
        for error in validation.error_messages:
            self.add("blocking", "validation_error", error)
        for warning in validation.warning_messages:
            self.add("warnings", "validation_warning", warning)

    def to_export_payload(self, translate: Callable[..., str] | None = None) -> dict[str, list[dict[str, Any]]]:
        return {
            "blocking": [item.to_payload(translate) for item in self.blocking],
            "auto_fixed": [item.to_payload(translate) for item in self.auto_fixed],
            "warnings": [item.to_payload(translate) for item in self.warnings],
        }

    def to_import_success_payload(self, translate: Callable[..., str] | None = None) -> dict[str, list[dict[str, Any]]]:
        return {
            "auto_fixed": [item.to_payload(translate) for item in self.auto_fixed],
            "warnings": [item.to_payload(translate) for item in self.warnings],
        }

    def to_import_error_payload(self, translate: Callable[..., str] | None = None) -> dict[str, list[dict[str, Any]]]:
        return {
            "blocking": [item.to_payload(translate) for item in self.blocking],
            "auto_fixable": [item.to_payload(translate) for item in self.auto_fixed],
            "warnings": [item.to_payload(translate) for item in self.warnings],
        }

    def blocking_messages(self) -> list[ValidationMessage]:
        return [item.message for item in self.blocking]

    def warning_messages(self) -> list[ValidationMessage]:
        return [item.message for item in self.warnings]


@dataclass(frozen=True)
class ProjectImportResult:
    project_name: str
    project: dict[str, Any]
    warnings: list[ValidationMessage]
    conflict_resolution: str
    diagnostics: dict[str, list[dict[str, Any]]]


class ProjectArchiveValidationError(ValueError):
    """归档导入/导出的用户可见失败。``detail`` / ``errors`` / ``warnings`` 均为结构化消息，
    由 router 按请求语言渲染。"""

    def __init__(
        self,
        detail: ValidationMessage,
        *,
        status_code: int = 400,
        errors: list[ValidationMessage] | None = None,
        warnings: list[ValidationMessage] | None = None,
        diagnostics: ArchiveDiagnostics | None = None,
        extra: dict[str, Any] | None = None,
    ):
        super().__init__(detail.render(default_translate))
        self.detail = detail
        self.status_code = status_code
        self.errors = errors or []
        self.warnings = warnings or []
        self.diagnostics = diagnostics
        self.extra = dict(extra or {})

    def render_errors(self, translate: Callable[..., str] | None = None) -> list[str]:
        return [error.render(translate or default_translate) for error in self.errors]

    def render_warnings(self, translate: Callable[..., str] | None = None) -> list[str]:
        return [warning.render(translate or default_translate) for warning in self.warnings]

    def diagnostics_payload(self, translate: Callable[..., str] | None = None) -> dict[str, list[dict[str, Any]]]:
        """导入失败响应里的诊断三桶；无诊断来源时给空桶，保持响应形状恒定。"""
        if self.diagnostics is None:
            return {"blocking": [], "auto_fixable": [], "warnings": []}
        return self.diagnostics.to_import_error_payload(translate)


def _registry_bucket_durations(
    project: dict[str, Any], generation_type: VideoGenerationType | None = None
) -> list[int] | None:
    ids = project_video_backend_ids(project, generation_type=generation_type)
    model_info = catalog.get_model(*ids) if ids is not None else None
    if model_info is None or not model_info.supported_durations:
        return None
    return list(model_info.supported_durations)


def _registry_supported_durations(project: dict[str, Any]) -> list[int] | None:
    """归档自报的视频模型在 registry 声明的时长全集；未声明型号或不在 registry 时为 None。

    只读 project.json 与 registry，不经能力合成也不收窄：导入在没有配置库会话的线程里跑，
    取不到视频请求事实，这份全集只用于给存量 per-shot 时长收编取档。参考生视频项目的单元按
    可用参考图落 r2v 或 i2v，取两桶声明全集的并集，任一桶查不到时为 None，与在线内容确认同口径。
    """
    if project.get("generation_mode") != "reference_video":
        return _registry_bucket_durations(project)
    with_references = _registry_bucket_durations(project, "r2v")
    without_references = _registry_bucket_durations(project, "i2v")
    if with_references is None or without_references is None:
        return None
    return sorted(set(with_references) | set(without_references))


class ProjectArchiveService:
    _ARCHIVE_EXCLUDED_ROOTS = frozenset({RENDERS_DIRNAME})
    _ROOT_VISIBLE_ENTRIES = frozenset(DataValidator.ALLOWED_ROOT_ENTRIES - _ARCHIVE_EXCLUDED_ROOTS)
    _AGENT_RUNTIME_EXCLUDES = frozenset({".agents", "AGENTS.md", ".claude", "CLAUDE.md"})

    def __init__(
        self,
        project_manager: ProjectManager,
        *,
        retire_project: RetireProject | None = None,
        formal_commit: FormalCommit | None = None,
        provider_asset_links: ProviderAssetLinkArchive | None = None,
    ):
        """``retire_project`` 收尾覆盖导入替换掉的现有项目，覆盖现有项目时必需。

        ``formal_commit`` 是导入图片的正式提交入口（``lib.material.formal_objects.formal_commit_on``），按目标实例的
        全局设置把导入的图片内容版本保存到本地或对象存储；缺省时一律本地保存。

        ``provider_asset_links`` 读写归档携带的供应商素材关联（:func:`provider_asset_link_archive_on`）；缺省时导出
        不带关联，导入也不写入。
        """
        self.project_manager = project_manager
        self._retire_project = retire_project
        self._formal_commit = formal_commit
        self._provider_asset_links = provider_asset_links
        self.validator = DataValidator(projects_dir=str(project_manager.projects_dir))

    @asynccontextmanager
    async def export_materials_held(self, project_name: str, *, scope: str = "full") -> AsyncGenerator[None]:
        """导出前取回这次归档要带的远端内容版本工作文件，并在上下文里登记使用，清理不会删掉它们。

        导出与导出诊断都须在这段上下文里执行：归档带的是图片的真实内容，工作文件被清理过时从对象存储取回并校验。
        项目不存在时什么也不做，由导出本身报告。

        Raises:
            MaterialConnectionUnavailableError, MaterialFetchFailedError: 远端内容取不回或与摘要不符。
        """
        self._validate_scope(scope)
        project_dir, paths = await asyncio.to_thread(self._export_work_file_paths, project_name, scope)
        if not paths:
            yield
            return
        async with held_work_files(project_dir, paths):
            yield

    def _export_work_file_paths(self, project_name: str, scope: str) -> tuple[Path, list[str]]:
        if not self.project_manager.project_exists(project_name):
            return Path(), []
        project_dir = self.project_manager.get_project_path(project_name)
        return project_dir, [item.path for item in self._exported_work_files(project_dir, scope)]

    def _exported_work_files(self, project_dir: Path, scope: str) -> list[RemoteWorkFile]:
        work_files = locked_remote_work_files(project_dir)
        if scope == "full" or not work_files:
            return work_files
        history = SQLiteHistory(project_dir)
        keys = {(item.resource_type, item.resource_id) for item in work_files if item.source != "media_locator"}
        versions = history.resources(keys) if history.is_enabled() else self._load_versions_payload(project_dir)
        _, retained = self._current_export_versions(versions)
        return [item for item in work_files if item.formal or item.path in retained]

    def _verify_remote_content(self, snapshot_dir: Path, scope: str) -> None:
        """校验快照中远端版本与无版本远端图片的内容摘要，并确认正式文件在场。"""
        for work_file in self._exported_work_files(snapshot_dir, scope):
            path = snapshot_dir / work_file.path
            if not path.is_file():
                raise MaterialFetchFailedError("work_file_missing")
            if (not work_file.formal or work_file.source == "media_locator") and sha256_file(path) != work_file.digest:
                raise MaterialFetchFailedError("content_mismatch")

    @staticmethod
    def _drop_remote_locators(payload: dict[str, Any]) -> bool:
        """去掉版本记录上的远端定位，返回是否改动。

        定位只在写入它的实例里有意义：导出不带出源实例的连接与桶，导入不按包里的定位读目标实例的桶。
        """
        changed = False
        for _resource_type, _resource_id, record in iter_version_records(payload):
            if STORAGE in record:
                del record[STORAGE]
                changed = True
        return changed

    def get_export_diagnostics(
        self,
        project_name: str,
        *,
        scope: str = "full",
        translate: Callable[..., str] | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        self._validate_scope(scope)
        if not self.project_manager.project_exists(project_name):
            raise FileNotFoundError(f"项目 '{project_name}' 不存在或未初始化")

        temp_dir, _, _, diagnostics = self._prepare_export_snapshot(project_name, scope=scope)
        temp_dir.cleanup()
        return diagnostics.to_export_payload(translate)

    def export_project(
        self,
        project_name: str,
        *,
        scope: str = "full",
    ) -> tuple[Path, str]:
        self._validate_scope(scope)
        if not self.project_manager.project_exists(project_name):
            raise FileNotFoundError(f"项目 '{project_name}' 不存在或未初始化")

        fd, archive_path_str = tempfile.mkstemp(
            prefix=f"{project_name}-",
            suffix=".zip",
        )
        os.close(fd)
        archive_path = Path(archive_path_str)

        temp_dir: tempfile.TemporaryDirectory[str] | None = None
        try:
            temp_dir, snapshot_dir, manifest, _ = self._prepare_export_snapshot(project_name, scope=scope)
            archived_links = self._archived_links(project_name, snapshot_dir, scope)
            if archived_links:
                manifest[ARCHIVED_LINKS_KEY] = [link.to_payload() for link in archived_links]
            with zipfile.ZipFile(
                archive_path,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
            ) as archive:
                self._write_directory_entry(archive, (project_name,))
                archive.writestr(
                    f"{project_name}/{ARCHIVE_MANIFEST_NAME}",
                    json.dumps(
                        manifest,
                        ensure_ascii=False,
                        indent=2,
                    ),
                )
                self._write_snapshot_members(
                    archive,
                    snapshot_dir,
                    project_name=project_name,
                    scope=scope,
                )
        except BaseException:
            archive_path.unlink(missing_ok=True)  # hard-delete: temp -- 导出失败的半成品归档
            raise
        finally:
            if temp_dir is not None:
                temp_dir.cleanup()

        download_name = f"{project_name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
        return archive_path, download_name

    def _archived_links(self, project_name: str, snapshot_dir: Path, scope: str) -> list[ArchivedLink]:
        """归档要带的供应商素材关联：包里每条版本记录所属内容版本的可用关联，摘要须与记录一致。

        仅当前版本的包按 ``CURRENT_EXPORT_VERSION_RETENTION`` 裁剪版本历史，没进包的版本记录不带关联。
        """
        if self._provider_asset_links is None:
            return []
        history = SQLiteHistory(snapshot_dir)
        if history.is_enabled():
            batches = history.iter_resources()
        else:
            batches = iter([self._load_versions_payload(snapshot_dir)])
        content_digests = {}
        for versions in batches:
            if scope == "current":
                versions, _ = self._current_export_versions(versions)
            for resource_type, _resource_id, record in iter_version_records(versions):
                identity, digest = record.get(CONTENT_VERSION_ID), record.get(CONTENT_DIGEST)
                if resource_type in UPLOADABLE_RESOURCE_TYPES and isinstance(identity, str) and isinstance(digest, str):
                    content_digests[identity] = digest
        return self._provider_asset_links.export(project_name, content_digests) if content_digests else []

    def _verified_archived_links(
        self, project_dir: Path, manifest: dict[str, Any] | None, project_name: str
    ) -> list[tuple[ArchivedLink, LinkHolder]]:
        """包里随带的关联中，内容版本身份与摘要都和暂存目录里的版本记录、快照的实际内容一致的那些。

        对不上的关联丢弃，不影响图片导入：关联证明的是这份内容与供应商素材对应，内容被改过就不再成立。
        """
        raw = (manifest or {}).get(ARCHIVED_LINKS_KEY)
        if self._provider_asset_links is None or not isinstance(raw, list) or not raw:
            return []
        versions = self._load_versions_payload(project_dir) or {}
        records: dict[str, tuple[str, str, dict[str, Any]]] = {}
        for resource_type, resource_id, record in iter_version_records(versions):
            content_version_id = record.get(CONTENT_VERSION_ID)
            if resource_type in UPLOADABLE_RESOURCE_TYPES and isinstance(content_version_id, str):
                records.setdefault(content_version_id, (resource_type, resource_id, record))
        snapshot_digests: dict[Path, str] = {}
        verified: list[tuple[ArchivedLink, LinkHolder]] = []
        for item in raw:
            link = ArchivedLink.from_payload(item)
            found = records.get(link.content_version_id) if link is not None else None
            if link is None or found is None:
                continue
            resource_type, resource_id, record = found
            snapshot = try_safe_join(project_dir, record["file"]) if isinstance(record.get("file"), str) else None
            if (
                record.get(CONTENT_DIGEST) != link.content_digest
                or type(record.get("version")) is not int
                or snapshot is None
                or not snapshot.is_file()
            ):
                continue
            if snapshot not in snapshot_digests:
                snapshot_digests[snapshot] = sha256_file(snapshot)
            if snapshot_digests[snapshot] != link.content_digest:
                continue
            holder = LinkHolder(
                project_name=project_name,
                content_version_id=link.content_version_id,
                content_digest=link.content_digest,
                resource_type=resource_type,
                resource_id=resource_id,
                version=record["version"],
                locator_path=record["file"],
            )
            verified.append((link, holder))
        if len(verified) < len(raw):
            logger.info("导入包随带的供应商素材关联有 %d 条与包内图片对不上，已丢弃", len(raw) - len(verified))
        return verified

    def _restore_archived_links(
        self, links: list[tuple[ArchivedLink, LinkHolder]], diagnostics: ArchiveDiagnostics
    ) -> None:
        """项目安装后写入核对过的关联。写入失败不撤销导入：图片照常可用，生成时按没有关联发送图片内容。"""
        if not links or self._provider_asset_links is None:
            return
        try:
            self._provider_asset_links.restore(links)
        except Exception:
            logger.exception("导入项目的供应商素材关联写入失败")
            diagnostics.add(
                "warnings",
                "provider_asset_links_not_restored",
                ValidationMessage("arch_provider_asset_links_not_restored", {"count": len(links)}),
            )

    @staticmethod
    def _raise_artifact_activation_validation_error(
        diagnostics: ArchiveDiagnostics,
        cause: Exception,
    ) -> NoReturn:
        diagnostics.add(
            "blocking",
            "artifact_activation_failed",
            ValidationMessage("arch_artifact_activation_failed", {"reason": str(cause)}),
            location=_failure_location(cause),
        )
        raise ProjectArchiveValidationError(
            ValidationMessage("arch_import_validation_failed"),
            errors=diagnostics.blocking_messages(),
            warnings=diagnostics.warning_messages(),
            diagnostics=diagnostics,
        ) from cause

    def _ledger_titles(self, project_dir: Path) -> list[dict[str, Any]]:
        project = self._load_json_file(project_dir / self.project_manager.PROJECT_FILE) or {}
        episodes = project.get("episodes")
        return [
            {"episode": entry["episode"], "title": entry.get("title") if isinstance(entry.get("title"), str) else ""}
            for entry in (episodes if isinstance(episodes, list) else [])
            if isinstance(entry, dict) and parse_positive_episode_num(entry.get("episode")) is not None
        ]

    @staticmethod
    def _raise_migration_validation_error(diagnostics: ArchiveDiagnostics, cause: Exception) -> NoReturn:
        """导入包的数据升级没能走完：带着原因拒绝导入，staging 随临时目录丢弃。

        数据本身被拒（读不出、结构违约）按校验失败返回；升级本身没能做完（磁盘、写入、程序缺陷）
        同样带原因，但按服务端错误返回。
        """
        detail = migration_failure_details(cause)[0]
        diagnostics.add(
            "blocking",
            "project_migration_failed",
            ValidationMessage("arch_project_migration_failed", {"reason": detail.violation}),
            location=_failure_location(cause),
        )
        data_rejected = isinstance(cause, _ARTIFACT_ACTIVATION_ERRORS) and not isinstance(cause, OSError)
        raise ProjectArchiveValidationError(
            ValidationMessage("arch_import_validation_failed"),
            status_code=400 if data_rejected else 500,
            errors=diagnostics.blocking_messages(),
            warnings=diagnostics.warning_messages(),
            diagnostics=diagnostics,
        ) from cause

    def import_project_archive(
        self,
        archive_path: Path,
        *,
        uploaded_filename: str | None = None,
        conflict_policy: str = "prompt",
        confirm_report: bool = False,
        translate: Callable[..., str] | None = None,
    ) -> ProjectImportResult:
        """导入归档。迁移报告非空且 ``confirm_report`` 为假时以 409 返回报告、不留下任何项目数据。"""
        if conflict_policy not in {"prompt", "rename", "overwrite"}:
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_invalid_conflict_policy"),
                errors=[ValidationMessage("arch_conflict_policy_unsupported", {"value": conflict_policy})],
            )

        try:
            with zipfile.ZipFile(archive_path) as archive:
                members = self._scan_archive_members(archive)
                root_parts, manifest = self._locate_project_root(archive, members)
                project_member = self._validate_archive_schema_version(archive, members, root_parts)

                with tempfile.TemporaryDirectory(prefix="arcreel-import-") as temp_dir:
                    staging_dir = Path(temp_dir) / "project"
                    staging_dir.mkdir(parents=True, exist_ok=True)

                    self._extract_archive_root(
                        archive,
                        members,
                        root_parts,
                        staging_dir,
                        project_member=project_member,
                    )

                    try:
                        preserved_manifest = (
                            decode_artifact_manifest_payload(manifest["artifact_manifest"])
                            if isinstance(manifest, dict) and "artifact_manifest" in manifest
                            else None
                        )
                        verified_json = (
                            verified_legacy_json_claims(staging_dir, preserved_manifest)
                            if preserved_manifest is not None
                            else frozenset()
                        )
                    except _ARTIFACT_ACTIVATION_ERRORS as exc:
                        self._raise_artifact_activation_validation_error(ArchiveDiagnostics(), exc)
                    self._confine_version_history(staging_dir)
                    diagnostics = self._repair_project_tree(staging_dir)
                    encoding_summary = migrate_project_source_encoding(staging_dir)
                    for failed_name in encoding_summary.failed:
                        diagnostics.add(
                            "warnings",
                            "source_encoding_unconverted",
                            ValidationMessage("arch_source_encoding_unconverted", {"name": failed_name}),
                        )
                    try:
                        staged = preserved_manifest is not None and stage_preserved_artifact_claims(
                            staging_dir, preserved_manifest
                        )
                    except _ARTIFACT_ACTIVATION_ERRORS as exc:
                        self._raise_artifact_activation_validation_error(diagnostics, exc)
                    try:
                        staged_version = parse_supported_project_schema_version(
                            self._load_project_file(staging_dir / "project.json")
                        )
                        if project_schema_uses_sqlite_history(staged_version):
                            source = staging_dir / "versions/versions.json"
                            SQLiteHistory(staging_dir).create(SQLiteHistory.read_exchange(source))
                            source.unlink()  # hard-delete: temp -- exchange payload in import staging
                        migrate_project_dir(staging_dir)
                    except Exception as exc:
                        self._raise_migration_validation_error(diagnostics, exc)
                    self._repair_unit_mentions_tree(staging_dir, diagnostics)
                    if preserved_manifest is not None and staged:
                        try:
                            preserved_manifest = take_migrated_artifact_claims(
                                staging_dir, preserved_manifest, verified_json=verified_json
                            )
                        except _ARTIFACT_ACTIVATION_ERRORS as exc:
                            self._raise_artifact_activation_validation_error(diagnostics, exc)
                    diagnostics.extend_validation(self.validator.validate_project_tree(staging_dir))
                    if diagnostics.blocking:
                        raise ProjectArchiveValidationError(
                            ValidationMessage("arch_import_validation_failed"),
                            errors=diagnostics.blocking_messages(),
                            warnings=diagnostics.warning_messages(),
                            diagnostics=diagnostics,
                        )
                    try:
                        import_skipped = ensure_imported_artifact_target_state(
                            staging_dir,
                            preserved_manifest=preserved_manifest,
                        )
                    except _ARTIFACT_ACTIVATION_ERRORS as exc:
                        self._raise_artifact_activation_validation_error(diagnostics, exc)

                    extend_migration_report(
                        staging_dir,
                        adjusted=_take_placeholder_adjustments(diagnostics),
                        skipped=import_skipped,
                    )
                    report = visible_migration_report(staging_dir)
                    if report is not None:
                        if not confirm_report:
                            raise ProjectArchiveValidationError(
                                ValidationMessage("arch_import_confirmation_required"),
                                status_code=409,
                                warnings=diagnostics.warning_messages(),
                                diagnostics=diagnostics,
                                extra={
                                    "confirmation_required": True,
                                    "migration_report": report.model_dump(mode="json"),
                                    "episodes": self._ledger_titles(staging_dir),
                                },
                            )
                        acknowledge_migration_report(staging_dir)

                    project = self._load_project_file(staging_dir / self.project_manager.PROJECT_FILE)
                    target_name = self._resolve_target_project_name(
                        project,
                        manifest=manifest,
                        root_parts=root_parts,
                        uploaded_filename=uploaded_filename,
                    )
                    self._ensure_standard_subdirs(staging_dir)
                    with (
                        self._prepare_project_dir(staging_dir, target_name) as prepared_dir,
                        project_names_lock(self.project_manager.layout),
                    ):
                        target_name, conflict_resolution = self._resolve_conflict(
                            target_name,
                            project_title=str(project.get("title") or "").strip(),
                            conflict_policy=conflict_policy,
                        )

                        archived_links = self._verified_archived_links(prepared_dir, manifest, target_name)

                        commit = (
                            self._formal_commit(target_name)
                            if self._formal_commit is not None and self._has_importable_images(prepared_dir)
                            else nullcontext(None)
                        )
                        with commit as storage:
                            if storage is not None:
                                self._track_current_images(prepared_dir)
                                try:
                                    self._store_imported_images(prepared_dir, storage)
                                except RemoteSaveFailedError as exc:
                                    raise BadGatewayError("archive_import_remote_save_failed", **exc.params) from exc
                                storage.track(self.project_manager.projects_dir / target_name)
                            target_dir = self.project_manager.projects_dir / target_name
                            if conflict_resolution == "overwritten" and target_dir.exists():
                                self._replace_project_dir(prepared_dir, target_dir)
                            else:
                                if conflict_resolution == "overwritten":
                                    conflict_resolution = "none"
                                self._install_prepared_project(prepared_dir, target_dir)
                    self._restore_archived_links(archived_links, diagnostics)

                    imported_project = self.project_manager.load_project(target_name)
                    emit_project_change_hint(
                        target_name,
                        source="webui",
                        changed_paths=[self.project_manager.PROJECT_FILE],
                    )

                    return ProjectImportResult(
                        project_name=target_name,
                        project=imported_project,
                        warnings=diagnostics.warning_messages(),
                        conflict_resolution=conflict_resolution,
                        diagnostics=diagnostics.to_import_success_payload(translate),
                    )
        except zipfile.BadZipFile as exc:
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_not_a_zip"),
                errors=[ValidationMessage.literal(str(exc))],
            ) from exc

    def _prepare_export_snapshot(
        self,
        project_name: str,
        *,
        scope: str,
    ) -> tuple[tempfile.TemporaryDirectory[str], Path, dict[str, Any], ArchiveDiagnostics]:
        source_dir = self.project_manager.get_project_path(project_name)
        temp_dir = tempfile.TemporaryDirectory(prefix="arcreel-export-")
        try:
            snapshot_dir = Path(temp_dir.name) / project_name
            source_manifest_entries = self._capture_stable_visible_tree(source_dir, snapshot_dir)
            self._verify_remote_content(snapshot_dir, scope)
            snapshot_versions_path = snapshot_dir / "versions" / "versions.json"
            snapshot_versions = self._load_json_file(snapshot_versions_path)
            if isinstance(snapshot_versions, dict) and self._drop_remote_locators(snapshot_versions):
                self._write_json_file(snapshot_versions_path, snapshot_versions)

            diagnostics = self._repair_project_tree(snapshot_dir)
            self._repair_unit_mentions_tree(snapshot_dir, diagnostics)
            diagnostics.extend_validation(self.validator.validate_project_tree(snapshot_dir))

            excluded_entries = self._collect_pass_through_entries(source_dir)
            for entry in excluded_entries:
                diagnostics.add(
                    "warnings",
                    "non_standard_entry_excluded",
                    ValidationMessage("arch_non_standard_entry_excluded", {"entry": entry}),
                    location=entry,
                )

            snapshot_project = self._load_json_file(snapshot_dir / self.project_manager.PROJECT_FILE)
            artifact_manifest = None
            if isinstance(snapshot_project, dict) and project_schema_is_current(snapshot_project):
                if source_manifest_entries is None:
                    raise ArtifactManifestError("archive snapshot has no matching Artifact Manifest state")
                artifact_manifest = encode_artifact_manifest_payload(
                    snapshot_preserved_artifact_manifest(
                        snapshot_dir,
                        source_manifest_entries,
                        ships_unselected_versions=scope == "full",
                    )
                )
            manifest = self._build_archive_manifest(
                project_name,
                snapshot_project,
                scope=scope,
                diagnostics=diagnostics.to_export_payload(),
                pass_through_entries=excluded_entries,
                artifact_manifest=artifact_manifest,
            )
            return temp_dir, snapshot_dir, manifest, diagnostics
        except BaseException:
            temp_dir.cleanup()
            raise

    def _build_archive_manifest(
        self,
        project_name: str,
        project: dict[str, Any] | None,
        *,
        scope: str,
        diagnostics: dict[str, Any],
        pass_through_entries: list[str],
        artifact_manifest: dict[str, object] | None,
    ) -> dict[str, Any]:
        project_payload = project or {}
        payload = {
            "format_version": ARCHIVE_FORMAT_VERSION,
            "script_schema_version": ARCHIVE_SCRIPT_SCHEMA_VERSION,
            "project_name": project_name,
            "project_title": project_payload.get("title", project_name),
            "content_mode": project_payload.get("content_mode", ""),
            "scope": scope,
            "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "export_diagnostics": diagnostics,
            "pass_through_entries": pass_through_entries,
        }
        if artifact_manifest is not None:
            payload["artifact_manifest"] = artifact_manifest
        return payload

    @staticmethod
    def _write_directory_entry(
        archive: zipfile.ZipFile,
        parts: tuple[str, ...],
    ) -> None:
        dirname = "/".join(parts).rstrip("/") + "/"
        info = zipfile.ZipInfo(dirname)
        info.external_attr = (0o40755 & 0xFFFF) << 16
        archive.writestr(info, b"")

    def _write_snapshot_members(
        self,
        archive: zipfile.ZipFile,
        snapshot_dir: Path,
        *,
        project_name: str,
        scope: str,
    ) -> None:
        is_current = scope == "current"
        retained_version_files: set[str] | frozenset[str] = set()
        store = SQLiteHistory(snapshot_dir)
        if store.is_enabled():
            retained: set[str] = set()

            def transform(payload: dict) -> dict:
                if is_current:
                    payload, paths = self._current_export_versions(payload)
                    retained.update(paths)
                self._drop_remote_locators(payload)
                return payload

            store.export_json(store.path.with_name("versions.json"), transform)
            retained_version_files = retained
        elif is_current:
            versions_path = snapshot_dir / "versions" / "versions.json"
            payload = self._load_json_file(versions_path) if versions_path.is_file() else None
            trimmed_versions, retained_version_files = self._current_export_versions(
                payload if isinstance(payload, dict) else {}
            )
            if versions_path.is_file():
                with versions_path.open("w", encoding="utf-8") as stream:
                    json.dump(trimmed_versions, stream, ensure_ascii=False)

        for current_dir, dirnames, filenames in os.walk(snapshot_dir):
            current_path = Path(current_dir)
            is_root = current_path == snapshot_dir
            dirnames[:] = [
                name
                for name in sorted(dirnames)
                if not name.startswith(".")
                and not (current_path / name).is_symlink()
                and not (is_root and name in self._AGENT_RUNTIME_EXCLUDES)
            ]

            relative_dir = current_path.relative_to(snapshot_dir)
            in_version_history = is_current and relative_dir.parts[:1] == ("versions",)
            if in_version_history:
                prefix = relative_dir.as_posix() + "/"
                dirnames[:] = [
                    name
                    for name in dirnames
                    if any(path.startswith(f"{prefix}{name}/") for path in retained_version_files)
                ]

            visible_files = [
                name
                for name in sorted(filenames)
                if not name.startswith(".")
                and not (relative_dir.parts == ("versions",) and is_history_database_name(name))
                and not (current_path / name).is_symlink()
                and not (is_root and name in self._AGENT_RUNTIME_EXCLUDES)
            ]
            if in_version_history:
                visible_files = [
                    name
                    for name in visible_files
                    if (relative_dir / name).as_posix() in retained_version_files
                    or (relative_dir.parts == ("versions",) and name == "versions.json")
                ]

            if relative_dir != Path("."):
                self._write_directory_entry(
                    archive,
                    (project_name, *relative_dir.parts),
                )

            for filename in visible_files:
                source_path = current_path / filename
                archive_name = Path(project_name, relative_dir, filename).as_posix()

                archive.write(source_path, arcname=archive_name)

    @staticmethod
    def _current_export_versions(payload: dict[str, Any]) -> tuple[dict[str, Any], frozenset[str]]:
        """Trim ``versions.json`` for a current-only export and name the snapshots that ship with it.

        Each bucket follows ``CURRENT_EXPORT_VERSION_RETENTION``; buckets of other
        resource types, and buckets that are not objects, are dropped.  Every retained record is the selected one and
        its managed snapshot is the only history file packed for that resource.
        """

        trimmed: dict[str, Any] = {}
        snapshots: set[str] = set()
        for resource_type, bucket in payload.items():
            retention = CURRENT_EXPORT_VERSION_RETENTION.get(resource_type, CurrentExportVersionRetention.NONE)
            if retention is CurrentExportVersionRetention.MANUAL_UPLOAD:
                if not isinstance(bucket, dict):
                    continue
                uploads: dict[str, Any] = {}
                for resource_id, resource_info in bucket.items():
                    snapshot = selected_manual_upload_snapshot(resource_info, resource_type)
                    if snapshot is None:
                        continue
                    upload = json.loads(json.dumps(resource_info))
                    upload["versions"] = [
                        record
                        for record in upload["versions"]
                        if isinstance(record, dict)
                        and record.get("version") == upload["current_version"]
                        and record.get("file") == snapshot
                    ]
                    uploads[resource_id] = upload
                    snapshots.add(snapshot)
                if uploads:
                    trimmed[resource_type] = uploads
            elif retention is CurrentExportVersionRetention.SELECTED:
                if not isinstance(bucket, dict):
                    continue
                selected_bucket = json.loads(json.dumps(bucket))
                trimmed[resource_type] = selected_bucket
                for resource_info in selected_bucket.values():
                    if not isinstance(resource_info, dict):
                        continue
                    current_ver = resource_info.get("current_version")
                    records = resource_info.get("versions", [])
                    if not isinstance(records, list):
                        continue
                    records = [
                        record
                        for record in records
                        if current_ver is not None and isinstance(record, dict) and record.get("version") == current_ver
                    ]
                    resource_info["versions"] = records
                    if len(records) == 1 and VersionManager.is_managed_snapshot_path(
                        resource_type, records[0].get("file")
                    ):
                        snapshots.add(records[0]["file"])
        return trimmed, frozenset(snapshots)

    def _capture_stable_visible_tree(
        self,
        source_dir: Path,
        target_dir: Path,
    ) -> dict[ArtifactKey, ArtifactManifestEntry] | None:
        """Copy one visible tree whose bytes and Manifest stayed unchanged.

        Export cannot atomically snapshot a directory with ordinary filesystem
        primitives.  Hold the shared formal-write lock around each attempt, then
        compare complete content signatures and the whole Manifest on both sides
        of the copy.  The comparison still rejects unmanaged filesystem changes
        that do not participate in the formal-write lock.
        """

        last_missing: FileNotFoundError | None = None
        for _attempt in range(_EXPORT_SNAPSHOT_ATTEMPTS):
            with project_metadata_lock(source_dir):
                if target_dir.exists():
                    shutil.rmtree(target_dir)  # hard-delete: temp -- 导出用的目录快照
                try:
                    history = SQLiteHistory(source_dir)
                    history_before = history.revision() if history.is_enabled() else None
                    manifest_before = self._source_manifest_entries(source_dir)
                    copied = self._copy_visible_tree(source_dir, target_dir)
                    copied_history: bytes | None = None
                    if history.is_enabled():
                        target_history = SQLiteHistory(target_dir)
                        history.backup_to(target_history)
                        copied_history = target_history.revision()
                    source_after = self._visible_tree_signature(source_dir)
                    manifest_after = self._source_manifest_entries(source_dir)
                    history_after = history.revision() if history.is_enabled() else None
                except FileNotFoundError as exc:
                    last_missing = exc
                    continue
            if (
                manifest_before == manifest_after
                and source_after == copied
                and history_before == history_after == copied_history
            ):
                return manifest_before
        if target_dir.exists():
            shutil.rmtree(target_dir)  # hard-delete: temp -- 导出用的目录快照
        raise ArtifactManifestError("project changed repeatedly while creating an archive snapshot") from last_missing

    def _source_manifest_entries(
        self,
        source_dir: Path,
    ) -> dict[ArtifactKey, ArtifactManifestEntry] | None:
        """源项目的完整 claim 快照；尚未进入清单体系的项目返回 ``None``。

        这道闸判的是「该项目有没有清单可保全」，不是产物读取口径，与写信封那处同判据。
        未进入体系的项目清单必然为空，而空清单与「这个项目一件产物都没有」在信封里长得
        一模一样：导入端见到信封就按保真路径原样落盘，项目里全部已生成产物会一次判
        missing、要用户重新付费生成。这类项目的归档不带信封，导入侧照常迁移并自证补录。
        """

        project = self._load_json_file(source_dir / self.project_manager.PROJECT_FILE)
        if not isinstance(project, dict) or not project_schema_is_current(project):
            return None
        if (
            parse_project_schema_version(project) >= SQLITE_HISTORY_SCHEMA_VERSION
            and not SQLiteHistory(source_dir).is_enabled()
        ):
            raise ArtifactManifestError("missing v21 version history: versions/history.sqlite3")
        return {
            key: entry
            for key, entry in ProjectArtifactManifestAdapter(source_dir).snapshot_entries().items()
            if entry.artifact_path.split("/", 1)[0] not in self._ARCHIVE_EXCLUDED_ROOTS
        }

    def _visible_tree_signature(self, root: Path) -> tuple[tuple[str, str], ...]:
        signature: list[tuple[str, str]] = []
        for current_path, relative_dir, filenames in self._iter_visible_tree(root):
            if relative_dir != Path("."):
                signature.append((f"{relative_dir.as_posix()}/", "directory"))
            for filename in filenames:
                path = current_path / filename
                signature.append(((relative_dir / filename).as_posix(), sha256_file(path)))
        return tuple(signature)

    def _iter_visible_tree(self, root: Path) -> Iterator[tuple[Path, Path, tuple[str, ...]]]:
        history = SQLiteHistory(root)
        retired_exchange = history.path.with_name("versions.json") if history.is_enabled() else None
        for current_dir, dirnames, filenames in os.walk(root):
            current_path = Path(current_dir)
            is_root = current_path == root

            def _visible_entry(name: str, *, current_path: Path = current_path, is_root: bool = is_root) -> bool:
                return (
                    not name.startswith(".")
                    and not (current_path / name).is_symlink()
                    and not (is_root and name in self._AGENT_RUNTIME_EXCLUDES)
                    and not (current_path == history.path.parent and is_history_database_name(name))
                    and not is_migration_copy_name(name)
                    and not (is_root and name not in self._ROOT_VISIBLE_ENTRIES)
                )

            dirnames[:] = [name for name in sorted(dirnames) if _visible_entry(name)]
            visible_files = tuple(
                name for name in sorted(filenames) if _visible_entry(name) and current_path / name != retired_exchange
            )
            yield current_path, current_path.relative_to(root), visible_files

    def _copy_visible_tree(self, source_dir: Path, target_dir: Path) -> tuple[tuple[str, str], ...]:
        target_dir.mkdir(parents=True, exist_ok=True)
        copied: list[tuple[str, str]] = []
        for current_path, relative_dir, filenames in self._iter_visible_tree(source_dir):
            destination_dir = target_dir / relative_dir
            destination_dir.mkdir(parents=True, exist_ok=True)
            if relative_dir != Path("."):
                copied.append((f"{relative_dir.as_posix()}/", "directory"))

            for filename in filenames:
                source_path = current_path / filename
                destination_path = destination_dir / filename
                destination_path.parent.mkdir(parents=True, exist_ok=True)
                with source_path.open("rb") as source, destination_path.open("wb") as destination:

                    def _copy_chunk(size: int, source=source, destination=destination) -> bytes:
                        chunk = source.read(size)
                        destination.write(chunk)
                        return chunk

                    hexdigest, _size, _content = digest_stream(_copy_chunk)
                shutil.copystat(source_path, destination_path, follow_symlinks=False)
                copied.append(((relative_dir / filename).as_posix(), hexdigest))
        return tuple(copied)

    def _repair_project_tree(self, project_dir: Path) -> ArchiveDiagnostics:
        diagnostics = ArchiveDiagnostics()
        project_path = project_dir / self.project_manager.PROJECT_FILE
        project = self._load_json_file(project_path)
        if project is None:
            diagnostics.add(
                "blocking",
                "invalid_project_json",
                ValidationMessage(
                    "arch_invalid_project_json",
                    {"file": self.project_manager.PROJECT_FILE, "path": project_path},
                ),
                location=self.project_manager.PROJECT_FILE,
            )
            return diagnostics

        basename_index = self._build_basename_index(project_dir)
        history = SQLiteHistory(project_dir)
        versions_payload = history if history.is_enabled() else self._load_versions_payload(project_dir)
        project_changed = False

        style_image_rel = project.get("style_image") or "style_reference.png"
        if self._repair_path_to_canonical(
            project_dir,
            project,
            field_name="style_image",
            canonical_rel=style_image_rel,
            location="project.style_image",
            diagnostics=diagnostics,
        ):
            project_changed = True

        characters = project.get("characters")
        if isinstance(characters, dict):
            for char_name, char_data in characters.items():
                if not isinstance(char_data, dict):
                    continue
                if self._repair_path_to_canonical(
                    project_dir,
                    char_data,
                    field_name="character_sheet",
                    canonical_rel=f"characters/{char_name}.png",
                    location=f"characters[{char_name}].character_sheet",
                    diagnostics=diagnostics,
                    resource_type="characters",
                    resource_id=char_name,
                    versions_payload=versions_payload,
                ):
                    project_changed = True
                if self._repair_path_to_canonical(
                    project_dir,
                    char_data,
                    field_name="reference_image",
                    canonical_rel=f"characters/refs/{char_name}.png",
                    location=f"characters[{char_name}].reference_image",
                    diagnostics=diagnostics,
                ):
                    project_changed = True
                audio_raw = char_data.get("reference_audio")
                audio_ext = Path(audio_raw).suffix if isinstance(audio_raw, str) and audio_raw.strip() else ""
                if self._repair_path_to_canonical(
                    project_dir,
                    char_data,
                    field_name="reference_audio",
                    canonical_rel=f"characters/refs_audio/{char_name}{audio_ext}",
                    location=f"characters[{char_name}].reference_audio",
                    diagnostics=diagnostics,
                ):
                    project_changed = True

        scenes = project.get("scenes")
        if isinstance(scenes, dict):
            for scene_name, scene_data in scenes.items():
                if not isinstance(scene_data, dict):
                    continue
                if self._repair_path_to_canonical(
                    project_dir,
                    scene_data,
                    field_name="scene_sheet",
                    canonical_rel=f"scenes/{scene_name}.png",
                    location=f"scenes[{scene_name}].scene_sheet",
                    diagnostics=diagnostics,
                    resource_type="scenes",
                    resource_id=scene_name,
                    versions_payload=versions_payload,
                ):
                    project_changed = True

        props = project.get("props")
        if isinstance(props, dict):
            for prop_name, prop_data in props.items():
                if not isinstance(prop_data, dict):
                    continue
                if self._repair_path_to_canonical(
                    project_dir,
                    prop_data,
                    field_name="prop_sheet",
                    canonical_rel=f"props/{prop_name}.png",
                    location=f"props[{prop_name}].prop_sheet",
                    diagnostics=diagnostics,
                    resource_type="props",
                    resource_id=prop_name,
                    versions_payload=versions_payload,
                ):
                    project_changed = True

        project_characters = {name for name, payload in (characters or {}).items() if isinstance(payload, dict)}
        project_scenes = {name for name, payload in (scenes or {}).items() if isinstance(payload, dict)}
        project_props = {name for name, payload in (props or {}).items() if isinstance(payload, dict)}
        products = project.get("products")
        if isinstance(products, dict):
            for product_name, product_data in products.items():
                if not isinstance(product_data, dict):
                    continue
                if self._repair_path_to_canonical(
                    project_dir,
                    product_data,
                    field_name="product_sheet",
                    canonical_rel=f"products/{product_name}.png",
                    location=f"products[{product_name}].product_sheet",
                    diagnostics=diagnostics,
                    resource_type="products",
                    resource_id=product_name,
                    versions_payload=versions_payload,
                ):
                    project_changed = True
                ref_images = product_data.get("reference_images")
                if isinstance(ref_images, list):
                    for idx, raw_ref in enumerate(ref_images):
                        if not isinstance(raw_ref, str) or not raw_ref.strip():
                            continue
                        normalized_ref = raw_ref.strip().replace("\\", "/")
                        if "/" not in normalized_ref:
                            candidate = f"products/refs/{normalized_ref}"
                            resolved_candidate = try_safe_join(project_dir, candidate)
                            if (
                                resolved_candidate is not None
                                and resolved_candidate.is_file()
                                and not resolved_candidate.is_symlink()
                            ):
                                ref_images[idx] = candidate
                                project_changed = True
                                diagnostics.add(
                                    "auto_fixed",
                                    "canonical_path_normalized",
                                    ValidationMessage(
                                        "arch_canonical_path_normalized",
                                        {
                                            "location": f"products[{product_name}].reference_images[{idx}]",
                                            "path": candidate,
                                        },
                                    ),
                                    location=f"products[{product_name}].reference_images[{idx}]",
                                )
                        elif normalized_ref != raw_ref:
                            ref_images[idx] = normalized_ref
                            project_changed = True
        project_products = {name for name, payload in (products or {}).items() if isinstance(payload, dict)}

        episodes = project.get("episodes")
        if isinstance(episodes, list):
            for index, episode_meta in enumerate(episodes):
                if not isinstance(episode_meta, dict):
                    continue

                script_location = f"episodes[{index}].script_file"
                script_file = episode_meta.get("script_file")
                if isinstance(script_file, str) and script_file.strip():
                    repaired_script = self._repair_relative_reference(
                        project_dir,
                        script_file,
                        default_dir="scripts",
                        basename_index=basename_index,
                        preferred_prefix="scripts/",
                    )
                    if repaired_script and repaired_script != script_file.replace("\\", "/"):
                        episode_meta["script_file"] = repaired_script
                        project_changed = True
                        diagnostics.add(
                            "auto_fixed",
                            "script_file_repaired",
                            ValidationMessage(
                                "arch_script_file_repaired",
                                {"location": script_location, "path": repaired_script},
                            ),
                            location=script_location,
                        )
                    script_path_rel = repaired_script or script_file.replace("\\", "/")
                else:
                    script_path_rel = None

                if not script_path_rel:
                    continue

                script_path = project_dir / script_path_rel
                if not script_path.exists():
                    if parse_positive_episode_num(episode_meta.get("episode")) is not None:
                        diagnostics.add(
                            "warnings",
                            "missing_script_file",
                            ValidationMessage(
                                "arch_missing_script_file_pending",
                                {"location": script_location, "path": script_path_rel},
                            ),
                            location=script_location,
                        )
                    else:
                        diagnostics.add(
                            "blocking",
                            "missing_script_file",
                            ValidationMessage(
                                "arch_missing_script_file",
                                {"location": script_location, "path": script_path_rel},
                            ),
                            location=script_location,
                        )
                    continue

                script_payload = self._load_json_file(script_path)
                if script_payload is None:
                    diagnostics.add(
                        "blocking",
                        "invalid_script_json",
                        ValidationMessage("arch_invalid_script_json", {"path": script_path_rel}),
                        location=script_location,
                    )
                    continue

                script_changed, project_changed_from_script = self._repair_script_payload(
                    project_dir,
                    script_path_rel=script_path_rel,
                    script_payload=script_payload,
                    project_payload=project,
                    project_characters=project_characters,
                    project_scenes=project_scenes,
                    project_props=project_props,
                    project_products=project_products,
                    versions_payload=versions_payload,
                    diagnostics=diagnostics,
                    basename_index=basename_index,
                )
                if script_changed:
                    self._write_json_file(script_path, script_payload)
                if project_changed_from_script:
                    project_changed = True

        if project_changed:
            self._write_json_file(project_path, project)

        return diagnostics

    def _repair_script_payload(
        self,
        project_dir: Path,
        *,
        script_path_rel: str,
        script_payload: dict[str, Any],
        project_payload: dict[str, Any],
        project_characters: set[str],
        project_scenes: set[str],
        project_props: set[str],
        project_products: set[str],
        versions_payload: SQLiteHistory | dict[str, Any],
        diagnostics: ArchiveDiagnostics,
        basename_index: dict[str, list[str]],
    ) -> tuple[bool, bool]:
        script_changed = False
        project_changed = False

        novel = script_payload.get("novel")
        if isinstance(novel, dict) and "source_file" in novel:
            novel.pop("source_file")
            script_changed = True
            diagnostics.add(
                "auto_fixed",
                "deprecated_source_file_removed",
                ValidationMessage("arch_deprecated_source_file_removed"),
                location=f"{script_path_rel}:novel.source_file",
            )

        for deprecated_field in ("characters_in_episode", "clues_in_episode"):
            if deprecated_field in script_payload:
                script_payload.pop(deprecated_field)
                script_changed = True
                diagnostics.add(
                    "auto_fixed",
                    "deprecated_field_removed",
                    ValidationMessage("arch_deprecated_field_removed", {"field": deprecated_field}),
                    location=f"{script_path_rel}:{deprecated_field}",
                )

        raw_content_mode = script_payload.get("content_mode") or project_payload.get("content_mode")
        if not isinstance(raw_content_mode, str):
            raise ValueError(f"未知或缺失 content_mode: {raw_content_mode!r}")
        content_mode = raw_content_mode
        generation_mode = project_payload.get("generation_mode")

        kind = resolve_declared_kind(content_mode, generation_mode)

        if kind == "video_units":
            units_changed = self._repair_video_units_payload(
                project_dir,
                script_path_rel=script_path_rel,
                script_payload=script_payload,
                project_payload=project_payload,
                content_mode=content_mode,
                versions_payload=versions_payload,
                diagnostics=diagnostics,
            )
            return script_changed or units_changed, project_changed

        items_key = kind
        raw_items, id_field, _kind = resolve_kind_items(script_payload, kind=kind)
        chars_field = SKELETONS[kind].chars_field
        assert chars_field is not None

        if not isinstance(raw_items, list):
            return script_changed, project_changed

        for index, item in enumerate(raw_items):
            if not isinstance(item, dict):
                continue

            location_prefix = f"{script_path_rel}:{items_key}[{index}]"
            resource_id = str(item.get(id_field) or "").strip()

            for legacy_field in ("clues_in_segment", "clues_in_scene", "clues"):
                if legacy_field in item:
                    item.pop(legacy_field)
                    script_changed = True
                    diagnostics.add(
                        "auto_fixed",
                        "deprecated_clue_field_removed",
                        ValidationMessage(
                            "arch_deprecated_clue_field_removed",
                            {"items_key": items_key, "index": index, "field": legacy_field},
                        ),
                        location=f"{location_prefix}.{legacy_field}",
                    )

            for asset_field in ("scenes", "props"):
                if asset_field not in item:
                    item[asset_field] = []
                    script_changed = True
                    diagnostics.add(
                        "auto_fixed",
                        f"missing_{asset_field}_field",
                        ValidationMessage(
                            "arch_missing_field_filled",
                            {"items_key": items_key, "index": index, "field": asset_field},
                        ),
                        location=f"{location_prefix}.{asset_field}",
                    )

            assets, assets_changed = self._backfill_generated_assets(
                item,
                content_mode=content_mode,
                label=items_key,
                index=index,
                location_prefix=location_prefix,
                diagnostics=diagnostics,
            )
            if assets_changed:
                script_changed = True

            characters = item.get(chars_field)
            if isinstance(characters, list):
                for character_name in characters:
                    if not isinstance(character_name, str):
                        continue
                    if self._add_placeholder_character(
                        project_payload,
                        project_characters,
                        character_name,
                        diagnostics,
                    ):
                        project_changed = True

            for asset_field, pool, asset_type in (
                ("scenes", project_scenes, "scene"),
                ("props", project_props, "prop"),
            ):
                refs = item.get(asset_field)
                if not isinstance(refs, list):
                    continue
                for name in refs:
                    if isinstance(name, str) and self._add_placeholder_asset(
                        project_payload, pool, asset_type, name, diagnostics
                    ):
                        project_changed = True

            if isinstance(assets, dict) and resource_id:
                for field_name, resource_type in (
                    ("storyboard_image", "storyboards"),
                    ("video_clip", "videos"),
                    ("narration_audio", "audio"),
                ):
                    if self._repair_path_to_canonical(
                        project_dir,
                        assets,
                        field_name=field_name,
                        canonical_rel=resource_relative_path(resource_type, resource_id),
                        location=f"{location_prefix}.generated_assets.{field_name}",
                        diagnostics=diagnostics,
                        resource_type=resource_type,
                        resource_id=resource_id,
                        versions_payload=versions_payload,
                    ):
                        script_changed = True

        return script_changed, project_changed

    def _backfill_generated_assets(
        self,
        item: dict[str, Any],
        *,
        content_mode: str,
        label: str,
        index: int,
        location_prefix: str,
        diagnostics: ArchiveDiagnostics,
    ) -> tuple[Any, bool]:
        """补全 item.generated_assets 的缺失字段，返回 (assets, changed)。"""
        assets = item.get("generated_assets")
        changed = False
        if isinstance(assets, dict):
            template = self.project_manager.create_generated_assets(content_mode)
            missing_keys = [key for key in template if key not in assets]
            if missing_keys:
                for key in missing_keys:
                    assets[key] = template[key]
                changed = True
                non_null_keys = sorted(k for k in missing_keys if template[k] is not None)
                if non_null_keys:
                    diagnostics.add(
                        "auto_fixed",
                        "generated_assets_defaults",
                        ValidationMessage(
                            "arch_generated_assets_defaults",
                            {"label": label, "index": index, "fields": ", ".join(non_null_keys)},
                        ),
                        location=f"{location_prefix}.generated_assets",
                    )
        else:
            if assets is None:
                code = "missing_generated_assets"
                message = ValidationMessage("arch_missing_generated_assets", {"label": label, "index": index})
            else:
                code = "invalid_generated_assets"
                message = ValidationMessage(
                    "arch_invalid_generated_assets",
                    {"label": label, "index": index, "actual": type(assets).__name__},
                )
            item["generated_assets"] = self.project_manager.create_generated_assets(content_mode)
            changed = True
            diagnostics.add(
                "auto_fixed",
                code,
                message,
                location=f"{location_prefix}.generated_assets",
            )
            assets = item["generated_assets"]
        return assets, changed

    def _add_placeholder_character(
        self,
        project_payload: dict[str, Any],
        project_characters: set[str],
        character_name: str,
        diagnostics: ArchiveDiagnostics,
    ) -> bool:
        """为缺失的角色引用补占位定义，返回是否改动 project_payload。

        成员判定经 :func:`_resolve_existing_asset`：已登记角色的另一种编码形式不再被
        当作缺失补进第二条占位定义（后写入胜出会盖掉真实的 sheet / 配音元数据）。
        """
        if _resolve_existing_asset(character_name, project_characters) in project_characters:
            return False
        project_payload.setdefault("characters", {})
        if not isinstance(project_payload.get("characters"), dict):
            return False
        project_payload["characters"][character_name] = {"description": ""}
        project_characters.add(character_name)
        diagnostics.add(
            "auto_fixed",
            "placeholder_character_added",
            ValidationMessage("arch_placeholder_character_added", {"name": character_name}),
            location=f"characters[{character_name}]",
        )
        return True

    @staticmethod
    def _add_placeholder_asset(
        project_payload: dict[str, Any],
        pool: set[str],
        asset_type: str,
        name: str,
        diagnostics: ArchiveDiagnostics,
    ) -> bool:
        """剧本引用了未定义的场景或道具：补一条不带描述的占位定义，返回是否改动 project_payload。"""
        if _resolve_existing_asset(name, pool) in pool:
            return False
        bucket_key = ASSET_SPECS[asset_type].bucket_key
        project_payload.setdefault(bucket_key, {})
        if not isinstance(project_payload.get(bucket_key), dict):
            return False
        project_payload[bucket_key][name] = build_asset_entry(asset_type, "")
        pool.add(name)
        diagnostics.add(
            "auto_fixed",
            f"placeholder_{asset_type}_added",
            ValidationMessage(
                "arch_placeholder_asset_added",
                {"asset_type": MessageRef(f"asset_type_{asset_type}"), "name": name},
            ),
            location=f"{bucket_key}[{name}]",
        )
        return True

    def _repair_video_units_payload(
        self,
        project_dir: Path,
        *,
        script_path_rel: str,
        script_payload: dict[str, Any],
        project_payload: dict[str, Any],
        content_mode: str,
        versions_payload: SQLiteHistory | dict[str, Any],
        diagnostics: ArchiveDiagnostics,
    ) -> bool:
        """修复 参考生视频剧本的 video_units，返回 script_changed。

        单元的引用不落盘，正文才是真相，因此本方法只碰结构与产物字段：per-unit 时长收编、
        generated_assets 补全、video_clip / video_thumbnail 路径规范化与版本回溯。正文里
        ``@[名称]`` 的自愈另走 :meth:`_repair_unit_mentions_tree`——它要等 schema 迁移把存量
        旧 ``shots`` 结构折成正文之后才有正文可读。
        video_uri 是远端 URL，不当作本地路径处理（否则会被同名 canonical 本地文件覆盖）。
        """
        raw_units = script_payload.get("video_units")
        if not isinstance(raw_units, list):
            return False

        migrated, migration_warnings = migrate_unit_durations(
            raw_units, supported_durations=_registry_supported_durations(project_payload)
        )
        changed = migrated
        for message in migration_warnings:
            diagnostics.add(
                "warnings",
                "reference_video_duration_migrated",
                message,
                location=script_path_rel,
            )

        for index, unit in enumerate(raw_units):
            if not isinstance(unit, dict):
                continue

            location_prefix = f"{script_path_rel}:video_units[{index}]"
            resource_id = str(unit.get("unit_id") or "").strip()

            assets, assets_changed = self._backfill_generated_assets(
                unit,
                content_mode=content_mode,
                label="video_units",
                index=index,
                location_prefix=location_prefix,
                diagnostics=diagnostics,
            )
            if assets_changed:
                changed = True

            if not (isinstance(assets, dict) and resource_id):
                continue

            if self._repair_path_to_canonical(
                project_dir,
                assets,
                field_name="video_clip",
                canonical_rel=resource_relative_path("reference_videos", resource_id),
                location=f"{location_prefix}.generated_assets.video_clip",
                diagnostics=diagnostics,
                resource_type="reference_videos",
                resource_id=resource_id,
                versions_payload=versions_payload,
            ):
                changed = True

            if self._repair_path_to_canonical(
                project_dir,
                assets,
                field_name="video_thumbnail",
                canonical_rel=f"reference_videos/thumbnails/{resource_id}.jpg",
                location=f"{location_prefix}.generated_assets.video_thumbnail",
                diagnostics=diagnostics,
            ):
                changed = True

        return changed

    def _repair_unit_mentions_tree(self, project_dir: Path, diagnostics: ArchiveDiagnostics) -> None:
        """迁移之后再扫一遍全部 video_units 正文：说话人缺定义补占位，其余未解析提及只警告。

        必须跑在 :func:`migrate_project_dir` **之后**：存量归档的单元把内容挂在旧 ``shots`` 结构上，
        正文是迁移折出来的，早跑一遍等于对着空正文自愈，占位角色与诊断都不会产生。
        本遍只改 ``project.json``（补占位角色），不改剧本。
        """
        project_path = project_dir / self.project_manager.PROJECT_FILE
        project = self._load_json_file(project_path)
        if project is None:
            return
        pools = {
            key: {name for name, payload in (project.get(key) or {}).items() if isinstance(payload, dict)}
            if isinstance(project.get(key), dict)
            else set[str]()
            for key in ("characters", "scenes", "props", "products")
        }
        episodes = project.get("episodes")
        if not isinstance(episodes, list):
            return

        project_changed = False
        for episode_meta in episodes:
            if not isinstance(episode_meta, dict):
                continue
            script_file = episode_meta.get("script_file")
            if not isinstance(script_file, str) or not script_file.strip():
                continue
            script_path = try_safe_join(project_dir, script_file)
            if script_path is None or not script_path.is_file():
                continue
            script_payload = self._load_json_file(script_path)
            if script_payload is None:
                continue
            raw_units = script_payload.get("video_units")
            if not isinstance(raw_units, list):
                continue
            script_path_rel = script_file.replace("\\", "/")
            for index, unit in enumerate(raw_units):
                if not isinstance(unit, dict):
                    continue
                if self._repair_unit_mentions(
                    unit,
                    project_payload=project,
                    project_characters=pools["characters"],
                    project_scenes=pools["scenes"],
                    project_props=pools["props"],
                    project_products=pools["products"],
                    index=index,
                    location_prefix=f"{script_path_rel}:video_units[{index}]",
                    diagnostics=diagnostics,
                ):
                    project_changed = True

        if project_changed:
            self._write_json_file(project_path, project)

    def _repair_unit_mentions(
        self,
        unit: dict[str, Any],
        *,
        project_payload: dict[str, Any],
        project_characters: set[str],
        project_scenes: set[str],
        project_props: set[str],
        project_products: set[str],
        index: int,
        location_prefix: str,
        diagnostics: ArchiveDiagnostics,
    ) -> bool:
        """自愈 video_unit 正文里的 ``@[名称]``：说话人缺定义补占位，其余未解析的只警告。

        正文是单元的唯一真相，参考图执行期才解析，未解析的提及只是「这一处不出参考图」，
        不阻断导入。说话人是例外：``@[角色]{台词}`` 的位置在语法上就断定它是角色，缺定义会
        让这句台词丢掉声音绑定，故与 narration/drama 同口径补占位角色。

        名字与 registered 集合的 key 可以是 NFC/NFD 中的任一形态，成员判定一律经
        :func:`_resolve_existing_asset`，与 narration/drama 分支同口径。

        返回是否补过占位角色（即 ``project_payload`` 是否改动）。
        """
        text = unit.get("text")
        if not isinstance(text, str) or not text.strip():
            return False

        project_changed = False
        for speaker in dialogue_speakers(text):
            name = asset_name_comparison_key(speaker)
            if _resolve_existing_asset(name, project_characters) in project_characters:
                continue
            if self._add_placeholder_character(project_payload, project_characters, name, diagnostics):
                project_changed = True

        unresolved: list[str] = []
        for name in extract_mentions(text):
            if any(
                _resolve_existing_asset(name, pool) in pool
                for pool in (project_characters, project_scenes, project_props, project_products)
            ):
                continue
            unresolved.append(name)

        if unresolved:
            diagnostics.add(
                "warnings",
                "unresolved_mention",
                ValidationMessage(
                    "arch_unit_unresolved_mentions",
                    {"index": index, "names": ", ".join(sorted(unresolved))},
                ),
                location=f"{location_prefix}.text",
            )
        return project_changed

    def _repair_path_to_canonical(
        self,
        project_dir: Path,
        payload: dict[str, Any],
        *,
        field_name: str,
        canonical_rel: str,
        location: str,
        diagnostics: ArchiveDiagnostics,
        resource_type: str | None = None,
        resource_id: str | None = None,
        versions_payload: SQLiteHistory | dict[str, Any] | None = None,
    ) -> bool:
        raw_value = payload.get(field_name)
        if not isinstance(raw_value, str) or not raw_value.strip():
            return False

        normalized_value = raw_value.strip().replace("\\", "/")
        canonical_path = project_dir / canonical_rel
        resolved_raw = self._resolve_existing_relative(project_dir, normalized_value)

        if canonical_path.exists():
            if resolved_raw and resolved_raw != canonical_rel:
                return False
            if normalized_value != canonical_rel:
                payload[field_name] = canonical_rel
                diagnostics.add(
                    "auto_fixed",
                    "canonical_path_normalized",
                    ValidationMessage("arch_canonical_path_normalized", {"location": location, "path": canonical_rel}),
                    location=location,
                )
                return True
            return False

        if resolved_raw:
            if (
                resource_type
                and resource_id
                and resolved_raw.startswith(f"versions/{resource_type}/")
                and Path(resolved_raw).name.startswith(f"{resource_id}_v")
            ) and self._materialize_current_file(
                project_dir / resolved_raw,
                canonical_path,
            ):
                payload[field_name] = canonical_rel
                diagnostics.add(
                    "auto_fixed",
                    "current_asset_materialized",
                    ValidationMessage(
                        "arch_current_asset_materialized",
                        {"location": location, "source": resolved_raw, "target": canonical_rel},
                    ),
                    location=location,
                )
                return True
            return False

        if resource_type and resource_id and versions_payload is not None:
            version_rel = self._resolve_version_file(
                project_dir,
                versions_payload,
                resource_type=resource_type,
                resource_id=resource_id,
            )
            if version_rel and self._materialize_current_file(
                project_dir / version_rel,
                canonical_path,
            ):
                payload[field_name] = canonical_rel
                diagnostics.add(
                    "auto_fixed",
                    "current_asset_restored_from_version",
                    ValidationMessage(
                        "arch_current_asset_restored_from_version",
                        {"location": location, "source": version_rel, "target": canonical_rel},
                    ),
                    location=location,
                )
                return True

        return False

    def _resolve_version_file(
        self,
        project_dir: Path,
        versions_payload: SQLiteHistory | dict[str, Any],
        *,
        resource_type: str,
        resource_id: str,
    ) -> str | None:
        if isinstance(versions_payload, SQLiteHistory):
            versions_payload = versions_payload.resources([(resource_type, resource_id)])
        type_payload = versions_payload.get(resource_type, {})
        resource_info = type_payload.get(resource_id) if isinstance(type_payload, dict) else None
        if isinstance(resource_info, dict):
            current_version = resource_info.get("current_version")
            versions = resource_info.get("versions", [])
            if current_version is not None and isinstance(versions, list):
                for version in versions:
                    if (
                        isinstance(version, dict)
                        and version.get("version") == current_version
                        and isinstance(version.get("file"), str)
                    ):
                        rel_path = version["file"].replace("\\", "/")
                        if self._resolve_existing_relative(project_dir, rel_path):
                            return rel_path

        version_dir = project_dir / "versions" / resource_type
        if not version_dir.exists():
            return None

        prefix = f"{resource_id}_v"
        extension = resource_extension(resource_type)
        candidates: list[str] = [
            candidate.relative_to(project_dir).as_posix()
            for candidate in sorted(version_dir.iterdir(), key=lambda path: path.name)
            if candidate.is_file() and candidate.name.startswith(prefix) and candidate.suffix == extension
        ]

        if len(candidates) == 1:
            return candidates[0]
        return None

    def _repair_relative_reference(
        self,
        project_dir: Path,
        raw_value: str,
        *,
        default_dir: str,
        basename_index: dict[str, list[str]],
        preferred_prefix: str | None = None,
        allow_single_preferred_candidate: bool = False,
    ) -> str | None:
        normalized = raw_value.strip().replace("\\", "/")
        if not normalized:
            return None

        resolved = self._resolve_existing_relative(
            project_dir,
            normalized,
            default_dir=default_dir,
        )
        if resolved:
            return resolved

        if "/" not in normalized:
            basename = Path(normalized).name
            preferred_matches = [
                candidate
                for candidate in basename_index.get(basename, [])
                if candidate.startswith(preferred_prefix or "")
            ]
            if len(preferred_matches) == 1:
                return preferred_matches[0]

            all_matches = basename_index.get(basename, [])
            if len(all_matches) == 1:
                return all_matches[0]

        if allow_single_preferred_candidate and preferred_prefix:
            preferred_candidates = sorted(
                {
                    candidate
                    for candidates in basename_index.values()
                    for candidate in candidates
                    if candidate.startswith(preferred_prefix)
                }
            )
            if len(preferred_candidates) == 1:
                return preferred_candidates[0]

        return None

    def _build_basename_index(self, project_dir: Path) -> dict[str, list[str]]:
        index: dict[str, list[str]] = {}
        for item in sorted(project_dir.rglob("*")):
            if not item.is_file() or item.is_symlink():
                continue
            relative = item.relative_to(project_dir)
            if self._is_hidden_path(relative) or (
                relative.parts[:-1] == ("versions",) and is_history_database_name(item.name)
            ):
                continue
            index.setdefault(item.name, []).append(relative.as_posix())
        return index

    def _confine_version_history(self, project_dir: Path) -> None:
        """Keep only typed history buckets and require every record to name a managed snapshot.

        Buckets of resource types this version does not know (such as ``clues``
        left behind by the v0→v1 migration) are dropped before installation.  In a
        typed bucket, a malformed resource entry or history, or a single record
        that is not an object naming a managed snapshot path, rejects the whole
        package.
        """

        versions_path = project_dir / "versions" / "versions.json"

        def _raise_malformed_history(cause: BaseException | None = None) -> NoReturn:
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[ValidationMessage("arch_version_history_malformed", {"location": "versions/versions.json"})],
            ) from cause

        payload = self._load_json_file(versions_path)
        if not isinstance(payload, dict):
            project = self._load_json_file(project_dir / "project.json")
            raw_version = project.get("schema_version") if isinstance(project, dict) else None
            if versions_path.exists() or (type(raw_version) is int and raw_version >= SQLITE_HISTORY_SCHEMA_VERSION):
                _raise_malformed_history()
            return

        unknown = [key for key in payload if key not in VersionManager.RESOURCE_TYPES]
        if unknown:
            try:
                staged_version = parse_supported_project_schema_version(
                    self._load_project_file(project_dir / "project.json")
                )
            except ValueError as exc:
                self._raise_migration_validation_error(ArchiveDiagnostics(), exc)
            if project_schema_uses_sqlite_history(staged_version):
                try:
                    SQLiteHistory.read_exchange(versions_path)
                except ValueError as exc:
                    _raise_malformed_history(exc)
        for key in unknown:
            records = sum(len(history) for _, history in self._iter_version_histories(payload.pop(key)))
            logger.info("导入包的版本历史含未知资源类型桶 %r（%d 条版本记录），已剔除", key, records)

        errors: list[ValidationMessage] = []
        for resource_type, bucket in payload.items():
            if not isinstance(bucket, dict):
                errors.append(ValidationMessage("arch_version_history_malformed", {"location": resource_type}))
                continue
            for resource_id, info in bucket.items():
                location = f"{resource_type}/{resource_id}"
                history = info.get("versions", []) if isinstance(info, dict) else None
                if not isinstance(history, list) or not all(isinstance(record, dict) for record in history):
                    errors.append(ValidationMessage("arch_version_history_malformed", {"location": location}))
                elif not all(
                    VersionManager.is_managed_snapshot_path(resource_type, record.get("file")) for record in history
                ):
                    errors.append(ValidationMessage("arch_version_snapshot_path_unmanaged", {"location": location}))
        if errors:
            raise ProjectArchiveValidationError(ValidationMessage("arch_import_validation_failed"), errors=errors)
        dropped_locators = self._drop_remote_locators(payload)
        if unknown or dropped_locators:
            self._write_json_file(versions_path, payload)

    def _importable_image_records(self, project_dir: Path) -> tuple[dict[str, Any], list[tuple[dict[str, Any], Path]]]:
        """暂存目录的版本历史，以及其中可保存到对象存储的图片版本记录与快照文件。"""
        store = SQLiteHistory(project_dir)
        if store.is_enabled():
            payload = store.resources(key for key in store.resource_keys() if stores_remotely(key[0]))
        else:
            payload = self._load_versions_payload(project_dir)
        records = []
        for resource_type, _resource_id, record in iter_version_records(payload):
            if not stores_remotely(resource_type) or not isinstance(record.get("file"), str):
                continue
            snapshot = try_safe_join(project_dir, record["file"])
            if snapshot is not None and snapshot.is_file():
                records.append((record, snapshot))
        return payload, records

    def _has_importable_images(self, project_dir: Path) -> bool:
        return bool(
            self._importable_image_records(project_dir)[1]
            or self._untracked_current_images(project_dir)
            or self._importable_unversioned_images(project_dir)
        )

    def _importable_unversioned_images(self, project_dir: Path) -> list[tuple[str, Path]]:
        """暂存目录里 4 类在用无版本图片：风格参考图、角色原图、商品原图列表与分镜尾帧。"""
        project = self._load_json_file(project_dir / self.project_manager.PROJECT_FILE)
        if not isinstance(project, dict):
            return []

        store = SQLiteHistory(project_dir)
        versioned_keys = store.resource_keys() if store.is_enabled() else set()
        seen: set[str] = set()
        result: list[tuple[str, Path]] = []

        def _collect(raw_value: object, *, default_dir: str | None = None) -> None:
            if not isinstance(raw_value, str) or not raw_value.strip():
                return
            resolved_rel = self._resolve_existing_relative(project_dir, raw_value, default_dir=default_dir)
            if resolved_rel is None:
                return
            try:
                normalized_rel = normalize_project_media_path(resolved_rel)
            except ValueError:
                return
            if normalized_rel in seen:
                return
            path = try_safe_join(project_dir, normalized_rel)
            if path is None or not path.is_file() or path.is_symlink():
                return
            if not stores_extension_remotely(path.suffix):
                return
            resource = resource_of_path(normalized_rel)
            if resource is not None and (resource[0] != END_FRAME_RESOURCE_TYPE or resource in versioned_keys):
                return
            seen.add(normalized_rel)
            result.append((normalized_rel, path))

        _collect(project.get("style_image"))

        characters = project.get("characters")
        if isinstance(characters, dict):
            for _char_name, char_data in sorted(characters.items()):
                if isinstance(char_data, dict):
                    _collect(char_data.get("reference_image"), default_dir="characters/refs")

        products = project.get("products")
        if isinstance(products, dict):
            for _prod_name, prod_data in sorted(products.items()):
                if not isinstance(prod_data, dict):
                    continue
                ref_images = prod_data.get("reference_images")
                if isinstance(ref_images, list):
                    for ref_img in ref_images:
                        _collect(ref_img, default_dir="products/refs")

        episodes = project.get("episodes")
        if isinstance(episodes, list):
            for episode_meta in episodes:
                if not isinstance(episode_meta, dict):
                    continue
                script_file = episode_meta.get("script_file")
                if not isinstance(script_file, str) or not script_file.strip():
                    continue
                script_path = try_safe_join(project_dir, script_file)
                if script_path is None or not script_path.is_file():
                    continue
                script_payload = self._load_json_file(script_path)
                if not isinstance(script_payload, dict):
                    continue
                raw_content_mode = script_payload.get("content_mode") or project.get("content_mode")
                if not isinstance(raw_content_mode, str):
                    continue
                try:
                    kind = resolve_declared_kind(raw_content_mode, project.get("generation_mode"))
                except ValueError:
                    continue
                if kind == "video_units":
                    continue
                raw_items, _id_field, _kind = resolve_kind_items(script_payload, kind=kind)
                if not isinstance(raw_items, list):
                    continue
                for item in raw_items:
                    if isinstance(item, dict):
                        _collect(item.get("end_frame_image"), default_dir="end_frames")

        return result

    def _untracked_current_images(self, project_dir: Path) -> list[tuple[str, str, Path]]:
        """暂存目录里没有版本记录的当前正式图片：``(资源类型, 资源 ID, 文件)``。

        生成图片的当前正式文件可随仅当前版本的包导入，版本记录按 ``CURRENT_EXPORT_VERSION_RETENTION`` 裁剪。
        资产图以 project.json 的资产图字段为准，其余图片取规范路径。尾帧不经存储选择，不在其列。
        """
        payload = self._load_versions_payload(project_dir)
        project = self._load_json_file(project_dir / self.project_manager.PROJECT_FILE)
        project = project if isinstance(project, dict) else {}

        candidates: dict[tuple[str, str], str] = {}
        for spec in ASSET_SPECS.values():
            bucket = project.get(spec.bucket_key)
            for name, entry in bucket.items() if isinstance(bucket, dict) else ():
                sheet = entry.get(spec.sheet_field) if isinstance(entry, dict) else None
                if isinstance(sheet, str) and sheet:
                    candidates[(spec.bucket_key, str(name))] = sheet
        for resource_type in ("storyboards", "grids", CHARACTER_DERIVATIVE_RESOURCE_TYPE):
            segments = resource_id_segments(resource_type)
            sample = Path(resource_relative_path(resource_type, "/".join(["x"] * segments)))
            subdir = project_dir / sample.parents[segments - 1]
            for path in sorted(subdir.rglob(f"*{resource_extension(resource_type)}")) if subdir.is_dir() else ():
                rel = path.relative_to(project_dir).as_posix()
                resource = resource_of_path(rel)
                if resource is not None and resource[0] == resource_type:
                    candidates.setdefault(resource, rel)

        result: list[tuple[str, str, Path]] = []
        for (resource_type, resource_id), rel in candidates.items():
            if not stores_remotely(resource_type) or resource_type == END_FRAME_RESOURCE_TYPE:
                continue
            bucket = payload.get(resource_type)
            history = bucket.get(resource_id) if isinstance(bucket, dict) else None
            if isinstance(history, dict) and history.get("versions"):
                continue
            path = try_safe_join(project_dir, rel)
            if path is not None and path.is_file() and not path.is_symlink():
                result.append((resource_type, resource_id, path))
        return result

    def _track_current_images(self, project_dir: Path) -> None:
        """为没有版本记录的当前正式图片补登一条内容版本（同 ``VersionManager.ensure_current_tracked``）。

        只在目标实例把新图片保存到对象存储时调用；导入到本地时照旧不补登，仅当前版本的范围语义不变。
        """
        versions = VersionManager(project_dir)
        for resource_type, resource_id, path in self._untracked_current_images(project_dir):
            versions.ensure_current_tracked(resource_type, resource_id, path, prompt="")

    def _store_imported_images(self, project_dir: Path, storage: ObjectContentStorage) -> None:
        """把暂存目录里的版本化与无版本图片保存为目标实例的正式对象，并写入对应定位表。

        早于内容版本身份的记录先补写身份与摘要（同 ``VersionManager.ensure_content_version``）。快照内容与记录的
        摘要不符时这条版本照旧本地保存，与导入到本地的结果一致。同字节同规范扩展名的图片共用一个对象，只保存一次。
        """
        payload, records = self._importable_image_records(project_dir)
        stored: dict[tuple[str, str], ObjectLocator] = {}
        for record, snapshot in records:
            digest = sha256_file(snapshot)
            if not isinstance(record.get(CONTENT_VERSION_ID), str):
                record[CONTENT_VERSION_ID] = new_content_version_id()
            if not isinstance(record.get(CONTENT_DIGEST), str):
                record[CONTENT_DIGEST] = digest
            if record[CONTENT_DIGEST] != digest:
                continue
            normalized_ext = normalize_media_extension(snapshot.suffix)
            key = (digest, normalized_ext)
            if key not in stored:
                stored[key] = storage.store(snapshot, digest, extension=normalized_ext)
            record[STORAGE] = stored[key].to_record()
        if records:
            if isinstance(payload, ResourceBatch):
                SQLiteHistory(project_dir).save(payload)
            else:
                self._write_json_file(project_dir / "versions" / "versions.json", payload)

        for rel_path, source_path in self._importable_unversioned_images(project_dir):
            digest = sha256_file(source_path)
            normalized_ext = normalize_media_extension(source_path.suffix)
            key = (digest, normalized_ext)
            if key not in stored:
                stored[key] = storage.store(source_path, digest, extension=normalized_ext)
            commit_unversioned_media_file(
                project_dir,
                rel_path,
                source_path,
                extension=normalized_ext,
                retain_stored=stored[key],
                retain_digest=digest,
            )

    @staticmethod
    def _iter_version_histories(bucket: object) -> Iterator[tuple[str, list[Any]]]:
        """Yield ``(resource_id, versions)`` for well-formed entries of one versions.json bucket.

        Only used to count records of dropped buckets; typed buckets are validated strictly.
        """

        if not isinstance(bucket, dict):
            return
        for resource_id, info in bucket.items():
            history = info.get("versions") if isinstance(info, dict) else None
            if isinstance(history, list):
                yield str(resource_id), history

    def _load_versions_payload(self, project_dir: Path) -> dict[str, Any]:
        history = SQLiteHistory(project_dir)
        if history.is_enabled():
            return history.snapshot()
        versions_path = project_dir / "versions" / "versions.json"
        payload = self._load_json_file(versions_path)
        if payload is None:
            return {
                "storyboards": {},
                "videos": {},
                "characters": {},
                "scenes": {},
                "props": {},
            }
        return payload

    def _collect_pass_through_entries(self, project_dir: Path) -> list[str]:
        entries: list[str] = []
        if not project_dir.exists():
            return entries

        for child in sorted(project_dir.iterdir(), key=lambda item: item.name):
            if self._is_hidden_path(Path(child.name)):
                continue
            if child.name in self._AGENT_RUNTIME_EXCLUDES or child.name in self._ARCHIVE_EXCLUDED_ROOTS:
                continue
            if child.name not in self._ROOT_VISIBLE_ENTRIES:
                entries.append(child.name)
        return entries

    @staticmethod
    def _is_hidden_path(path: Path) -> bool:
        return any(part.startswith(".") or part == "__MACOSX" for part in path.parts)

    def _materialize_current_file(self, source_path: Path, target_path: Path) -> bool:
        if not source_path.exists() or source_path.resolve() == target_path.resolve():
            return False
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, target_path)
        return True

    def _resolve_existing_relative(
        self,
        project_dir: Path,
        raw_path: str,
        *,
        default_dir: str | None = None,
    ) -> str | None:
        normalized = raw_path.strip().replace("\\", "/")
        if not normalized:
            return None

        candidates = [Path(normalized)]
        if default_dir and len(candidates[0].parts) == 1:
            candidates.append(Path(default_dir) / candidates[0])

        seen: set[str] = set()
        for candidate in candidates:
            key = candidate.as_posix()
            if key in seen:
                continue
            seen.add(key)

            resolved = try_safe_join(project_dir, candidate)
            if resolved is None:
                continue

            if resolved.exists():
                return candidate.as_posix()

        return None

    def _resolve_json_path(self, path: Path) -> Path | None:
        """归档读写只允许落在项目目录或系统临时目录内；越界返回 None。"""
        for base in (self.project_manager.projects_dir, tempfile.gettempdir()):
            resolved = try_safe_join(base, path)
            if resolved is not None:
                return resolved
        return None

    def _load_json_file(self, path: Path) -> dict[str, Any] | None:
        real = self._resolve_json_path(path)
        if real is None:
            logger.warning("路径越界，拒绝读取: %s", path)
            return None
        try:
            return load_json(real)
        except OSError, UnicodeDecodeError, json.JSONDecodeError:
            return None

    def _write_json_file(self, path: Path, payload: dict[str, Any]) -> None:
        real = self._resolve_json_path(path)
        if real is None:
            raise ValueError(f"路径越界，拒绝写入: {path}")
        real.parent.mkdir(parents=True, exist_ok=True)
        with open(real, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

    @staticmethod
    def _validate_scope(scope: str) -> None:
        if scope not in {"full", "current"}:
            raise ValueError(f"scope 仅支持 full 或 current，收到: {scope}")

    def _scan_archive_members(self, archive: zipfile.ZipFile) -> list[ArchiveMember]:
        members: list[ArchiveMember] = []
        for info in archive.infolist():
            if info.flag_bits & 0x1:
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_zip_encrypted_entry", {"name": info.filename})],
                )

            normalized_name = info.filename.replace("\\", "/")
            if normalized_name.startswith("/"):
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_zip_absolute_path_entry", {"name": info.filename})],
                )

            stripped_name = normalized_name.strip("/")
            if not stripped_name:
                continue

            parts = tuple(part for part in stripped_name.split("/") if part)
            if parts and len(parts[0]) == 2 and parts[0][1] == ":":
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_zip_absolute_path_entry", {"name": info.filename})],
                )
            if any(part == ".." for part in parts):
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_zip_traversal_entry", {"name": info.filename})],
                )

            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_zip_symlink_entry", {"name": info.filename})],
                )

            members.append(
                ArchiveMember(
                    info=info,
                    parts=parts,
                    is_dir=info.is_dir() or normalized_name.endswith("/"),
                )
            )

        return members

    @staticmethod
    def _is_hidden_member(parts: tuple[str, ...]) -> bool:
        return any(part.startswith(".") or part == "__MACOSX" for part in parts)

    def _load_member_json(
        self,
        archive: zipfile.ZipFile,
        member: ArchiveMember,
        label: str,
    ) -> dict[str, Any]:
        if member.is_dir:
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[
                    ValidationMessage("arch_zip_unparsable_member", {"label": label, "path": "/".join(member.parts)})
                ],
            )
        try:
            with archive.open(member.info) as handle:
                parsed = json.loads(handle.read().decode("utf-8"))
        except Exception as exc:
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[
                    ValidationMessage("arch_zip_unparsable_member", {"label": label, "path": "/".join(member.parts)})
                ],
            ) from exc
        if not isinstance(parsed, dict):
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[
                    ValidationMessage("arch_zip_unparsable_member", {"label": label, "path": "/".join(member.parts)})
                ],
            )
        return parsed

    @staticmethod
    def _casefold_parts(parts: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(part.casefold() for part in parts)

    def _locate_project_root(
        self,
        archive: zipfile.ZipFile,
        members: list[ArchiveMember],
    ) -> tuple[tuple[str, ...], dict[str, Any] | None]:
        visible_members = [member for member in members if not self._is_hidden_member(member.parts)]

        manifest_members = [member for member in visible_members if member.parts[-1] == ARCHIVE_MANIFEST_NAME]
        if manifest_members:
            if len(manifest_members) != 1:
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_multiple_manifests")],
                )
            manifest_member = manifest_members[0]
            root_parts = manifest_member.parts[:-1]
            target_parts = (*root_parts, self.project_manager.PROJECT_FILE)
            target_folded = self._casefold_parts(target_parts)
            project_entries = [
                member for member in visible_members if self._casefold_parts(member.parts) == target_folded
            ]
            nested_under_project = any(
                len(member.parts) > len(target_folded)
                and self._casefold_parts(member.parts[: len(target_folded)]) == target_folded
                for member in visible_members
            )
            if not project_entries and not nested_under_project:
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_manifest_missing_project_json")],
                )
            if nested_under_project or any(member.is_dir for member in project_entries):
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[
                        ValidationMessage(
                            "arch_zip_unparsable_member",
                            {"label": self.project_manager.PROJECT_FILE, "path": "/".join(target_parts)},
                        )
                    ],
                )
            if not any(member.parts == target_parts for member in project_entries):
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_manifest_missing_project_json")],
                )
            if len(project_entries) != 1:
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_multiple_project_json")],
                )

            manifest = self._load_member_json(
                archive,
                manifest_member,
                ARCHIVE_MANIFEST_NAME,
            )
            return root_parts, manifest

        nested_project_entries = [
            member for member in visible_members if self.project_manager.PROJECT_FILE in member.parts[:-1]
        ]
        if nested_project_entries:
            first = nested_project_entries[0]
            idx = first.parts.index(self.project_manager.PROJECT_FILE)
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[
                    ValidationMessage(
                        "arch_zip_unparsable_member",
                        {"label": self.project_manager.PROJECT_FILE, "path": "/".join(first.parts[: idx + 1])},
                    )
                ],
            )

        project_members = [
            member for member in visible_members if member.parts[-1] == self.project_manager.PROJECT_FILE
        ]
        root_candidates = {member.parts[:-1] for member in project_members}
        if not root_candidates:
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[ValidationMessage("arch_no_project_json")],
            )
        if len(root_candidates) != 1:
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[ValidationMessage("arch_multiple_project_json")],
            )
        if any(member.is_dir for member in project_members):
            dir_member = next(member for member in project_members if member.is_dir)
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[
                    ValidationMessage(
                        "arch_zip_unparsable_member",
                        {"label": self.project_manager.PROJECT_FILE, "path": "/".join(dir_member.parts)},
                    )
                ],
            )
        if len(project_members) != 1:
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[ValidationMessage("arch_multiple_project_json")],
            )

        return next(iter(root_candidates)), None

    def _validate_archive_schema_version(
        self,
        archive: zipfile.ZipFile,
        members: list[ArchiveMember],
        root_parts: tuple[str, ...],
    ) -> ArchiveMember:
        """在解压任何文件前检查归档内唯一常规 project.json 的格式与 schema_version。"""
        target_parts = (*root_parts, self.project_manager.PROJECT_FILE)
        target_folded = self._casefold_parts(target_parts)
        matching_members = [member for member in members if self._casefold_parts(member.parts) == target_folded]
        nested_under_project = any(
            len(member.parts) > len(target_folded)
            and self._casefold_parts(member.parts[: len(target_folded)]) == target_folded
            for member in members
        )
        if nested_under_project or any(member.is_dir for member in matching_members):
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[
                    ValidationMessage(
                        "arch_zip_unparsable_member",
                        {"label": self.project_manager.PROJECT_FILE, "path": "/".join(target_parts)},
                    )
                ],
            )
        if not matching_members or not any(member.parts == target_parts for member in matching_members):
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[ValidationMessage("arch_no_project_json")],
            )
        if len(matching_members) != 1:
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                errors=[ValidationMessage("arch_multiple_project_json")],
            )
        project_member = matching_members[0]
        project_data = self._load_member_json(archive, project_member, self.project_manager.PROJECT_FILE)
        try:
            version = parse_project_schema_version(project_data)
        except ValueError as exc:
            self._raise_migration_validation_error(ArchiveDiagnostics(), exc)
        if version < MIN_SUPPORTED_PROJECT_SCHEMA_VERSION:
            diagnostics = ArchiveDiagnostics()
            diagnostics.add(
                "blocking",
                "project_schema_too_old",
                ValidationMessage(
                    "arch_project_schema_too_old",
                    {
                        "version": version,
                        "min_version": MIN_SUPPORTED_PROJECT_SCHEMA_VERSION,
                        "min_app_version": MIN_SUPPORTED_APP_VERSION,
                    },
                ),
                location=self.project_manager.PROJECT_FILE,
            )
            raise ProjectArchiveValidationError(
                ValidationMessage("arch_import_validation_failed"),
                status_code=400,
                errors=diagnostics.blocking_messages(),
                diagnostics=diagnostics,
            )
        if version > CURRENT_PROJECT_SCHEMA_VERSION:
            self._raise_migration_validation_error(
                ArchiveDiagnostics(),
                ValueError(
                    f"schema_version {version} is newer than supported version {CURRENT_PROJECT_SCHEMA_VERSION}"
                ),
            )
        return project_member

    def _extract_archive_root(
        self,
        archive: zipfile.ZipFile,
        members: list[ArchiveMember],
        root_parts: tuple[str, ...],
        staging_dir: Path,
        *,
        project_member: ArchiveMember | None = None,
    ) -> None:
        root_length = len(root_parts)
        target_folded = self._casefold_parts((*root_parts, self.project_manager.PROJECT_FILE))

        for member in members:
            if (
                project_member is not None
                and self._casefold_parts(member.parts) == target_folded
                and member is not project_member
            ):
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_multiple_project_json")],
                )
            if member.parts[:root_length] != root_parts:
                continue

            relative_parts = member.parts[root_length:]
            if not relative_parts:
                continue
            if relative_parts == (ARCHIVE_MANIFEST_NAME,):
                continue
            if (
                relative_parts[:-1] == ("versions",) and is_history_database_name(relative_parts[-1])
            ) or self._is_hidden_member(relative_parts):
                continue

            try:
                target_path = safe_join(staging_dir, *relative_parts)
            except PathTraversalError as exc:
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_import_validation_failed"),
                    errors=[ValidationMessage("arch_extract_path_traversal", {"path": "/".join(member.parts)})],
                ) from exc

            if member.is_dir:
                target_path.mkdir(parents=True, exist_ok=True)
                continue

            target_path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member.info) as source, open(target_path, "wb") as target:
                shutil.copyfileobj(source, target)

    def _normalize_project_name(self, value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        try:
            return self.project_manager.normalize_project_name(value)
        except ValueError:
            return None

    def _resolve_target_project_name(
        self,
        project: dict[str, Any],
        *,
        manifest: dict[str, Any] | None,
        root_parts: tuple[str, ...],
        uploaded_filename: str | None,
    ) -> str:
        manifest_name = self._normalize_project_name((manifest or {}).get("project_name"))
        if manifest_name:
            return manifest_name

        root_name = self._normalize_project_name(root_parts[-1] if root_parts else None)
        if root_name:
            return root_name

        project_title = str(project.get("title") or "").strip()
        if project_title:
            return self.project_manager.generate_project_name(project_title)

        filename_stem = Path(uploaded_filename or DEFAULT_IMPORT_FILENAME).stem
        return self.project_manager.generate_project_name(filename_stem)

    @staticmethod
    def _load_project_file(project_path: Path) -> dict[str, Any]:
        with open(project_path, encoding="utf-8") as handle:
            return json.load(handle)

    def _resolve_conflict(
        self,
        preferred_name: str,
        *,
        project_title: str,
        conflict_policy: str,
    ) -> tuple[str, str]:
        target_dir = self.project_manager.projects_dir / preferred_name
        if conflict_policy == "prompt":
            if target_dir.exists():
                raise ProjectArchiveValidationError(
                    ValidationMessage("arch_conflict_detected"),
                    status_code=409,
                    errors=[ValidationMessage("arch_project_name_conflict", {"name": preferred_name})],
                    extra={"conflict_project_name": preferred_name},
                )
            return preferred_name, "none"

        if conflict_policy == "rename":
            if target_dir.exists():
                generated_name = self.project_manager.generate_project_name(project_title or preferred_name)
                return generated_name, "renamed"
            return preferred_name, "none"

        if target_dir.exists():
            return preferred_name, "overwritten"
        return preferred_name, "none"

    def _ensure_standard_subdirs(self, project_dir: Path) -> None:
        for subdir in self.project_manager.SUBDIRS:
            (project_dir / subdir).mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _prepare_project_dir(self, staging_dir: Path, project_name: str) -> Generator[Path]:
        prepared_dir = self.project_manager.projects_dir / f".import-staging-{project_name}-{secrets.token_hex(4)}"
        try:
            shutil.move(str(staging_dir), str(prepared_dir))
            self.project_manager.sync_agent_profile(prepared_dir)
            yield prepared_dir
        finally:
            if prepared_dir.exists():
                shutil.rmtree(prepared_dir, ignore_errors=True)  # hard-delete: temp -- 导入暂存目录

    @staticmethod
    def _install_prepared_project(prepared_dir: Path, target_dir: Path) -> None:
        prepared_dir.rename(target_dir)
        try:
            refresh_relocated_skill_projections(target_dir)
        except BaseException:
            target_dir.rename(prepared_dir)
            raise

    def _replace_project_dir(self, prepared_dir: Path, target_dir: Path) -> None:
        """覆盖导入等同于删除现有项目再导入：现有项目的记录按删除收尾，旧目录连同项目记忆成为已删除项目。

        收尾里只做两次改名，数据库事务持有的时间不随项目大小增长。替换目录或提交记录失败时，
        记录回滚，旧目录原样还原；还原也只用改名，不会因删不净新目录而卡在已删除项目里。
        """
        if self._retire_project is None:
            raise RuntimeError("覆盖导入需要收尾现有项目的记录")
        deleted_dir: Path | None = None

        try:
            with self._retire_project(target_dir) as tombstone:
                deleted_dir = deleted_projects.move_in(self.project_manager.layout, target_dir, tombstone)
                self._install_prepared_project(prepared_dir, target_dir)
        except BaseException:
            if deleted_dir is not None and deleted_dir.exists():
                if target_dir.exists():
                    discarded_dir = target_dir.with_name(f".import-discard-{target_dir.name}-{secrets.token_hex(4)}")
                    target_dir.rename(discarded_dir)
                    # hard-delete: rollback -- 交换失败时移除新装的导入
                    shutil.rmtree(discarded_dir, ignore_errors=True)
                deleted_dir.rename(target_dir)
            raise
