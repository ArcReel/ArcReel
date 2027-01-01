"""剪辑时间线读取与新建所依据的一集素材事实：按脚本顺序的视频单元、发声归属与 current 媒体。"""

import asyncio
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from math import ceil
from typing import Any

from lib.artifacts.version_manager import UnmanagedSnapshotPathError, VersionManager, content_version_of
from lib.artifacts.version_media import MEDIA_INFO, MEDIA_KINDS, version_media
from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.materials import project_sources, references
from lib.edit_timeline.model import ClipTrim, TimelineRevision, seconds_to_microseconds
from lib.infra.api_errors import NotFoundError
from lib.infra.content_digest import CONTENT_DIGEST_RE
from lib.material.materials import MaterialRecord
from lib.material.storage import ContentVersion, VersionSnapshotCorruptedError
from lib.material.work_files import (
    MaterialConnectionUnavailableError,
    MaterialFetchFailedError,
    ensure_content_version_file,
    ensure_work_file,
)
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

    ``subtitle_sentences`` 保留从台词与画外音切分出的字幕原句，逐条改字时按原句匹配。
    """

    unit_id: str
    speech_mode: SpeechMode | None
    scripted_duration_us: int
    subtitle_sentences: tuple[SubtitleUtteranceEvidence, ...] = ()


def video_resource_type_for(script_kind: str) -> str:
    return "reference_videos" if script_kind == "video_units" else "videos"


@dataclass(frozen=True, slots=True)
class EpisodeScriptUnits:
    episode: int
    kind: str
    units: tuple[ScriptUnit, ...]

    @property
    def video_resource_type(self) -> str:
        return video_resource_type_for(self.kind)


@dataclass(frozen=True, slots=True)
class UnitMedia:
    """视频单元的 current 媒体：没有可用视频时 ``video_version`` 为 None；时长探测不出时为 None。"""

    video_version: int | None
    video_duration_us: int | None
    narration_duration_us: int | None


@dataclass(frozen=True, slots=True)
class EpisodeSources:
    script: EpisodeScriptUnits
    media: Mapping[str, UnitMedia]
    tts_narration: bool
    materials: Mapping[str, MaterialRecord] = field(default_factory=dict)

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

    def unit(self, unit_id: str | None) -> ScriptUnit | None:
        return self.by_id.get(unit_id) if unit_id else None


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


# 值为 True 表示除本地缓存外，还需要补测该内容版本。
type PendingMedia = dict[ContentVersion, bool]


def resolve_selected_snapshot(
    versions: VersionManager,
    kind: str,
    key: str,
    record: dict[str, Any] | None,
    *,
    pending: PendingMedia | None = None,
) -> dict[str, Any]:
    """根据已读取的当前版本记录检查本地与远端状态；供单条读取与批量读取共用。"""
    if not record:
        return {}
    root = versions.project_path
    try:
        snapshot = versions.resolve_snapshot_path(root, kind, record.get("file"))
    except UnmanagedSnapshotPathError:
        return {}
    formal = root / resource_relative_path(kind, key)
    local = formal.is_file() and snapshot.is_file()
    if kind in MEDIA_KINDS:
        content = content_version_of(kind, key, record)
        if not local and not (
            content.stored and content.id and content.digest and CONTENT_DIGEST_RE.fullmatch(content.digest)
        ):
            return {}
        if pending is not None and (not local or MEDIA_INFO not in record):
            pending[content] = MEDIA_INFO not in record
        return record
    return record if local else {}


def selected_snapshot(
    versions: VersionManager, kind: str, key: str, *, pending: PendingMedia | None = None
) -> dict[str, Any]:
    """提交补片时也会在事务内调用。只看登记和本地状态，回取与补测由异步入口完成。"""
    return resolve_selected_snapshot(versions, kind, key, versions.get_current_record(kind, key), pending=pending)


def episode_sources(
    projects: ProjectManager,
    project_name: str,
    script: EpisodeScriptUnits,
    unit_ids: set[str],
    *,
    material_ids: Collection[str] | None = None,
    pending: PendingMedia | None = None,
) -> EpisodeSources:
    project_path = projects.get_project_path(project_name)
    project = projects.load_project(project_name)
    versions = VersionManager(project_path)
    target_ids = [unit.unit_id for unit in script.units if unit.unit_id in unit_ids]
    video_type = script.video_resource_type
    records = versions.get_current_records_bulk(
        (res_type, key) for key in target_ids for res_type in (video_type, "audio")
    )
    media = {}
    for key in target_ids:
        video = resolve_selected_snapshot(versions, video_type, key, records.get((video_type, key)), pending=pending)
        picture = version_media(video)
        sound = version_media(
            resolve_selected_snapshot(versions, "audio", key, records.get(("audio", key)), pending=pending)
        )
        media[key] = UnitMedia(
            video["version"] if video else None,
            picture.video_us if picture else None,
            sound.audio_us if sound else None,
        )
    return EpisodeSources(
        script=script,
        media=media,
        tts_narration=project_narration_delivery(project) == USE_TTS,
        materials=project_sources(project_path, verify_ids=material_ids),
    )


async def load_episode_sources(
    projects: ProjectManager,
    project_name: str,
    script: EpisodeScriptUnits,
    unit_ids: set[str],
    *,
    material_ids: Collection[str] | None = None,
) -> EpisodeSources:
    pending: PendingMedia = {}
    sources = await asyncio.to_thread(
        episode_sources, projects, project_name, script, unit_ids, material_ids=material_ids, pending=pending
    )
    if not pending:
        return sources
    await prepare_media(projects, project_name, pending)
    return await asyncio.to_thread(episode_sources, projects, project_name, script, unit_ids, material_ids=material_ids)


async def load_revision_sources(
    projects: ProjectManager, project_name: str, episode: int, revision: TimelineRevision
) -> EpisodeSources:
    """只为指定修订引用的镜头与素材加载当前媒体事实。"""
    script = await asyncio.to_thread(load_episode_script_units, projects, project_name, episode)
    return await load_episode_sources(
        projects,
        project_name,
        script,
        {clip.unit_id for clip in revision.content.clips if clip.unit_id},
        material_ids={ref.material_id for ref in references(revision.content)},
    )


async def prepare_media(projects: ProjectManager, project_name: str, pending: PendingMedia) -> None:
    """在写锁外取回或补测，调用方随后重读选用版本。"""
    root = await asyncio.to_thread(projects.get_project_path, project_name)
    for content, missing_media in pending.items():
        try:
            if missing_media:
                await ensure_content_version_file(root, content, missing_media=True)
            else:
                await ensure_work_file(root, content.locator.path)
            if not content.stored:
                continue
            material = content.material
            await ensure_work_file(root, resource_relative_path(material.resource_type, material.resource_id))
        except (
            MaterialConnectionUnavailableError,
            MaterialFetchFailedError,
            VersionSnapshotCorruptedError,
            FileNotFoundError,
            NotFoundError,
        ):
            # 离线或换版都不能把已登记的视频变成可付费补片的缺口。
            continue


__all__ = [
    "EpisodeScriptUnits",
    "EpisodeSources",
    "PendingMedia",
    "ScriptUnit",
    "UnitMedia",
    "episode_sources",
    "load_episode_script_units",
    "load_episode_sources",
    "load_revision_sources",
    "prepare_media",
    "resolve_selected_snapshot",
    "selected_snapshot",
    "video_resource_type_for",
]
