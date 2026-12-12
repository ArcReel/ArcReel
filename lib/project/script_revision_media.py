"""脚本修订恢复原镜号时，取回该镜最后一次被移走的媒体。调用方持脚本锁和项目锁。"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestEntry, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import VersionManager
from lib.infra.json_io import load_json_or_none
from lib.infra.path_safety import safe_resolve
from lib.material.project_media import project_media_path_occupied
from lib.material.storage import MediaLocator
from lib.material.work_files import archived_remote_files
from lib.project import project_trash
from lib.project.revision_store import RevisionInfo
from lib.project.script_entry_cleanup import ENTRY_MEDIA_RESOURCE_TYPES, entry_derived_paths, entry_media_paths
from lib.script.script_editor import resolve_items
from lib.script.script_history import HistoryConflict, script_revision, shot_map
from lib.script.script_models import get_generated_assets


@dataclass
class RevisionMedia:
    records: list[project_trash.TrashRecord] = field(default_factory=list)
    files: list[tuple[Path, str]] = field(default_factory=list)
    locators: dict[str, MediaLocator] = field(default_factory=dict)
    versions: dict[str, dict[str, Any]] = field(default_factory=dict)
    claims: dict[ArtifactKey, ArtifactManifestEntry] = field(default_factory=dict)

    def add(self, project_dir: Path, record: project_trash.TrashRecord, shot: dict) -> None:
        self.records.append(record)
        uid, episode = record.object["id"], record.object["episode"]
        root = project_trash.trash_dir(project_dir) / record.id
        snapshot = root / project_trash.SNAPSHOT_DIRNAME
        resources = [(t, uid) for t in ENTRY_MEDIA_RESOURCE_TYPES]
        if VersionManager(project_dir).resource_records(resources):
            raise HistoryConflict
        versions = VersionManager(snapshot)
        history_records = versions.resource_records(resources)
        for resource_type, bucket in history_records.items():
            self.versions.setdefault(resource_type, {}).update(bucket)
        media = set(entry_media_paths(uid))
        snapshots = set(versions.snapshot_files(history_records))
        remote = set(archived_remote_files(history_records))
        for raw in record.media_locators:
            locator = MediaLocator.from_record(raw)
            if locator is None or locator.path not in media:
                raise HistoryConflict
            self.locators[locator.path] = locator
            if locator.stored:
                remote.add(locator.path)
        allowed = media | snapshots | set(entry_derived_paths(episode, uid))
        if not allowed.issuperset(record.files) or any(
            project_media_path_occupied(project_dir, rel) for rel in allowed
        ):
            raise HistoryConflict
        stored = root / project_trash.FILES_DIRNAME
        for rel in record.files:
            source = safe_resolve(stored, rel)
            if source is not None and source == stored.resolve() / rel:
                self.files.append((source, rel))
            elif rel not in remote:
                raise HistoryConflict
        available = set(record.files) | remote
        references = [shot.get("end_frame_image"), *get_generated_assets(shot).values()]
        missing = media - available
        if not snapshots <= available or any(isinstance(p, str) and p in missing for p in references):
            raise HistoryConflict
        claims = ProjectArtifactManifestAdapter(snapshot).snapshot_entries()
        for key in ArtifactKey.episode_resource_artifacts(episode, uid):
            if key in claims and claims[key].artifact_path in available:
                self.claims[key] = claims[key]

    def commit(self, project_dir: Path, then: Callable[[], None] | None) -> None:
        def finish() -> None:
            VersionManager(project_dir).attach_resources(self.versions)
            project_trash.consume_restored(project_dir, self.records, then)

        project_trash.land_files(project_dir, self.files, {}, then=finish, media_locators=self.locators)


def prepare_revision_media(
    project_dir: Path,
    filename: str,
    original: dict,
    candidate: dict,
    history: tuple[RevisionInfo, ...],
    *,
    restored_from: int | None,
) -> RevisionMedia:
    """仅处理从缺席变为在稿的镜头。删除前的修订号区分同一镜反复删除产生的记录。"""
    plan = RevisionMedia()
    shots = shot_map(candidate)
    returning = shots.keys() - shot_map(original).keys()
    if not returning:
        return plan
    episode = original["episode"]
    _, _, kind = resolve_items(original)
    retained = {row.number for row in history}
    last_change = {uid: row.number for row in history for uid in row.changed_ids if uid in returning}
    found = set()
    for record in project_trash.list_records(project_dir):
        obj = record.object
        uid = obj.get("id")
        if (
            uid not in returning
            or obj.get("kind") != project_trash.SCRIPT_ENTRY_KIND
            or obj.get("episode") != episode
            or obj.get("script_file") != filename
            or obj.get("item_kind") != kind
            or not record.has_snapshot
            or record.download_only
        ):
            continue
        root = project_trash.trash_dir(project_dir) / record.id
        snapshot = root / project_trash.SNAPSHOT_DIRNAME
        before = load_json_or_none(snapshot / "scripts" / filename)
        if not isinstance(before, dict) or before.get("episode") != episode or kind not in before:
            continue
        deletion = script_revision(before) + 1
        # 撤销已有连续历史。整版恢复可跨裁剪缺口，仅接受目标稿之后、未被后续改镜否定的唯一记录。
        if restored_from is not None and deletion <= restored_from:
            continue
        pruned = (
            restored_from is not None
            and deletion not in retained
            and last_change.get(uid, 0) < deletion < script_revision(original)
        )
        if not pruned and deletion != last_change.get(uid):
            continue
        if uid in found or uid not in shot_map(before):
            raise HistoryConflict
        found.add(uid)
        plan.add(project_dir, record, shots[uid])
    if found != returning:
        raise HistoryConflict
    return plan
