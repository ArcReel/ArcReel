"""待处理建议仅在读取时产生，不参与写入或生成准入。"""

from collections.abc import Iterator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from lib.artifacts.artifact_activation import RegisteredArtifactResolver
from lib.edit_timeline.store import EditTimelineStore
from lib.project.focus import AssetTarget, EpisodeTarget, FocusTarget, ShotTarget
from lib.project.project_migration_guard import assert_project_migration_ok
from lib.project.project_summary import ProjectSummaryService
from lib.script.script_skeleton import ensure_route_skeleton, resolve_kind_items

type Stage = Literal["script", "assets", "shots", "edit"]
STAGES: tuple[Stage, ...] = ("script", "assets", "shots", "edit")


class PendingItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: Stage
    shot_number: str | None = None
    reason: str
    action: str
    target: FocusTarget


class PendingItemsReader(ProjectSummaryService):
    """各领域按播出顺序、镜头顺序提供建议。稳定排序只改变阶段间的先后。"""

    def read(self, name: str) -> list[PendingItem]:
        assert_project_migration_ok(name, self.pm)
        return self.for_project(name, self.pm.load_project(name))

    def for_project(self, name: str, project: dict[str, Any]) -> list[PendingItem]:
        path = self.pm.get_project_path(name)
        resolver = RegisteredArtifactResolver(path, project)
        timelines = EditTimelineStore(self.pm, name)
        items: list[PendingItem] = []
        with resolver.batch_inspect():
            for asset_type, sheets in self._asset_sheets(path, project, [], resolver).items():
                items.extend(
                    PendingItem(
                        stage="assets",
                        reason="missing_sheet",
                        action="add_sheet",
                        target=AssetTarget.model_validate({"asset_type": asset_type, "asset_id": key}),
                    )
                    for key in sheets["missing_ids"]
                )
            for number, entry in self._episodes(project, []):
                items.extend(self._episode_items(name, project, number, entry, resolver, timelines))
        return sorted(items, key=lambda item: STAGES.index(item.stage))

    def _episode_items(
        self,
        name: str,
        project: dict[str, Any],
        number: int,
        entry: dict[str, Any],
        resolver: RegisteredArtifactResolver,
        timelines: EditTimelineStore,
    ) -> Iterator[PendingItem]:
        episode = EpisodeTarget(episode_id=number)
        if self._episode_script_status(number, entry, resolver) == "none":
            yield PendingItem(stage="script", reason="missing_script", action="patch_episode_script", target=episode)
            return
        script = self._summary_script(name, entry, None)
        try:
            if script is None:
                raise ValueError
            kind = ensure_route_skeleton(script, project.get("content_mode"), project.get("generation_mode"))
            shots, _, _ = resolve_kind_items(script, kind=kind)
            if not isinstance(shots, list) or not all(isinstance(shot, dict) for shot in shots):
                raise ValueError
        except ValueError:
            yield PendingItem(stage="script", reason="script_unavailable", action="get_episode_script", target=episode)
            return
        if not shots:
            yield PendingItem(stage="script", reason="empty_script", action="add_shot", target=episode)
            return

        fields = [("video_clip", "missing_video", "add_video")]
        if project.get("generation_mode") == "storyboard":
            fields.insert(0, ("storyboard_image", "missing_storyboard", "add_storyboard"))
        for shot in shots:
            unavailable = False
            for field, reason, action in fields:
                for shot_id, state in self._media_states(
                    [shot], kind, field, episode=number, resolver=resolver, issues=[], count_replan_as_stale=False
                ):
                    if state == "blocked":
                        if unavailable:
                            continue
                        unavailable = True
                    if state in {"blocked", "missing"}:
                        yield PendingItem(
                            stage="shots",
                            shot_number=shot_id,
                            reason="media_unavailable" if state == "blocked" else reason,
                            action="check_media" if state == "blocked" else action,
                            target=ShotTarget(episode_id=number, shot_id=shot_id, shot_number=shot_id),
                        )
        if not timelines.has_documents(number):
            yield PendingItem(stage="edit", reason="missing_timeline", action="create_timeline", target=episode)
