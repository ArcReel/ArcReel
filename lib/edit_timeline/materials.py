"""Shared version checks and loudness policy for timeline material references."""

from collections.abc import Collection, Mapping
from math import isfinite
from pathlib import Path

from lib.bgm.library import loudness_gain_db
from lib.edit_timeline.model import AudioClip, EditTimelineContent, MaterialClipSource
from lib.infra.content_digest import sha256_file
from lib.infra.path_safety import safe_join
from lib.material.materials import MaterialRecord, read_index
from lib.material.work_files import ensure_work_file

type MaterialSources = Mapping[str, MaterialRecord]


def project_sources(
    root: Path,
    content: EditTimelineContent | None = None,
    *,
    verify_ids: Collection[str] | None = None,
) -> dict[str, MaterialRecord]:
    ids = None if content is None else {s.material_id for s in references(content)}
    sources: dict[str, MaterialRecord] = {}
    if ids is not None and not ids:
        return sources
    to_verify = ids if ids is not None else (set(verify_ids) if verify_ids is not None else None)
    resolved_root = root.resolve()
    for item in read_index(root):
        if item.scope != "project" or (ids is not None and item.id not in ids):
            continue
        path = safe_join(root, item.relative_path)
        if path != resolved_root / item.relative_path:
            continue
        if path.is_file():
            if to_verify is not None and item.id in to_verify and sha256_file(path) != item.content_digest:
                continue
        elif not item.storage:
            continue
        sources[item.id] = item
    return sources


def references(content: EditTimelineContent) -> tuple[MaterialClipSource | AudioClip, ...]:
    return (
        *(clip.source for clip in content.clips if isinstance(clip.source, MaterialClipSource)),
        *content.audio_clips,
    )


def resolve(sources: MaterialSources, ref: MaterialClipSource | AudioClip) -> MaterialRecord | None:
    item = sources.get(ref.material_id)
    media_type = ref.media_type if isinstance(ref, MaterialClipSource) else "audio"
    if item and item.media_type == media_type and item.content_version_id == ref.content_version_id:
        return item
    return None


def duration_us(item: MaterialRecord) -> int:
    return round((item.duration_seconds or 0) * 1_000_000)


def gain(item: MaterialRecord, clip: AudioClip) -> float:
    lufs = item.loudness_lufs
    if clip.role != "music" or lufs is None or not isfinite(lufs) or lufs <= -70:
        return 1.0
    return 10 ** (loudness_gain_db(lufs) / 20)


def material_basis(sources: MaterialSources) -> dict[str, object]:
    return {
        key: item.model_dump(include={"content_version_id", "content_digest", "has_audio", "loudness_lufs"})
        for key, item in sources.items()
    }


async def prepare_images(root: Path, sources: MaterialSources) -> None:
    for item in sources.values():
        if item.storage:
            await ensure_work_file(root, item.relative_path)
