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
from contextlib import nullcontext
from pathlib import Path
from typing import Annotated, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from arcreel_market_core.validation_messages import ValidationMessage
from lib.artifacts.artifact_activation import (
    prepare_episode_script_manifest_commit,
)
from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactKey,
    ArtifactManifestAdapter,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.formal_write import formal_write_transaction
from lib.episode.episode_paths import episode_script_filename
from lib.infra.validation_messages import default_translate
from lib.project.asset_types import ASSET_SPECS, asset_name_comparison_key
from lib.project.focus import ShotTarget
from lib.project.project_change_hints import (
    build_change_label,
    changed_fields,
    emit_project_change_batch,
    get_project_change_source,
)
from lib.project.project_manager import EpisodeScriptReboundError, ProjectManager
from lib.project.project_migration_failure import (
    MIGRATION_FAILURE_CODE,
    RETRY_MIGRATION_ACTION,
    ProjectMigrationError,
    load_migration_verdict,
)
from lib.project.revision_store import RevisionStore, RevisionSummary
from lib.project.sample import is_sample_metadata
from lib.project.script_entry_cleanup import trash_entries
from lib.project.script_revision_media import RevisionMedia, prepare_revision_media
from lib.project.script_store import find_episode, resolve_episode_script_binding
from lib.references.reference_catalog import build_reference_catalog
from lib.script.formal_script import ForeignFormalScriptError, formal_script_filename
from lib.script.item_ids import item_id_number, raise_item_id_high_water
from lib.script.patch_operations import (
    HistoryOperation,
    PatchAppendOperation,
    PatchReplaceOperation,
    PatchSplitOperation,
)
from lib.script.patch_operations import PatchInsertOperation as InsertAfterOperation
from lib.script.patch_operations import PatchMoveOperation as MoveAfterOperation
from lib.script.patch_operations import PatchRemoveOperation as RemoveOperation
from lib.script.patch_operations import PatchUpdateOperation as UpdateOperation
from lib.script.prompt_authoring_scope import VISUAL_LAYER_FIELDS, visual_layer_complete
from lib.script.reference_video.text_parser import (
    canonicalize_speech_tags,
    dialogue_speakers,
    referenced_asset_names,
)
from lib.script.script_editor import (
    ScriptEditError,
    new_item_id,
    new_item_ids,
    patch_field,
    replace_in_field,
    resolve_items,
    split_segment,
)
from lib.script.script_history import (
    HistoryConflict,
    ScriptChange,
    apply_history,
    changes_since,
    public_history,
    script_revision,
)
from lib.script.script_models import PENDING_AUTHORING_FIELD
from lib.script.script_skeleton import SKELETON_ENTITY_TYPES, SKELETON_ITEM_LABEL_KEYS
from lib.script.script_structure_validator import validate_script_structure
from lib.script.storyboard_mentions import storyboard_mention_warnings
from lib.speech.speech_composition import (
    SpeechAdmission,
    SpeechProblemCode,
    admit_script_unit,
    refresh_video_unit_replan_state,
)
from lib.telemetry.client import ProjectSource, telemetry

logger = logging.getLogger(__name__)

ScriptBatchOperation = Annotated[
    UpdateOperation
    | InsertAfterOperation
    | MoveAfterOperation
    | RemoveOperation
    | PatchAppendOperation
    | PatchReplaceOperation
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
    expected_revision: int = Field(ge=0, strict=True)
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
        if not self.expected_revision and self.operations[0].op != "append":
            raise ValueError("only an initial append may start at revision 0")
        if len(self.operations) > 1 and any(
            isinstance(op, (HistoryOperation, PatchReplaceOperation)) for op in self.operations
        ):
            raise ValueError("history actions and replace must be submitted separately")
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
        on_commit: Callable[[dict[str, Any], dict[str, Any], frozenset[str]], None] | None = None,
        source: ProjectSource = "unknown",
    ) -> ScriptBatchEditResult:
        """所有入口在同一临界区内判断镜号、参照位置、分配新号并一次提交。"""
        change = ScriptChange()
        create_episode = None
        if command.expected_revision == 0:
            create_episode = command.episode or self._pm.canonical_script_episode(command.script or "")
            if create_episode is None:
                raise FileNotFoundError(command.script)
        base_revision = command.expected_revision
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
            if command.script is not None and create_episode is None:
                resolved_script = self._pm.normalize_script_filename(command.script)
                return resolved_script
            entry = find_episode(project, create_episode or command.episode)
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

            def commit() -> None:
                with formal_write_transaction(project_dir / MANIFEST_FILENAME) if on_commit else nullcontext():
                    if commit_manifest:
                        commit_manifest()
                    if on_commit:
                        on_commit(original, candidate, frozenset(affected_ids))

            trash_entries(
                project_dir,
                episode=episode_number or 0,
                script_file=resolved_script,
                entries=departed,
                before=before_files,
                removed=removed_ids,
                then=(lambda: media.commit(project_dir, commit)) if media.records else commit,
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
                created_by: dict[str, int] = {}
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
                    if create_episode is not None:
                        change.writing_base = 0
                    for index, requested in enumerate(command.operations):
                        if isinstance(requested, HistoryOperation):
                            try:
                                apply_history(
                                    store,
                                    history,
                                    candidate,
                                    change,
                                    action=requested.op,
                                    number=requested.revision,
                                    base=base_revision,
                                )
                            except FileNotFoundError as exc:
                                raise HistoryConflict from exc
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
                        if isinstance(requested, (PatchAppendOperation, PatchReplaceOperation)):
                            if later:
                                raise HistoryConflict
                            rows, key, kind = resolve_items(candidate)
                            if isinstance(requested, PatchReplaceOperation):
                                change.changed_ids.extend(row[key] for row in rows)
                                rows.clear()
                                candidate.get("metadata", {}).pop("writing", None)
                            change.anchors.add(rows[-1][key] if rows else None)
                            ids = new_item_ids(candidate, len(requested.items), floor=id_floor)
                            created_by.update(dict.fromkeys(ids, index))
                            existing = {row[key] for row in rows}
                            for shot, identity in zip(requested.items, ids, strict=True):
                                row = shot.model_dump(exclude_unset=True)
                                if (alias := row.get(key)) and alias not in existing:
                                    issued_ids[alias] = identity
                                row.update({key: identity, "generated_assets": {}})
                                _prepare_insert(kind, row)
                                rows.append(row)
                                change.changed_ids.append(identity)
                            if ids:
                                id_floor = item_id_number(ids[-1]) or id_floor
                            operations.append(requested)
                            continue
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
                        if isinstance(operation, (InsertAfterOperation, PatchSplitOperation)):
                            created_by.update(dict.fromkeys(touched, index))
                        for item_id in touched:
                            id_floor = max(id_floor, item_id_number(item_id) or 0)
                            if item_id not in change.changed_ids:
                                change.changed_ids.append(item_id)
                    if operations:
                        change.summary = operations[0].op if len(operations) == 1 else "batch"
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
                        created_by,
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
                missing = _unregistered_assets(project, candidate, affected_ids)
                if missing:
                    unit_id, path = next(iter(missing.values()))
                    raise _AbortEdit(
                        self._failure(
                            script=resolved_script,
                            episode=episode_number,
                            revision=before_revision,
                            code="references_invalid",
                            reason="、".join(missing),
                            action="请先用 upsert_project_assets 登记以下资产或造型并填写完整描述，再提交分镜："
                            + "、".join(missing),
                            unit_id=unit_id,
                            operation_index=_responsible_operation(unit_id, path, operations, created_by),
                            locations=tuple(ScriptBatchEditLocation(path=loc) for _, loc in missing.values()),
                        )
                    )
                warnings: list[dict[str, Any]] = []
                is_history_op = bool(command.operations) and isinstance(command.operations[0], HistoryOperation)
                original_items, original_id_field, _ = resolve_items(original)
                original_rows = {
                    str(row.get(original_id_field)): row
                    for row in original_items
                    if isinstance(row, dict) and isinstance(row.get(original_id_field), str)
                }
                admission_items, admission_id_field, admission_kind = resolve_items(candidate)
                indexed_items = {
                    str(row.get(admission_id_field)): (row_index, row)
                    for row_index, row in enumerate(admission_items)
                    if isinstance(row, dict) and isinstance(row.get(admission_id_field), str)
                }
                for item_id, admission in _admissions(candidate).items():
                    if item_id not in affected_ids:
                        continue
                    row_entry = indexed_items.get(item_id)
                    before_row = original_rows.get(item_id)
                    speech_text_authored = (
                        not is_history_op
                        and row_entry is not None
                        and (
                            before_row is None
                            or any(
                                before_row.get(f) != row_entry[1].get(f)
                                for f in ("text", "video_prompt", "voiceover", "novel_text", "voiceover_text")
                            )
                        )
                    )
                    for p in admission.problems:
                        if p.code in {SpeechProblemCode.PARSE_FAILED, SpeechProblemCode.EMPTY_SPEAKER} or (
                            p.code is SpeechProblemCode.MIXED_SPEECH and speech_text_authored
                        ):
                            row_index = row_entry[0] if row_entry is not None else 0
                            full_locations = tuple(
                                ScriptBatchEditLocation(path=(admission_kind, row_index, *loc.path), line=loc.line)
                                for loc in p.locations
                            )
                            first_path = full_locations[0].path if full_locations else (admission_kind, row_index)
                            raise _AbortEdit(
                                self._failure(
                                    script=resolved_script,
                                    episode=episode_number,
                                    revision=before_revision,
                                    code=p.code.value,
                                    reason=p.reason.value,
                                    action=_speech_problem_action_hint(p.code),
                                    unit_id=item_id,
                                    operation_index=_responsible_operation(item_id, first_path, operations, created_by),
                                    locations=full_locations,
                                )
                            )
                        warnings.append({"code": p.code.value, "unit_id": item_id})
                try:
                    final_items, final_id_field, _kind = resolve_items(candidate)
                    final_ids = {
                        item[final_id_field] for item in final_items if isinstance(item.get(final_id_field), str)
                    }
                    commit_manifest = self._prepare_manifest_commit(
                        project_dir=project_dir,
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
        if revision != before_revision and change.restored_from is not None:
            telemetry.rework(
                "script_restore",
                project_name,
                resolved_script,
                source="webui" if source == "unknown" and get_project_change_source() == "webui" else source,
                is_sample=is_sample_metadata(project),
            )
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
            regeneration_required_ids=regeneration,
            warnings=(*storyboard_mention_warnings(project, candidate, unit_ids=affected_ids), *warnings),
        )

    def _prepare_manifest_commit(
        self,
        *,
        project_dir: Path,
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
        "novel_text": "",
        "characters_in_segment": [],
        "scenes": [],
        "props": [],
    },
    "scenes": {
        "characters_in_scene": [],
        "scenes": [],
        "props": [],
        "voiceover": "",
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
    if not issued_ids or isinstance(operation, (HistoryOperation, PatchAppendOperation, PatchReplaceOperation)):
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
    return (
        None if isinstance(operation, (HistoryOperation, PatchAppendOperation, PatchReplaceOperation)) else operation.id
    )


def _filename_episode(script_file: str) -> int | None:
    match = re.search(r"episode[-_\s]*(\d+)", script_file, re.IGNORECASE)
    return int(match.group(1)) if match is not None else None


def _find_index(items: list[Any], id_field: str, item_id: str) -> int:
    for index, item in enumerate(items):
        if isinstance(item, dict) and str(item.get(id_field)) == item_id:
            return index
    raise ScriptEditError(f"item not found: {item_id}")


def _apply_operation(script: dict[str, Any], operation: ScriptBatchOperation, floor: int) -> list[str]:
    if isinstance(operation, (HistoryOperation, PatchAppendOperation, PatchReplaceOperation)):
        raise ScriptEditError("unexpected batch action")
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
        for field, value in (operation.fields or {}).items():
            try:
                patch_field(script, item_id, field, value)
            except ScriptEditError as exc:
                raise _OperationApplyError(
                    f"{field}: {exc}",
                    location=("fields", *_parse_path(field)),
                ) from exc
        for field, replacements in (operation.replacements or {}).items():
            for rep_index, rep in enumerate(replacements):
                try:
                    replace_in_field(script, item_id, field, rep.old_text, rep.new_text)
                except ScriptEditError as exc:
                    raise _OperationApplyError(
                        f"{field}[{rep_index}]: {exc}",
                        location=("replacements", *_parse_path(field), rep_index),
                    ) from exc
        touched_fields = [*(operation.fields or ()), *(operation.replacements or ())]
        roots = {field.split(".", 1)[0] for field in touched_fields}
        if roots.intersection(VISUAL_LAYER_FIELDS[kind]):
            if visual_layer_complete(kind, item):
                item.pop(PENDING_AUTHORING_FIELD, None)
            else:
                item[PENDING_AUTHORING_FIELD] = True
        if kind == "video_units":
            if roots & {"text", "voiceover", "duration_seconds"}:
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
    elif admit_script_unit(kind, item, ignore_marker=True).allowed:
        item.pop("needs_replan", None)


def _unregistered_assets(
    project: dict, script: dict, changed: list[str]
) -> dict[str, tuple[str, tuple[str | int, ...]]]:
    catalog = build_reference_catalog(project)
    items, key, kind = resolve_items(script)
    missing = {}
    changed_ids = set(changed)
    for index, item in enumerate(items):
        if item[key] not in changed_ids:
            continue
        for asset_type, spec in ASSET_SPECS.items():
            for field in spec.reference_list_fields:
                if field not in item:
                    continue
                item[field] = [asset_name_comparison_key(name) for name in item[field]]
                for pos, name in enumerate(item[field]):
                    if not catalog.lookup(asset_type, name):
                        missing.setdefault(name, (item[key], (kind, index, field, pos)))
        for field in VISUAL_LAYER_FIELDS[kind]:
            text = item.get(field) or ""
            for name in referenced_asset_names(text):
                if not catalog.resolve(name):
                    missing.setdefault(name, (item[key], (kind, index, field)))
        for speech_field in ("text", "video_prompt"):
            raw_speech = item.get(speech_field)
            if isinstance(raw_speech, str) and raw_speech:
                canonical = canonicalize_speech_tags(raw_speech)
                if canonical != raw_speech:
                    item[speech_field] = canonical
                for name in dialogue_speakers(canonical):
                    if not catalog.lookup("character", name):
                        missing.setdefault(name, (item[key], (kind, index, speech_field)))
    return missing


def _speech_problem_action_hint(code: SpeechProblemCode) -> str:
    if code is SpeechProblemCode.EMPTY_SPEAKER:
        return '请为 <say who="角色名">台词</say> 指定非空的已登记角色名'
    if code is SpeechProblemCode.MIXED_SPEECH:
        return "同一镜头不能同时包含角色台词与后期旁白，请拆分为两镜或只保留其一"
    return '请检查 <say who="角色名">台词</say> 是否成对闭合、属性完整且台词非空；后期旁白请写入独立的 voiceover 字段'


def _admissions(script: dict[str, Any]) -> dict[str, SpeechAdmission]:
    items, id_field, kind = resolve_items(script)
    return {
        str(item.get(id_field)): admit_script_unit(kind, item, ignore_marker=True)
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
        if operation.fields:
            field = next(iter(operation.fields))
            return ScriptBatchEditLocation(path=("operations", index, "fields", *field.split(".")))
        if operation.replacements:
            field = next(iter(operation.replacements))
            return ScriptBatchEditLocation(path=("operations", index, "replacements", *field.split(".")))
        return ScriptBatchEditLocation(path=("operations", index, "fields"))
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
    created_by: Mapping[str, int],
) -> int | None:
    relative_path = location[2:] if len(location) >= 3 and isinstance(location[1], int) else ()
    if item_id is not None and relative_path:
        for index in range(len(operations) - 1, -1, -1):
            operation = operations[index]
            if isinstance(operation, UpdateOperation) and operation.id == item_id:
                edited_fields = [*(operation.fields or ()), *(operation.replacements or ())]
                if any(_operation_field_affects_location(field, relative_path) for field in edited_fields):
                    return index
            elif created_by.get(item_id) == index:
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
