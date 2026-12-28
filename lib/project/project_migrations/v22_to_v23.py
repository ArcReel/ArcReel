"""v0.40.0 → 1.0。先在原件上取证，再按固定顺序落盘，最后撤下规划。"""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from lib.material.materials import MaterialRecord

from lib.artifacts.artifact_manifest import MANIFEST_FILENAME, ArtifactKind, ProjectArtifactManifestAdapter
from lib.episode.episode_paths import EPISODE_DRAFT_DIR_PATTERN, episode_source_path
from lib.episode.source_kinds import DEFAULT_SOURCE_KIND
from lib.episode.source_text import normalize_source_text
from lib.infra.content_digest import canonical_json_digest
from lib.infra.json_io import atomic_write_bytes, atomic_write_json, load_json
from lib.infra.project_write_journal import track_write
from lib.project.project_migration_report import MigrationAdjustment, MigrationSkippedArtifact
from lib.project.project_migrations.backups import ensure_versioned_backup, set_aside_as_kept_copy
from lib.project.project_migrations.v22_sources import prepare_episode_sources
from lib.project.project_schema import STORYBOARD_BASIS_VERSION
from lib.script.item_ids import max_item_number, raise_item_id_high_water, stored_item_id_high_water

type Apply = Callable[[], None]


@dataclass
class Upgrade:
    """prepare 只读 original 和磁盘，返回的操作改 project 和领域文件。报告由 runner 合并。"""

    root: Path
    original: dict[str, Any]
    project: dict[str, Any]
    adjusted: list[MigrationAdjustment] = field(default_factory=list)
    skipped: list[MigrationSkippedArtifact] = field(default_factory=list)


def prepare_formal_scripts(upgrade: Upgrade) -> Apply | None:
    """Read all formal scripts before any domain starts writing."""
    from lib.project.project_migrations.v22_prompts import convert_item
    from lib.project.project_migrations.v22_storyboards import (
        StoryboardFiles,
        current_storyboards,
        reanchor_storyboards,
    )
    from lib.script.formal_script import ForeignFormalScriptError, formal_script_filename
    from lib.script.script_skeleton import resolve_kind_items

    version = upgrade.original["schema_version"]
    changes = {}
    current = {}
    files = StoryboardFiles(upgrade.root)
    legacy_basis = version == 22 or upgrade.original.get("storyboard_basis_version") is None
    scripts = upgrade.root / "scripts"
    if scripts.is_symlink():
        raise ValueError("unexpected scripts symlink")
    for episode in upgrade.original.get("episodes", []):
        number = episode["episode"]
        try:
            path = scripts / formal_script_filename(upgrade.root, upgrade.original, number)
        except ForeignFormalScriptError:
            # 未绑定且规范路径属于别集，不能按本集内容重写它。
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(scripts.resolve()):
            raise ValueError("unexpected script path")
        if not path.is_file():
            continue
        try:
            script = load_json(path)
        except ValueError:
            upgrade.skipped.append(
                MigrationSkippedArtifact(
                    kind="episode-script",
                    episode=number,
                    resource_id=str(number),
                    artifact_path=path.relative_to(upgrade.root).as_posix(),
                    reason="unreadable script",
                    category="unreadable",
                )
            )
            continue
        if not isinstance(script, dict):
            continue
        items, _, kind = resolve_kind_items(script)
        if not isinstance(items, list):
            continue
        if kind != "video_units" and legacy_basis:
            current.update(current_storyboards(upgrade.root, upgrade.original, number, script))
        changed = keep = False
        if (
            kind != "video_units"
            and upgrade.original.get("generation_mode") == "storyboard"
            and script.get("episode") == number
        ):
            changed = files.prepare(number, script)
        for item in items:
            if isinstance(item, dict):
                before = dict(item)
                if legacy_basis:
                    item.pop("segment_break", None)
                if version == 22:
                    keep |= convert_item(item, kind)
                changed |= item != before
        if changed:
            changes[path] = (script, number, keep)

    def apply() -> None:
        files.apply(version, current)
        for path, (script, number, keep) in changes.items():
            ensure_versioned_backup(path, version)
            if keep:
                backup = set_aside_as_kept_copy(path, 22, copy=True)
                upgrade.adjusted.append(
                    MigrationAdjustment(
                        code="prompt_original_preserved",
                        episode=number,
                        file=path.relative_to(upgrade.root).as_posix(),
                        backup=backup.relative_to(upgrade.root).as_posix(),
                    )
                )
            atomic_write_json(path, script)
        reanchor_storyboards(upgrade.root, current, version)

    return apply if changes or current or files.commits or files.copies else None


def prepare_ads(upgrade: Upgrade) -> Apply | None:
    """商品已经是命名资产。简报成为唯一一集的原文，口播和媒体留在正式稿。"""
    original = upgrade.original
    if original.get("content_mode") != "ad":
        return None
    if [e["episode"] for e in original.get("episodes", [])] != [1]:
        raise ValueError("广告项目应只有第 1 集")
    brief = normalize_source_text(original.get("brief") or "")
    path = episode_source_path(upgrade.root, 1)
    if path.is_symlink() or path.is_junction():
        raise ValueError("unexpected ad source link")
    contents = brief.encode()
    previous = path.read_bytes() if contents and path.is_file() else None

    def apply() -> None:
        project = upgrade.project
        project.pop("brief", None)
        if not brief.strip():
            return
        if previous is not None and previous != contents:
            backup = set_aside_as_kept_copy(path, 22, copy=True)
            upgrade.adjusted.append(
                MigrationAdjustment(
                    code="source_original_preserved",
                    episode=1,
                    file=path.relative_to(upgrade.root).as_posix(),
                    backup=backup.relative_to(upgrade.root).as_posix(),
                )
            )
        if previous != contents:
            path.parent.mkdir(exist_ok=True)
            atomic_write_bytes(path, contents)
        entry = project["episodes"][0]
        entry.update(source_origin="own", source_kind=DEFAULT_SOURCE_KIND)
        entry.pop("source_revision", None)
        project["story_initialized"] = True

    return apply


def prepare_grids(upgrade: Upgrade) -> Apply | None:
    """联合图和已切分的分镜图原样保留，出图方式由每批请求指定。"""
    if "grid_storyboard" not in upgrade.original:
        return None

    def apply() -> None:
        if upgrade.project.pop("grid_storyboard"):
            upgrade.adjusted.append(MigrationAdjustment(code="grid_per_batch", file="project.json"))

    return apply


def _measure_versions(root: Path):
    """只认不可变快照，忽略生成请求、旧时长标签和可能已被替换的正式文件。"""
    from lib.artifacts.sqlite_history import ResourceBatch, SQLiteHistory
    from lib.artifacts.version_manager import UnmanagedSnapshotPathError, VersionManager
    from lib.artifacts.version_media import MEDIA_INFO, MEDIA_KINDS, record_media
    from lib.infra.content_digest import sha256_file
    from lib.material.storage import new_content_version_id

    history = SQLiteHistory(root)
    if not history.is_enabled():
        return ResourceBatch({})
    records = history.resources(key for kind in MEDIA_KINDS for key in history.resource_keys(kind))
    for kind, resources in records.items():
        for versions in resources.values():
            for record in versions["versions"]:
                record.pop(MEDIA_INFO, None)
                try:
                    path = VersionManager.resolve_snapshot_path(root, kind, record.get("file"))
                    digest = sha256_file(path)
                except UnmanagedSnapshotPathError, FileNotFoundError:
                    continue
                if record.get("content_digest", digest) != digest:
                    continue
                record["content_digest"] = digest
                record.setdefault("content_version_id", new_content_version_id())
                record_media(record, path)
    return records


def _script_video_writes(upgrade: Upgrade, episode: int, kind: str) -> dict[str, str]:
    """旧版手动上传在同一事务写入正式稿视频路径与微秒级 updated_at。"""
    from lib.infra.json_io import load_json_or_none
    from lib.project.resource_paths import resource_relative_path
    from lib.script.formal_script import ForeignFormalScriptError, formal_script_filename
    from lib.script.script_skeleton import resolve_kind_items

    try:
        path = upgrade.root / "scripts" / formal_script_filename(upgrade.root, upgrade.original, episode)
    except ForeignFormalScriptError:
        return {}
    script = load_json_or_none(path) if not path.is_symlink() else None
    if not isinstance(script, dict) or script.get("episode") != episode:
        return {}
    metadata = script.get("metadata")
    updated = metadata.get("updated_at") if isinstance(metadata, dict) else None
    items, key, _ = resolve_kind_items(script)
    if not isinstance(updated, str) or not isinstance(items, list):
        return {}
    writes = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(unit := item.get(key), str):
            continue
        assets = item.get("generated_assets")
        if isinstance(assets, dict) and assets.get("video_clip") == resource_relative_path(kind, unit):
            writes[unit] = updated
    return writes


def prepare_timeline_revisions(upgrade: Upgrade, prepared: list[MaterialRecord] | None) -> Apply | None:
    """在 v22 原件上读取全部修订。区间转换也须在这里取证。"""
    from lib.artifacts.sqlite_history import SQLiteHistory
    from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE
    from lib.artifacts.version_media import version_media
    from lib.edit_timeline.model import ClipTrim, EditClip, EditTimelineDocument, TimelineRevision, is_timeline_id
    from lib.edit_timeline.store import episode_timeline_dirs, upgrade_content
    from lib.project.revision_store import Revision, RevisionStore

    records = _measure_versions(upgrade.root)
    kind = "reference_videos" if upgrade.original.get("generation_mode") == "reference_video" else "videos"

    def freeze(clip: EditClip, created: str, writes: dict[str, str]) -> EditClip:
        # v22 显式截取已经记录了两端。整段使用没有版本号，只有装配前唯一的首版可以取证。
        if clip.trim or clip.unit_id is None:
            return clip
        history = records.get(kind, {}).get(clip.unit_id, {})
        versions = history.get("versions", [])
        if len(versions) != 1 or history.get("current_version") != 1 or versions[0]["version"] != 1:
            return clip
        record = versions[0]
        metadata = version_media(record)
        if not metadata or not metadata.video_us or record.get("_previous_current_version", 0) != 0:
            return clip
        try:
            video = datetime.fromisoformat(record["created_at"])
            assembled = datetime.fromisoformat(created)
            if video > assembled:
                return clip
            # v22 版本时间截断到秒。同秒不能判先后，须另证正式稿已经引用该首版。
            if video == assembled.replace(microsecond=0):
                written = datetime.fromisoformat(writes[clip.unit_id])
                if record.get("source") != MANUAL_UPLOAD_VERSION_SOURCE or not video < written < assembled:
                    return clip
        except KeyError, TypeError, ValueError:
            return clip
        return clip.model_copy(update={"trim": ClipTrim(in_us=0, out_us=metadata.video_us, basis_version=1)})

    pending: list[tuple[Path, EditTimelineDocument, list[TimelineRevision]]] = []
    if (upgrade.root / "edit_timelines").is_symlink():
        raise ValueError("unexpected timeline symlink")
    for episode, directory in episode_timeline_dirs(upgrade.root):
        if directory.is_symlink():
            raise ValueError("unexpected timeline directory symlink")
        writes = _script_video_writes(upgrade, episode, kind)
        for path in sorted(directory.glob("*.json")):
            if not is_timeline_id(path.stem):
                continue
            if path.is_symlink():
                raise ValueError("unexpected timeline file symlink")
            raw = load_json(path)
            if raw.pop("schema_version", 1) != 1:
                raise ValueError(f"unsupported v22 timeline: {path.name}")
            raw["next_audio_number"] = raw.pop("next_bgm_number", 1)
            revisions = [
                TimelineRevision.model_validate(
                    {**item, "content": upgrade_content(upgrade.root, item["content"], prepared=prepared)}
                )
                for item in raw.pop("revisions")
            ]
            if not revisions or any(item.number != n for n, item in enumerate(revisions, 1)):
                raise ValueError(f"invalid revision chain: {path.name}")
            first_seen: dict[str, str] = {}
            for index, revision in enumerate(revisions):
                clips = tuple(
                    freeze(c, first_seen.setdefault(c.id, revision.created_at), writes) for c in revision.content.clips
                )
                content = revision.content.model_copy(update={"clips": clips})
                revisions[index] = revision.model_copy(update={"content": content})
            document = EditTimelineDocument.model_validate({**raw, "latest": revisions[-1]})
            if document.id != path.stem or document.episode != episode:
                raise ValueError(f"unexpected timeline identity: {path.name}")
            pending.append((path, document, revisions))

    def apply() -> None:
        if records != records.original:
            SQLiteHistory(upgrade.root).save(records)
        for path, document, revisions in pending:
            ensure_versioned_backup(path, 22)
            store = RevisionStore(upgrade.root, "timeline", document.id)
            for revision in revisions:
                unknown = [c.id for c in revision.content.clips if not c.trim]
                if unknown:
                    upgrade.adjusted.append(
                        MigrationAdjustment(
                            code="timeline_range_unknown",
                            episode=document.episode,
                            file=path.relative_to(upgrade.root).as_posix(),
                            params={
                                "name": document.name,
                                "revision": str(revision.number),
                                "clips": ", ".join(unknown),
                            },
                        )
                    )
            restored = {item.restored_from for item in revisions}
            store.import_history(
                [
                    Revision(
                        number=item.number,
                        author=item.author,
                        summary=item.summary,
                        created_at=item.created_at,
                        restored_from=item.restored_from,
                        was_restored=item.number in restored,
                        changed_ids=item.changed_clip_ids or (),
                        clip_count=len(item.content.clips),
                        content=item.content.model_dump(mode="json"),
                    )
                    for item in revisions
                ]
            )
            atomic_write_json(path, document.model_dump(mode="json"))
            upgrade.adjusted.append(
                MigrationAdjustment(
                    code="timeline_revisions_split",
                    episode=document.episode,
                    file=path.relative_to(upgrade.root).as_posix(),
                    params={"name": document.name, "count": str(len(revisions))},
                )
            )

    return apply if pending or records else None


# v22 文件格式独立于即将退役的运行时规划器。只处理产品写入的确切文件名。
_PLAN_ITEMS = {
    "script_plan_segments.json": ("segments", "segment_id"),
    "script_plan_normalized_script.json": ("scenes", "scene_id"),
    "script_plan_reference_units.json": ("units", "unit_id"),
}
PLAN_FILES = tuple(
    Path(name).with_suffix(suffix).name for name in _PLAN_ITEMS for suffix in (".json", ".invalid.json", ".md")
)
_REVIEW_FIELDS = (
    "script_plan",
    "script_plan_review",
    "stale_script_plan_revision",
    "stale_script_plan_rebuilt_revision",
)


def _plan_evidence(path: Path, number: int) -> tuple[int, str | None]:
    """原规划占用的最大号码和确认指纹。不能解读的草稿不能视为已确认。"""
    if path.name not in _PLAN_ITEMS:
        return 0, None
    try:
        plan = load_json(path)
    except ValueError:
        return 0, None
    if not isinstance(plan, dict):
        return 0, None
    key, id_field = _PLAN_ITEMS[path.name]
    items = plan.get(key)
    if not isinstance(items, list):
        return 0, None
    ids = (item.get(id_field) for item in items if isinstance(item, dict))
    return max_item_number(ids, number), canonical_json_digest(plan)


def _prepare_planning(upgrade: Upgrade) -> Apply:
    from lib.project.item_id_history import max_used_item_numbers

    floors = max_used_item_numbers(upgrade.root)
    reviews = {}
    for entry in upgrade.original.get("episodes", []):
        number = entry["episode"]
        floors[number] = max(floors.get(number, 0), stored_item_id_high_water(entry))
        reviews[number] = entry.get("script_plan_review")
    files: list[Path] = []
    drafts = upgrade.root / "drafts"
    if drafts.is_symlink():
        raise ValueError("unexpected drafts symlink")
    directories = sorted(drafts.iterdir()) if drafts.exists() else []
    for directory in directories:
        match = EPISODE_DRAFT_DIR_PATTERN.fullmatch(directory.name)
        if not match:
            continue
        if directory.is_symlink():
            raise ValueError("unexpected episode drafts symlink")
        if not directory.is_dir():
            continue
        number = int(match[1])
        review = reviews.get(number)
        for filename in PLAN_FILES:
            path = directory / filename
            if path.is_symlink():
                raise ValueError("unexpected script plan symlink")
            if not path.is_file():
                continue
            files.append(path)
            highest, fingerprint = _plan_evidence(path, number)
            floors[number] = max(floors.get(number, 0), highest)
            if fingerprint and isinstance(review, dict) and review.get("fingerprint") == fingerprint:
                continue
            upgrade.adjusted.append(
                MigrationAdjustment(
                    code="script_plan_discarded", episode=number, file=path.relative_to(upgrade.root).as_posix()
                )
            )

    def apply() -> None:
        for entry in upgrade.project.get("episodes", []):
            for key in _REVIEW_FIELDS:
                entry.pop(key, None)
            raise_item_id_high_water(entry, floors.get(entry.get("episode"), 0))
        adapter = ProjectArtifactManifestAdapter(upgrade.root)
        claims = {k: v for k, v in adapter.snapshot_entries().items() if k.kind is ArtifactKind.EPISODE_SCRIPT_PLAN}
        if claims:
            ensure_versioned_backup(upgrade.root / MANIFEST_FILENAME, 22)
            if not adapter.replace_entries_if_matches_atomically(expected=claims, replacements=dict.fromkeys(claims)):
                raise ValueError("script plan claims changed during upgrade")
        for path in files:
            ensure_versioned_backup(path, 22)
            track_write(path)
            path.unlink()

    return apply


def _prepare_bgm(upgrade: Upgrade, items: list[MaterialRecord] | None) -> Apply | None:
    from lib.artifacts.formal_write import formal_write_transaction
    from lib.material.materials import INDEX, write_index

    if not items:
        return None

    def apply() -> None:
        with formal_write_transaction(upgrade.root / INDEX):
            write_index(upgrade.root, items)

    return apply


def migrate(project_dir: Path) -> Upgrade:
    original = load_json(project_dir / "project.json")
    upgrade = Upgrade(project_dir, original, deepcopy(original))
    from lib.material.materials import prepare_legacy_bgm

    items = prepare_legacy_bgm(project_dir, original)
    operations = (
        prepare_formal_scripts(upgrade),
        prepare_episode_sources(upgrade),
        prepare_ads(upgrade),
        prepare_grids(upgrade),
        prepare_timeline_revisions(upgrade, items),
        _prepare_bgm(upgrade, items),
        _prepare_planning(upgrade),
    )
    for apply in operations:
        if apply is not None:
            apply()
    upgrade.project["storyboard_basis_version"] = STORYBOARD_BASIS_VERSION
    return upgrade
