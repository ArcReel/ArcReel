"""剪辑时间线读取与新建所依据的一集素材事实：按脚本顺序的视频单元、发声归属与 current 媒体。"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from math import ceil
from pathlib import Path
from typing import Any

from lib.artifacts.version_manager import UnmanagedSnapshotPathError, VersionManager
from lib.artifacts.version_media import version_media
from lib.bgm.library import read_bgm_library
from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.model import ClipTrim, seconds_to_microseconds
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import resource_relative_path
from lib.project.source_language import project_source_language
from lib.script.script_editor import ScriptEditError, resolve_items
from lib.speech.narration_config import USE_TTS, project_narration_delivery
from lib.speech.speech_artifact_provenance import SubtitleUtteranceEvidence, project_subtitle_utterances
from lib.speech.speech_composition import SpeechMode, admit_script_unit
from lib.speech.speech_rate import estimate_spoken_seconds, project_speech_rate_override


@dataclass(frozen=True, slots=True)
class ScriptUnit:
    """脚本里的一个视频单元及其发声归属；归属判不出（混合发声、待重新规划）时为 None。

    ``subtitle_text`` 是该单元台词与画外音的原文，``subtitle_sentences`` 是由它切分出的字幕原句（逐条改字按原句匹配）。
    """

    unit_id: str
    speech_mode: SpeechMode | None
    scripted_duration_us: int
    subtitle_text: str = ""
    subtitle_sentences: tuple[SubtitleUtteranceEvidence, ...] = ()


@dataclass(frozen=True, slots=True)
class EpisodeScriptUnits:
    episode: int
    kind: str
    units: tuple[ScriptUnit, ...]

    @property
    def video_resource_type(self) -> str:
        return "reference_videos" if self.kind == "video_units" else "videos"


@dataclass(frozen=True, slots=True)
class UnitMedia:
    """视频单元的 current 媒体：没有可用视频时 ``video_version`` 为 None；时长探测不出时为 None。"""

    video_version: int | None
    video_duration_us: int | None
    narration_duration_us: int | None


@dataclass(frozen=True, slots=True)
class BgmMedia:
    """项目里一首已上传、文件在场的 BGM。"""

    name: str
    duration_us: int


@dataclass(frozen=True, slots=True)
class EpisodeSources:
    """``tts_narration`` 为项目的旁白交付方式是否为 TTS 配音；后期配音项目不检查旁白。

    ``bgm`` 是项目里已上传、文件在场的 BGM，按 BGM ID 索引。
    """

    script: EpisodeScriptUnits
    media: Mapping[str, UnitMedia]
    tts_narration: bool
    bgm: Mapping[str, BgmMedia] = field(default_factory=dict)

    by_id: dict[str, ScriptUnit] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_id", {unit.unit_id: unit for unit in self.script.units})

    def whole_range(self, unit_id: str) -> ClipTrim:
        media = self.media[unit_id]
        unit = self.unit(unit_id)
        duration = media.video_duration_us or (unit.scripted_duration_us if unit else 0)
        if not duration:
            raise EditTimelineError(
                "duration_missing", f"请在脚本中为镜头 {unit_id} 填写大于零的时长。", unit_id=unit_id
            )
        return ClipTrim(
            in_us=0, out_us=duration, basis_version=media.video_version if media.video_duration_us else None
        )

    def unit(self, unit_id: str) -> ScriptUnit | None:
        return self.by_id.get(unit_id)


def _episode_script_file(project: Mapping[str, Any], episode: int) -> str:
    for entry in project.get("episodes") or []:
        if isinstance(entry, Mapping) and entry.get("episode") == episode:
            script_file = entry.get("script_file")
            if isinstance(script_file, str) and script_file:
                return ProjectManager.normalize_script_filename(script_file)
            break
    raise EditTimelineError("episode_not_found", f"集（id={episode}）不存在或尚无脚本", episode=episode)


def load_episode_script_units(projects: ProjectManager, project_name: str, episode: int) -> EpisodeScriptUnits:
    """按当前脚本顺序列出一集的视频单元。"""
    project = projects.load_project(project_name)
    script_file = _episode_script_file(project, episode)
    try:
        script = projects.load_script_readonly(project_name, script_file)
        items, id_field, kind = resolve_items(script)
    except FileNotFoundError as exc:
        raise EditTimelineError("episode_not_found", f"集（id={episode}）的脚本不存在", episode=episode) from exc
    except ScriptEditError as exc:
        raise EditTimelineError("script_invalid", f"集（id={episode}）的脚本无法解析：{exc}", episode=episode) from exc
    units: list[ScriptUnit] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        unit_id = item.get(id_field)
        if not isinstance(unit_id, str) or not unit_id:
            continue
        admission = admit_script_unit(kind, item, ignore_marker=True)
        duration = item.get("duration_seconds")
        if type(duration) is not int or duration <= 0:
            duration = ceil(
                sum(
                    estimate_spoken_seconds(
                        line.text, project_source_language(project), project_speech_rate_override(project)
                    )
                    for line in admission.preparation.utterances
                )
            )
        units.append(
            ScriptUnit(
                unit_id=unit_id,
                speech_mode=admission.mode,
                scripted_duration_us=seconds_to_microseconds(duration),
                subtitle_text="\n".join(utterance.text for utterance in admission.preparation.utterances),
                subtitle_sentences=(
                    project_subtitle_utterances(admission.preparation)
                    if admission.mode is not None
                    and not admission.preparation.problems
                    and not item.get("needs_replan")
                    else ()
                ),
            )
        )
    return EpisodeScriptUnits(episode=episode, kind=kind, units=tuple(units))


def selected_snapshot(versions: VersionManager, kind: str, key: str) -> dict[str, Any]:
    record = versions.get_current_record(kind, key)
    root = versions.project_path
    if record and (root / resource_relative_path(kind, key)).is_file():
        try:
            if versions.resolve_snapshot_path(root, kind, record.get("file")).is_file():
                return record
        except UnmanagedSnapshotPathError:
            pass
    return {}


def episode_sources(
    projects: ProjectManager, project_name: str, script: EpisodeScriptUnits, unit_ids: set[str]
) -> EpisodeSources:
    project_path = projects.get_project_path(project_name)
    project = projects.load_project(project_name)
    versions = VersionManager(project_path)
    media = {}
    for unit in script.units:
        key = unit.unit_id
        if key not in unit_ids:
            continue
        video = selected_snapshot(versions, script.video_resource_type, key)
        picture = version_media(video)
        sound = version_media(selected_snapshot(versions, "audio", key))
        media[key] = UnitMedia(
            video["version"] if video else None,
            picture.video_us if picture else None,
            sound.audio_us if sound else None,
        )
    return EpisodeSources(
        script=script,
        media=media,
        tts_narration=project_narration_delivery(project) == USE_TTS,
        bgm=_present_bgm(project_path, project),
    )


async def load_episode_sources(
    projects: ProjectManager, project_name: str, script: EpisodeScriptUnits, unit_ids: set[str]
) -> EpisodeSources:
    return await asyncio.to_thread(episode_sources, projects, project_name, script, unit_ids)


def _present_bgm(project_path: Path, project: Mapping[str, Any]) -> dict[str, BgmMedia]:
    return {
        track.id: BgmMedia(name=track.name, duration_us=track.duration_us)
        for track in read_bgm_library(project).values()
        if (project_path / track.file).is_file()
    }


__all__ = [
    "BgmMedia",
    "EpisodeScriptUnits",
    "EpisodeSources",
    "ScriptUnit",
    "UnitMedia",
    "episode_sources",
    "load_episode_script_units",
    "load_episode_sources",
    "selected_snapshot",
]
