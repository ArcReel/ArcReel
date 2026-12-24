"""成片命令：渲染前检查、渲染并登记、读取已有成片的时效；渲染任务、HTTP 与 Agent 工具共用。

渲染按「依据快照 → 临时文件 → 验收 → 原子替换并登记」进行（:mod:`lib.artifacts.rendered_artifact`）：
依据按任务开始时的指定修订（缺省为最新修订；HTTP 与 Agent 工具提交时已解析成具体修订）取快照，渲染期间剪辑时间线被改动、或显式渲染旧修订时，
成片一出来就如实判为 stale。

音频按片段起点混入整集音频，音量是登记时缓存的响度增益乘以片段音量，超出成片末尾的部分截断并在截断处淡出。

带旁白或烧入字幕的版本另取各视频单元的素材层（:class:`~lib.jianying_draft.placement.UnitMaterialSource`，由服务端注入），
与剪映草稿用同一份摆放：旁白从承载片段的起点整段混入，越界如实渲染；字幕跟随旁白或按源素材时间烧入。
"""

import asyncio
import errno
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from lib.artifacts.artifact_currency import active_artifact_currency_resolver, read_artifact_content_digest
from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactKey, ArtifactStatus, ProjectArtifactManifestAdapter
from lib.artifacts.rendered_artifact import (
    RenderedArtifact,
    commit_rendered_artifact,
    read_render_status,
    snapshot_render,
)
from lib.artifacts.version_manager import VersionManager
from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.materials import prepare_images, project_sources, references
from lib.edit_timeline.model import EditTimelineDocument, TimelineRevision
from lib.edit_timeline.readout import (
    IssueScope,
    IssueSeverity,
    TimelineIssue,
    project_readout,
)
from lib.edit_timeline.sources import EpisodeScriptUnits, load_episode_script_units, load_episode_sources
from lib.edit_timeline.store import EditTimelineStore
from lib.final_cut.basis import (
    FinalCutInputs,
    FinalCutVariant,
    SubtitleMode,
    current_video,
    final_cut_artifact_path,
    final_cut_basis,
    final_cut_key,
    output_profile_for_project,
    resolve_final_cut_inputs,
    resolve_final_cut_variant,
    video_resource_type_for,
)
from lib.final_cut.errors import FinalCutError
from lib.final_cut.ffmpeg_render import (
    DEFAULT_RENDER_DEADLINES,
    AudioInput,
    FinalCutAcceptance,
    NarrationInput,
    RenderDeadlines,
    accept_final_cut,
    render_plan_to_file,
)
from lib.final_cut.render_plan import OutputProfile, plan_render
from lib.final_cut.subtitles import BurnedSubtitle
from lib.infra.ffmpeg import FfmpegUnavailableError, ffmpeg_executable
from lib.infra.path_safety import PathTraversalError, safe_join
from lib.infra.subprocess_deadline import Spawner
from lib.jianying_draft.basis import DraftNarration
from lib.jianying_draft.placement import (
    DraftPlacement,
    UnitMaterial,
    UnitMaterials,
    UnitMaterialSource,
    UnitMaterialUnavailableError,
    place_timeline,
)
from lib.material.storage import VersionSnapshotCorruptedError
from lib.project.project_manager import ProjectManager
from lib.speech.narration_config import project_narration_delivery
from lib.speech.narration_delivery import USE_TTS


class FinalCutCheck(BaseModel):
    """渲染前检查通过：将要渲染的修订与版本，以及该版本里不阻断出片的 issues。"""

    model_config = ConfigDict(frozen=True)

    episode: int
    timeline_id: str
    revision: int
    narration: DraftNarration
    subtitles: SubtitleMode
    duration: float
    warnings: tuple[TimelineIssue, ...]

    @property
    def variant(self) -> FinalCutVariant:
        return FinalCutVariant(self.narration, self.subtitles)


class FinalCutRender(BaseModel):
    """一次渲染登记下来的成片。"""

    model_config = ConfigDict(frozen=True)

    episode: int
    timeline_id: str
    revision: int
    narration: str
    subtitles: str
    artifact_path: str
    version: int
    rendered_at: str
    acceptance: FinalCutAcceptance
    warnings: tuple[TimelineIssue, ...]


class FinalCutStatus(BaseModel):
    """一个成片产物身份的现状；``status`` 为 missing 时没有版本与渲染时间。"""

    model_config = ConfigDict(frozen=True)

    episode: int
    timeline_id: str
    narration: str
    subtitles: str
    status: ArtifactStatus
    artifact_path: str
    version: int | None
    rendered_at: str | None


def _verify_snapshots(versions: VersionManager, resource_type: str, snapshot_paths: set[str]) -> None:
    """渲染直接读取的版本快照先对照版本记录里的内容指纹校验，快照损坏就阻断渲染并指明是哪个单元的哪个版本。"""
    try:
        versions.verify_snapshots(resource_type, snapshot_paths)
    except VersionSnapshotCorruptedError as exc:
        unit_id, version = exc.params["resource_id"], exc.params["version"]
        raise FinalCutError(
            "final_cut_narration_version_corrupted"
            if resource_type == "audio"
            else "final_cut_video_version_corrupted",
            f"视频单元 {unit_id} 的 {resource_type} 版本 {version} 快照已损坏：内容与该版本入库时记录的指纹不一致",
            unit_id=unit_id,
            resource_type=resource_type,
            version=version,
        ) from exc


def _applies(issue: TimelineIssue, variant: FinalCutVariant) -> bool:
    return issue.applies_to is IssueScope.ALL or variant.with_narration


@dataclass(frozen=True, slots=True)
class _Checked:
    document: EditTimelineDocument
    revision: TimelineRevision
    script: EpisodeScriptUnits
    check: FinalCutCheck


class FinalCutService:
    """``unit_materials`` 是带旁白或烧入字幕的版本取素材层的来源；只做检查与读取时效的调用方可以不给。"""

    def __init__(
        self,
        projects: ProjectManager,
        *,
        unit_materials: UnitMaterialSource | None = None,
        spawn: Spawner | None = None,
        deadlines: RenderDeadlines = DEFAULT_RENDER_DEADLINES,
    ) -> None:
        self._projects = projects
        self._unit_materials = unit_materials
        self._spawn = spawn
        self._deadlines = deadlines

    def _project_dir(self, project_name: str) -> Path:
        if not self._projects.project_exists(project_name):
            raise EditTimelineError("project_not_found", f"项目「{project_name}」不存在", project=project_name)
        return self._projects.get_project_path(project_name)

    def _load_project(self, project_name: str) -> dict[str, Any]:
        self._project_dir(project_name)
        return self._projects.load_project(project_name)

    async def _checked(
        self,
        project_name: str,
        timeline_id: str,
        revision: int | None,
        narration: DraftNarration | None,
        subtitles: SubtitleMode | None,
    ) -> _Checked:
        project = await asyncio.to_thread(self._load_project, project_name)
        variant = resolve_final_cut_variant(project, narration=narration, subtitles=subtitles)
        if variant.with_narration and project_narration_delivery(project) != USE_TTS:
            raise FinalCutError(
                "final_cut_narration_unavailable", "只有 TTS 配音项目可以渲染带旁白版本", narration=variant.narration
            )
        document, target = await asyncio.to_thread(
            lambda: EditTimelineStore(self._projects, project_name).load(timeline_id, revision)
        )
        script = await asyncio.to_thread(load_episode_script_units, self._projects, project_name, document.episode)
        sources = await load_episode_sources(
            self._projects,
            project_name,
            script,
            {clip.unit_id for clip in target.content.clips if clip.unit_id},
            material_ids={ref.material_id for ref in references(target.content)},
        )
        readout = project_readout(document, target, sources)
        applicable = [issue for issue in readout.issues if _applies(issue, variant)]
        blocking = [issue for issue in applicable if issue.severity is IssueSeverity.BLOCKING]
        if blocking:
            raise FinalCutError(
                "final_cut_blocked",
                "剪辑时间线有阻断出片的问题："
                + "、".join(f"{issue.code}({issue.unit_id or '、'.join(issue.clip_ids)})" for issue in blocking),
                issues=[issue.model_dump(mode="json") for issue in blocking],
            )
        if not readout.clips:
            raise FinalCutError("final_cut_empty", "剪辑时间线没有可渲染的剪辑片段", timeline_id=document.id)
        try:
            await asyncio.to_thread(ffmpeg_executable)
        except FfmpegUnavailableError as exc:
            raise FinalCutError("final_cut_ffmpeg_unavailable", f"随包 ffmpeg 不可用：{exc}") from exc
        check = FinalCutCheck(
            episode=document.episode,
            timeline_id=document.id,
            revision=target.number,
            narration=variant.narration,
            subtitles=variant.subtitles,
            duration=readout.duration,
            warnings=tuple(issue for issue in applicable if issue.severity is IssueSeverity.WARNING),
        )
        return _Checked(document=document, revision=target, script=script, check=check)

    async def check(
        self,
        project_name: str,
        timeline_id: str,
        *,
        revision: int | None = None,
        narration: DraftNarration | None = None,
        subtitles: SubtitleMode | None = None,
    ) -> FinalCutCheck:
        """渲染前检查：剪辑时间线与修订存在、旁白版本可选、没有适用于该版本的阻断级 issue、内容可渲染、随包 ffmpeg 可用。

        省略的旁白版本与字幕方式按 :func:`~lib.final_cut.basis.resolve_final_cut_variant` 补齐，
        结果的 ``narration`` / ``subtitles`` 是实际检查的版本。
        """
        return (await self._checked(project_name, timeline_id, revision, narration, subtitles)).check

    def _snapshot(self, project_name: str, checked: _Checked) -> FinalCutInputs:
        project_dir = self._project_dir(project_name)
        adapter = ProjectArtifactManifestAdapter(project_dir)
        versions = VersionManager(project_dir)
        resource_type = video_resource_type_for(checked.script.kind)
        project = self._projects.load_project(project_name)
        materials = project_sources(project_dir, checked.revision.content)
        inputs = resolve_final_cut_inputs(
            document=checked.document,
            revision=checked.revision,
            variant=checked.check.variant,
            profile=output_profile_for_project(project, checked.script.kind),
            script_unit_ids={unit.unit_id for unit in checked.script.units},
            video_of=lambda unit_id: current_video(
                project_dir,
                versions,
                resource_type,
                unit_id,
                lambda path: read_artifact_content_digest(adapter, path),
            ),
            materials=materials,
        )
        if inputs.missing_video_units:
            raise FinalCutError(
                "final_cut_blocked",
                "视频单元还没有可用视频：" + "、".join(inputs.missing_video_units),
                issues=[{"code": "video_missing", "unit_id": unit_id} for unit_id in inputs.missing_video_units],
            )
        _verify_snapshots(
            versions, resource_type, {item.video.snapshot.relative_to(project_dir).as_posix() for item in inputs.clips}
        )
        return inputs

    async def _materials(self, project_name: str, checked: _Checked) -> UnitMaterials:
        if not any(clip.unit_id for clip in checked.revision.content.clips):
            return UnitMaterials(materials={}, bases=())
        if self._unit_materials is None:
            raise RuntimeError("rendering narration or subtitles needs a unit material source")
        try:
            return await self._unit_materials(
                project_name,
                episode=checked.document.episode,
                content=checked.revision.content,
                narration=checked.check.variant.narration,
            )
        except UnitMaterialUnavailableError as exc:
            if checked.check.variant.with_narration:
                await asyncio.to_thread(self._verify_selected_narration, project_name, exc.unit_id)
            raise FinalCutError(
                "final_cut_presentation_unavailable",
                f"视频单元 {exc.unit_id} 的旁白配音或字幕取不出：{exc}",
                unit_id=exc.unit_id,
            ) from exc

    def _verify_selected_narration(self, project_name: str, unit_id: str) -> None:
        versions = VersionManager(self._project_dir(project_name))
        history = versions.get_versions("audio", unit_id)
        selected = {item["file"] for item in history["versions"] if item["version"] == history["current_version"]}
        _verify_snapshots(versions, "audio", selected)

    @staticmethod
    def _placement(checked: _Checked, inputs: FinalCutInputs, materials: UnitMaterials | None) -> DraftPlacement:
        units = {}
        for item in inputs.clips:
            video = item.video
            if video.unit_id in units:
                continue
            info = video.media
            layer = materials.materials.get(video.unit_id) if materials else None
            if not info or not info.video_us or (materials and (not layer or layer.video_version != video.version)):
                raise FinalCutError("final_cut_blocked", "素材已变化，请重新检查时间线", unit_id=video.unit_id)
            units[video.unit_id] = UnitMaterial(
                unit_id=video.unit_id,
                video_path=str(video.snapshot),
                video_version=video.version,
                video_duration_us=info.video_us,
                source_gain=float(video.provider_audio and info.has_audio),
                subtitles=layer.subtitles if layer else (),
                narration_path=layer.narration_path if layer else None,
                narration_duration_us=layer.narration_duration_us if layer else None,
            )
        try:
            return place_timeline(checked.revision.content, units, inputs.materials)
        except UnitMaterialUnavailableError as exc:
            raise FinalCutError("final_cut_blocked", str(exc), unit_id=exc.unit_id) from exc

    def _narrations(self, project_dir: Path, placement: DraftPlacement) -> tuple[NarrationInput, ...]:
        narrations: list[NarrationInput] = []
        for narration in placement.narrations:
            try:
                path = safe_join(project_dir, narration.audio_path, require_file=True)
            except (PathTraversalError, FileNotFoundError) as exc:
                raise FinalCutError(
                    "final_cut_render_failed",
                    f"剪辑片段 {narration.clip_id} 的旁白配音已不在：{narration.audio_path}",
                    clip_id=narration.clip_id,
                ) from exc
            narrations.append(NarrationInput(path=path, start_us=narration.start_us))
        _verify_snapshots(VersionManager(project_dir), "audio", {item.audio_path for item in placement.narrations})
        return tuple(narrations)

    @staticmethod
    def _audio_clips(project_dir: Path, placement: DraftPlacement) -> tuple[AudioInput, ...]:
        """按成片实际时长摆放音频；音量是音频的响度增益乘以片段音量。"""
        items: list[AudioInput] = []
        for placed in placement.audio_clips:
            try:
                path = safe_join(project_dir, placed.audio_path, require_file=True)
            except (PathTraversalError, FileNotFoundError) as exc:
                raise FinalCutError(
                    "final_cut_render_failed",
                    f"音频片段 {placed.clip_id} 的音频文件已不在：{placed.audio_path}",
                    clip_id=placed.clip_id,
                ) from exc
            items.append(
                AudioInput(
                    path=path,
                    start_us=placed.start_us,
                    source_in_us=placed.source_in_us,
                    duration_us=placed.duration_us,
                    volume=placed.volume,
                    fade_in_us=placed.fade_in_us,
                    fade_out_us=placed.fade_out_us,
                )
            )
        return tuple(items)

    async def render(
        self,
        project_name: str,
        timeline_id: str,
        *,
        revision: int | None = None,
        narration: DraftNarration | None = None,
        subtitles: SubtitleMode | None = None,
    ) -> FinalCutRender:
        """把剪辑时间线的指定修订（缺省为最新修订）渲染成成片并登记；省略的选项按项目补齐，同 :meth:`check`。"""
        checked = await self._checked(project_name, timeline_id, revision, narration, subtitles)
        variant = checked.check.variant
        inputs = await asyncio.to_thread(self._snapshot, project_name, checked)
        materials = await self._materials(project_name, checked) if variant.consumes_unit_materials else None
        if materials is not None:
            inputs = replace(inputs, units=materials.bases)
        basis = final_cut_basis(inputs)
        project_dir = await asyncio.to_thread(self._project_dir, project_name)
        await prepare_images(project_dir, inputs.materials)
        placement = self._placement(checked, inputs, materials)
        placement = replace(
            placement,
            clips=tuple(
                replace(c, video_path=str(project_dir / c.video_path)) if c.material_id else c for c in placement.clips
            ),
        )
        rendered = await self.render_placement(
            project_dir,
            placement,
            inputs.profile,
            variant,
            key=final_cut_key(inputs.episode, inputs.timeline_id, variant),
            artifact_path=final_cut_artifact_path(inputs.episode, inputs.timeline_id, variant),
            basis=basis,
        )
        return FinalCutRender(
            episode=inputs.episode,
            timeline_id=inputs.timeline_id,
            revision=inputs.revision,
            narration=variant.narration,
            subtitles=variant.subtitles,
            artifact_path=rendered.artifact_path,
            version=rendered.record.version,
            rendered_at=rendered.record.rendered_at,
            acceptance=rendered.acceptance,
            warnings=checked.check.warnings,
        )

    async def render_placement(
        self,
        project_dir: Path,
        placement: DraftPlacement,
        profile: OutputProfile,
        variant: FinalCutVariant,
        *,
        key: ArtifactKey,
        artifact_path: str,
        basis: ArtifactBasis,
    ) -> RenderedArtifact[FinalCutAcceptance]:
        """成片和预演共用画面切点、音轨、字幕、验收与登记。"""
        plan = plan_render(placement.clips, profile)
        if not plan.segments:
            raise FinalCutError("final_cut_empty", "剪辑时间线没有可渲染的剪辑片段", timeline_id=key.components[1])
        burned: tuple[BurnedSubtitle, ...] | None = None
        if variant.burns_subtitles:
            burned = tuple(
                BurnedSubtitle(start_us=item.start_us, end_us=item.end_us, text=item.text)
                for item in placement.subtitles
            )

        def audio_inputs() -> tuple[tuple[NarrationInput, ...], tuple[AudioInput, ...]]:
            narrations: tuple[NarrationInput, ...] = ()
            if variant.with_narration:
                narrations = self._narrations(project_dir, placement)
            return narrations, self._audio_clips(project_dir, placement)

        narrations, audio_clips = await asyncio.to_thread(audio_inputs)
        ffmpeg = await asyncio.to_thread(ffmpeg_executable)

        async def render_step(output: Path, workspace: Path) -> None:
            await render_plan_to_file(
                ffmpeg,
                plan,
                output,
                workspace,
                narrations=narrations,
                audio_clips=audio_clips,
                subtitles=burned,
                deadlines=self._deadlines,
                spawn=self._spawn,
            )

        async def accept_step(output: Path) -> FinalCutAcceptance:
            return await accept_final_cut(output, plan, spawn=self._spawn)

        try:
            return await commit_rendered_artifact(
                project_dir,
                key=key,
                artifact_path=artifact_path,
                basis=basis,
                render=render_step,
                accept=accept_step,
            )
        except OSError as exc:
            if exc.errno == errno.ENAMETOOLONG or getattr(exc, "winerror", None) == 206:
                raise FinalCutError.path_too_long() from exc
            raise

    def snapshot(
        self, project_name: str, timeline_id: str, directory: Path, *, variant: FinalCutVariant, version: int
    ) -> tuple[Path, str] | None:
        project_dir = self._project_dir(project_name)
        document = EditTimelineStore(self._projects, project_name).find(timeline_id)
        path = snapshot_render(
            project_dir,
            final_cut_key(document.episode, document.id, variant),
            final_cut_artifact_path(document.episode, document.id, variant),
            directory,
            version=version,
        )
        return (path, f"{document.name}.mp4") if path else None

    async def status(
        self,
        project_name: str,
        timeline_id: str,
        *,
        narration: DraftNarration | None = None,
        subtitles: SubtitleMode | None = None,
    ) -> FinalCutStatus:
        """一个成片产物身份的时效：current、stale（仍可下载）或 missing；省略的选项按项目补齐，同 :meth:`check`。"""

        def resolve() -> FinalCutStatus:
            project_dir = self._project_dir(project_name)
            document = EditTimelineStore(self._projects, project_name).find(timeline_id)
            project = self._projects.load_project(project_name)
            chosen = resolve_final_cut_variant(project, narration=narration, subtitles=subtitles)
            artifact_path = final_cut_artifact_path(document.episode, document.id, chosen)
            resolver = active_artifact_currency_resolver(project_dir, project)
            key = final_cut_key(document.episode, document.id, chosen)
            status, record = read_render_status(project_dir, key, artifact_path, resolver.resolve_basis(key))
            return FinalCutStatus(
                episode=document.episode,
                timeline_id=document.id,
                narration=chosen.narration,
                subtitles=chosen.subtitles,
                status=status,
                artifact_path=artifact_path,
                version=record.version if record is not None else None,
                rendered_at=record.rendered_at if record is not None else None,
            )

        return await asyncio.to_thread(resolve)


__all__ = ["FinalCutCheck", "FinalCutRender", "FinalCutService", "FinalCutStatus"]
