"""项目归档导出与导入的数据模型、诊断载体与公共辅助。"""

import zipfile
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Protocol

from arcreel_market_core.validation_messages import ValidationMessage
from lib.artifacts.artifact_manifest import (
    ArtifactManifestError,
)
from lib.asset_library.links import (
    ArchivedLink,
    LinkHolder,
    adopt_archived_links,
    archivable_links,
)
from lib.catalog import query as catalog
from lib.config.resolver import VideoGenerationType, project_video_backend_ids
from lib.db.engine import AsyncSessionFactory
from lib.infra.async_thread import EventLoopBridge, run_noninterruptible_async
from lib.infra.validation_messages import ValidationResult, default_translate
from lib.material.formal_objects import (
    ObjectContentStorage,
)
from lib.project.asset_derivatives import DERIVATIVE_RESOURCE_TYPES
from lib.project.asset_types import ASSET_SPECS, normalize_asset_name
from lib.project.project_migration_failure import ProjectMigrationError
from lib.project.project_migration_report import (
    MigrationAdjustment,
)
from lib.project.resource_paths import END_FRAME_RESOURCE_TYPE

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


ARCHIVE_MANIFEST_NAME = "arcreel-export.json"
ARCHIVED_LINKS_KEY = "provider_asset_links"
ARCHIVE_FORMAT_VERSION = 2
ARCHIVE_SCRIPT_SCHEMA_VERSION = 2
DEFAULT_IMPORT_FILENAME = "imported-project.zip"
ARTIFACT_ACTIVATION_ERRORS = (ArtifactManifestError, OSError, UnicodeError, ValueError)
EXPORT_SNAPSHOT_ATTEMPTS = 3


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
        "character_views": CurrentExportVersionRetention.SELECTED,
        **dict.fromkeys(DERIVATIVE_RESOURCE_TYPES, CurrentExportVersionRetention.MANUAL_UPLOAD),
        "videos": CurrentExportVersionRetention.SELECTED,
        "reference_videos": CurrentExportVersionRetention.SELECTED,
        "audio": CurrentExportVersionRetention.SELECTED,
        **{spec.bucket_key: CurrentExportVersionRetention.MANUAL_UPLOAD for spec in ASSET_SPECS.values()},
    }
)


def resolve_existing_asset(name: str, candidates: set[str]) -> str:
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


def failure_location(exc: BaseException) -> str | None:
    """迁移拒绝点名的文件与集，作为诊断的定位。"""
    if not isinstance(exc, ProjectMigrationError) or exc.file is None:
        return None
    return exc.file if exc.episode is None else f"{exc.file} (episode {exc.episode})"


def take_placeholder_adjustments(diagnostics: ArchiveDiagnostics) -> list[MigrationAdjustment]:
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


def registry_supported_durations(project: dict[str, Any]) -> list[int] | None:
    """归档自报的视频模型在 registry 声明的时长全集；未声明型号或不在 registry 时为 None。

    只读 project.json 与 registry，不经能力合成也不收窄：导入在没有配置库会话的线程里跑，
    取不到视频请求事实，这份全集只用于给存量 per-shot 时长收编取档。参考生视频项目的单元按
    可用参考图落 r2v 或 i2v，取两桶声明全集的并集，任一桶查不到时为 None。
    """
    if project.get("generation_mode") != "reference_video":
        return _registry_bucket_durations(project)
    with_references = _registry_bucket_durations(project, "r2v")
    without_references = _registry_bucket_durations(project, "i2v")
    if with_references is None or without_references is None:
        return None
    return sorted(set(with_references) | set(without_references))


__all__ = [
    "ARCHIVED_LINKS_KEY",
    "ARCHIVE_FORMAT_VERSION",
    "ARCHIVE_MANIFEST_NAME",
    "ARCHIVE_SCRIPT_SCHEMA_VERSION",
    "ARTIFACT_ACTIVATION_ERRORS",
    "CURRENT_EXPORT_VERSION_RETENTION",
    "DEFAULT_IMPORT_FILENAME",
    "EXPORT_SNAPSHOT_ATTEMPTS",
    "ArchiveDiagnostic",
    "ArchiveDiagnostics",
    "ArchiveMember",
    "CurrentExportVersionRetention",
    "FormalCommit",
    "ProjectArchiveValidationError",
    "ProjectImportResult",
    "ProviderAssetLinkArchive",
    "failure_location",
    "provider_asset_link_archive_on",
    "registry_supported_durations",
    "resolve_existing_asset",
    "take_placeholder_adjustments",
]
