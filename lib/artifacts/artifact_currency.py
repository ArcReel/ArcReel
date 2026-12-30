"""产物时新性判定。

在不写盘的前提下回答「磁盘上这份产物是否仍等于规范状态应有的那份」，
以及由此派生的剧集身份解析与可用性分类。
"""

import json
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Protocol

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactComparison,
    ArtifactKey,
    ArtifactManifest,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactObservation,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.artifact_planner import (
    RuntimePlanningContext,
    TargetStatePlanner,
    episode_scope_for_key,
    selected_media_record,
)
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.project.asset_derivatives import derivative_artifact_id, derivative_resource_type
from lib.project.asset_types import ASSET_SPECS, DERIVATIVES_FIELD, asset_name_comparison_key, resolve_asset_key
from lib.project.project_migration_failure import ProjectMigrationError
from lib.project.project_schema import (
    CURRENT_PROJECT_SCHEMA_VERSION,
    parse_project_schema_version,
    project_schema_is_current,
)


def read_artifact_content_digest(
    adapter: ProjectArtifactManifestAdapter,
    artifact_path: str,
    *,
    chunk_observer: Callable[[bytes], None] | None = None,
) -> str:
    """Hash one safely admitted formal path without requiring an active Manifest."""

    observation = adapter.inspect_artifact_content(artifact_path, chunk_observer=chunk_observer)
    if observation.blocker is not None:
        raise ArtifactManifestError(observation.blocker.detail)
    if not observation.present:
        raise ValueError(f"formal artifact input is no longer registered: {observation.artifact_path}")
    if observation.content_digest is None:
        raise ArtifactManifestError(f"formal artifact input has no content digest: {observation.artifact_path}")
    return observation.content_digest


def read_artifact_content_snapshot(
    adapter: ProjectArtifactManifestAdapter,
    artifact_path: str,
) -> tuple[bytes, str]:
    """Read one safely admitted artifact and its digest from one descriptor."""

    observation = adapter.inspect_artifact_snapshot(artifact_path)
    if observation.blocker is not None:
        raise ArtifactManifestError(observation.blocker.detail)
    if not observation.present:
        raise ValueError(f"formal artifact input is no longer registered: {observation.artifact_path}")
    if observation.content_bytes is None or observation.content_digest is None:
        raise ArtifactManifestError(f"formal artifact input has no content snapshot: {observation.artifact_path}")
    return observation.content_bytes, observation.content_digest


def decode_script_content_snapshot(content: bytes, artifact_path: str) -> dict[str, Any]:
    """Decode the exact script bytes used to establish a formal input claim."""

    from lib.script.reference_video.duration_migration import migrate_script_unit_durations

    try:
        script = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"episode script is not valid UTF-8 JSON: {artifact_path}") from exc
    if not isinstance(script, dict):
        raise ValueError(f"episode script must contain an object: {artifact_path}")
    migrate_script_unit_durations(script)
    return script


class ArtifactComparer(Protocol):
    """一件产物的可用性判定入口：完整时新性比对与只看登记的轻量判定共用。"""

    def compare(self, key: ArtifactKey, *, artifact_path: str) -> ArtifactComparison: ...


class RegisteredArtifactResolver:
    """只按「清单已登记且文件在场」判定产物，不重建规范状态。

    与 ``ArtifactCurrencyResolver`` 的差别是不回答「是否比当前内容旧」：清单一次读入
    内存，每件产物只做一次路径准入检查（在场探针只读一个字节），不哈希产物内容、
    不构造目标态规划。
    因此它只会返回 current / missing / blocked，登记在案的过期产物一律按 current 报告。
    适用于项目列表这类只需要「有几件可用」的广度视图；工作台的决策仍走完整比对。
    """

    def __init__(self, project_dir: Path, project: Mapping[str, Any]) -> None:
        if not project_schema_is_current(project):
            raise ProjectMigrationError("Artifact Manifest is not activated for this project schema")
        self._adapter = ProjectArtifactManifestAdapter(Path(project_dir).resolve(strict=True))
        self._entries = self._adapter.snapshot_entries()

    def batch_inspect(self) -> AbstractContextManager[None]:
        return self._adapter.batch_inspect()

    def compare(self, key: ArtifactKey, *, artifact_path: str) -> ArtifactComparison:
        observation = self._adapter.inspect_artifact(artifact_path)
        if observation.blocker is not None:
            return ArtifactComparison(
                status=ArtifactStatus.BLOCKED,
                artifact_path=observation.artifact_path,
                blocker=observation.blocker,
            )
        if not observation.present:
            return ArtifactComparison(status=ArtifactStatus.MISSING, artifact_path=observation.artifact_path)
        entry = self._entries.get(key)
        if entry is None or entry.artifact_path != observation.artifact_path:
            return ArtifactComparison(status=ArtifactStatus.MISSING, artifact_path=observation.artifact_path)
        return ArtifactComparison(status=ArtifactStatus.CURRENT, artifact_path=observation.artifact_path)


class ArtifactCurrencyResolver:
    """Side-effect-free runtime comparison against canonical target state.

    A resolver is request-scoped: it reads the Manifest once on construction and
    answers every comparison from that snapshot, so a Manifest replaced mid-request
    does not change this request's answers.
    """

    def __init__(self, project_dir: Path, *, project: dict[str, Any] | None = None) -> None:
        self._runtime = RuntimePlanningContext()
        self._project_dir = project_dir.resolve(strict=True)
        self._root: TargetStatePlanner | None = None
        if project is None:
            self._root = TargetStatePlanner(self._project_dir, runtime=self._runtime)
            project = self._root.project
        if not project_schema_is_current(project):
            raise ProjectMigrationError("Artifact Manifest is not activated for this project schema")
        self._project = project
        self._runtime.index_asset_names(project)
        self._adapter = ProjectArtifactManifestAdapter(self._project_dir, legacy_history=self._runtime.history)
        self.manifest_snapshot = self._adapter.read_snapshot()
        if self._root is not None:
            self._root.adapter = self._adapter
            self._root.manifest_snapshot = self.manifest_snapshot
            self._root.shared_observations = {}
        self._active: TargetStatePlanner | None = None
        history = SQLiteHistory(self._project_dir)
        self._history = history if history.path.is_file() else None
        self._manifest = ArtifactManifest(self._adapter)
        self._all_sheets_preloaded = False

    def batch_inspect(self) -> AbstractContextManager[None]:
        return self._adapter.batch_inspect()

    def _preload_all_project_sheets(self) -> None:
        if self._all_sheets_preloaded or self._history is None:
            return
        self._all_sheets_preloaded = True
        keys: set[tuple[str, str]] = set()
        for spec in ASSET_SPECS.values():
            bucket = self._project.get(spec.bucket_key)
            if not isinstance(bucket, Mapping):
                continue
            for raw_name, raw_entry in bucket.items():
                if not isinstance(raw_name, str) or not isinstance(raw_entry, Mapping):
                    continue
                name = asset_name_comparison_key(raw_name)
                if not name:
                    continue
                if isinstance(raw_entry.get(spec.sheet_field), str) and raw_entry.get(spec.sheet_field):
                    keys.add((spec.bucket_key, name))
                if spec.supports_derivatives:
                    table = raw_entry.get(DERIVATIVES_FIELD)
                    if isinstance(table, Mapping):
                        for raw_deriv, deriv_entry in table.items():
                            if not isinstance(raw_deriv, str) or not isinstance(deriv_entry, Mapping):
                                continue
                            deriv_name = asset_name_comparison_key(raw_deriv)
                            if (
                                deriv_name
                                and isinstance(deriv_entry.get(spec.sheet_field), str)
                                and deriv_entry.get(spec.sheet_field)
                            ):
                                keys.add(
                                    (
                                        derivative_resource_type(spec.asset_type),
                                        derivative_artifact_id(name, deriv_name),
                                    )
                                )
        if keys:
            self.preload_sheet_history(keys)

    def preload_sheet_history(self, keys: set[tuple[str, str]]) -> None:
        if self._history is not None and keys:
            self._runtime.selected_sheets.update(self._history.selected_equivalents(keys))

    def selected_sheet(self, resource_type: str, name: str) -> Mapping[str, Any] | None:
        history = self._runtime.selected_history(
            self._project_dir, self._adapter, self._history, [(resource_type, name)], equivalent=True
        )
        bucket = history.get(resource_type, {})
        identity = resolve_asset_key(bucket, name)
        return selected_media_record(bucket[identity]) if identity is not None else None

    def script_snapshot(self, path: str) -> ArtifactObservation:
        snapshot = self._runtime.script_snapshot
        if snapshot is None or snapshot.artifact_path != path:
            snapshot = self._adapter.inspect_artifact_snapshot(path)
            self._runtime.script_snapshot = snapshot
        return snapshot

    def _registered_script(self, key: ArtifactKey, path: str) -> bool:
        entry = self.manifest_snapshot.entries.get(key)
        return key.kind.value == "episode-script" and entry is not None and entry.artifact_path == path

    def release_episode(self) -> None:
        self._active = None
        self._runtime.clear_episode_history()

    def _planner_for(self, key: ArtifactKey) -> TargetStatePlanner:
        scope = episode_scope_for_key(key)
        if scope is None:
            self._preload_all_project_sheets()
            if self._root is None:
                self._root = TargetStatePlanner(
                    self._project_dir,
                    parsed_project=self._project,
                    project_bytes=b"",
                    runtime=self._runtime,
                    manifest_snapshot=self.manifest_snapshot,
                    shared_observations={},
                    adapter=self._adapter,
                )
            return self._root
        if self._active is None or self._active.episode_scope != scope:
            self.release_episode()
            self._active = TargetStatePlanner(
                self._project_dir,
                episode_scope=scope,
                project_bytes=b"",
                parsed_project=self._project,
                runtime=self._runtime,
                manifest_snapshot=self.manifest_snapshot,
                shared_observations={},
                adapter=self._adapter,
            )
        return self._active

    def compare(self, key: ArtifactKey, *, artifact_path: str) -> ArtifactComparison:
        planner = self._planner_for(key)
        if self._registered_script(key, artifact_path):
            self.script_snapshot(artifact_path)
        entries = self.manifest_snapshot.entries
        admission = self._manifest.compare_observed_entry(
            key, observation=planner.observe(artifact_path), expected=None, entries=entries
        )
        if admission.status in {ArtifactStatus.MISSING, ArtifactStatus.BLOCKED}:
            return admission
        expected = planner.resolve_key(key)
        return self._manifest.compare_observed_entry(
            key, observation=planner.observe(artifact_path), expected=expected, entries=entries
        )

    def resolve_basis(self, key: ArtifactKey) -> ArtifactBasis | None:
        """Canonical basis of *key* from this resolver's planners; ``None`` when none is derivable."""

        return self._planner_for(key).resolve_basis(key)

    def resolve_usable_entry(self, key: ArtifactKey, *, artifact_path: str) -> ArtifactManifestEntry | None:
        """Return the exact registered entry selected through canonical admission."""

        comparison = self.compare(key, artifact_path=artifact_path)
        if comparison.status is ArtifactStatus.BLOCKED:
            assert comparison.blocker is not None
            raise ArtifactManifestError(comparison.blocker.detail)
        if comparison.status not in {ArtifactStatus.CURRENT, ArtifactStatus.STALE}:
            return None
        entry = self.manifest_snapshot.entries.get(key)
        if entry is None or entry.artifact_path != comparison.artifact_path:
            return None
        return entry

    def compare_frozen_entry(self, key: ArtifactKey, entry: ArtifactManifestEntry) -> ArtifactComparison:
        """Compare the current formal claim with one provider-selected entry."""

        return self._manifest.compare_entry(
            key, artifact_path=entry.artifact_path, expected=entry, entries=self.manifest_snapshot.entries
        )

    def artifact_content_digest(self, artifact_path: str) -> str:
        """Hash one safely admitted formal path for provider-input identity."""

        return read_artifact_content_digest(self._adapter, artifact_path)

    def read_script_input(self, artifact_path: str) -> dict[str, Any]:
        """Read fresh, safely admitted script content, independent of the planner's cached snapshot."""

        content, _ = read_artifact_content_snapshot(self._adapter, artifact_path)
        return decode_script_content_snapshot(content, artifact_path)


def active_artifact_currency_resolver(
    project_dir: Path,
    project: Mapping[str, Any],
) -> ArtifactCurrencyResolver:
    """Return the resolver, refusing a project short of the current schema.

    The Manifest is the only reading rule for produced artifacts. A project that
    never reached the current schema has no backfilled claims to read, so it is
    refused with the migration verdict instead of being served from filesystem
    existence.
    """

    if not project_schema_is_current(project):
        raise ProjectMigrationError(
            f"project schema v{parse_project_schema_version(project)} did not reach v{CURRENT_PROJECT_SCHEMA_VERSION}",
            file="project.json",
        )
    return ArtifactCurrencyResolver(project_dir, project=project if isinstance(project, dict) else dict(project))


def resolve_artifact_episode(
    *,
    project: Mapping[str, object],
    script: dict[str, Any],
    script_filename: str,
) -> int:
    """Resolve the Manifest episode identity of one bound script.

    A positive identity bound in ``project.json`` is required: the canonical
    filename is valid evidence when the script omits its redundant top-level
    field, but an unbound or unreadable identity is refused rather than guessed.
    """

    from lib.project.project_manager import ProjectManager, resolve_episode_script_binding

    episode = ProjectManager.resolve_episode_from_script(script, script_filename)
    if episode < 1:
        raise ValueError("script episode must be a positive integer")
    if (
        resolve_episode_script_binding(
            project,
            episode,
            script_filename,
            require_indexed=True,
        )
        is None
    ):
        raise ValueError(f"script {script_filename} is not bound to episode {episode} in project.json")
    return episode


def artifact_is_usable(
    resolver: ArtifactCurrencyResolver,
    key: ArtifactKey,
    artifact_path: object,
) -> bool:
    """Classify selection eligibility without treating stale artifacts as missing.

    Only Manifest current/stale entries are usable; a blocked comparison fails
    loud so a damaged sidecar cannot trigger paid regeneration.
    """

    if not isinstance(artifact_path, str) or not artifact_path:
        return False
    comparison = resolver.compare(key, artifact_path=artifact_path)
    if comparison.status is ArtifactStatus.BLOCKED:
        assert comparison.blocker is not None
        raise ArtifactManifestError(comparison.blocker.detail)
    return comparison.status in {ArtifactStatus.CURRENT, ArtifactStatus.STALE}


def resolve_current_artifact_basis(project_dir: Path, key: ArtifactKey) -> ArtifactBasis | None:
    """Resolve canonical evidence for a formal write before its bytes are selected."""

    return TargetStatePlanner(project_dir, episode_scope=episode_scope_for_key(key)).resolve_basis(key)


def resolve_current_artifact_target(
    project_dir: Path,
    key: ArtifactKey,
    *,
    pending_entries: Mapping[ArtifactKey, ArtifactManifestEntry | None] | None = None,
) -> ArtifactManifestEntry | None:
    """Resolve one formal post-commit target without repairing any other key."""

    return TargetStatePlanner(
        project_dir, episode_scope=episode_scope_for_key(key), pending_entries=pending_entries
    ).resolve_key(key)
