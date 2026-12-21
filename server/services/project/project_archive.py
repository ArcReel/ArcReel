"""项目归档导出与导入服务门面。"""

import json
import logging
import os
import shutil
import tempfile
import zipfile
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from pathlib import Path

from arcreel_market_core.validation_messages import ValidationMessage
from lib.artifacts.artifact_activation import (
    ensure_imported_artifact_target_state,
    snapshot_preserved_artifact_manifest,
    stage_preserved_artifact_claims,
    take_migrated_artifact_claims,
    verified_legacy_json_claims,
)
from lib.artifacts.artifact_manifest import (
    decode_artifact_manifest_payload,
)
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.infra.api_errors import BadGatewayError
from lib.material.formal_objects import (
    ObjectContentStorage,
    RemoteSaveFailedError,
)
from lib.project.project_change_hints import emit_project_change_hint
from lib.project.project_manager import project_names_lock
from lib.project.project_migration_report import (
    acknowledge_migration_report,
    extend_migration_report,
    visible_migration_report,
)
from lib.project.project_migrations.backups import archive_kept_copy_names
from lib.project.project_migrations.runner import migrate_project_dir
from lib.project.project_schema import (
    parse_supported_project_schema_version,
    project_schema_uses_sqlite_history,
)
from lib.script.source_loader.migration import migrate_project_source_encoding

FormalCommit = Callable[[str], AbstractContextManager[ObjectContentStorage | None]]


from server.services.project.archive.export_pipeline import ProjectArchiveExporter
from server.services.project.archive.models import (
    ARCHIVE_FORMAT_VERSION,
    ARCHIVE_MANIFEST_NAME,
    ARCHIVE_SCRIPT_SCHEMA_VERSION,
    ARCHIVED_LINKS_KEY,
    ARTIFACT_ACTIVATION_ERRORS,
    CURRENT_EXPORT_VERSION_RETENTION,
    DEFAULT_IMPORT_FILENAME,
    ArchiveDiagnostic,
    ArchiveDiagnostics,
    ArchiveMember,
    CurrentExportVersionRetention,
    ProjectArchiveValidationError,
    ProjectImportResult,
    ProviderAssetLinkArchive,
    provider_asset_link_archive_on,
    take_placeholder_adjustments,
)

logger = logging.getLogger(__name__)


class ProjectArchiveService(ProjectArchiveExporter):
    """项目归档导出与导入编排门面。"""

    def export_project(
        self,
        project_name: str,
        *,
        scope: str = "full",
    ) -> tuple[Path, str]:
        path, filename, _ = self.export_project_with_diagnostics(project_name, scope=scope)
        return path, filename

    def export_project_with_diagnostics(
        self, project_name: str, *, scope: str = "full"
    ) -> tuple[Path, str, ArchiveDiagnostics]:
        if scope == "current_only":
            scope = "current"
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
            temp_dir, snapshot_dir, manifest, diagnostics = self._prepare_export_snapshot(project_name, scope=scope)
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
            archive_path.unlink(missing_ok=True)
            raise
        finally:
            if temp_dir is not None:
                temp_dir.cleanup()

        download_name = f"{project_name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
        return archive_path, download_name, diagnostics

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
                    except ARTIFACT_ACTIVATION_ERRORS as exc:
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
                    except ARTIFACT_ACTIVATION_ERRORS as exc:
                        self._raise_artifact_activation_validation_error(diagnostics, exc)
                    try:
                        staged_version = parse_supported_project_schema_version(
                            self._load_project_file(staging_dir / "project.json")
                        )
                        if project_schema_uses_sqlite_history(staged_version):
                            source = staging_dir / "versions/versions.json"
                            SQLiteHistory(staging_dir).create(SQLiteHistory.read_exchange(source))
                            source.unlink()
                        with archive_kept_copy_names():
                            migrate_project_dir(staging_dir)
                    except Exception as exc:
                        self._raise_migration_validation_error(diagnostics, exc)
                    self._repair_unit_mentions_tree(staging_dir, diagnostics)
                    if preserved_manifest is not None and staged:
                        try:
                            preserved_manifest = take_migrated_artifact_claims(
                                staging_dir, preserved_manifest, verified_json=verified_json
                            )
                        except ARTIFACT_ACTIVATION_ERRORS as exc:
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
                    except ARTIFACT_ACTIVATION_ERRORS as exc:
                        self._raise_artifact_activation_validation_error(diagnostics, exc)

                    extend_migration_report(
                        staging_dir,
                        adjusted=take_placeholder_adjustments(diagnostics),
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
                                    "migration_report": report.public_payload(),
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

                        try:
                            self._restore_material_index(prepared_dir)
                        except (ValueError, FileNotFoundError) as exc:
                            raise ProjectArchiveValidationError(
                                ValidationMessage("arch_import_validation_failed"),
                                errors=[ValidationMessage("material_invalid")],
                            ) from exc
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


__all__ = [
    "ARCHIVE_FORMAT_VERSION",
    "ARCHIVE_MANIFEST_NAME",
    "ARCHIVE_SCRIPT_SCHEMA_VERSION",
    "CURRENT_EXPORT_VERSION_RETENTION",
    "DEFAULT_IMPORT_FILENAME",
    "ArchiveDiagnostic",
    "ArchiveDiagnostics",
    "ArchiveMember",
    "CurrentExportVersionRetention",
    "ProjectArchiveService",
    "ProjectArchiveValidationError",
    "ProjectImportResult",
    "ProviderAssetLinkArchive",
    "provider_asset_link_archive_on",
    "shutil",
    "snapshot_preserved_artifact_manifest",
    "tempfile",
]
