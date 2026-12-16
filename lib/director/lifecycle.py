"""片场与项目的生命周期边界：只处理当前分镜的绑定，不改写已发布的场景。"""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from lib.director.store import DirectorStore, Draft
from lib.episode.episode_paths import episode_script_filename
from lib.infra.content_digest import canonical_json_digest
from lib.infra.json_io import load_json_or_none
from lib.project.asset_types import asset_name_comparison_key
from lib.references.reference_catalog import split_derivative_reference
from lib.script.script_skeleton import STORYBOARD_ITEM_ID_PATTERN


def binding_token(
    project_name: str,
    project: dict,
    episode: int,
    filename: str,
    script: dict,
    id_field: str,
    resource_id: str,
    epoch: str,
) -> str:
    return canonical_json_digest(
        [
            project_name,
            (project.get("metadata") or {}).get("created_at"),
            episode,
            filename,
            (script.get("metadata") or {}).get("created_at"),
            id_field,
            resource_id,
            epoch,
        ]
    )


def bound_drafts(
    root: Path,
    project_name: str,
    *,
    rename_to: str | None = None,
) -> Iterator[tuple[DirectorStore, Draft]]:
    """已持有剧本和项目锁，或在隔离的归档暂存区。失效草稿不能靠改名复活。"""
    from lib.project.script_store import is_episode_number, resolve_episode_script_binding
    from lib.script.script_editor import ScriptEditError, resolve_items

    drafts = root / "director/drafts"
    if not drafts.is_dir() or drafts.is_symlink() or drafts.parent.is_symlink():
        return
    project = load_json_or_none(root / "project.json")
    if not isinstance(project, dict):
        return
    for entry in project.get("episodes") or []:
        episode = entry.get("episode") if isinstance(entry, dict) else None
        if not is_episode_number(episode):
            continue
        directory = drafts / str(episode)
        if not directory.is_dir() or directory.is_symlink():
            continue
        filename = episode_script_filename(episode)
        if not resolve_episode_script_binding(project, episode, filename, require_indexed=True):
            continue
        script = load_json_or_none(root / "scripts" / filename)
        if not isinstance(script, dict) or script.get("episode") != episode:
            continue
        try:
            items, field, kind = resolve_items(script)
        except ScriptEditError:
            continue
        if kind not in ("segments", "scenes"):
            continue
        for item in items:
            key = item.get(field) if isinstance(item, dict) else None
            if not isinstance(key, str) or len(key) > 128 or not STORYBOARD_ITEM_ID_PATTERN.fullmatch(key):
                continue
            if not (directory / f"{key}.json").is_file():
                continue
            store = DirectorStore(root, episode, key)
            epoch = store.binding_epoch()
            draft = store.read(binding_token(project_name, project, episode, filename, script, field, key, epoch))
            if draft is not None:
                if rename_to:
                    draft.binding_token = binding_token(
                        rename_to, project, episode, filename, script, field, key, epoch
                    )
                yield store, draft


def _binding_groups(payload: dict, asset_type: str) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    if asset_type == "character":
        for kind, field in (("segments", "segment_id"), ("scenes", "scene_id")):
            items = payload.get(kind)
            for item in items if isinstance(items, list) else ():
                ref = item.get("composition_ref") if isinstance(item, dict) else None
                mapping = ref.get("mapping") if isinstance(ref, dict) else None
                if isinstance(mapping, list):
                    yield str(item.get(field)), [m for m in mapping if isinstance(m, dict)]
    scene = payload.get("scene")
    if "binding_token" in payload and isinstance(scene, dict):
        yield (
            str(payload["resource_id"]),
            [obj["asset"] for obj in scene["objects"] if obj.get("asset") and obj["asset"]["type"] == asset_type],
        )


def rewrite_bindings(
    payload: dict,
    asset_type: str,
    remap: Callable[[str], str | None],
    *,
    on_collision: Callable[[str], None] | None = None,
) -> int:
    """只迁移正式引用映射和活跃草稿；合并不能让原本不同的角色代理悄悄指向同一人。"""
    changes = 0
    for resource_id, bindings in _binding_groups(payload, asset_type):
        originals: dict[str, str] = {}
        for binding in bindings:
            old = binding.get("name")
            if not isinstance(old, str):
                continue
            new = remap(old) or old
            if on_collision and asset_type == "character":
                # 并为衍生后名字不同，但两个代理的本体已经相同。
                key, _ = split_derivative_reference(asset_name_comparison_key(new))
                original, _ = split_derivative_reference(asset_name_comparison_key(old))
                if originals.setdefault(key, original) != original:
                    on_collision(resource_id)
            if new != old:
                binding["name"] = new
                changes += 1
    if changes and "binding_token" in payload:
        payload["revision"] += 1
    return changes
