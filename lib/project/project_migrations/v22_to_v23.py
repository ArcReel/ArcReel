"""v0.40.0 → 1.0。先在原件上取证，再按固定顺序落盘，最后撤下规划。"""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_manifest import MANIFEST_FILENAME, ArtifactKind, ProjectArtifactManifestAdapter
from lib.episode.episode_paths import EPISODE_DRAFT_DIR_PATTERN
from lib.infra.content_digest import canonical_json_digest
from lib.infra.json_io import load_json
from lib.infra.project_write_journal import track_write
from lib.project.project_migration_report import MigrationAdjustment, MigrationSkippedArtifact
from lib.project.project_migrations.backups import ensure_versioned_backup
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


def prepare_plain_text_prompts(upgrade: Upgrade) -> Apply | None:
    """B3：按旧渲染结果保留提示词。"""
    return None


def prepare_episode_sources(upgrade: Upgrade) -> Apply | None:
    """C3：在移除账本前核对原文、切片与归属。"""
    return None


def prepare_ads(upgrade: Upgrade) -> Apply | None:
    """C4：广告简报和商品。"""
    return None


def prepare_grids(upgrade: Upgrade) -> Apply | None:
    """D2：宫格开关及出图方式。"""
    return None


def prepare_timeline_revisions(upgrade: Upgrade) -> Apply | None:
    """E2：用原镜头和媒体还原区间，分存时间线修订。"""
    return None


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
            path.unlink()  # hard-delete: infra -- 已备份的 v22 规划中间文件

    return apply


def migrate(project_dir: Path) -> Upgrade:
    original = load_json(project_dir / "project.json")
    upgrade = Upgrade(project_dir, original, deepcopy(original))
    operations = (
        prepare_plain_text_prompts(upgrade),
        prepare_episode_sources(upgrade),
        prepare_ads(upgrade),
        prepare_grids(upgrade),
        prepare_timeline_revisions(upgrade),
        _prepare_planning(upgrade),
    )
    for apply in operations:
        if apply is not None:
            apply()
    return upgrade
