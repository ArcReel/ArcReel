"""按时间线修订交付分镜图。三种格式都读静图安排，预演与成片共用渲染和验收。"""

import asyncio
import os
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from textwrap import wrap
from typing import Any
from zipfile import ZipFile

from PIL import Image, ImageDraw, ImageFont, ImageOps

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactKind,
    ArtifactManifest,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.manifest_types import StoryboardFormat
from lib.artifacts.rendered_artifact import commit_rendered_artifact, read_render_record
from lib.artifacts.version_manager import VersionManager
from lib.final_cut.basis import BURNED_SUBTITLES, FinalCutVariant
from lib.final_cut.errors import FinalCutError
from lib.final_cut.service import FinalCutService
from lib.infra.async_thread import run_sync_transaction
from lib.infra.path_safety import safe_join
from lib.jianying_draft.placement import DraftPlacement
from lib.project.project_manager import ProjectManager
from lib.subtitle_style.font import SUBTITLE_FONT_FILE
from server.services.presentation.timeline_preview import TimelinePreviewMedia, TimelinePreviewService


@dataclass(frozen=True)
class StoryboardExport:
    root: Path
    key: ArtifactKey
    path: str
    media: TimelinePreviewMedia
    basis: ArtifactBasis

    def check(self) -> None:
        if self.media.missing:
            raise FinalCutError(
                "storyboard_export_missing",
                "分镜图或片段区间不完整",
                issues=[{"unit_id": key} for key in self.media.missing],
            )
        if not self.media.schedule.clips:
            raise FinalCutError("final_cut_empty", "没有可导出的片段")

    def status(self) -> dict[str, Any]:
        with project_metadata_lock(self.root, journal=False):
            return self._locked_status()

    def _locked_status(self) -> dict[str, Any]:
        manifest = ArtifactManifest(ProjectArtifactManifestAdapter(self.root))
        status = manifest.compare(self.key, artifact_path=self.path, basis=self.basis).status
        record = (
            read_render_record(self.root, self.path)
            if status in (ArtifactStatus.CURRENT, ArtifactStatus.STALE)
            else None
        )
        # 旧登记只有摘要，不能把所查修订当作文件来源。
        if record and record.revision != self.media.revision:
            status = ArtifactStatus.STALE
        return {
            "revision": record.revision if record else None,
            "episode": self.key.components[0],
            "timeline_id": self.media.timeline_id,
            "artifact_path": self.path,
            "status": status if record else ArtifactStatus.MISSING,
            "version": record.version if record else None,
            "rendered_at": record.rendered_at if record else None,
            "missing": self.media.missing,
        }

    def snapshot(self, directory: Path, *, version: int, revision: int | None) -> Path | None:
        """只在产物锁下固定下载对象。时间线与素材已在加锁前读取，发送不占锁。"""
        with project_metadata_lock(self.root, journal=False):
            status = self._locked_status()
            if status["version"] != version or status["revision"] != revision:
                return None
            source = safe_join(self.root, self.path, require_file=True)
            target = directory / source.name
            try:
                # 提交总是原子替换，硬链接保留旧文件。临时目录跨卷时改为复制。
                os.link(source, target)
            except OSError:
                shutil.copyfile(source, target)
            return target

    def files(self) -> DraftPlacement:
        placement = self.media.schedule
        paths = {clip.video_path for clip in placement.clips}
        versions = VersionManager(self.root)
        versions.verify_snapshots("storyboards", paths)
        resolved = {path: str(safe_join(self.root, path, require_file=True)) for path in paths}
        return replace(placement, clips=tuple(replace(c, video_path=resolved[c.video_path]) for c in placement.clips))


async def prepare_export(
    projects: ProjectManager, project: str, timeline: str, revision: int | None, kind: StoryboardFormat
) -> StoryboardExport:
    media = await TimelinePreviewService(projects).media(project, timeline, revision=revision, images_only=True)

    root = await asyncio.to_thread(projects.get_project_path, project)
    key = ArtifactKey(ArtifactKind.EPISODE_STORYBOARD_EXPORT, (media.episode, media.timeline_id, kind.value))
    return StoryboardExport(root, key, media.storyboard_path(kind), media, media.storyboard_basis(kind))


def _write_boards(output: Path, schedule: DraftPlacement) -> None:
    if output.suffix == ".zip":
        with ZipFile(output, "w") as archive:
            for index, clip in enumerate(schedule.clips, 1):
                source = Path(clip.video_path)
                archive.write(source, f"{index:04d}-{clip.clip_id}-{source.name}")
        return

    # 分页追加，长片无需同时持有整集解码后的图像。
    subtitles: dict[str, list[str]] = {}
    for cue in schedule.subtitles:
        subtitles.setdefault(cue.clip_id, []).append(cue.text)
    title = ImageFont.truetype(str(SUBTITLE_FONT_FILE), 34)
    label = ImageFont.truetype(str(SUBTITLE_FONT_FILE), 27)
    for start in range(0, len(schedule.clips), 4):
        page = Image.new("RGB", (1240, 1754), "white")
        draw = ImageDraw.Draw(page)
        draw.text((70, 45), "ArcReel   /   Storyboard", font=title, fill="#0a6c78")
        draw.text((1050, 50), f"{start // 4 + 1} / {(len(schedule.clips) + 3) // 4}", font=label, fill="#40515a")
        for row, clip in enumerate(schedule.clips[start : start + 4]):
            y = 145 + row * 394
            draw.line((70, y - 18, 1170, y - 18), fill="#ced9dc", width=2)
            with Image.open(clip.video_path) as picture:
                picture = ImageOps.contain(picture, (605, 340))
                page.paste(picture, (70 + (605 - picture.width) // 2, y + (340 - picture.height) // 2))
            draw.text((735, y + 25), f"{start + row + 1:03d}    {clip.unit_id}", font=title, fill="#12272d")
            draw.text((735, y + 93), f"{clip.clip_id}   /   {clip.start_us / 1e6:.3f} s", font=label, fill="#40515a")
            draw.text(
                (735, y + 143), f"Δ  {(clip.source_duration_us + clip.hold_us) / 1e6:.3f} s", font=label, fill="#0a6c78"
            )
            lines = wrap(" ".join(subtitles.get(clip.clip_id, [])), width=15, max_lines=3, placeholder="…")
            draw.multiline_text((735, y + 202), "\n".join(lines), font=label, fill="#40515a")
        page.save(output, format="PDF", resolution=150, quality=90, append=start > 0)


async def render_storyboards(projects: ProjectManager, project: str, payload: dict[str, Any]) -> dict[str, Any]:
    kind = StoryboardFormat(payload["format"])
    export = await prepare_export(projects, project, payload["timeline_id"], payload["revision"], kind)
    export.check()
    if export.basis.digest != payload["basis_digest"]:
        raise FinalCutError("storyboard_export_changed", "排队期间分镜素材已更新，请重新导出")
    placement = await asyncio.to_thread(export.files)
    if kind == StoryboardFormat.ANIMATIC:
        result = await FinalCutService(projects).render_placement(
            export.root,
            placement,
            export.media.profile,
            FinalCutVariant(export.media.narration, BURNED_SUBTITLES),
            key=export.key,
            artifact_path=export.path,
            basis=export.basis,
        )
        version = result.record.version
    else:

        async def write(output: Path, workspace: Path) -> None:
            await run_sync_transaction(_write_boards, output, placement)

        async def accept(output: Path) -> None:
            if not (await asyncio.to_thread(output.stat)).st_size:
                raise FinalCutError("final_cut_acceptance_failed", "导出文件为空")

        boards = await commit_rendered_artifact(
            export.root, key=export.key, artifact_path=export.path, basis=export.basis, render=write, accept=accept
        )
        version = boards.record.version
    return {"file_path": export.path, "version": version, "revision": export.media.revision}
