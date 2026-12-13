"""把指定修订排到当前素材上。预览容许空位，也可仅使用分镜图供预演。"""

import asyncio

from pydantic import BaseModel, ConfigDict

from lib.artifacts.version_manager import VersionManager
from lib.artifacts.version_media import version_media
from lib.bgm.library import resolve_bgm_sources
from lib.edit_timeline.bgm import bgm_ids
from lib.edit_timeline.sources import selected_snapshot
from lib.edit_timeline.store import EditTimelineStore
from lib.final_cut.basis import provider_audio_recorded, video_resource_type_for
from lib.infra.content_digest import sha256_file
from lib.jianying_draft.basis import DraftNarration, default_draft_narration, draft_unit_ids, effective_unit_variant
from lib.jianying_draft.placement import DraftPlacement, UnitCue, UnitMaterial, place_timeline
from lib.project.project_manager import ProjectManager
from lib.speech.narration_delivery import USE_TTS
from lib.speech.speech_artifact_provenance import project_subtitle_utterances
from lib.speech.speech_composition import admit_script_unit
from lib.speech.speech_presentation import MechanicalSubtitleTiming
from server.services.presentation.timeline_units import load_episode_items


class TimelinePreviewMedia(BaseModel):
    model_config = ConfigDict(frozen=True)
    timeline_id: str
    revision: int
    narration: DraftNarration
    schedule: DraftPlacement


class TimelinePreviewService:
    def __init__(self, projects: ProjectManager) -> None:
        self._projects = projects

    async def media(
        self, project_name: str, timeline_id: str, *, revision: int | None = None, images_only: bool = False
    ) -> TimelinePreviewMedia:
        return await asyncio.to_thread(self._schedule, project_name, timeline_id, revision, images_only)

    def _schedule(
        self, project_name: str, timeline_id: str, revision: int | None, images_only: bool
    ) -> TimelinePreviewMedia:
        document, target = EditTimelineStore(self._projects, project_name).load(timeline_id, revision)
        project = self._projects.load_project(project_name)
        root = self._projects.get_project_path(project_name)
        kind, items = load_episode_items(self._projects, project_name, project, document.episode)
        narration = default_draft_narration(project)
        versions = VersionManager(root)
        content = target.content
        # 同一镜头的多段分割共用源时间，静图没有天然的源时长。
        bounds: dict[str, int] = {}
        for clip in content.clips:
            if clip.trim:
                bounds[clip.unit_id] = max(bounds.get(clip.unit_id, 0), clip.trim.out_us)
        units = {}
        for key in draft_unit_ids(content, items):
            video = selected_snapshot(versions, video_resource_type_for(kind), key)
            picture = ({} if images_only else video) or selected_snapshot(versions, "storyboards", key)
            info = version_media(video)
            duration = info.video_us if info else None
            admission = admit_script_unit(kind, items[key])
            audio = selected_snapshot(versions, "audio", key)
            sound = version_media(audio)
            variant = effective_unit_variant(
                narration, admission.mode, has_narration_audio=bool(sound and sound.audio_us)
            )
            voice = sound.audio_us if sound and variant == USE_TTS else None
            boundary = voice or duration or bounds.get(key)
            cues = ()
            if boundary and admission.mode is not None and not admission.preparation.problems:
                cues = MechanicalSubtitleTiming().distribute(
                    project_subtitle_utterances(admission.preparation), boundary_microseconds=boundary
                )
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
                subtitles=tuple(UnitCue(c.start_microseconds, c.duration_microseconds, c.text) for c in cues),
            )
        bgm = resolve_bgm_sources(root, project, bgm_ids(content.bgm), lambda path: sha256_file(root / path))
        return TimelinePreviewMedia(
            timeline_id=document.id,
            revision=target.number,
            narration=narration,
            schedule=place_timeline(content, units, bgm, allow_gaps=True),
        )
