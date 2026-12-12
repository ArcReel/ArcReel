"""项目与分集共用的读取、校验和产物计数规则。"""

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from lib.artifacts.artifact_activation import ArtifactComparer
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestError, ArtifactStatus
from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.store import EditTimelineStore
from lib.episode.episode_ledger import parse_positive_episode_num
from lib.episode.episode_paths import episode_source_relpath
from lib.project.data_validator import DataValidator
from lib.project.project_manager import ProjectManager
from lib.script.script_models import get_generated_assets
from lib.script.script_skeleton import SKELETONS, STORYBOARD_ITEM_ID_PATTERN, ensure_route_skeleton, resolve_kind_items


class WorkflowTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode: int
    script: str
    script_filename: str
    source: str


class WorkflowBlocker(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    path: str
    reason: str


INVALID_EDIT_TIMELINES_CODE = "invalid_edit_timelines"


def empty_collection() -> dict[str, list[str]]:
    return {"current_ids": [], "missing_ids": [], "stale_ids": []}


class ProjectFactsReader:
    """从项目、脚本、产物和时间线读取事实，不决定下一步操作。"""

    def __init__(self, project_manager: ProjectManager):
        self.pm = project_manager

    @staticmethod
    def _artifact_state(
        resolver: ArtifactComparer,
        key: ArtifactKey,
        artifact_path: str,
        issues: list[WorkflowBlocker],
    ) -> str:
        try:
            comparison = resolver.compare(key, artifact_path=artifact_path)
        except (ArtifactManifestError, OSError, RuntimeError, sqlite3.DatabaseError, TypeError, ValueError) as exc:
            issues.append(
                WorkflowBlocker(
                    code="artifact_currency_unavailable",
                    path=artifact_path,
                    reason=str(exc),
                )
            )
            return ArtifactStatus.BLOCKED.value
        if comparison.status is ArtifactStatus.BLOCKED:
            assert comparison.blocker is not None
            issues.append(
                WorkflowBlocker(
                    code=comparison.blocker.code,
                    path=comparison.blocker.path,
                    reason=comparison.blocker.detail,
                )
            )
        return comparison.status.value

    @staticmethod
    def _episodes(project: dict[str, Any], issues: list[WorkflowBlocker]) -> list[tuple[int, dict[str, Any]]]:
        raw = project.get("episodes")
        if not isinstance(raw, list):
            issues.append(
                WorkflowBlocker(code="invalid_episode_ledger", path="episodes", reason="episodes must be an array")
            )
            return []
        parsed: list[tuple[int, dict[str, Any]]] = []
        seen: set[int] = set()
        for index, entry in enumerate(raw):
            if not isinstance(entry, dict):
                issues.append(
                    WorkflowBlocker(
                        code="invalid_episode_entry",
                        path=f"episodes[{index}]",
                        reason="episode entry must be an object",
                    )
                )
                continue
            number = parse_positive_episode_num(entry.get("episode"))
            if number is None or number in seen:
                issues.append(
                    WorkflowBlocker(
                        code="invalid_episode_number",
                        path=f"episodes[{index}].episode",
                        reason="episode number must be a unique positive integer",
                    )
                )
                continue
            seen.add(number)
            ledger_status = entry.get("ledger_status")
            if ledger_status is not None and not isinstance(ledger_status, str):
                issues.append(
                    WorkflowBlocker(
                        code="invalid_ledger_status",
                        path=f"episodes[{index}].ledger_status",
                        reason="ledger_status must be a string",
                    )
                )
                continue
            parsed.append((number, entry))
        return parsed

    def _validate_loaded_script(
        self,
        project_path: Path,
        project: dict[str, Any],
        target_episode: int,
        path: str,
        script: Any,
        issues: list[WorkflowBlocker],
        *,
        validator: DataValidator | None = None,
        reference_catalog: Any | None = None,
    ) -> tuple[bool, list[dict[str, Any]], str | None]:
        if not isinstance(script, dict):
            issues.append(WorkflowBlocker(code="invalid_script", path=path, reason="script must be an object"))
            return False, [], None
        script_episode = script.get("episode")
        if script_episode != target_episode or isinstance(script_episode, bool):
            issues.append(
                WorkflowBlocker(
                    code="script_episode_mismatch",
                    path=f"{path}.episode",
                    reason=f"script episode must equal target episode {target_episode}",
                )
            )
            return False, [], None
        try:
            kind = ensure_route_skeleton(script, project.get("content_mode"), project.get("generation_mode"))
        except ValueError as exc:
            issues.append(WorkflowBlocker(code="invalid_project_mode", path="content_mode", reason=str(exc)))
            return False, [], None
        raw_items, id_field, _kind = resolve_kind_items(script, kind=kind)
        if not isinstance(raw_items, list) or not all(isinstance(item, dict) for item in raw_items):
            issues.append(
                WorkflowBlocker(
                    code="invalid_script_collection",
                    path=f"{path}.{kind}",
                    reason=f"{kind} must be an array of objects",
                )
            )
            return False, [], kind
        seen_ids: set[str] = set()
        for index, item in enumerate(raw_items):
            resource_id = item.get(id_field)
            if not isinstance(resource_id, str) or not resource_id:
                issues.append(
                    WorkflowBlocker(
                        code="invalid_script_id",
                        path=f"{path}.{kind}[{index}].{id_field}",
                        reason=f"{id_field} must be a non-empty string",
                    )
                )
                return False, [], kind
            if kind != "video_units" and STORYBOARD_ITEM_ID_PATTERN.fullmatch(resource_id) is None:
                issues.append(
                    WorkflowBlocker(
                        code="invalid_script_id",
                        path=f"{path}.{kind}[{index}].{id_field}",
                        reason=f"invalid {id_field}: {resource_id}",
                    )
                )
                return False, [], kind
            if resource_id in seen_ids:
                issues.append(
                    WorkflowBlocker(
                        code="duplicate_script_id",
                        path=f"{path}.{kind}[{index}].{id_field}",
                        reason=f"duplicate {id_field}: {resource_id}",
                    )
                )
                return False, [], kind
            seen_ids.add(resource_id)
            duration = item.get("duration_seconds")
            duration_max = 300 if kind == "video_units" else 60
            replan_shell = (
                kind == "video_units"
                and item.get("needs_replan") is True
                and not str(item.get("text") or "").strip()
                and duration == 0
            )
            if (
                duration is not None
                and not replan_shell
                and (isinstance(duration, bool) or not isinstance(duration, int) or not 1 <= duration <= duration_max)
            ):
                issues.append(
                    WorkflowBlocker(
                        code="invalid_script_structure",
                        path=f"{path}.{kind}[{index}].duration_seconds",
                        reason=f"duration_seconds must be an integer between 1 and {duration_max}",
                    )
                )
                return False, [], kind
        active_validator = DataValidator(str(self.pm.projects_dir)) if validator is None else validator
        validation = active_validator.validate_episode_payload(
            project_path,
            project,
            script,
            validate_artifacts=False,
            reference_catalog=reference_catalog,
        )
        if not validation.valid:
            issues.append(
                WorkflowBlocker(
                    code="invalid_script_structure",
                    path=path,
                    reason="; ".join(validation.errors),
                )
            )
            return False, [], kind
        return True, raw_items, kind

    @classmethod
    def _media_states(
        cls,
        items: list[dict[str, Any]],
        kind: str | None,
        field: str,
        *,
        episode: int,
        resolver: ArtifactComparer | None,
        issues: list[WorkflowBlocker],
        count_replan_as_stale: bool = True,
    ) -> Iterator[tuple[str, str]]:
        if kind is None:
            return
        id_field = SKELETONS[kind].id_field
        for item in items:
            resource_id = item.get(id_field)
            if not isinstance(resource_id, str) or not resource_id:
                continue
            if count_replan_as_stale and kind == "video_units" and item.get("needs_replan") is True:
                yield resource_id, "stale"
                continue
            artifact_path = get_generated_assets(item).get(field)
            if resolver is not None and isinstance(artifact_path, str) and artifact_path:
                key = (
                    ArtifactKey.episode_storyboard(episode, resource_id)
                    if field == "storyboard_image"
                    else ArtifactKey.episode_video(episode, resource_id)
                    if field == "video_clip"
                    else ArtifactKey.episode_audio(episode, resource_id)
                )
                yield resource_id, cls._artifact_state(resolver, key, artifact_path, issues)
            else:
                yield resource_id, "missing"

    @staticmethod
    def _collect_media(states: Iterator[tuple[str, str]]) -> dict[str, Any]:
        collection: dict[str, Any] = empty_collection()
        for resource_id, state in states:
            if state == "blocked":
                collection["state"] = "blocked"
            else:
                collection[f"{state}_ids"].append(resource_id)
        return collection

    @classmethod
    def _media_collection(
        cls,
        items: list[dict[str, Any]],
        kind: str | None,
        field: str,
        *,
        episode: int,
        resolver: ArtifactComparer | None,
        issues: list[WorkflowBlocker],
        count_replan_as_stale: bool = True,
    ) -> dict[str, Any]:
        return cls._collect_media(
            cls._media_states(
                items,
                kind,
                field,
                episode=episode,
                resolver=resolver,
                issues=issues,
                count_replan_as_stale=count_replan_as_stale,
            )
        )

    def _edit_timeline_ids(
        self,
        project_name: str,
        episode: int,
        issues: list[WorkflowBlocker],
        *,
        timeline_store: EditTimelineStore | None = None,
        episode_dirs: Sequence[Path] | None = None,
    ) -> list[str] | None:
        """「剪辑」一步的完成判据：该集至少有一条剪辑时间线。

        目录读取失败或有时间线文件无法解析时记一条 issue 并返回 None。
        """

        store = EditTimelineStore(self.pm, project_name) if timeline_store is None else timeline_store
        try:
            documents = store.list_documents(episode, strict=True, episode_dirs=episode_dirs)
        except (OSError, EditTimelineError) as exc:
            issues.append(
                WorkflowBlocker(
                    code=INVALID_EDIT_TIMELINES_CODE, path=f"edit_timelines/episode_{episode}", reason=str(exc)
                )
            )
            return None
        return [document.id for document in documents]

    @staticmethod
    def _episode_target(number: int, entry: Mapping[str, Any], issues: list[WorkflowBlocker]) -> WorkflowTarget | None:
        script_path = entry.get("script_file")
        if not isinstance(script_path, str) or not script_path:
            issues.append(
                WorkflowBlocker(
                    code="invalid_script_binding",
                    path=f"episodes.{number}.script_file",
                    reason="script_file must be a non-empty string",
                )
            )
            return None
        script_filename = ProjectManager.normalize_script_filename(script_path)
        if "/" in script_filename or "\\" in script_filename:
            issues.append(
                WorkflowBlocker(
                    code="invalid_script_path",
                    path=f"episodes.{number}.script_file",
                    reason="script_file must resolve to a bare filename under scripts/",
                )
            )
            return None
        return WorkflowTarget(
            episode=number,
            script=script_path,
            script_filename=script_filename,
            source=episode_source_relpath(number),
        )
