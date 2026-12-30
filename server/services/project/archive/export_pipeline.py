"""项目归档导出快照、版本保留、远端素材校验与 ZIP 写入。"""

import asyncio
import json
import logging
import os
import shutil
import tempfile
import zipfile
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from arcreel_market_core.validation_messages import ValidationMessage
from lib.agent.profile_manifest import reconcile_cli_skills_for_export
from lib.agent.skill_files import portable_skill_path
from lib.artifacts.artifact_activation import (
    snapshot_preserved_artifact_manifest,
)
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactKind,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ProjectArtifactManifestAdapter,
    encode_artifact_manifest_payload,
)
from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.artifacts.version_manager import VersionManager, selected_manual_upload_snapshot
from lib.asset_library.links import (
    UPLOADABLE_RESOURCE_TYPES,
    ArchivedLink,
    LinkHolder,
)
from lib.infra.content_digest import digest_stream, remember_file_digest, sha256_file
from lib.infra.path_safety import try_safe_join
from lib.infra.project_write_journal import is_history_database_name
from lib.material.formal_objects import (
    iter_version_records,
)
from lib.material.storage import (
    CONTENT_DIGEST,
    CONTENT_VERSION_ID,
)
from lib.material.work_files import (
    MaterialFetchFailedError,
    RemoteWorkFile,
    held_work_files,
    locked_remote_work_files,
)
from lib.project.asset_derivatives import (
    derivative_resource_type,
    derivative_table,
    is_derivative_artifact_id,
    split_derivative_artifact_id,
)
from lib.project.asset_types import ASSET_SPECS, resolve_asset_key
from lib.project.project_migrations.backups import is_migration_copy_name
from lib.project.project_schema import (
    SQLITE_HISTORY_SCHEMA_VERSION,
    parse_project_schema_version,
    project_schema_is_current,
)
from lib.project.resource_paths import resource_relative_path, version_snapshot_dir
from server.services.project.archive.import_repair import ProjectArchiveImportRepairer
from server.services.project.archive.models import (
    ARCHIVE_FORMAT_VERSION,
    ARCHIVE_SCRIPT_SCHEMA_VERSION,
    ARCHIVED_LINKS_KEY,
    CURRENT_EXPORT_VERSION_RETENTION,
    EXPORT_SNAPSHOT_ATTEMPTS,
    ArchiveDiagnostics,
    CurrentExportVersionRetention,
)

logger = logging.getLogger("server.services.project.project_archive")

_STORED_MEDIA_SUFFIXES = frozenset(
    {
        # Video
        ".mp4",
        ".webm",
        ".mov",
        ".mkv",
        ".avi",
        ".m4v",
        ".flv",
        ".ts",
        # Image
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".avif",
        ".heic",
        ".heif",
        # Compressed audio
        ".mp3",
        ".m4a",
        ".aac",
        ".ogg",
        ".opus",
        ".flac",
        # Already compressed archives
        ".zip",
        ".gz",
        ".bz2",
        ".xz",
        ".zst",
    }
)

_StatSignature = tuple[int, int, int, int, int]


def _stat_signature(file_stat: os.stat_result) -> _StatSignature:
    return (
        file_stat.st_dev,
        file_stat.st_ino,
        file_stat.st_size,
        file_stat.st_mtime_ns,
        file_stat.st_ctime_ns,
    )


class ProjectArchiveExporter(ProjectArchiveImportRepairer):
    """归档导出阶段的稳定快照采集、远端素材校验与归档打包。"""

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
            if scope in {"current", "current_only"}:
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

    def _omit_missing_asset_sheets(
        self,
        source_dir: Path,
        snapshot_dir: Path,
        project: dict[str, Any],
        entries: dict[ArtifactKey, ArtifactManifestEntry],
        diagnostics: ArchiveDiagnostics,
    ) -> None:
        """只在导出副本中撤掉确已消失的资产图及同路径引用。先让归档修复从版本恢复能找回的图。

        快照不复制符号链接等不安全文件，故还要向源项目确认缺失。版本有登记却没恢复出图时，
        留给正式声明校验拒绝，不能把损坏的版本证据当作删图。
        """
        source = ProjectArtifactManifestAdapter(source_dir)
        snapshot = ProjectArtifactManifestAdapter(snapshot_dir)
        history = SQLiteHistory(snapshot_dir)
        changed = False
        for key, claim in list(entries.items()):
            if key.kind is not ArtifactKind.ASSET_SHEET:
                continue
            path = claim.artifact_path
            observed = snapshot.inspect_artifact(path)
            if observed.present or observed.blocker is not None:
                continue
            original = source.inspect_artifact(path)
            if original.present or original.blocker is not None:
                continue
            asset_type, asset_id = cast(tuple[str, str], key.components)
            spec = ASSET_SPECS[asset_type]
            resource_type = spec.bucket_key
            bucket = project.get(spec.bucket_key, {})
            if not isinstance(bucket, dict):
                continue
            name = asset_id
            if spec.supports_derivatives and is_derivative_artifact_id(asset_id):
                owner, name = split_derivative_artifact_id(asset_id)
                owner_key = resolve_asset_key(bucket, owner)
                bucket = derivative_table(bucket[owner_key]) if owner_key is not None else {}
                resource_type = derivative_resource_type(asset_type)
            if path != resource_relative_path(resource_type, asset_id):
                continue
            entry_key = resolve_asset_key(bucket, name)
            entry = bucket[entry_key] if entry_key is not None else {}
            if not isinstance(entry, dict) or entry.get(spec.sheet_field) not in (None, "", path):
                continue
            if any(history.equivalent_keys(resource_type, asset_id)):
                continue
            # 老项目还可能只有版本文件、没有记录。字段已清空时归档修复不会查找这些文件。
            versions = (snapshot_dir / version_snapshot_dir(resource_type) / asset_id).parent
            if versions.is_dir() and any(
                file.name.startswith(f"{name}_v") and file.suffix == ".png" for file in versions.iterdir()
            ):
                continue

            del entries[key]
            for field in (spec.sheet_field, *spec.original_image_fields):
                value = entry.get(field)
                if value == path:
                    entry[field] = ""
                    changed = True
                elif isinstance(value, list) and path in value:
                    entry[field] = [item for item in value if item != path]
                    changed = True
            diagnostics.add(
                "warnings",
                "missing_asset_sheet_omitted",
                ValidationMessage("arch_missing_asset_sheet_omitted", {"path": path}),
                location=path,
            )
        if changed:
            self._write_json_file(snapshot_dir / self.project_manager.PROJECT_FILE, project)

    def _prepare_export_snapshot(
        self,
        project_name: str,
        *,
        scope: str,
    ) -> tuple[tempfile.TemporaryDirectory[str], Path, dict[str, Any], ArchiveDiagnostics]:
        source_dir = self.project_manager.get_project_path(project_name)
        reconcile_cli_skills_for_export(source_dir)
        temp_dir = tempfile.TemporaryDirectory(prefix="arcreel-export-")
        try:
            snapshot_dir = Path(temp_dir.name) / project_name
            source_manifest_entries = self._capture_stable_visible_tree(source_dir, snapshot_dir, scope=scope)
            from lib.edit_timeline.model import is_timeline_id
            from lib.project.revision_store import RevisionStore

            for directory in (snapshot_dir / "revisions" / "timeline").glob("tl-*"):
                if is_timeline_id(directory.name):
                    RevisionStore(snapshot_dir, "timeline", directory.name).clear_exported_tasks()
            self._verify_remote_content(snapshot_dir, scope)
            snapshot_versions_path = snapshot_dir / "versions" / "versions.json"
            snapshot_versions = self._load_json_file(snapshot_versions_path)
            if isinstance(snapshot_versions, dict) and self._drop_remote_locators(snapshot_versions):
                self._write_json_file(snapshot_versions_path, snapshot_versions)

            diagnostics = self._repair_project_tree(snapshot_dir)
            self._repair_unit_mentions_tree(snapshot_dir, diagnostics)
            snapshot_project = self._load_json_file(snapshot_dir / self.project_manager.PROJECT_FILE)
            if isinstance(snapshot_project, dict) and source_manifest_entries:
                self._omit_missing_asset_sheets(
                    source_dir, snapshot_dir, snapshot_project, source_manifest_entries, diagnostics
                )
            diagnostics.extend_validation(self.validator.validate_project_tree(snapshot_dir))

            excluded_entries = self._collect_pass_through_entries(source_dir)
            for entry in excluded_entries:
                diagnostics.add(
                    "warnings",
                    "non_standard_entry_excluded",
                    ValidationMessage("arch_non_standard_entry_excluded", {"entry": entry}),
                    location=entry,
                )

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
        from lib.material.materials import read_index, write_index

        # Owned items have no history. Both scopes carry the entire index and verified bytes.
        items = read_index(snapshot_dir)
        if any(m.storage for m in items):
            write_index(snapshot_dir, [m.changed(storage=None) for m in items])
        is_current = scope in {"current", "current_only"}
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
                if (
                    not name.startswith(".")
                    or (is_root and name == ".arcreel")
                    or portable_skill_path(current_path.relative_to(snapshot_dir).parts)
                )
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
                if (not name.startswith(".") or portable_skill_path(relative_dir.parts))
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
                compress_type = (
                    zipfile.ZIP_STORED if source_path.suffix.lower() in _STORED_MEDIA_SUFFIXES else zipfile.ZIP_DEFLATED
                )
                archive.write(source_path, arcname=archive_name, compress_type=compress_type)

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

    def _unneeded_current_version_files(self, source_dir: Path, history: SQLiteHistory) -> frozenset[str]:
        """Tracked historical version snapshots that a ``current`` export never ships or repairs from.

        Untracked files under ``versions/`` are never skipped so integrity checks still see them;
        selected/retained snapshots, each resource's ``current_version`` snapshot (for missing-formal
        repair), and any historical snapshot referenced by persisted presentations (for unselected
        media claim proof) are also kept.
        """
        batches = history.iter_resources() if history.is_enabled() else iter([self._load_versions_payload(source_dir)])
        all_tracked: set[str] = set()
        keep: set[str] = set()
        for versions in batches:
            _, retained = self._current_export_versions(versions)
            keep.update(retained)
            for resource_type, bucket in versions.items():
                if not isinstance(bucket, dict):
                    continue
                for info in bucket.values():
                    if not isinstance(info, dict):
                        continue
                    current_ver = info.get("current_version")
                    records = info.get("versions")
                    if not isinstance(records, list):
                        continue
                    for record in records:
                        if not isinstance(record, dict):
                            continue
                        file_rel = record.get("file")
                        if not isinstance(file_rel, str) or not VersionManager.is_managed_snapshot_path(
                            resource_type, file_rel
                        ):
                            continue
                        all_tracked.add(file_rel)
                        if current_ver is not None and record.get("version") == current_ver:
                            keep.add(file_rel)
        skippable = all_tracked - keep
        if not skippable:
            return frozenset()
        presentations_dir = source_dir / "presentations"
        if presentations_dir.is_dir():
            for pres_file in presentations_dir.rglob("*.json"):
                if not pres_file.is_file() or pres_file.is_symlink():
                    continue
                payload = self._load_json_file(pres_file)
                if not isinstance(payload, dict):
                    continue
                for media_key in ("video", "narration_audio"):
                    media_obj = payload.get(media_key)
                    if not isinstance(media_obj, dict):
                        continue
                    for path_holder in (media_obj, media_obj.get("media")):
                        if isinstance(path_holder, dict):
                            art_path = path_holder.get("artifact_path")
                            if isinstance(art_path, str):
                                keep.add(art_path.replace("\\", "/"))
        return frozenset(all_tracked - keep)

    def _capture_stable_visible_tree(
        self,
        source_dir: Path,
        target_dir: Path,
        *,
        scope: str = "full",
    ) -> dict[ArtifactKey, ArtifactManifestEntry] | None:
        """Copy one visible tree whose bytes and Manifest stayed unchanged.

        Export cannot atomically snapshot a directory with ordinary filesystem
        primitives.  Hold the shared formal-write lock around each attempt, then
        compare complete content signatures and the whole Manifest on both sides
        of the copy.  The comparison still rejects unmanaged filesystem changes
        that do not participate in the formal-write lock.
        """

        is_current = scope in {"current", "current_only"}
        last_missing: FileNotFoundError | None = None
        for _attempt in range(EXPORT_SNAPSHOT_ATTEMPTS):
            with project_metadata_lock(source_dir):
                if target_dir.exists():
                    shutil.rmtree(target_dir)
                try:
                    history = SQLiteHistory(source_dir)
                    history_before = history.revision() if history.is_enabled() else None
                    manifest_before = self._source_manifest_entries(source_dir)
                    skip_relative_paths = (
                        self._unneeded_current_version_files(source_dir, history) if is_current else None
                    )
                    copied, copied_stats, copied_digests = self._copy_visible_tree_with_stats(
                        source_dir,
                        target_dir,
                        skip_relative_paths=skip_relative_paths,
                    )
                    copied_history: bytes | None = None
                    if history.is_enabled():
                        target_history = SQLiteHistory(target_dir)
                        history.backup_to(target_history)
                        copied_history = target_history.revision()
                    source_after = self._visible_tree_signature(
                        source_dir,
                        skip_relative_paths=skip_relative_paths,
                        expected_stats=copied_stats,
                        expected_digests=copied_digests,
                    )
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
            shutil.rmtree(target_dir)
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

    def _visible_tree_signature(
        self,
        root: Path,
        *,
        skip_relative_paths: frozenset[str] | None = None,
        expected_stats: dict[str, _StatSignature] | None = None,
        expected_digests: dict[str, str] | None = None,
    ) -> tuple[tuple[str, str], ...]:
        signature: list[tuple[str, str]] = []
        for current_path, relative_dir, filenames in self._iter_visible_tree(
            root, skip_relative_paths=skip_relative_paths
        ):
            if relative_dir != Path("."):
                signature.append((f"{relative_dir.as_posix()}/", "directory"))
            for filename in filenames:
                path = current_path / filename
                rel_posix = (relative_dir / filename).as_posix()
                if expected_stats is not None and expected_digests is not None:
                    expected_sig = expected_stats.get(rel_posix)
                    current_stat = path.stat()
                    if expected_sig is not None and _stat_signature(current_stat) == expected_sig:
                        remember_file_digest(current_stat, expected_digests[rel_posix])
                        signature.append((rel_posix, expected_digests[rel_posix]))
                        continue
                # The digest cache omits ctime. A same-size rewrite can restore mtime.
                with path.open("rb") as source:
                    signature.append((rel_posix, digest_stream(source.read)[0]))
        return tuple(signature)

    def _iter_visible_tree(
        self,
        root: Path,
        *,
        skip_relative_paths: frozenset[str] | None = None,
    ) -> Iterator[tuple[Path, Path, tuple[str, ...]]]:
        history = SQLiteHistory(root)
        retired_exchange = history.path.with_name("versions.json") if history.is_enabled() else None
        for current_dir, dirnames, filenames in os.walk(root):
            current_path = Path(current_dir)
            is_root = current_path == root

            def _visible_entry(name: str, *, current_path: Path = current_path, is_root: bool = is_root) -> bool:
                entry = current_path / name
                parts = entry.relative_to(root).parts
                if parts[0] == ".arcreel":
                    if entry.is_symlink() or entry.is_junction():
                        return False
                    if is_root:
                        skills = entry / "skills"
                        return skills.is_dir() and not skills.is_symlink() and not skills.is_junction()
                    return portable_skill_path(parts)
                return (
                    not name.startswith(".")
                    and not (current_path / name).is_symlink()
                    and not (is_root and name in self._AGENT_RUNTIME_EXCLUDES)
                    and not (current_path == history.path.parent and is_history_database_name(name))
                    and not is_migration_copy_name(name)
                    and not (is_root and name not in self._ROOT_VISIBLE_ENTRIES)
                )

            dirnames[:] = [name for name in sorted(dirnames) if _visible_entry(name)]
            relative_dir = current_path.relative_to(root)
            visible_files = tuple(
                name
                for name in sorted(filenames)
                if _visible_entry(name)
                and current_path / name != retired_exchange
                and (not skip_relative_paths or (relative_dir / name).as_posix() not in skip_relative_paths)
            )
            yield current_path, relative_dir, visible_files

    def _copy_visible_tree(self, source_dir: Path, target_dir: Path) -> tuple[tuple[str, str], ...]:
        copied, _, _ = self._copy_visible_tree_with_stats(source_dir, target_dir)
        return copied

    def _copy_visible_tree_with_stats(
        self,
        source_dir: Path,
        target_dir: Path,
        *,
        skip_relative_paths: frozenset[str] | None = None,
    ) -> tuple[tuple[tuple[str, str], ...], dict[str, _StatSignature], dict[str, str]]:
        target_dir.mkdir(parents=True, exist_ok=True)
        copied: list[tuple[str, str]] = []
        copied_stats: dict[str, _StatSignature] = {}
        copied_digests: dict[str, str] = {}
        for current_path, relative_dir, filenames in self._iter_visible_tree(
            source_dir, skip_relative_paths=skip_relative_paths
        ):
            destination_dir = target_dir / relative_dir
            destination_dir.mkdir(parents=True, exist_ok=True)
            if relative_dir != Path("."):
                copied.append((f"{relative_dir.as_posix()}/", "directory"))

            for filename in filenames:
                source_path = current_path / filename
                destination_path = destination_dir / filename
                destination_path.parent.mkdir(parents=True, exist_ok=True)
                before_stat = source_path.stat()
                with source_path.open("rb") as source, destination_path.open("wb") as destination:
                    opened_stat = os.fstat(source.fileno())

                    def _copy_chunk(size: int, source=source, destination=destination) -> bytes:
                        chunk = source.read(size)
                        destination.write(chunk)
                        return chunk

                    hexdigest, _size, _content = digest_stream(_copy_chunk)
                    completed_stat = os.fstat(source.fileno())
                after_stat = source_path.stat()
                shutil.copystat(source_path, destination_path, follow_symlinks=False)
                rel_posix = (relative_dir / filename).as_posix()
                after_sig = _stat_signature(after_stat)
                completed_sig = _stat_signature(completed_stat)
                # Windows fstat can truncate timestamps to seconds and report different file IDs.
                handle_matches_path = (
                    completed_stat.st_size == after_stat.st_size if os.name == "nt" else completed_sig == after_sig
                )
                if (
                    _stat_signature(before_stat) == after_sig
                    and _stat_signature(opened_stat) == completed_sig
                    and handle_matches_path
                ):
                    copied_stats[rel_posix] = after_sig
                    copied_digests[rel_posix] = hexdigest
                    dest_stat = destination_path.stat()
                    if dest_stat.st_size == completed_stat.st_size:
                        remember_file_digest(dest_stat, hexdigest)
                copied.append((rel_posix, hexdigest))
        return tuple(copied), copied_stats, copied_digests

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
