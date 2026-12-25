"""大厅、项目详情和工作台的只读项目摘要。"""

import contextlib
import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.artifact_activation import ArtifactComparer, ArtifactCurrencyResolver, RegisteredArtifactResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestError, ArtifactStatus
from lib.artifacts.rendered_artifact import read_render_record, timeline_renders_dir
from lib.edit_timeline.store import EditTimelineStore, episode_timeline_dir_index
from lib.episode.episode_sources import stored_source_remaining
from lib.project.asset_types import ASSET_SPECS, asset_name_comparison_key
from lib.project.data_validator import DataValidator
from lib.project.project_facts import ProjectFactsReader, WorkflowBlocker, empty_collection
from lib.project.project_migration_failure import (
    MigrationFailureRecord,
    load_migration_verdict,
)
from lib.references.reference_catalog import build_reference_catalog
from lib.script.script_models import get_generated_assets, script_duration_total
from lib.script.script_skeleton import SKELETONS, ensure_route_skeleton, resolve_kind_items


class ProjectSummaryRequestError(ValueError):
    """请求的集号无效或与摘要范围冲突。"""


EpisodeScriptStatus = Literal["none", "generated"]

EpisodeProductionStatus = Literal["draft", "scripted", "in_production", "completed"]
ProjectSummaryCurrency = Literal["verified", "registered"]


class ArtifactCount(BaseModel):
    """一组产物的计数：可用 = current ∪ stale，stale 另计。

    stale 不从 available 里扣——比当前内容旧的产物仍然可用（见 ADR 0012），
    它是「可以决定要不要重生」的提示，不是缺口。
    """

    model_config = ConfigDict(extra="forbid")

    total: int
    available: int
    stale: int

    @classmethod
    def zero(cls) -> ArtifactCount:
        return cls(total=0, available=0, stale=0)

    @classmethod
    def of(cls, collection: Mapping[str, Any], *, total: int) -> ArtifactCount:
        stale = len(collection["stale_ids"])
        return cls(total=total, available=len(collection["current_ids"]) + stale, stale=stale)


def is_episode_complete(videos: ArtifactCount, *, has_edit_timeline: bool) -> bool:
    """一集完成：视频齐全（可用 = current ∪ stale），且至少有一条剪辑时间线。

    这是「一集完成」唯一的判定，集进度、项目卡、制作状态的 ``episode_complete`` 与跨集选择都用它。
    分镜图、待编写条目、待重新规划的单元与资产图都不参与，它们只作为集内建议的下一步。
    """

    return videos.total > 0 and videos.available >= videos.total and has_edit_timeline


class EpisodeSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode: int
    script_status: EpisodeScriptStatus
    status: EpisodeProductionStatus
    needs_replan: int = Field(default=0, exclude=True)
    item_count: int
    duration_seconds: int
    storyboards: ArtifactCount
    videos: ArtifactCount
    video_ids: set[str] = Field(default_factory=set, exclude=True)


class EpisodesSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int
    scripted: int
    in_production: int
    completed: int


class ProjectSummary(BaseModel):
    """项目在广度视图上的投影：资产可用计数、分集汇总与各集进度。

    只读项目元数据、各集脚本、产物清单与剪辑时间线的文件名。为避免列出 N 个项目就要读 N 份小说，
    是否仍有未规划原文取自项目账本的 ``source_remaining``。在服务之外改动源文后，该值可能暂时滞后。

    产物判定有两种口径（``ProjectSummaryCurrency``）：``verified`` 逐件与规范状态比对，能
    区分 current 与 stale；``registered`` 只看清单登记与文件在场，产物比对不产生 stale。
    前者供单个项目的详情与剧集卡，后者供项目列表——列出 N 个项目时不读任何产物内容。
    参考生视频的重规划壳（``needs_replan``）在两种口径下都计 stale：那是脚本条目自身的
    标记，不是产物比对的结果。
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[2] = 2
    needs_repair: bool
    repair_reason: str | None
    assets: dict[str, ArtifactCount]
    episodes_summary: EpisodesSummary
    episodes: list[EpisodeSummary]
    source_remaining: bool


def _safe_timeline_dir_index(project_path: Path) -> dict[int, list[Path]] | None:
    try:
        return episode_timeline_dir_index(project_path)
    except OSError:
        return None


@dataclass(frozen=True)
class _WorkspaceSummaryContext:
    timeline_store: EditTimelineStore
    timeline_dirs: Mapping[int, list[Path]] | None = None
    validator: DataValidator | None = None
    reference_catalog: Any | None = None


def _episode_production_status(
    script_status: EpisodeScriptStatus,
    storyboards: ArtifactCount,
    videos: ArtifactCount,
    *,
    has_edit_timeline: bool,
) -> EpisodeProductionStatus:
    """完成按 ``is_episode_complete`` 判定；分镜图或视频有任何一件可用即为制作中。"""

    if script_status != "generated":
        return "draft"
    if is_episode_complete(videos, has_edit_timeline=has_edit_timeline):
        return "completed"
    if storyboards.available + videos.available:
        return "in_production"
    return "scripted"


def _asset_bucket_total(project: Mapping[str, Any], bucket_key: str) -> int:
    bucket = project.get(bucket_key)
    return len(bucket) if isinstance(bucket, Mapping) else 0


def _episodes_summary(episodes: list[EpisodeSummary]) -> EpisodesSummary:
    return EpisodesSummary(
        total=len(episodes),
        scripted=sum(1 for episode in episodes if episode.script_status == "generated"),
        in_production=sum(1 for episode in episodes if episode.status == "in_production"),
        completed=sum(1 for episode in episodes if episode.status == "completed"),
    )


class ProjectSummaryService(ProjectFactsReader):
    """按读取范围汇总项目，逐集释放产物校验用的脚本快照。"""

    def lobby_pipeline(self, name: str, summary: ProjectSummary) -> dict[str, Any]:
        """只在大厅聚合各集。每条时间线取最新修订，重复用镜按片段计数。"""
        episodes = summary.episodes
        shots = sum(ep.item_count for ep in episodes)
        assets = sum(item.total for item in summary.assets.values())
        ready = sum(item.available for item in summary.assets.values())
        boards = sum(ep.storyboards.total for ep in episodes)
        drawn = sum(ep.storyboards.available for ep in episodes)
        videos = sum(len(ep.video_ids) for ep in episodes)
        clips = video_clips = 0
        exported = False
        edited: set[int] = set()
        if episodes and not summary.needs_repair:
            root = self.pm.get_project_path(name)
            from lib.edit_timeline.materials import project_sources, resolve
            from lib.edit_timeline.model import MaterialClipSource

            available = {ep.episode: ep.video_ids for ep in episodes}
            documents = [
                document
                for document in EditTimelineStore(self.pm, name).list_documents()
                if document.episode in available
            ]
            referenced_materials = {
                clip.source.material_id
                for document in documents
                for clip in document.latest.content.clips
                if isinstance(clip.source, MaterialClipSource)
            }
            materials = project_sources(root, verify_ids=referenced_materials) if referenced_materials else {}
            for document in documents:
                track = document.latest.content.clips
                clips += len(track)
                for clip in track:
                    if isinstance(clip.source, MaterialClipSource):
                        video_clips += int(resolve(materials, clip.source) is not None)
                    elif clip.unit_id in available[document.episode]:
                        video_clips += 1
                if track:
                    edited.add(document.episode)
                directory = root / timeline_renders_dir(document.episode, document.id)
                if not exported and directory.is_dir():
                    exported = any(
                        path.is_file() and read_render_record(root, path.relative_to(root).as_posix()) is not None
                        for glob in ("final_cut.*.mp4", "jianying_draft.*.zip")
                        for path in directory.glob(glob)
                    )

        # 先提示缺口，再建议交付。已导出只表示有成片或剪映草稿，不代表所有集都已完成。
        gaps = (
            ("repair", int(summary.needs_repair)),
            ("script", sum(not ep.item_count for ep in episodes) if episodes else 1),
            ("assets", assets - ready),
            ("replan", sum(ep.needs_replan for ep in episodes)),
            ("storyboards", boards - drawn),
            ("videos", shots - videos),
            ("edit", len(episodes) - len(edited)),
            ("missing_clips", clips - video_clips),
            ("source", int(summary.source_remaining)),
            ("export", int(not exported)),
        )
        step, count = next(((key, n) for key, n in gaps if n > 0), ("done", 0))
        return {
            "episode_order": [ep.episode for ep in episodes],
            "shots": shots,
            "assets": {"ready": ready, "total": assets},
            "storyboards": {"ready": drawn, "total": boards},
            "videos": {"ready": videos, "total": shots},
            "edit": {"clips": clips, "video_clips": video_clips},
            "state": "exported" if exported else "in_progress" if shots or ready or clips else "draft",
            "next_step": {"kind": step, "count": count},
        }

    def get_project_summary(
        self,
        project_name: str,
        *,
        preloaded_scripts: Mapping[str, dict[str, Any] | None] | None = None,
        detail_scripts: dict[str, dict[str, Any] | None] | None = None,
        project: dict[str, Any] | None = None,
        workspace: bool = False,
        episode_numbers: list[int] | None = None,
        include_episodes: bool = True,
        media_paths: set[str] | None = None,
        currency: ProjectSummaryCurrency = "verified",
    ) -> ProjectSummary:
        """项目在广度视图上的投影（见 ``ProjectSummary``）。

        ``preloaded_scripts`` 按 ``episodes[].script_file`` 原值作 key，命中即复用调用方
        （项目列表把同一份剧本喂给封面解析）已经读过的那份，一次列表请求每集只读一次剧本。

        ``currency`` 选产物判定口径：``verified`` 逐件与规范状态比对，代价是每件产物都要
        重建基线（读清单、哈希分镜图与其引用图）；``registered`` 一次读入清单，只判断登记
        与在场，不读产物内容（在场检查只探一个字节）。列表和工作台用 registered，详情用 verified。
        """

        if not include_episodes and episode_numbers is not None:
            raise ProjectSummaryRequestError("include_episodes=false cannot be combined with episode_numbers")
        project = self.pm.load_project(project_name) if project is None else project
        project_path = self.pm.get_project_path(project_name)
        episodes = [] if not include_episodes else self._episodes(project, [])
        if episode_numbers is not None:
            requested = set(episode_numbers)
            episodes = [pair for pair in episodes if pair[0] in requested]
            if (
                not requested
                or min(requested) < 1
                or len(requested) != len(episode_numbers)
                or len(episodes) != len(requested)
            ):
                raise ProjectSummaryRequestError("expected distinct positive episode numbers from the current ledger")
        failure = load_migration_verdict(project_path, project=project)
        if failure is not None:
            return self._migration_blocked_summary(project, episodes, failure)
        try:
            resolver: ArtifactComparer | None
            if currency == "registered":
                # 空项目没有可判定的产物，省去打开清单和历史库的成本。
                has_media = episodes or any(project.get(spec.bucket_key) for spec in ASSET_SPECS.values())
                resolver = RegisteredArtifactResolver(project_path, project) if has_media else None
            else:
                resolver = ArtifactCurrencyResolver(project_path, project=project)
        except ArtifactManifestError, OSError, RuntimeError, sqlite3.DatabaseError, TypeError, ValueError:
            resolver = None
        with contextlib.ExitStack() as stack:
            if isinstance(resolver, (RegisteredArtifactResolver, ArtifactCurrencyResolver)):
                stack.enter_context(resolver.batch_inspect())
            assets = self._asset_counts(project_path, project, resolver) if episode_numbers is None else {}
            workspace_ctx = (
                _WorkspaceSummaryContext(
                    timeline_store=EditTimelineStore(self.pm, project_name),
                    timeline_dirs=_safe_timeline_dir_index(project_path) if workspace else None,
                    validator=DataValidator(str(self.pm.projects_dir)) if workspace else None,
                    reference_catalog=(
                        build_reference_catalog(project)
                        if workspace and project.get("generation_mode") != "reference_video"
                        else None
                    ),
                )
                if episodes
                else None
            )
            episode_summaries = []
            for number, entry in episodes:
                script_file = entry.get("script_file")
                if detail_scripts is not None and script_file and script_file not in detail_scripts:
                    path = f"scripts/{self.pm.normalize_script_filename(script_file)}"
                    snapshot = (
                        resolver.script_snapshot(path) if isinstance(resolver, ArtifactCurrencyResolver) else None
                    )
                    try:
                        detail_scripts[script_file] = self.pm.load_script(
                            project_name, script_file, snapshot=snapshot.content_bytes if snapshot else None
                        )
                    except FileNotFoundError:
                        detail_scripts[script_file] = None
                episode_summaries.append(
                    self._episode_summary(
                        project_name,
                        project,
                        project_path,
                        number,
                        entry,
                        workspace=workspace,
                        media_paths=media_paths,
                        resolver=resolver,
                        preloaded_scripts=detail_scripts if detail_scripts is not None else preloaded_scripts,
                        workspace_ctx=workspace_ctx,
                    )
                )
                if isinstance(resolver, ArtifactCurrencyResolver):
                    resolver.release_episode()
        return ProjectSummary(
            needs_repair=False,
            repair_reason=None,
            assets=assets,
            episodes_summary=_episodes_summary(episode_summaries),
            episodes=episode_summaries,
            source_remaining=stored_source_remaining(project),
        )

    @classmethod
    def _classify_artifact(
        cls,
        collection: dict[str, Any],
        *,
        resolver: ArtifactComparer,
        key: ArtifactKey,
        artifact_path: str,
        resource_id: str,
        issues: list[WorkflowBlocker],
    ) -> None:
        state = cls._artifact_state(resolver, key, artifact_path, issues)
        if state == ArtifactStatus.BLOCKED.value:
            collection["state"] = "blocked"
        else:
            collection[f"{state}_ids"].append(resource_id)

    def _asset_sheets(
        self,
        project_path: Path,
        project: dict[str, Any],
        issues: list[WorkflowBlocker],
        resolver: ArtifactComparer | None,
    ) -> dict[str, dict[str, Any]]:
        collections: dict[str, dict[str, Any]] = {}
        for asset_type, spec in ASSET_SPECS.items():
            collection: dict[str, Any] = empty_collection()
            bucket = project.get(spec.bucket_key, {})
            if not isinstance(bucket, Mapping):
                issues.append(
                    WorkflowBlocker(
                        code="invalid_asset_bucket",
                        path=spec.bucket_key,
                        reason=f"{spec.bucket_key} must be an object",
                    )
                )
                collection["state"] = "blocked"
                collections[asset_type] = collection
                continue
            for name, item in bucket.items():
                if not isinstance(name, str) or not isinstance(item, Mapping):
                    issues.append(
                        WorkflowBlocker(
                            code="invalid_asset_entry",
                            path=f"{spec.bucket_key}.{name}",
                            reason="asset entries must be named objects",
                        )
                    )
                    collection["state"] = "blocked"
                    collection["current_ids"] = []
                    collection["missing_ids"] = []
                    break
                path = item.get(spec.sheet_field)
                if resolver is not None and isinstance(path, str) and path:
                    self._classify_artifact(
                        collection,
                        resolver=resolver,
                        key=ArtifactKey.asset_sheet(asset_type, asset_name_comparison_key(name)),
                        artifact_path=path,
                        resource_id=name,
                        issues=issues,
                    )
                else:
                    collection["missing_ids"].append(name)
            collections[asset_type] = collection
        return collections

    def _asset_counts(
        self,
        project_path: Path,
        project: dict[str, Any],
        resolver: ArtifactComparer | None,
    ) -> dict[str, ArtifactCount]:
        sheets = self._asset_sheets(project_path, project, [], resolver)
        return {
            asset_type: ArtifactCount.of(
                sheets.get(asset_type, empty_collection()),
                total=_asset_bucket_total(project, spec.bucket_key),
            )
            for asset_type, spec in ASSET_SPECS.items()
        }

    def _episode_summary(
        self,
        project_name: str,
        project: dict[str, Any],
        project_path: Path,
        number: int,
        entry: dict[str, Any],
        *,
        workspace: bool,
        media_paths: set[str] | None = None,
        resolver: ArtifactComparer | None,
        preloaded_scripts: Mapping[str, dict[str, Any] | None] | None,
        workspace_ctx: _WorkspaceSummaryContext | None = None,
    ) -> EpisodeSummary:
        script_status = self._episode_script_status(number, entry, resolver)
        script = None
        items: list[dict[str, Any]] = []
        kind: str | None = None
        if script_status == "generated":
            script = self._summary_script(project_name, entry, preloaded_scripts)
            if script is not None:
                try:
                    kind = ensure_route_skeleton(script, project.get("content_mode"), project.get("generation_mode"))
                except ValueError:
                    kind = None
                if kind is not None:
                    raw_items, _id_field, _kind = resolve_kind_items(script, kind=kind)
                    items = (
                        [item for item in raw_items if isinstance(item, dict)] if isinstance(raw_items, list) else []
                    )
        if media_paths is not None:
            for item in items:
                generated = item.get("generated_assets")
                if isinstance(generated, dict):
                    media_paths.update(path for path in generated.values() if isinstance(path, str))
        storyboards = (
            ArtifactCount.of(
                self._media_collection(
                    items,
                    kind,
                    "storyboard_image",
                    episode=number,
                    resolver=resolver,
                    issues=[],
                ),
                total=len(items),
            )
            if project.get("generation_mode") == "storyboard"
            else ArtifactCount.zero()
        )
        replan = sum(item.get("needs_replan") is True for item in items) if kind == "video_units" else 0
        if workspace:
            video_collection: dict[str, Any] = empty_collection()
            complete_available = 0
            video_blocked = False
            if kind is not None:
                id_field = SKELETONS[kind].id_field
                for item in items:
                    resource_id = item.get(id_field)
                    if not isinstance(resource_id, str) or not resource_id:
                        continue
                    artifact_path = get_generated_assets(item).get("video_clip")
                    if resolver is not None and isinstance(artifact_path, str) and artifact_path:
                        state = self._artifact_state(
                            resolver,
                            ArtifactKey.episode_video(number, resource_id),
                            artifact_path,
                            [],
                        )
                    else:
                        state = "missing"
                    if state == "blocked":
                        video_collection["state"] = "blocked"
                    else:
                        video_collection[f"{state}_ids"].append(resource_id)
                    if kind == "video_units" and item.get("needs_replan") is True:
                        complete_available += 1
                    elif state == "blocked":
                        video_blocked = True
                    elif state in {"current", "stale"}:
                        complete_available += 1
            videos = ArtifactCount.of(video_collection, total=len(items))
        else:
            complete_available = 0
            video_blocked = False
            video_collection = self._media_collection(
                items, kind, "video_clip", episode=number, resolver=resolver, issues=[], count_replan_as_stale=True
            )
            videos = ArtifactCount.of(video_collection, total=len(items))
        store = workspace_ctx.timeline_store if workspace_ctx is not None else EditTimelineStore(self.pm, project_name)
        status = _episode_production_status(
            script_status,
            storyboards,
            videos,
            has_edit_timeline=not workspace and store.has_documents(number),
        )
        if workspace and script is not None and items and not video_blocked and complete_available >= len(items):
            target = self._episode_target(number, entry, [])
            if target is not None:
                valid, validated_items, _validated_kind = self._validate_loaded_script(
                    project_path,
                    project,
                    number,
                    target.script,
                    script,
                    [],
                    validator=workspace_ctx.validator if workspace_ctx is not None else None,
                    reference_catalog=workspace_ctx.reference_catalog if workspace_ctx is not None else None,
                )
                if valid and len(validated_items) == len(items):
                    episode_dirs = (
                        workspace_ctx.timeline_dirs.get(number, ())
                        if workspace_ctx is not None and workspace_ctx.timeline_dirs is not None
                        else None
                    )
                    timelines = self._edit_timeline_ids(
                        project_name,
                        number,
                        [],
                        timeline_store=store,
                        episode_dirs=episode_dirs,
                    )
                    if timelines:
                        status = "completed"
        return EpisodeSummary(
            episode=number,
            script_status=script_status,
            video_ids=set(video_collection["current_ids"]),
            status=status,
            needs_replan=replan,
            item_count=len(items),
            duration_seconds=script_duration_total(kind, items) if kind is not None else 0,
            storyboards=storyboards,
            videos=videos,
        )

    def _summary_script(
        self,
        project_name: str,
        entry: dict[str, Any],
        preloaded_scripts: Mapping[str, dict[str, Any] | None] | None,
    ) -> dict[str, Any] | None:
        script_file = entry.get("script_file")
        if not isinstance(script_file, str) or not script_file:
            return None
        if preloaded_scripts is not None and script_file in preloaded_scripts:
            return preloaded_scripts[script_file]
        try:
            return self.pm.load_script_readonly(project_name, script_file)
        except FileNotFoundError, OSError, ValueError, json.JSONDecodeError:
            return None

    def _episode_script_status(
        self, number: int, entry: dict[str, Any], resolver: ArtifactComparer | None
    ) -> EpisodeScriptStatus:
        script_file = entry.get("script_file")
        if resolver is not None and isinstance(script_file, str) and script_file:
            state = self._artifact_state(resolver, ArtifactKey.episode_script(number), script_file, [])
            if state in {ArtifactStatus.CURRENT.value, ArtifactStatus.STALE.value}:
                return "generated"
        return "none"

    @classmethod
    def _migration_blocked_summary(
        cls,
        project: dict[str, Any],
        episodes: list[tuple[int, dict[str, Any]]],
        failure: MigrationFailureRecord,
    ) -> ProjectSummary:
        """升级失败的项目照常列出，但一件产物都不报可用。

        产物清单是唯一的产物口径，而它对未升级的数据不可读——报「有几件可用」就要
        退回按文件是否存在计数，恰是本口径要退场的那一套。用户仍看到项目、集数与
        待修复原因，只读入口照常打开。
        """

        summaries = [
            EpisodeSummary(
                episode=number,
                script_status="none",
                status="draft",
                item_count=0,
                duration_seconds=0,
                storyboards=ArtifactCount.zero(),
                videos=ArtifactCount.zero(),
            )
            for number, _entry in episodes
        ]
        return ProjectSummary(
            needs_repair=True,
            repair_reason=failure.reason,
            assets={
                asset_type: ArtifactCount(
                    total=_asset_bucket_total(project, spec.bucket_key),
                    available=0,
                    stale=0,
                )
                for asset_type, spec in ASSET_SPECS.items()
            },
            episodes_summary=_episodes_summary(summaries),
            episodes=summaries,
            source_remaining=stored_source_remaining(project),
        )
