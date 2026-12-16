"""Transactional batch editing for complete episode-script aggregates.

The module is the single admission and commit seam used by transport adapters.  It applies
an ordered command to an in-memory candidate, validates the whole aggregate, checks
optimistic concurrency under the episode lock, then commits the script, project index, and
applicable Artifact Manifest entry as one recoverable operation.
"""

import copy
import logging
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Annotated, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from arcreel_market_core.validation_messages import ValidationMessage
from lib.artifacts.artifact_activation import (
    prepare_episode_script_manifest_commit,
)
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifestAdapter,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ProjectArtifactManifestAdapter,
)
from lib.episode.episode_paths import episode_script_filename, episode_source_relpath
from lib.episode.episode_source_commands import episode_source_snapshot
from lib.episode.episode_sources import SourceOrigin, episode_entry, episode_source_origin
from lib.episode.source_text import normalize_source_text
from lib.infra.path_safety import try_safe_join
from lib.infra.validation_messages import default_translate
from lib.project.asset_types import (
    ASSET_SPECS,
    asset_name_comparison_key,
    build_asset_entry,
    find_project_asset_name,
    validate_asset_name,
)
from lib.project.focus import ShotTarget
from lib.project.project_change_hints import build_change_label, changed_fields, emit_project_change_batch
from lib.project.project_manager import EpisodeScriptReboundError, ProjectManager
from lib.project.project_migration_failure import (
    MIGRATION_FAILURE_CODE,
    RETRY_MIGRATION_ACTION,
    ProjectMigrationError,
    load_migration_verdict,
)
from lib.project.revision_store import RevisionStore, RevisionSummary
from lib.project.script_entry_cleanup import trash_entries
from lib.project.script_revision_media import RevisionMedia, prepare_revision_media
from lib.project.script_store import find_episode, resolve_episode_script_binding
from lib.script.formal_script import ForeignFormalScriptError, formal_script_filename
from lib.script.item_ids import item_id_number, raise_item_id_high_water
from lib.script.patch_operations import HistoryOperation, PatchSplitOperation
from lib.script.patch_operations import PatchInsertOperation as InsertAfterOperation
from lib.script.patch_operations import PatchMoveOperation as MoveAfterOperation
from lib.script.patch_operations import PatchRemoveOperation as RemoveOperation
from lib.script.patch_operations import PatchUpdateOperation as UpdateOperation
from lib.script.prompt_authoring_scope import VISUAL_LAYER_FIELDS, visual_layer_complete
from lib.script.reference_video.script_text import is_verbatim_source_anchor
from lib.script.reference_video.text_parser import mention_names, speech_speaker_references
from lib.script.script_editor import ScriptEditError, new_item_id, patch_field, resolve_items, split_segment
from lib.script.script_history import (
    HistoryConflict,
    ScriptChange,
    WritingBasis,
    WritingProgress,
    apply_history,
    changes_since,
    public_history,
    script_revision,
)
from lib.script.script_models import PENDING_AUTHORING_FIELD
from lib.script.script_skeleton import SKELETON_ENTITY_TYPES, SKELETON_ITEM_LABEL_KEYS, SKELETONS
from lib.script.script_structure_validator import validate_script_structure
from lib.script.storyboard_mentions import storyboard_mention_warnings
from lib.speech.speech_composition import SpeechAdmission, admit_script_unit, refresh_video_unit_replan_state

logger = logging.getLogger(__name__)

ScriptBatchOperation = Annotated[
    UpdateOperation
    | InsertAfterOperation
    | MoveAfterOperation
    | RemoveOperation
    | PatchSplitOperation
    | HistoryOperation,
    Field(discriminator="op"),
]


class ScriptBatchEditCommand(BaseModel):
    """Transport-neutral ordered edit command.

    Exactly one target coordinate is accepted: ``episode`` resolves the project ledger
    binding, while ``script`` addresses an already known script filename. Episode-scoped
    compatibility adapters may also pin the binding they originally loaded so a same-content
    rebind cannot evade the revision check.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    script: str | None = Field(default=None, min_length=1)
    episode: int | None = Field(default=None, ge=1, strict=True)
    expected_script_file: str | None = Field(default=None, min_length=1)
    expected_revision: int = Field(ge=1, strict=True)
    operations: list[ScriptBatchOperation] = Field(min_length=1)

    @field_validator("script", "expected_script_file")
    @classmethod
    def _safe_script_filename(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.removeprefix("scripts/")
        if (
            not normalized
            or normalized in {".", ".."}
            or "/" in normalized
            or "\\" in normalized
            or not normalized.endswith(".json")
        ):
            raise ValueError("script must be a JSON filename, optionally prefixed by scripts/")
        return value

    @model_validator(mode="after")
    def _exactly_one_target(self) -> ScriptBatchEditCommand:
        if (self.script is None) == (self.episode is None):
            raise ValueError("exactly one of script or episode is required")
        if self.expected_script_file is not None and self.episode is None:
            raise ValueError("expected_script_file requires an episode target")
        if len(self.operations) > 1 and any(isinstance(op, HistoryOperation) for op in self.operations):
            raise ValueError("history actions must be submitted separately")
        return self


class ScriptBatchEditLocation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: tuple[str | int, ...]
    line: int | None = None


class ScriptBatchEditProblem(BaseModel):
    """Stable machine-facing failure detail shared by REST and MCP adapters."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    operation_index: int | None
    unit_id: str | None
    locations: tuple[ScriptBatchEditLocation, ...] = ()
    reason: str
    action: str


class ShotChange(BaseModel):
    shot_id: str
    before: dict[str, Any]
    after: dict[str, Any]
    fields: list[str]


class ScriptBatchEditResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    success: bool
    script: str
    episode: int | None
    before_revision: int
    revision: int
    writing_basis: WritingBasis | None = Field(default=None, exclude=True)
    preview_change: ShotChange | None = Field(default=None, exclude=True)
    committed_items: list[dict[str, Any]] = Field(default_factory=list, exclude=True)
    regeneration_required_ids: tuple[str, ...] = Field(default=(), exclude=True)
    affected_ids: tuple[str, ...] = ()
    problems: tuple[ScriptBatchEditProblem, ...] = ()
    changes: tuple[RevisionSummary, ...] = ()
    warnings: tuple[dict[str, Any], ...] = ()


class _ManifestAdapterFactory(Protocol):
    def __call__(self, project_dir: Path) -> ArtifactManifestAdapter:
        raise NotImplementedError


class _AbortEdit(Exception):
    def __init__(self, result: ScriptBatchEditResult) -> None:
        super().__init__(result.problems[0].code if result.problems else "script_batch_edit_rejected")
        self.result = result


class _OperationApplyError(ScriptEditError):
    def __init__(self, message: str, *, location: tuple[str | int, ...]) -> None:
        super().__init__(message)
        self.location = location


def _shot_changes(
    original: dict[str, Any], candidate: dict[str, Any], affected: list[str], episode: int, filename: str, revision: int
) -> tuple[list[dict[str, Any]], tuple[str, ...], ShotChange | None]:
    """用本次提交的前后镜头计算字段；重新读盘可能已经是下一位作者的版本。"""
    items, key, kind = resolve_items(candidate)
    before = {
        item[key]: item for item in original.get(kind, []) if isinstance(item, dict) and isinstance(item.get(key), str)
    }
    after = {item[key]: item for item in items if isinstance(item, dict) and isinstance(item.get(key), str)}
    changes = []
    regeneration = []
    preview = None
    for item_id in affected:
        fields = changed_fields(before.get(item_id, {}), after.get(item_id, {}))
        if not fields:
            continue
        if preview is None and (visible := [field for field in fields if field not in {key, "generated_assets"}]):
            preview = ShotChange(
                shot_id=item_id, before=before.get(item_id, {}), after=after.get(item_id, {}), fields=visible
            )
        action = "deleted" if item_id not in after else "created" if item_id not in before else "updated"
        if action == "updated" and set(fields).intersection(VISUAL_LAYER_FIELDS[kind]):
            regeneration.append(item_id)
        changes.append(
            {
                "entity_type": SKELETON_ENTITY_TYPES[kind],
                "entity_id": item_id,
                "action": action,
                "important": action != "deleted",
                "episode": episode,
                "script_file": filename,
                "target": ShotTarget(episode_id=episode, shot_id=item_id, version=revision).model_dump(
                    exclude_none=True
                ),
                "fields": fields,
                **build_change_label(SKELETON_ITEM_LABEL_KEYS[kind], id=item_id),
            }
        )
    if list(before) != list(after):
        changes.append(
            {
                "entity_type": "episode",
                "entity_id": str(episode),
                "action": "updated",
                "important": False,
                "episode": episode,
                "script_file": filename,
                "fields": [kind],
                **build_change_label("episode", episode=episode),
            }
        )
    return changes, tuple(regeneration), preview


class ScriptBatchEditor:
    """Preflight and commit ordered script operations through one deep public interface."""

    def __init__(
        self,
        project_manager: ProjectManager,
        *,
        manifest_adapter_factory: _ManifestAdapterFactory = ProjectArtifactManifestAdapter,
    ) -> None:
        self._pm = project_manager
        self._manifest_adapter_factory = manifest_adapter_factory

    def execute(
        self,
        project_name: str,
        command: ScriptBatchEditCommand,
        *,
        generation_id: str | None = None,
        writing: WritingProgress | None = None,
    ) -> ScriptBatchEditResult:
        """所有入口在同一临界区内判断镜号、参照位置、分配新号并一次提交。"""
        change = ScriptChange(generation_id=generation_id)
        # 公开编辑命令只接受正修订号。仅内部写稿可要求从无稿开始，锁内核对文件仍不存在。
        create_episode = command.episode if writing and writing.create else None
        base_revision = 0 if create_episode is not None else command.expected_revision
        verdict = load_migration_verdict(self._pm.get_project_path(project_name))
        if verdict is not None:
            return self._failure(
                script=self._pm.normalize_script_filename(command.script) if command.script is not None else "",
                episode=command.episode,
                revision=base_revision,
                code=MIGRATION_FAILURE_CODE,
                reason=verdict.reason,
                action=RETRY_MIGRATION_ACTION,
            )
        expected_script_file = (
            self._pm.normalize_script_filename(command.expected_script_file)
            if command.expected_script_file is not None
            else None
        )
        resolved_script = (
            self._pm.normalize_script_filename(command.script)
            if command.script is not None
            else expected_script_file or episode_script_filename(command.episode or 0)
        )
        episode_number: int | None = command.episode
        before_revision = base_revision
        affected_ids: list[str] = []
        commit_manifest: Callable[[], None] | None = None
        resolved_project: dict[str, Any] = {}

        def resolve_script_file(project: dict[str, Any]) -> str:
            nonlocal resolved_script
            resolved_project["value"] = project
            if command.script is not None:
                resolved_script = self._pm.normalize_script_filename(command.script)
                return resolved_script
            entry = find_episode(project, command.episode)
            if create_episode is not None:
                if entry is None:
                    raise EpisodeScriptReboundError(f"episode {create_episode} no longer exists")
                bound_script = formal_script_filename(self._pm.get_project_path(project_name), project, create_episode)
            else:
                if entry is None or not isinstance(entry.get("script_file"), str):
                    raise FileNotFoundError(f"episode {command.episode} has no script binding")
                bound_script = self._pm.normalize_script_filename(entry["script_file"])
            if expected_script_file is not None and bound_script != expected_script_file:
                raise EpisodeScriptReboundError(
                    f"episode script binding changed: {expected_script_file} -> {bound_script}"
                )
            resolved_script = bound_script
            return resolved_script

        media = RevisionMedia()
        departed: dict[str, str] = {}
        removed_ids: set[str] = set()
        before_files: dict[str, bytes] = {}

        def finalize_manifest(_script_path: Path) -> None:
            project_dir = self._pm.get_project_path(project_name)
            trash_entries(
                project_dir,
                episode=episode_number or 0,
                script_file=resolved_script,
                entries=departed,
                before=before_files,
                removed=removed_ids,
                then=(lambda: media.commit(project_dir, commit_manifest)) if media.records else commit_manifest,
            )

        try:
            with self._pm.locked_episode_script(
                project_name,
                resolve_script_file,
                on_commit=finalize_manifest,
                change=change,
                create_episode=create_episode,
                emit_change=False,  # 提交后按实际受影响的镜头发布，避免多窗口写入被轮询合并。
            ) as candidate:
                if create_episode is None:
                    before_revision = script_revision(candidate)
                episode_value = candidate.get("episode")
                if command.episode is None and isinstance(episode_value, int) and not isinstance(episode_value, bool):
                    episode_number = episode_value
                expected_episode = command.episode or _filename_episode(resolved_script)
                if type(episode_value) is not int or (
                    expected_episode is not None and episode_value != expected_episode
                ):
                    raise _AbortEdit(
                        self._failure(
                            script=resolved_script,
                            episode=episode_number,
                            revision=before_revision,
                            code="schema_invalid",
                            reason="episode_binding_mismatch",
                            action="refresh_script",
                            locations=(ScriptBatchEditLocation(path=("episode",)),),
                        )
                    )

                original = copy.deepcopy(candidate)
                project = resolved_project["value"]
                try:
                    resolve_items(original)
                except ScriptEditError as exc:
                    kind = exc.params.get("kind")
                    locations = (ScriptBatchEditLocation(path=(kind,)),) if isinstance(kind, str) else ()
                    raise _AbortEdit(
                        self._failure(
                            script=resolved_script,
                            episode=episode_number,
                            revision=before_revision,
                            code="schema_invalid",
                            reason="stored_schema_invalid",
                            action="repair_script",
                            locations=locations,
                        )
                    ) from exc
                store = RevisionStore(self._pm.get_project_path(project_name), "script", str(episode_number))
                history = store.history()
                issued_ids: dict[str, str] = {}
                id_floor = self._pm.item_id_floor(project, candidate, episode_value)
                operations: list[ScriptBatchOperation] = []
                try:
                    if (
                        create_episode is None
                        and resolve_episode_script_binding(project, episode_value, resolved_script) is None
                    ):
                        raise HistoryConflict
                    if history and history[-1].number != before_revision:
                        raise HistoryConflict
                    later = changes_since(history, base_revision, before_revision)
                    if writing:
                        source = episode_source_snapshot(
                            self._pm.get_project_path(project_name), project, episode_value
                        )
                        if source.revision != writing.source_revision:
                            raise _AbortEdit(
                                self._failure(
                                    script=resolved_script,
                                    episode=episode_value,
                                    revision=before_revision,
                                    code="episode_source_conflict",
                                    reason="episode_source_conflict",
                                    action="refresh_script",
                                )
                            )
                        if WritingBasis.capture(candidate) != writing.basis:
                            raise HistoryConflict
                        change.writing_base = before_revision
                        if writing.written_ids:
                            checkpoint = candidate.get("metadata", {}).get("writing")
                            if (
                                not checkpoint
                                or checkpoint["generation_id"] != generation_id
                                or checkpoint["written_ids"] != list(writing.written_ids)
                            ):
                                raise HistoryConflict
                            group_base: int = checkpoint["base"]
                            change.writing_base = group_base
                            if not any(
                                e.number == group_base + 1 and e.generation_id == generation_id for e in history
                            ):
                                raise HistoryConflict
                        later = [entry for entry in later if entry.generation_id != generation_id]
                        if writing.redo and later:
                            raise HistoryConflict
                    for index, requested in enumerate(command.operations):
                        if isinstance(requested, HistoryOperation):
                            apply_history(
                                store,
                                history,
                                candidate,
                                change,
                                action=requested.op,
                                number=requested.revision,
                                base=base_revision,
                            )
                            if requested.op != "restore" and not change.changed_ids:
                                raise _AbortEdit(
                                    self._failure(
                                        script=resolved_script,
                                        episode=episode_number,
                                        revision=before_revision,
                                        code="operation_invalid",
                                        reason="no_shot_changes",
                                        action="select_revision_with_shot_changes",
                                        operation_index=index,
                                    )
                                )
                            media = prepare_revision_media(
                                self._pm.get_project_path(project_name),
                                resolved_script,
                                original,
                                candidate,
                                history,
                                restored_from=change.restored_from,
                            )
                            break
                        operation = _with_issued_ids(requested, issued_ids)
                        if isinstance(operation, (InsertAfterOperation, MoveAfterOperation)):
                            change.anchors.add(operation.after_id)
                        if isinstance(operation, MoveAfterOperation):
                            change.moved_ids.add(operation.id)
                        if isinstance(operation, InsertAfterOperation):
                            new_id = new_item_id(candidate, floor=id_floor)
                            carried = _operation_id(operation)
                            items, key, _ = resolve_items(candidate)
                            if carried and not any(item.get(key) == carried for item in items):
                                issued_ids[carried] = new_id
                            operation = operation.model_copy(update={"item": {**operation.item, key: new_id}})
                        elif isinstance(operation, PatchSplitOperation):
                            change.anchors.add(operation.id)
                        operations.append(operation)
                        identity = _operation_id(operation)
                        if identity and identity not in change.changed_ids:
                            change.changed_ids.append(identity)
                        if change.conflicts(later):
                            raise HistoryConflict
                        try:
                            touched = _apply_operation(candidate, operation, id_floor)
                        except ScriptEditError as exc:
                            raise _AbortEdit(
                                self._failure(
                                    script=resolved_script,
                                    episode=episode_number,
                                    revision=before_revision,
                                    code="operation_invalid",
                                    reason="operation_invalid",
                                    action="fix_operation",
                                    operation_index=index,
                                    unit_id=identity,
                                    locations=(_operation_error_location(index, operation, exc),),
                                )
                            ) from exc
                        for item_id in touched:
                            id_floor = max(id_floor, item_id_number(item_id) or 0)
                            if item_id not in change.changed_ids:
                                change.changed_ids.append(item_id)
                    if operations:
                        change.summary = operations[0].op if len(operations) == 1 else "batch"
                    if writing:
                        # 重做的首批可能同时移除旧稿，断点只记录新增或补写。
                        candidate.setdefault("metadata", {})["writing"] = {
                            "generation_id": generation_id,
                            "base": change.writing_base,
                            "revision": before_revision + 1,
                            "source_revision": writing.source_revision,
                            "position": writing.position,
                            "completed_source_digest": writing.completed_source_digest,
                            "written_ids": [*writing.written_ids, *change.changed_ids[-writing.count :]],
                        }
                    if entry := find_episode(project, episode_number):
                        raise_item_id_high_water(entry, id_floor)
                except (HistoryConflict, KeyError) as exc:
                    failure = self._failure(
                        script=resolved_script,
                        episode=episode_number,
                        revision=before_revision,
                        code="revision_conflict",
                        reason="revision_mismatch",
                        action="refresh_script",
                    )
                    since = base_revision
                    if isinstance(command.operations[0], HistoryOperation):
                        since = min(since, command.operations[0].revision)
                    changes = tuple(row for row in history if row.number > since)
                    raise _AbortEdit(
                        failure.model_copy(update={"changes": public_history(changes or history[-1:])})
                    ) from exc
                affected_ids = change.changed_ids
                structure = validate_script_structure(copy.deepcopy(candidate))
                if not structure.valid:
                    message = structure.error_messages[0]
                    location = _validation_location(message)
                    item_id = _unit_id_at_location(candidate, location.path)
                    operation_index = _responsible_operation(
                        item_id,
                        location.path,
                        operations,
                    )
                    raise _AbortEdit(
                        self._failure(
                            script=resolved_script,
                            episode=episode_number,
                            revision=before_revision,
                            code="schema_invalid",
                            reason="candidate_schema_invalid",
                            action="fix_operation" if operation_index is not None else "repair_script",
                            operation_index=operation_index,
                            unit_id=item_id,
                            locations=(location,),
                        )
                    )

                project_dir = self._pm.get_project_path(project_name)
                source_text_problems = _source_text_problems(
                    project_dir,
                    project,
                    episode_number,
                    original,
                    candidate,
                    operations,
                )
                warnings = [p.model_dump(mode="json") for p in source_text_problems]
                warnings.extend(_register_assets(project, candidate, affected_ids))
                for item_id, admission in _admissions(candidate).items():
                    if item_id in affected_ids:
                        warnings.extend({"code": p.code.value, "unit_id": item_id} for p in admission.problems)
                try:
                    final_items, final_id_field, _kind = resolve_items(candidate)
                    final_ids = {
                        item[final_id_field] for item in final_items if isinstance(item.get(final_id_field), str)
                    }
                    commit_manifest = self._prepare_manifest_commit(
                        project_dir=project_dir,
                        project=project,
                        script=candidate,
                        script_file=resolved_script,
                        resource_ids=frozenset(final_ids),
                        removed_resource_ids=frozenset(affected_ids) - final_ids,
                        restored_entries=media.claims,
                    )
                    original_items, original_id_field, original_kind = resolve_items(original)
                    original_ids = [
                        item[original_id_field]
                        for item in original_items
                        if isinstance(item, Mapping) and isinstance(item.get(original_id_field), str)
                    ]
                    removed_ids.update(item_id for item_id in original_ids if item_id not in final_ids)
                    departed.update(dict.fromkeys(removed_ids, original_kind))
                    if removed_ids:
                        for rel in (f"scripts/{resolved_script}", ProjectManager.PROJECT_FILE):
                            before_files[rel] = (project_dir / rel).read_bytes()
                except ProjectMigrationError:
                    raise
                except (ArtifactManifestError, OSError, UnicodeError, ValueError) as exc:
                    raise _AbortEdit(
                        self._failure(
                            script=resolved_script,
                            episode=episode_number,
                            revision=before_revision,
                            code="manifest_invalid",
                            reason="artifact_manifest_unavailable",
                            action="retry",
                        )
                    ) from exc
        except _AbortEdit as exc:
            return exc.result
        except FileNotFoundError:
            raise
        except EpisodeScriptReboundError, ForeignFormalScriptError:
            return self._failure(
                script=resolved_script,
                episode=episode_number,
                revision=before_revision,
                code="revision_conflict",
                reason="script_binding_changed",
                action="refresh_script",
            )
        except ProjectMigrationError as exc:
            return self._failure(
                script=resolved_script,
                episode=episode_number,
                revision=before_revision,
                code=MIGRATION_FAILURE_CODE,
                reason=exc.violation,
                action=RETRY_MIGRATION_ACTION,
            )
        except Exception:
            logger.exception("script batch edit commit failed")
            return self._failure(
                script=resolved_script,
                episode=episode_number,
                revision=before_revision,
                code="commit_failed",
                reason="durable_commit_failed",
                action="retry",
            )

        revision = script_revision(candidate)
        regeneration: tuple[str, ...] = ()
        preview = None
        if episode_number and episode_number > 0 and revision != before_revision:
            changes, regeneration, preview = _shot_changes(
                original, candidate, affected_ids, episode_number, resolved_script, revision
            )
            emit_project_change_batch(project_name, changes)
        return ScriptBatchEditResult(
            success=True,
            script=resolved_script,
            episode=episode_number,
            before_revision=before_revision,
            revision=revision,
            affected_ids=tuple(affected_ids),
            preview_change=preview,
            committed_items=final_items,
            writing_basis=WritingBasis.capture(candidate) if writing else None,
            regeneration_required_ids=regeneration,
            warnings=(*storyboard_mention_warnings(project, candidate, unit_ids=affected_ids), *warnings),
        )

    def _prepare_manifest_commit(
        self,
        *,
        project_dir: Path,
        project: dict[str, Any],
        script: dict[str, Any],
        script_file: str,
        resource_ids: frozenset[str],
        removed_resource_ids: frozenset[str],
        restored_entries: Mapping[ArtifactKey, ArtifactManifestEntry],
    ) -> Callable[[], None] | None:
        episode = script.get("episode")
        if not isinstance(episode, int) or isinstance(episode, bool) or episode < 1:
            return None
        artifact_path = f"scripts/{self._pm.normalize_script_filename(script_file)}"
        return prepare_episode_script_manifest_commit(
            project_dir,
            episode=episode,
            artifact_path=artifact_path,
            resource_ids=tuple(sorted(resource_ids)),
            removed_resource_ids=tuple(sorted(removed_resource_ids)),
            restored_entries=restored_entries,
            adapter=self._manifest_adapter_factory(project_dir),
        )

    @staticmethod
    def _failure(
        *,
        script: str,
        episode: int | None,
        revision: int,
        code: str,
        reason: str,
        action: str,
        operation_index: int | None = None,
        unit_id: str | None = None,
        locations: tuple[ScriptBatchEditLocation, ...] = (),
    ) -> ScriptBatchEditResult:
        return ScriptBatchEditResult(
            success=False,
            script=script,
            episode=episode,
            before_revision=revision,
            revision=revision,
            affected_ids=(),
            problems=(
                ScriptBatchEditProblem(
                    code=code,
                    operation_index=operation_index,
                    unit_id=unit_id,
                    locations=locations,
                    reason=reason,
                    action=action,
                ),
            ),
        )


_BLANK_ITEM_FIELDS: dict[str, dict[str, Any]] = {
    "segments": {
        "segment_break": False,
        "novel_text": "",
        "characters_in_segment": [],
        "scenes": [],
        "props": [],
    },
    "scenes": {
        "segment_break": False,
        "characters_in_scene": [],
        "scenes": [],
        "props": [],
        "utterances": [],
    },
    "shots": {
        "section": "",
        "voiceover_text": "",
        "characters_in_shot": [],
        "scenes": [],
        "props": [],
        "products_in_shot": [],
    },
}


def blank_item(kind: str) -> dict[str, Any]:
    if kind not in _BLANK_ITEM_FIELDS:
        raise ScriptEditError(f"{kind} does not support blank item insertion")
    return {
        "duration_seconds": None,
        **copy.deepcopy(_BLANK_ITEM_FIELDS[kind]),
        "image_prompt": None,
        "video_prompt": None,
    }


def _with_issued_ids(operation: ScriptBatchOperation, issued_ids: Mapping[str, str]) -> ScriptBatchOperation:
    """把操作里指向本批新增条目的编号（调用方带来的编号）改指服务端发出的编号。"""
    if not issued_ids or isinstance(operation, HistoryOperation):
        return operation
    update: dict[str, Any] = {}
    if not isinstance(operation, InsertAfterOperation) and operation.id in issued_ids:
        update["id"] = issued_ids[operation.id]
    after_id = operation.after_id if isinstance(operation, InsertAfterOperation | MoveAfterOperation) else None
    if after_id is not None and after_id in issued_ids:
        update["after_id"] = issued_ids[after_id]
    return operation.model_copy(update=update) if update else operation


def _operation_id(operation: ScriptBatchOperation) -> str | None:
    if isinstance(operation, InsertAfterOperation):
        _items = operation.item
        for field in ("segment_id", "scene_id", "shot_id", "unit_id"):
            value = _items.get(field)
            if isinstance(value, str):
                return value
        return None
    return None if isinstance(operation, HistoryOperation) else operation.id


def _filename_episode(script_file: str) -> int | None:
    match = re.search(r"episode[-_\s]*(\d+)", script_file, re.IGNORECASE)
    return int(match.group(1)) if match is not None else None


def _find_index(items: list[Any], id_field: str, item_id: str) -> int:
    for index, item in enumerate(items):
        if isinstance(item, dict) and str(item.get(id_field)) == item_id:
            return index
    raise ScriptEditError(f"item not found: {item_id}")


def _apply_operation(script: dict[str, Any], operation: ScriptBatchOperation, floor: int) -> list[str]:
    if isinstance(operation, HistoryOperation):
        raise ScriptEditError("unexpected history action")
    if isinstance(operation, PatchSplitOperation):
        split_segment(script, operation.id, operation.parts, floor=floor)
        items, key, kind = resolve_items(script)
        start = _find_index(items, key, operation.id)
        parts = items[start : start + len(operation.parts)]
        for part in parts:
            _prepare_insert(kind, part)
        return [part[key] for part in parts]
    if isinstance(operation, UpdateOperation):
        item_id = operation.id
        items, id_field, kind = resolve_items(script)
        try:
            item_index = _find_index(items, id_field, item_id)
        except ScriptEditError as exc:
            raise _OperationApplyError(str(exc), location=("id",)) from exc
        item = items[item_index]
        before_content_admission = admit_script_unit(kind, item, ignore_marker=True)
        for field, value in operation.fields.items():
            try:
                patch_field(script, item_id, field, value)
            except ScriptEditError as exc:
                raise _OperationApplyError(
                    f"{field}: {exc}",
                    location=("fields", *_parse_path(field)),
                ) from exc
        roots = {field.split(".", 1)[0] for field in operation.fields}
        if roots.intersection(VISUAL_LAYER_FIELDS[kind]):
            if visual_layer_complete(kind, item):
                item.pop(PENDING_AUTHORING_FIELD, None)
            else:
                item[PENDING_AUTHORING_FIELD] = True
        if kind == "video_units":
            if roots & {"text", "duration_seconds"}:
                refresh_video_unit_replan_state(item)
        else:
            after_content_admission = admit_script_unit(kind, item, ignore_marker=True)
            if (
                after_content_admission.preparation != before_content_admission.preparation
                and after_content_admission.allowed
            ):
                item.pop("needs_replan", None)
        return [item_id]

    if isinstance(operation, InsertAfterOperation):
        items, id_field, kind = resolve_items(script)
        item = copy.deepcopy(operation.item)
        item_id = item.get(id_field)
        if not isinstance(item_id, str) or not item_id:
            raise _OperationApplyError(
                f"inserted item must contain non-empty {id_field}",
                location=("item", id_field),
            )
        if any(isinstance(existing, dict) and str(existing.get(id_field)) == item_id for existing in items):
            raise _OperationApplyError(f"duplicate item id: {item_id}", location=("item", id_field))
        if operation.after_id is None:
            insert_at = 0
        else:
            try:
                insert_at = _find_index(items, id_field, operation.after_id) + 1
            except ScriptEditError as exc:
                raise _OperationApplyError(str(exc), location=("after_id",)) from exc
        item["generated_assets"] = {}
        item.pop("end_frame_image", None)
        _prepare_insert(kind, item)
        items.insert(insert_at, item)
        return [item_id]

    if isinstance(operation, MoveAfterOperation):
        if operation.after_id == operation.id:
            raise _OperationApplyError("move target cannot be its own anchor", location=("after_id",))
        items, id_field, _kind = resolve_items(script)
        try:
            source_index = _find_index(items, id_field, operation.id)
        except ScriptEditError as exc:
            raise _OperationApplyError(str(exc), location=("id",)) from exc
        item = items.pop(source_index)
        if operation.after_id is None:
            insert_at = 0
        else:
            try:
                insert_at = _find_index(items, id_field, operation.after_id) + 1
            except ScriptEditError as exc:
                raise _OperationApplyError(str(exc), location=("after_id",)) from exc
        items.insert(insert_at, item)
        return [operation.id]

    items, id_field, _kind = resolve_items(script)
    try:
        index = _find_index(items, id_field, operation.id)
    except ScriptEditError as exc:
        raise _OperationApplyError(str(exc), location=("id",)) from exc
    items.pop(index)
    return [operation.id]


def _prepare_insert(kind: str, item: dict) -> None:
    item.pop(PENDING_AUTHORING_FIELD, None)
    if not visual_layer_complete(kind, item):
        item[PENDING_AUTHORING_FIELD] = True
    if kind == "video_units":
        refresh_video_unit_replan_state(item)


def _source_text_problems(
    project_dir: Path,
    project: Mapping[str, Any],
    episode: int | None,
    original: dict[str, Any],
    candidate: dict[str, Any],
    operations: list[ScriptBatchOperation],
) -> tuple[ScriptBatchEditProblem, ...]:
    """本次写入的对应原文须是本集源文的逐字子串，与参考生视频拆分工具同一判定口径。

    只查新增或改动过的非空 ``source_text``：未动的条目即使源文后来变了也不拦无关编辑，清空
    对应原文始终允许。比对源文见 :func:`_anchor_sources`；项目没有源文时不校验。
    """
    items, id_field, kind = resolve_items(candidate)
    original_items, original_id_field, _original_kind = resolve_items(original)
    previous = {
        item.get(original_id_field): item.get("source_text")
        for item in original_items
        if isinstance(item, dict) and isinstance(item.get(original_id_field), str)
    }
    written: list[tuple[int, str, str]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        item_id = item.get(id_field)
        source_text = item.get("source_text")
        if not isinstance(item_id, str) or not isinstance(source_text, str) or not source_text.strip():
            continue
        if item_id in previous and previous[item_id] == source_text:
            continue
        written.append((index, item_id, source_text))
    if not written:
        return ()
    sources = _anchor_sources(project_dir, project, episode)
    problems: list[ScriptBatchEditProblem] = []
    for index, item_id, source_text in written:
        if not sources or any(is_verbatim_source_anchor(source_text, source) for source in sources):
            continue
        path: tuple[str | int, ...] = (kind, index, "source_text")
        problems.append(
            ScriptBatchEditProblem(
                code="source_text_not_verbatim",
                operation_index=_responsible_operation(item_id, path, operations),
                unit_id=item_id,
                locations=(ScriptBatchEditLocation(path=path),),
                reason="source_text_not_verbatim",
                action="fix_operation",
            )
        )
    return tuple(problems)


def _anchor_sources(project_dir: Path, project: Mapping[str, Any], episode: int | None) -> list[str]:
    """摘录只匹配本集原文。"""
    entry = None if episode is None else episode_entry(project, episode)
    episode_source = (
        None
        if episode is None or entry is None or episode_source_origin(entry) is SourceOrigin.NONE
        else try_safe_join(project_dir, episode_source_relpath(episode), require_file=True)
    )
    if episode_source is not None:
        try:
            text = normalize_source_text(episode_source.read_text(encoding="utf-8"))
        except OSError, UnicodeDecodeError:
            text = ""
        if text.strip():
            return [text]
    return []


def _register_assets(project: dict, script: dict, changed: list[str]) -> list[dict[str, Any]]:
    """只登记有明确类别的名称。文稿里单独出现的 @ 引用可能是道具或商品，不猜类别。"""
    warnings = []
    items, key, kind = resolve_items(script)
    for item in items:
        if item[key] not in changed:
            continue
        chars = SKELETONS[kind].chars_field
        for field in (chars, "scenes", "props", "products_in_shot"):
            if field and field in item:
                item[field] = [asset_name_comparison_key(name) for name in item[field]]
        speakers = [u["speaker"] for u in item.get("utterances", []) if u.get("speaker")]
        text = item.get("text", "")
        speakers.extend(speech_speaker_references(text))
        for asset_type, names in (
            ("character", [*item.get(chars or "", []), *speakers]),
            ("scene", item.get("scenes", [])),
            ("product", item.get("products_in_shot", [])),
        ):
            for raw in names:
                try:
                    name = validate_asset_name(raw.split("/", 1)[0] if asset_type == "character" else raw)
                except ValueError:
                    warnings.append({"unit_id": item[key], "code": "unknown_reference", "name": raw})
                    continue
                match = find_project_asset_name(project, name)
                if match is None:
                    project.setdefault(ASSET_SPECS[asset_type].bucket_key, {})[name] = build_asset_entry(asset_type, "")
                elif not match.is_entry(asset_type, name):
                    warnings.append({"unit_id": item[key], "code": "unknown_reference", "name": raw})
        warnings.extend(
            {"unit_id": item[key], "code": "unknown_reference", "name": name}
            for name in [*mention_names(text), *item.get("props", [])]
            if not find_project_asset_name(project, name.split("/", 1)[0])
        )
    return warnings


def _admissions(script: dict[str, Any]) -> dict[str, SpeechAdmission]:
    items, id_field, kind = resolve_items(script)
    return {
        str(item.get(id_field)): admit_script_unit(kind, item)
        for item in items
        if isinstance(item, dict) and isinstance(item.get(id_field), str)
    }


def _operation_error_location(
    index: int,
    operation: ScriptBatchOperation,
    error: ScriptEditError,
) -> ScriptBatchEditLocation:
    if isinstance(error, _OperationApplyError):
        return ScriptBatchEditLocation(path=("operations", index, *error.location))
    if isinstance(operation, UpdateOperation):
        field = next(iter(operation.fields), "fields")
        return ScriptBatchEditLocation(path=("operations", index, "fields", *field.split(".")))
    if isinstance(operation, InsertAfterOperation):
        return ScriptBatchEditLocation(path=("operations", index, "item"))
    return ScriptBatchEditLocation(path=("operations", index, "id"))


def _validation_location(message: ValidationMessage) -> ScriptBatchEditLocation:
    prefix = message.params.get("prefix")
    field = message.params.get("field")
    if isinstance(prefix, str):
        path = _parse_path(prefix)
        if isinstance(field, str):
            field_path = _parse_path(field)
            if field_path[: len(path)] != path:
                path += field_path
        return ScriptBatchEditLocation(path=path)
    if isinstance(field, str):
        return ScriptBatchEditLocation(path=_parse_path(field))
    rendered = message.render(default_translate)
    prefix = rendered.split(":", 1)[0]
    return ScriptBatchEditLocation(path=_parse_path(prefix))


def _parse_path(value: str) -> tuple[str | int, ...]:
    value = value.replace(": ", ".").replace(":", ".")
    parts: list[str | int] = []
    for name, index in re.findall(r"([^.\[\]]+)|\[(\d+)\]", value):
        if name:
            parts.extend(int(part) if part.isdecimal() else part for part in name.split(".") if part)
        elif index:
            parts.append(int(index))
    return tuple(parts)


def _unit_id_at_location(script: dict[str, Any], path: tuple[str | int, ...]) -> str | None:
    items, id_field, kind = resolve_items(script)
    if len(path) < 2 or path[0] != kind or not isinstance(path[1], int):
        return None
    index = path[1]
    if index < 0 or index >= len(items) or not isinstance(items[index], dict):
        return None
    value = items[index].get(id_field)
    return value if isinstance(value, str) else None


def _responsible_operation(
    item_id: str | None,
    location: tuple[str | int, ...],
    operations: list[ScriptBatchOperation],
) -> int | None:
    relative_path = location[2:] if len(location) >= 3 and isinstance(location[1], int) else ()
    if item_id is not None and relative_path:
        for index in range(len(operations) - 1, -1, -1):
            operation = operations[index]
            if isinstance(operation, UpdateOperation) and operation.id == item_id:
                if any(_operation_field_affects_location(field, relative_path) for field in operation.fields):
                    return index
            elif isinstance(operation, InsertAfterOperation) and _operation_id(operation) == item_id:
                return index
    return None


def _operation_field_affects_location(field: str, location: tuple[str | int, ...]) -> bool:
    field_path = _parse_path(field)
    return field_path[: len(location)] == location or location[: len(field_path)] == field_path


__all__ = [
    "InsertAfterOperation",
    "MoveAfterOperation",
    "RemoveOperation",
    "ScriptBatchEditCommand",
    "ScriptBatchEditLocation",
    "ScriptBatchEditProblem",
    "ScriptBatchEditResult",
    "ScriptBatchEditor",
    "ScriptBatchOperation",
    "UpdateOperation",
    "blank_item",
    "script_revision",
]
