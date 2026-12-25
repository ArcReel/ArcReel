"""把指定修订排到当前素材上。预览容许空位，也可仅使用分镜图供预演。"""

from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.artifact_manifest import ArtifactBasis
from lib.artifacts.manifest_types import StoryboardFormat
from lib.artifacts.rendered_artifact import timeline_renders_dir
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.version_media import version_media
from lib.edit_timeline.materials import duration_us, project_sources, resolve
from lib.edit_timeline.model import EditTimelineDocument, TimelineRevision
from lib.edit_timeline.sources import PendingMedia, resolve_selected_snapshot
from lib.edit_timeline.subtitles import subtitle_bounds, timed_subtitles
from lib.final_cut.basis import output_profile_for_project, provider_audio_recorded, video_resource_type_for
from lib.final_cut.render_plan import OutputProfile
from lib.jianying_draft.basis import DraftNarration, default_draft_narration, draft_unit_ids, effective_unit_variant
from lib.jianying_draft.placement import DraftPlacement, UnitMaterial, place_timeline
from lib.material.materials import MaterialRecord
from lib.speech.narration_delivery import USE_TTS
from lib.speech.speech_artifact_provenance import project_subtitle_utterances
from lib.speech.speech_composition import admit_script_unit


class TimelinePreviewMedia(BaseModel):
    model_config = ConfigDict(frozen=True)
    timeline_id: str
    revision: int
    narration: DraftNarration
    schedule: DraftPlacement

    # 交付时的输入与可用性，同一次读取取得，不进入预览响应。
    episode: int = Field(exclude=True)
    profile: OutputProfile = Field(exclude=True)
    missing: tuple[str, ...] = Field(exclude=True)
    missing_audio: tuple[str, ...] = Field(default=(), exclude=True)
    material_digests: dict[str, str] = Field(exclude=True)
    materials: dict[str, MaterialRecord] = Field(default_factory=dict, exclude=True)

    def storyboard_basis(self, kind: StoryboardFormat) -> ArtifactBasis:
        """当前产物判定和执行前核对用同一份输入摘要。"""
        if kind == StoryboardFormat.ANIMATIC:
            inputs = {**self.model_dump(mode="json"), "output": asdict(self.profile), "music": self.material_digests}
        elif kind == StoryboardFormat.PDF:
            inputs = {
                "revision": self.revision,
                **self.model_dump(mode="json", include={"schedule": {"clips", "subtitles"}}),
            }
        else:
            inputs = {
                "revision": self.revision,
                "clips": [[c.clip_id, c.unit_id, c.content_version_id, c.video_path] for c in self.schedule.clips],
            }
        return ArtifactBasis.build(f"storyboard-{kind}", kind_version=1, inputs=inputs)

    def storyboard_path(self, kind: StoryboardFormat) -> str:
        return f"{timeline_renders_dir(self.episode, self.timeline_id)}/{_FILENAME[kind]}"


_FILENAME = {
    StoryboardFormat.IMAGES: "images.zip",
    StoryboardFormat.PDF: "storyboard.pdf",
    StoryboardFormat.ANIMATIC: "animatic.mp4",
}


def preview_media(
    root: Path,
    project: Mapping[str, Any],
    document: EditTimelineDocument,
    target: TimelineRevision,
    kind: str,
    items: Mapping[str, dict[str, Any]],
    *,
    images_only: bool,
    pending: PendingMedia | None = None,
) -> TimelinePreviewMedia:
    narration = default_draft_narration(project)
    versions = VersionManager(root)
    content = target.content
    bounds = subtitle_bounds(content)
    unit_ids = list(draft_unit_ids(content, items))
    video_type = video_resource_type_for(kind)
    records = versions.get_current_records_bulk(
        (res_type, key) for key in unit_ids for res_type in (video_type, "storyboards", "audio")
    )
    units = {}
    for key in unit_ids:
        video = resolve_selected_snapshot(versions, video_type, key, records.get((video_type, key)), pending=pending)
        picture = ({} if images_only else video) or resolve_selected_snapshot(
            versions, "storyboards", key, records.get(("storyboards", key))
        )
        info = version_media(video)
        duration = info.video_us if info else None
        admission = admit_script_unit(kind, items[key])
        audio = resolve_selected_snapshot(versions, "audio", key, records.get(("audio", key)), pending=pending)
        sound = version_media(audio)
        variant = effective_unit_variant(narration, admission.mode, has_narration_audio=bool(sound and sound.audio_us))
        voice = sound.audio_us if sound and variant == USE_TTS else None
        boundary = voice or duration or bounds.get(key)
        cues = ()
        if boundary and admission.mode is not None and not admission.preparation.problems:
            cues = timed_subtitles(project_subtitle_utterances(admission.preparation), boundary)
        units[key] = UnitMaterial(
            unit_id=key,
            video_path=picture.get("file", ""),
            video_version=picture.get("version"),
            content_version_id=picture.get("content_version_id"),
            video_duration_us=0 if images_only else duration or 0,
            is_image=bool(picture and (images_only or not video)),
            source_gain=float(bool(info and info.has_audio and provider_audio_recorded(video))),
            narration_path=audio.get("file") if voice else None,
            narration_duration_us=voice,
            subtitles=cues,
        )
    materials = dict(project_sources(root, content))
    schedule = place_timeline(content, units, materials, allow_gaps=True)
    placed = {c.clip_id for c in schedule.clips if c.is_image and c.video_path}
    missing_audio = tuple(
        dict.fromkeys(
            a.material_id
            for a in content.audio_clips
            if not (record := resolve(materials, a)) or duration_us(record) < a.out_us
        )
    )
    return TimelinePreviewMedia(
        episode=document.episode,
        profile=output_profile_for_project(project, kind),
        missing=tuple(dict.fromkeys(c.unit_id or c.id for c in content.clips if images_only and c.id not in placed)),
        missing_audio=missing_audio,
        material_digests={key: source.content_digest for key, source in materials.items()},
        materials=materials,
        timeline_id=document.id,
        revision=target.number,
        narration=narration,
        schedule=schedule,
    )
