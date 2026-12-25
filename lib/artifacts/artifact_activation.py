"""Eager Artifact Manifest target-state planning and activation.

The schema migration and archive-import boundary both call this module.  It is
the only place that reconstructs a complete manifest from canonical project
state; ordinary readers never repair or infer entries on first access.

规划、时新性判定、输入认领与注册各自独立成模块（``artifact_planner`` /
``artifact_currency`` / ``artifact_input_claims`` / ``artifact_registration``）；
本模块留下激活与提交编排，并作为四者对外的统一入口 re-export 全部公开符号。
"""

import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, cast

from lib.artifacts.artifact_currency import (
    ArtifactComparer,
    ArtifactCurrencyResolver,
    RegisteredArtifactResolver,
    active_artifact_currency_resolver,
    artifact_is_usable,
    read_artifact_content_digest,
    resolve_artifact_episode,
    resolve_current_artifact_basis,
    resolve_current_artifact_target,
)
from lib.artifacts.artifact_input_claims import (
    EpisodeScriptInput,
    artifact_input_is_usable,
    assert_artifact_input_claims_usable,
    assert_current_artifact_input_claims_usable,
    bind_artifact_input_claims_to_content_digests,
    bind_artifact_input_claims_to_frozen_visuals,
    resolve_usable_artifact_input_claim,
    resolve_usable_episode_script_input,
    resolve_usable_storyboard_video_inputs,
    snapshot_usable_artifact_input_claim,
)
from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactBasis,
    ArtifactBasisDescriptor,
    ArtifactInputClaim,
    ArtifactKey,
    ArtifactKind,
    ArtifactManifestAdapter,
    ArtifactManifestArchiveSnapshot,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.artifact_planner import (
    ARTIFACT_MANIFEST_SCHEMA_VERSION,
    ArtifactTargetStatePlan,
    SharedVersionMetadata,
    TargetStatePlanner,
    control_file_names,
    episode_scope_for_key,
    gap_backfill_entries,
    plan_artifact_target_state,
    plan_artifact_target_state_by_gap_rule,
)
from lib.artifacts.artifact_registration import (
    artifact_key_for_resource,
    forget_current_resource_artifact,
    forget_unbound_grid_artifacts,
    forget_unbound_storyboard_artifacts,
    register_artifact_entries_atomically,
    register_current_artifact,
    register_current_artifact_if_provable,
    register_current_resource_artifact,
    register_task_current_resource_artifact,
    resolve_current_resource_artifact_basis,
)
from lib.artifacts.formal_write import project_metadata_lock
from lib.infra.content_digest import TextModeDigest
from lib.infra.json_io import atomic_write_bytes, atomic_write_json
from lib.material.work_files import material_file_digest
from lib.project.project_migration_report import MigrationSkippedArtifact, skipped_artifact_identity
from lib.project.project_schema import needs_storyboard_upgrade, parse_project_schema_version, project_schema_is_current

_EPISODE_RESOURCE_KINDS = frozenset(
    {
        ArtifactKind.EPISODE_STORYBOARD,
        ArtifactKind.EPISODE_VIDEO,
        ArtifactKind.EPISODE_AUDIO,
        ArtifactKind.EPISODE_SUBTITLE,
        ArtifactKind.EPISODE_PRESENTATION,
    }
)


def activate_artifact_target_state(
    project_dir: Path,
    *,
    bump_schema: bool,
    plan: ArtifactTargetStatePlan | None = None,
    target_schema_version: int = ARTIFACT_MANIFEST_SCHEMA_VERSION,
) -> bool:
    """Commit one complete target state, optionally advancing schema last.

    ``plan`` 供调用方把只读预检提到自身写盘段之前完成；缺省即在此就地预检。传入的计划仍要
    过 ``assert_artifact_target_state_plan_unchanged``，它对着盘上事实自证，晚于预检的改动一律拒绝。
    ``target_schema_version`` 是 ``bump_schema`` 时提交的版本：项目必须正停在它的前一版，
    备份按那一版命名（``*.bak.v<前一版>-*``）。
    """

    if plan is None:
        plan = plan_artifact_target_state(project_dir)
    current_schema = plan.project.get("schema_version")
    from_version = target_schema_version - 1
    if bump_schema and current_schema != from_version:
        raise ValueError(f"schema bump requires a v{from_version} project")
    if not bump_schema and not project_schema_is_current(plan.project):
        raise ValueError("schema-preserving activation requires a current-schema project")

    assert_artifact_target_state_plan_unchanged(project_dir, plan)
    adapter = ProjectArtifactManifestAdapter(project_dir)
    if bump_schema:
        with project_metadata_lock(project_dir):
            assert_artifact_target_state_plan_unchanged(project_dir, plan)
            _backup_activation_inputs(project_dir, plan, from_version=from_version)
            previous_entries = adapter.snapshot_entries()
            changed = adapter.replace_entries_atomically(plan.entries)
            try:
                assert_artifact_target_state_plan_unchanged(project_dir, plan)
            except BaseException as original_error:
                if changed:
                    try:
                        restored = adapter.replace_snapshot_if_matches_atomically(
                            expected=plan.entries,
                            replacement=previous_entries,
                        )
                        if not restored and adapter.snapshot_entries() != previous_entries:
                            raise ArtifactManifestError(
                                "artifact manifest changed concurrently after activation commit"
                            )
                    except BaseException as rollback_error:
                        rollback_error.__cause__ = original_error
                        raise RuntimeError(
                            "artifact activation dependency drifted and Manifest rollback was incomplete"
                        ) from rollback_error
                raise
            _commit_schema_version(project_dir, plan.project, target_schema_version)
            return True
    return adapter.replace_entries_atomically(plan.entries)


def ensure_imported_artifact_target_state(
    project_dir: Path,
    *,
    preserved_manifest: ArtifactManifestArchiveSnapshot | None = None,
) -> tuple[MigrationSkippedArtifact, ...]:
    """Eagerly materialize the v8 sidecar at the archive staging boundary.

    Official exports carry the complete source Manifest in their visible archive
    envelope.  Its basis digests are immutable generation evidence and its content
    digests bind those claims to the exported formal bytes.  Validate the claims
    against the imported canonical target plan, then commit one snapshot in which
    each claim is settled by its content evidence: an exact digest match restores
    the frozen claim; a digest that only matches the text-mode view (CRLF folded,
    cut at ``0x1A``) cannot prove the whole artifact, so that key is re-registered
    from the current self-proving projection instead; any other digest rejects the
    import.  Formal artifacts the envelope carries no claim for because generation-input
    gaps once blocked their projection are backfilled from the self-proving projection
    (ADR 0025, the same rule as the v17→v18 backfill); other unclaimed
    artifacts stay unregistered.  Legacy archives without the envelope retain the
    self-proving path.

    返回规划器看见、但最终没有登记的产物及原因：导入不分 schema 版本都把它们列进迁移报告的
    「未能带入」（ADR 0025）。
    """

    raw = (project_dir / "project.json").read_bytes()
    try:
        project = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("project.json is not valid UTF-8 JSON") from exc
    if not isinstance(project, Mapping) or not project_schema_is_current(project):
        raise ValueError("archive activation requires a current-schema project")
    if preserved_manifest is not None:
        preserved_entries = dict(preserved_manifest.entries)
        preserved_content_digests = dict(preserved_manifest.content_digests)
        if set(preserved_entries) != set(preserved_content_digests):
            raise ValueError("archive Artifact Manifest content evidence does not cover every formal claim")
        with project_metadata_lock(project_dir):
            adapter = ProjectArtifactManifestAdapter(project_dir)
            with adapter.batch_inspect():
                plan = _plan_preserved_artifact_target_state(project_dir, adapter=adapter)
                rebased = _rebase_preserved_artifact_entries(plan, preserved_entries)
                invalid = [key.encode() for key, archived in preserved_entries.items() if rebased[key] != archived]
                if invalid:
                    raise ValueError(f"archive Artifact Manifest contains unprovable formal claims: {sorted(invalid)}")
                needs_gap_backfill = bool(plan.entries.keys() - preserved_entries.keys())
                gaps_refused = (
                    plan_artifact_target_state_by_gap_rule(project_dir, project, record_gaps=False)
                    if needs_gap_backfill
                    else None
                )
                gaps_recorded = (
                    plan_artifact_target_state_by_gap_rule(project_dir, project, record_gaps=True)
                    if needs_gap_backfill
                    else None
                )
                restored: dict[ArtifactKey, ArtifactManifestEntry] = {}
                replaced: list[str] = []
                for key, entry in preserved_entries.items():
                    evidence = _archived_content_evidence(adapter, entry.artifact_path, preserved_content_digests[key])
                    if evidence == "exact":
                        projected = plan.entries.get(key)
                        content = projected.content if projected is not None else None
                        restored[key] = (
                            replace(entry, content=content)
                            if content is not None and content.digest == preserved_content_digests[key]
                            else entry
                        )
                    elif evidence == "text_mode":
                        projected = plan.entries.get(key)
                        if projected is not None:
                            restored[key] = projected
                    else:
                        replaced.append(key.encode())
                if replaced:
                    raise ValueError(
                        f"archive Artifact Manifest formal artifact content does not match its claims: {sorted(replaced)}"
                    )
                if gaps_refused is not None and gaps_recorded is not None:
                    restored.update(
                        gap_backfill_entries(preserved_entries, gaps_refused.entries, gaps_recorded.entries)
                    )
            # TOCTOU 复核须在 batch_inspect 作用域之外执行，确保连远端工作文件摘要也重新核验实时状态。
            if gaps_refused is not None and gaps_recorded is not None:
                _assert_artifact_target_state_plans_unchanged(
                    project_dir, (plan, gaps_refused, gaps_recorded), expected_project_bytes=raw
                )
            else:
                assert_artifact_target_state_plan_unchanged(project_dir, plan, expected_project_bytes=raw)
            adapter.replace_entries_atomically(restored)
            registered = {skipped_artifact_identity(key) for key in restored}
            return tuple(item for item in plan.skipped if item.identity not in registered)
    plan = plan_artifact_target_state(project_dir)
    activate_artifact_target_state(project_dir, bump_schema=False, plan=plan)
    return plan.skipped


def stage_preserved_artifact_claims(project_dir: Path, preserved: ArtifactManifestArchiveSnapshot) -> bool:
    """把归档信封里的 claim 落成暂存项目的清单，迁移链随后像原地升级一样平移它们。

    归档 schema 早于清单引入（v8）时不落，返回 ``False``：那一步迁移自己从项目状态建清单。``project.json``
    读不出时同样不落，由迁移链报告它。
    """

    try:
        project = json.loads((project_dir / "project.json").read_bytes().decode("utf-8"))
        if not isinstance(project, Mapping) or parse_project_schema_version(project) < ARTIFACT_MANIFEST_SCHEMA_VERSION:
            return False
    except OSError, UnicodeError, ValueError:
        return False
    ProjectArtifactManifestAdapter(project_dir).replace_entries_atomically(preserved.entries)
    return True


def verified_legacy_json_claims(
    project_dir: Path, preserved: ArtifactManifestArchiveSnapshot
) -> frozenset[ArtifactKey]:
    """在归档修复与版本迁移改写 JSON 前，用信封指纹核对原始文件。"""
    try:
        project = json.loads((project_dir / "project.json").read_bytes().decode("utf-8"))
    except OSError, UnicodeError, ValueError:
        return frozenset()
    if not isinstance(project, Mapping):
        return frozenset()
    current = project_schema_is_current(project)
    if current and not needs_storyboard_upgrade(project):
        return frozenset()
    if set(preserved.entries) != set(preserved.content_digests):
        raise ValueError("archive Artifact Manifest content evidence does not cover every formal claim")
    adapter = ProjectArtifactManifestAdapter(project_dir)
    verified = set()
    with adapter.batch_inspect():
        for key, entry in preserved.entries.items():
            if current and key.kind is not ArtifactKind.EPISODE_SCRIPT:
                continue
            if key.kind not in {
                ArtifactKind.EPISODE_SCRIPT,
                ArtifactKind.EPISODE_SUBTITLE,
                ArtifactKind.EPISODE_PRESENTATION,
            }:
                continue
            observed = adapter.inspect_artifact(entry.artifact_path)
            if not observed.present:
                continue
            evidence = _archived_content_evidence(adapter, entry.artifact_path, preserved.content_digests[key])
            if evidence == "mismatch":
                raise ValueError(
                    f"archive Artifact Manifest formal artifact content does not match its claim: {key.encode()}"
                )
            if evidence == "exact":
                verified.add(key)
    return frozenset(verified)


def take_migrated_artifact_claims(
    project_dir: Path,
    preserved: ArtifactManifestArchiveSnapshot,
    *,
    verified_json: frozenset[ArtifactKey] = frozenset(),
) -> ArtifactManifestArchiveSnapshot:
    """读回迁移链平移后的 claim，撤下暂存清单，交给 :func:`ensure_imported_artifact_target_state`。

    同键同路径且导入前精确核验过的 JSON 使用迁移后的字节摘要。其余内容摘要按键沿用信封。迁移给 claim 换键并搬图（如链首规整把重名资产的衍生迁到保留名下）时依据摘要
    不变、图的字节不变：新键的图若与某条依据相同、已消失的旧 claim 的内容摘要一致，就沿用这个摘要。
    迁移撤掉的 claim 一并丢弃；迁移补录的条目对不上旧 claim，不在其列，由导入激活按缺口规则重新补录。
    """

    adapter = ProjectArtifactManifestAdapter(project_dir)
    entries = adapter.snapshot_entries()
    departed: dict[str, set[str]] = {}
    for key, entry in preserved.entries.items():
        if key not in entries and key in preserved.content_digests:
            departed.setdefault(entry.basis_digest, set()).add(preserved.content_digests[key])
    digests = {key: digest for key, digest in preserved.content_digests.items() if key in entries}
    for key, entry in entries.items():
        if key in verified_json and entry.artifact_path == preserved.entries[key].artifact_path:
            digests[key] = read_artifact_content_digest(adapter, entry.artifact_path)
            continue
        candidates = departed.get(entry.basis_digest) if key not in preserved.entries else None
        if candidates:
            digest = read_artifact_content_digest(adapter, entry.artifact_path)
            if digest in candidates:
                digests[key] = digest
    (project_dir / MANIFEST_FILENAME).unlink(missing_ok=True)
    return ArtifactManifestArchiveSnapshot(
        entries={key: entry for key, entry in entries.items() if key in digests},
        content_digests=digests,
    )


def snapshot_preserved_artifact_manifest(
    project_dir: Path,
    preserved_entries: Mapping[ArtifactKey, ArtifactManifestEntry],
    *,
    ships_unselected_versions: bool,
) -> ArtifactManifestArchiveSnapshot:
    """Rebase preserved claims and bind them to one stable formal-byte snapshot.

    依据的视频或音频已不是选中版本的字幕与呈现登记暂不适用、不让导出失败。``ships_unselected_versions`` 为假时
    包里没有它们依据的旧版本快照，导入方核验不了，这些登记不随包。
    """

    with project_metadata_lock(project_dir):
        adapter = ProjectArtifactManifestAdapter(project_dir)
        with adapter.batch_inspect():
            plan = _plan_preserved_artifact_target_state(project_dir, adapter=adapter)
            rebased = _rebase_preserved_artifact_entries(
                plan, preserved_entries, keep_unselected_media_claims=ships_unselected_versions
            )
            content_digests = {
                key: read_artifact_content_digest(adapter, entry.artifact_path) for key, entry in rebased.items()
            }
        assert_artifact_target_state_plan_unchanged(project_dir, plan)
    return ArtifactManifestArchiveSnapshot(entries=rebased, content_digests=content_digests)


def _archived_content_evidence(
    adapter: ProjectArtifactManifestAdapter,
    artifact_path: str,
    archived_digest: str,
) -> Literal["exact", "text_mode", "mismatch"]:
    """Classify whether the archived content digest binds a claim to the imported bytes.

    Archives exported through a text-mode descriptor hashed CRLF folded to LF and stopped at
    the first ``0x1A``.  Both translations drop bytes, so such a digest cannot prove the whole
    artifact; it only shows the bytes came through that export path.  Both digests come from
    one streamed read so large formal media is never buffered.
    """

    text_mode = TextModeDigest()
    if read_artifact_content_digest(adapter, artifact_path, chunk_observer=text_mode.update) == archived_digest:
        return "exact"
    return "text_mode" if text_mode.hexdigest() == archived_digest else "mismatch"


def _plan_preserved_artifact_target_state(
    project_dir: Path, *, adapter: ProjectArtifactManifestAdapter | None = None
) -> ArtifactTargetStatePlan:
    """Prove canonical paths while leaving preserved generation digests immutable."""

    return TargetStatePlanner(project_dir, allow_stale_formal_targets=True, adapter=adapter).plan()


def _rebase_preserved_artifact_entries(
    plan: ArtifactTargetStatePlan,
    preserved_entries: Mapping[ArtifactKey, ArtifactManifestEntry],
    *,
    keep_unselected_media_claims: bool = True,
) -> dict[ArtifactKey, ArtifactManifestEntry]:
    """把保全的 claim 落到规划器证明的正式路径上，依据摘要不变；证明不了的 claim 一律拒绝。

    依据的视频或音频已不是选中版本、对那个版本仍自证的字幕与呈现 claim 暂不适用：保留时照常落路径，
    ``keep_unselected_media_claims`` 为假时略去。
    """

    rebased: dict[ArtifactKey, ArtifactManifestEntry] = {}
    invalid: list[str] = []
    for key, archived in preserved_entries.items():
        current = plan.entries.get(key)
        artifact_path = current.artifact_path if current is not None else plan.formal_paths.get(key)
        if artifact_path is None and key in plan.unselected_media_formal_paths:
            if not keep_unselected_media_claims:
                continue
            artifact_path = plan.unselected_media_formal_paths[key]
        if artifact_path is None:
            invalid.append(key.encode())
            continue
        rebased[key] = ArtifactManifestEntry(
            artifact_path=artifact_path,
            basis_digest=archived.basis_digest,
        )
    if invalid:
        raise ValueError(f"archive Artifact Manifest contains unprovable formal claims: {sorted(invalid)}")
    return rebased


def reconcile_artifact_target_claims(
    project_dir: Path,
    keys: Sequence[ArtifactKey],
    *,
    adapter: ArtifactManifestAdapter | None = None,
) -> bool:
    """Forget claims whose canonical target disappeared or moved.

    Metadata edits may remove a formal target without touching its artifact
    bytes.  Resolve the selected claims against one frozen project snapshot,
    verify every dependency remains unchanged, then remove the invalid claims
    in one Manifest compare-and-swap.  Claims whose path is still canonical are
    deliberately retained: changed inputs make them stale, not unowned.
    """

    requested = tuple(dict.fromkeys(keys))
    if not requested:
        return False

    storage = adapter or ProjectArtifactManifestAdapter(project_dir)
    manifest_snapshot = storage.snapshot_entries()
    claimed = {key: manifest_snapshot[key] for key in requested if key in manifest_snapshot}
    if not claimed:
        return False

    replacements, plan = _plan_artifact_claim_reconciliation(project_dir, claimed)
    if not replacements:
        return False
    assert_artifact_target_state_plan_unchanged(project_dir, plan)
    return register_artifact_entries_atomically(
        project_dir,
        replacements,
        expected_entries={key: claimed[key] for key in replacements},
        adapter=storage,
    )


def _plan_artifact_claim_reconciliation(
    project_dir: Path,
    claimed: Mapping[ArtifactKey, ArtifactManifestEntry],
) -> tuple[dict[ArtifactKey, None], ArtifactTargetStatePlan]:
    """Resolve claimed paths through one canonical dependency snapshot."""

    shared_versions = SharedVersionMetadata()
    root_planner = TargetStatePlanner(project_dir, shared_versions=shared_versions)
    groups: dict[int | None, list[ArtifactKey]] = {}
    absent_paths: set[Path] = set()
    dependency_bytes: dict[Path, bytes] = {}
    dependency_digests: dict[Path, str] = {}
    replacements: dict[ArtifactKey, None] = {}

    def _merge_dependency_snapshot[T](destination: dict[Path, T], source: Mapping[Path, T]) -> None:
        for path, value in source.items():
            previous = destination.setdefault(path, value)
            if previous != value:
                raise RuntimeError(f"artifact target dependency changed during reconciliation: {path}")

    for key in claimed:
        groups.setdefault(episode_scope_for_key(key), []).append(key)
    for scope, keys in groups.items():
        planner = (
            root_planner
            if scope is None
            else TargetStatePlanner(
                project_dir,
                episode_scope=scope,
                project_bytes=root_planner.project_bytes,
                parsed_project=root_planner.project,
                shared_versions=shared_versions,
            )
        )
        for key in keys:
            target = planner.resolve_key(key)
            if target is None or target.artifact_path != claimed[key].artifact_path:
                replacements[key] = None
        absent_paths.update(planner.absent_paths)
        _merge_dependency_snapshot(dependency_bytes, planner.dependencies)
        _merge_dependency_snapshot(dependency_digests, planner.dependency_digests)
    return (
        replacements,
        ArtifactTargetStatePlan(
            entries={},
            formal_paths={},
            project=root_planner.project,
            project_bytes=root_planner.project_bytes,
            absent_paths=frozenset(absent_paths),
            dependency_bytes=dependency_bytes,
            dependency_digests=dependency_digests,
            script_paths=(),
        ),
    )


def prepare_episode_script_manifest_commit(
    project_dir: Path,
    *,
    episode: int,
    artifact_path: str,
    resource_ids: Sequence[str],
    removed_resource_ids: Sequence[str] = (),
    restored_entries: Mapping[ArtifactKey, ArtifactManifestEntry] | None = None,
    basis: ArtifactBasis | ArtifactBasisDescriptor | None = None,
    adapter: ArtifactManifestAdapter | None = None,
) -> Callable[[], None] | None:
    """Preflight one script replacement and return its atomic claim commit.

    The script claim and every claim orphaned by removal share one Manifest
    compare-and-swap. Callers invoke the returned closure
    inside the same formal-write transaction that selects the script bytes.
    """

    if type(episode) is not int or episode < 1:
        raise ValueError("episode must be a positive integer")
    remaining_ids = frozenset(resource_ids)
    removed_ids = frozenset(removed_resource_ids)
    if any(not resource_id for resource_id in (*remaining_ids, *removed_ids)):
        raise ValueError("script resource identities must be non-empty strings")

    storage = adapter or ProjectArtifactManifestAdapter(project_dir)
    snapshot = storage.snapshot_entries()
    observation = storage.inspect_artifact(artifact_path)
    if observation.blocker is not None:
        raise ArtifactManifestError(observation.blocker.detail)
    script_key = ArtifactKey.episode_script(episode)
    orphaned_keys = [
        key
        for key in snapshot
        if key.episode_number == episode
        and key.kind in _EPISODE_RESOURCE_KINDS
        and cast(str, key.components[1]) not in remaining_ids
    ]
    orphaned_keys.extend(
        key
        for resource_id in sorted(removed_ids - remaining_ids)
        for key in ArtifactKey.episode_resource_artifacts(episode, resource_id)
    )
    orphaned_keys = list(dict.fromkeys(orphaned_keys))
    grid_claims = {
        key: entry
        for key, entry in snapshot.items()
        if key.kind is ArtifactKind.EPISODE_GRID and key.episode_number == episode
    }
    expected = {key: snapshot.get(key) for key in (script_key, *orphaned_keys)}
    expected.update(grid_claims)
    restored = dict(restored_entries or {})
    expected.update(dict.fromkeys(restored))
    frozen_entry: ArtifactManifestEntry | None = None
    if basis is not None:
        descriptor = basis if isinstance(basis, ArtifactBasisDescriptor) else ArtifactBasisDescriptor.from_basis(basis)
        frozen_entry = ArtifactManifestEntry(artifact_path=artifact_path, basis_digest=descriptor.digest)

    def commit() -> None:
        replacements: dict[ArtifactKey, ArtifactManifestEntry | None] = dict.fromkeys(orphaned_keys)
        replacements.update(restored)
        if grid_claims:
            grid_replacements, grid_plan = _plan_artifact_claim_reconciliation(project_dir, grid_claims)
            assert_artifact_target_state_plan_unchanged(project_dir, grid_plan)
            replacements.update(grid_replacements)
        replacements[script_key] = frozen_entry or resolve_current_artifact_target(project_dir, script_key)
        register_artifact_entries_atomically(
            project_dir,
            replacements,
            expected_entries=expected,
            adapter=storage,
        )

    return commit


def _assert_artifact_target_state_plans_unchanged(
    project_dir: Path,
    plans: Sequence[ArtifactTargetStatePlan],
    *,
    expected_project_bytes: bytes | None = None,
) -> None:
    """Verify multiple plans in one deduplicated pass so shared dependencies are hashed once."""
    if not plans:
        return
    _assert_project_unchanged(
        project_dir,
        plans[0].project_bytes if expected_project_bytes is None else expected_project_bytes,
    )
    from lib.artifacts.sqlite_history import SQLiteHistory

    history = SQLiteHistory(project_dir.resolve(strict=True))
    history_resolved = history.path.resolve(strict=False)
    checked_absent: set[Path] = set()
    script_records_actual: frozenset[str] | None = None
    grid_records_actual: frozenset[str] | None = None
    actual_bytes: dict[Path, bytes] = {}
    actual_digests: dict[Path, str] = {}
    for plan in plans:
        if expected_project_bytes is None and plan.project_bytes != plans[0].project_bytes:
            _assert_project_unchanged(project_dir, plan.project_bytes)
        for path in plan.absent_paths:
            if path in checked_absent:
                continue
            if path.exists() or path.is_symlink():
                raise RuntimeError(f"artifact activation dependency appeared after preflight: {path}")
            checked_absent.add(path)
        if plan.script_records is not None:
            if script_records_actual is None:
                script_records_actual = control_file_names(project_dir / "scripts")
            if script_records_actual != plan.script_records:
                raise RuntimeError("script files changed after artifact activation preflight")
        if plan.grid_records is not None:
            if grid_records_actual is None:
                grid_records_actual = control_file_names(project_dir / "grids")
            if grid_records_actual != plan.grid_records:
                raise RuntimeError("grid records changed after artifact activation preflight")
        for path, expected in plan.dependency_bytes.items():
            if path not in actual_bytes:
                try:
                    actual_bytes[path] = (
                        history.revision() if path.resolve(strict=False) == history_resolved else path.read_bytes()
                    )
                except OSError as exc:
                    raise RuntimeError(f"artifact activation dependency changed after preflight: {path}") from exc
            if actual_bytes[path] != expected:
                raise RuntimeError(f"artifact activation dependency changed after preflight: {path}")
        for path, expected in plan.dependency_digests.items():
            if path not in actual_digests:
                try:
                    actual_digests[path] = material_file_digest(path)
                except OSError as exc:
                    raise RuntimeError(f"artifact activation dependency changed after preflight: {path}") from exc
            if actual_digests[path] != expected:
                raise RuntimeError(f"artifact activation dependency changed after preflight: {path}")


def assert_artifact_target_state_plan_unchanged(
    project_dir: Path,
    plan: ArtifactTargetStatePlan,
    *,
    expected_project_bytes: bytes | None = None,
) -> None:
    """Reject a target-state plan when any project input has drifted since planning."""
    _assert_artifact_target_state_plans_unchanged(project_dir, (plan,), expected_project_bytes=expected_project_bytes)


def _assert_project_unchanged(project_dir: Path, expected: bytes) -> None:
    try:
        current = (project_dir / "project.json").read_bytes()
    except OSError as exc:
        raise RuntimeError("project.json changed after artifact activation preflight") from exc
    if current != expected:
        raise RuntimeError("project.json changed after artifact activation preflight")


def _backup_activation_inputs(
    project_dir: Path,
    plan: ArtifactTargetStatePlan,
    *,
    from_version: int = ARTIFACT_MANIFEST_SCHEMA_VERSION - 1,
) -> None:
    candidates = [project_dir / "project.json", *plan.script_paths]
    manifest = project_dir / MANIFEST_FILENAME
    if manifest.exists():
        candidates.append(manifest)
    stamp = time.time_ns()
    for source in candidates:
        _ensure_activation_backup(source, stamp=stamp, from_version=from_version)


def _ensure_activation_backup(source: Path, *, stamp: int, from_version: int) -> None:
    content = source.read_bytes()
    pattern = f"{source.name}.bak.v{from_version}-*"
    for candidate in source.parent.glob(pattern):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            if candidate.read_bytes() == content:
                try:
                    os.utime(candidate, None, follow_symlinks=False)
                except NotImplementedError, OSError:
                    continue
                return
        except OSError:
            continue
    backup = source.with_name(f"{source.name}.bak.v{from_version}-{stamp}")
    atomic_write_bytes(backup, content)


def _commit_schema_version(project_dir: Path, project: Mapping[str, Any], target_schema_version: int) -> None:
    updated = dict(project)
    updated["schema_version"] = target_schema_version
    atomic_write_json(project_dir / "project.json", updated)


__all__ = [
    "ARTIFACT_MANIFEST_SCHEMA_VERSION",
    "ArtifactComparer",
    "ArtifactCurrencyResolver",
    "ArtifactInputClaim",
    "ArtifactTargetStatePlan",
    "EpisodeScriptInput",
    "RegisteredArtifactResolver",
    "activate_artifact_target_state",
    "active_artifact_currency_resolver",
    "artifact_input_is_usable",
    "artifact_is_usable",
    "artifact_key_for_resource",
    "assert_artifact_input_claims_usable",
    "assert_artifact_target_state_plan_unchanged",
    "assert_current_artifact_input_claims_usable",
    "bind_artifact_input_claims_to_content_digests",
    "bind_artifact_input_claims_to_frozen_visuals",
    "ensure_imported_artifact_target_state",
    "forget_current_resource_artifact",
    "forget_unbound_grid_artifacts",
    "forget_unbound_storyboard_artifacts",
    "plan_artifact_target_state",
    "prepare_episode_script_manifest_commit",
    "reconcile_artifact_target_claims",
    "register_artifact_entries_atomically",
    "register_current_artifact",
    "register_current_artifact_if_provable",
    "register_current_resource_artifact",
    "register_task_current_resource_artifact",
    "resolve_artifact_episode",
    "resolve_current_artifact_basis",
    "resolve_current_artifact_target",
    "resolve_current_resource_artifact_basis",
    "resolve_usable_artifact_input_claim",
    "resolve_usable_episode_script_input",
    "resolve_usable_storyboard_video_inputs",
    "snapshot_preserved_artifact_manifest",
    "snapshot_usable_artifact_input_claim",
    "stage_preserved_artifact_claims",
    "take_migrated_artifact_claims",
    "verified_legacy_json_claims",
]
