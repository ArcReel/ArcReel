"""产物目标态规划上下文、共享版本读取与底层观察基础。"""

import json
import os
import re
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from lib.artifacts.artifact_manifest import (
    PROJECT_LEVEL_ARTIFACT_KINDS,
    ArtifactBasis,
    ArtifactBlocker,
    ArtifactKey,
    ArtifactKind,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactManifestSnapshot,
    ArtifactObservation,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.artifact_version_provenance import GridCellMembership, parse_storyboard_grid_membership
from lib.artifacts.generation_input import (
    InputRefused,
    ObservedFile,
)
from lib.artifacts.input_gap import project_basis_records_gaps
from lib.artifacts.legacy_history_index import LegacyHistoryIndex
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.artifacts.visual_artifact_provenance import (
    VisualReference,
)
from lib.material.work_files import material_file_digest
from lib.project.asset_types import (
    ASSET_SPECS,
    DERIVATIVES_FIELD,
    asset_name_comparison_key,
    normalize_asset_name,
)
from lib.project.project_migration_failure import ProjectMigrationError
from lib.project.project_migration_report import MigrationSkippedArtifact, SkippedArtifactCategory
from lib.project.project_schema import (
    CURRENT_PROJECT_SCHEMA_VERSION,
)
from lib.project.resource_paths import resource_relative_path
from lib.references.reference_catalog import ReferenceCatalog
from lib.script.reference_video.reference_assets import (
    FilesystemReferenceAssets,
    MemoizedReferenceAssets,
    ReferenceAssetAvailability,
    ReferenceExpansionCache,
    resolve_reference_assets,
)
from lib.script.script_editor import resolve_items
from lib.speech.speech_composition import (
    SpeechPreparation,
    replan_marked_only_for_mixed_speech,
)
from lib.speech.speech_presentation import (
    SpeechPresentation,
)

ARTIFACT_MANIFEST_SCHEMA_VERSION = 8

ACTIVATION_SCHEMA_VERSIONS = frozenset(
    {ARTIFACT_MANIFEST_SCHEMA_VERSION - 1, *range(ARTIFACT_MANIFEST_SCHEMA_VERSION, CURRENT_PROJECT_SCHEMA_VERSION + 1)}
)


GRID_RECORD_RE = re.compile(r"grid_[0-9a-f]{12}\.json\Z")


def _selected_equivalents(store: SQLiteHistory, keys: Iterable[tuple[str, str]]) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for bucket_map in store.selected_equivalents(keys).values():
        for kind, bucket in bucket_map.items():
            merged.setdefault(kind, {}).update(bucket)
    return merged


def control_file_names(directory: Path) -> frozenset[str]:
    if directory.is_symlink():
        raise ValueError(f"{directory.name} control directory is not a safe directory")
    if not directory.exists():
        return frozenset()
    if not directory.is_dir():
        raise ValueError(f"{directory.name} control directory is not a safe directory")
    return frozenset(
        path.name
        for path in directory.glob("*.json")
        if directory.name != "grids" or GRID_RECORD_RE.fullmatch(path.name)
    )


_FORMAL_IMAGE_KINDS = frozenset(
    {
        ArtifactKind.ASSET_SHEET,
        ArtifactKind.ASSET_VIEW,
        ArtifactKind.EPISODE_GRID,
        ArtifactKind.EPISODE_STORYBOARD,
    }
)


@dataclass(frozen=True, slots=True)
class ArtifactTargetStatePlan:
    """Immutable preflight result consumed by the activation commit."""

    entries: Mapping[ArtifactKey, ArtifactManifestEntry]
    formal_paths: Mapping[ArtifactKey, str]
    project: Mapping[str, Any]
    project_bytes: bytes
    dependency_bytes: Mapping[Path, bytes]
    dependency_digests: Mapping[Path, str]
    script_paths: tuple[Path, ...]
    skipped: tuple[MigrationSkippedArtifact, ...] = ()
    """Formal pointers the planner saw but could not register, with the reason each was left out."""
    unselected_media_formal_paths: Mapping[ArtifactKey, str] = field(default_factory=dict)
    """依据的视频或音频版本已不是单元当前选中版本、对那个版本仍完整自证的字幕与呈现产物的正式路径。

    只在 ``allow_stale_formal_targets`` 下收集：这类登记暂不适用于当前媒体，切回它依据的版本即重新成立。
    """
    absent_paths: frozenset[Path] = frozenset()
    grid_records: frozenset[str] | None = None
    script_records: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class EpisodeBinding:
    episode: int
    script_file: str


def _episode_bindings(project: Mapping[str, Any]) -> list[EpisodeBinding]:
    bindings: list[EpisodeBinding] = []
    raw_episodes = project.get("episodes")
    if raw_episodes is None:
        raw_episodes = []
    if not isinstance(raw_episodes, list):
        raise ValueError("project episodes must be an array")
    seen_episodes: set[int] = set()
    seen_scripts: set[str] = set()
    for index, raw in enumerate(raw_episodes):
        if not isinstance(raw, Mapping):
            raise ValueError(f"project episode {index} must be an object")
        episode = raw.get("episode")
        script_file = raw.get("script_file")
        if type(episode) is not int or episode < 1 or not isinstance(script_file, str) or not script_file:
            raise ValueError(f"project episode {index} has an invalid binding")
        normalized = normalize_script_binding(script_file)
        if episode in seen_episodes or normalized in seen_scripts:
            raise ValueError("project episode bindings must be unique")
        seen_episodes.add(episode)
        seen_scripts.add(normalized)
        bindings.append(EpisodeBinding(episode=episode, script_file=normalized))
    return bindings


@dataclass(slots=True)
class RuntimePlanningContext:
    script_snapshot: ArtifactObservation | None = None
    history: LegacyHistoryIndex = field(default_factory=LegacyHistoryIndex)
    bindings: dict[int, EpisodeBinding] | None = None
    catalog: ReferenceCatalog | None = None

    selected_sheets: dict[tuple[str, str], dict] = field(default_factory=dict)
    asset_aliases: dict[int, dict[str, str]] = field(default_factory=dict)
    episode_selected: dict[tuple[str, str], dict[str, Any] | None] = field(default_factory=dict)
    digest_cache: dict[Path, str] = field(default_factory=dict)
    record_gaps: bool | None = None
    reference_expansion: ReferenceExpansionCache | None = None
    reference_fs_assets: MemoizedReferenceAssets | None = None
    reference_current_assets: MemoizedReferenceAssets | None = None
    currency_resolver_ref: Callable[[], Any] | None = None

    def get_reference_expansion(self, project: dict[str, Any], project_dir: Path) -> ReferenceExpansionCache:
        if self.reference_expansion is None:
            self.reference_expansion = ReferenceExpansionCache(project, project_dir)
            if self.catalog is None:
                self.catalog = self.reference_expansion.catalog
        return self.reference_expansion

    def get_filesystem_reference_assets(self, project_dir: Path) -> MemoizedReferenceAssets:
        if self.reference_fs_assets is None:
            self.reference_fs_assets = MemoizedReferenceAssets(FilesystemReferenceAssets(project_dir))
        return self.reference_fs_assets

    def get_current_reference_assets(self, project: dict[str, Any], project_dir: Path) -> MemoizedReferenceAssets:
        if self.reference_current_assets is None:
            from lib.script.reference_video.artifact_selection import CurrentReferenceAssets

            resolver = self.currency_resolver_ref() if self.currency_resolver_ref is not None else None
            self.reference_current_assets = MemoizedReferenceAssets(
                CurrentReferenceAssets(project_dir, project, resolver=resolver)
            )
        return self.reference_current_assets

    def episode_bindings(self, project: Mapping[str, Any]) -> Mapping[int, EpisodeBinding]:
        if self.bindings is None:
            self.bindings = {binding.episode: binding for binding in _episode_bindings(project)}
        return self.bindings

    def preload_episode_history(self, store: SQLiteHistory | None, episode: EpisodeScriptInputs) -> None:
        if store is None or not episode.by_id:
            return
        video_type = "reference_videos" if episode.kind == "video_units" else "videos"
        missing = [
            (kind, item_id)
            for item_id in episode.by_id
            for kind in ("storyboards", video_type, "audio")
            if (kind, item_id) not in self.episode_selected
        ]
        if not missing:
            return
        loaded = store.selected_resources(missing)
        for kind, item_id in missing:
            self.episode_selected[kind, item_id] = loaded.get(kind, {}).get(item_id)

    def clear_episode_history(self) -> None:
        self.episode_selected.clear()

    def selected_history(
        self,
        directory: Path,
        adapter: ProjectArtifactManifestAdapter,
        store: SQLiteHistory | None,
        keys: Iterable[tuple[str, str]],
        *,
        equivalent: bool = False,
        proof_version: int | None = None,
    ) -> Mapping[str, Any]:
        if store is not None:
            key_list = list(keys)
            if equivalent:
                if proof_version is None and len(key_list) == 1:
                    kind, name = key_list[0]
                    lookup_key = (kind, normalize_asset_name(name))
                    if lookup_key in self.selected_sheets:
                        return self.selected_sheets[lookup_key]
                    if key_list[0] in self.selected_sheets:
                        return self.selected_sheets[key_list[0]]
                if proof_version is None:
                    return _selected_equivalents(store, key_list)
                key_list = [pair for kind, name in key_list for pair in store.equivalent_keys(kind, name)]
            elif proof_version is None and key_list and all(key in self.episode_selected for key in key_list):
                cached_result: dict[str, dict[str, Any]] = {}
                for kind, name in key_list:
                    entry = self.episode_selected[kind, name]
                    if entry is not None:
                        cached_result.setdefault(kind, {})[name] = entry
                return cached_result
            return store.selected_resources(key_list, proof_version=proof_version)
        relative = "versions/versions.json"
        observation = adapter.inspect_artifact(relative)
        if observation.blocker is not None:
            raise ArtifactManifestError(observation.blocker.detail)
        if not observation.present:
            return {}
        return self.history.resources(directory / relative, keys, equivalent=equivalent, proof_version=proof_version)

    def index_asset_names(self, project: Mapping[str, Any]) -> None:
        def index(bucket: Mapping[Any, Any]) -> None:
            for raw in bucket:
                if isinstance(raw, str) and (normalized := asset_name_comparison_key(raw)) != raw:
                    self.asset_aliases.setdefault(id(bucket), {}).setdefault(normalized, raw)

        for spec in ASSET_SPECS.values():
            bucket = project.get(spec.bucket_key)
            if isinstance(bucket, Mapping):
                index(bucket)
                if spec.supports_derivatives:
                    for owner in bucket.values():
                        children = owner.get(DERIVATIVES_FIELD) if isinstance(owner, Mapping) else None
                        if isinstance(children, Mapping):
                            index(children)


@dataclass(frozen=True, slots=True)
class EpisodeScriptInputs:
    episode: int
    script_file: str
    script_path: Path
    script: dict[str, Any]
    positions: dict[str, int]
    by_id: dict[str, dict[str, Any]]
    items: tuple[dict[str, Any], ...]
    id_field: str
    kind: str

    @classmethod
    def parse(cls, directory: Path, binding: EpisodeBinding, raw_script: bytes) -> EpisodeScriptInputs:
        try:
            parsed = json.loads(raw_script.decode("utf-8"))
        except ValueError as exc:
            raise ValueError(f"episode script {binding.script_file} is not valid UTF-8 JSON") from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"episode script {binding.script_file} must contain an object")
        script = cast(dict[str, Any], parsed)
        if script.get("episode") != binding.episode:
            raise ValueError(f"episode script {binding.script_file} does not match its project binding")
        items, id_field, kind = resolve_items(script)
        seen_ids: set[str] = set()
        typed_items: list[dict[str, Any]] = []
        for item_index, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError(f"episode script {binding.script_file} item {item_index} must be an object")
            resource_id = item.get(id_field)
            if not isinstance(resource_id, str) or not resource_id:
                raise ValueError(f"episode script {binding.script_file} item {item_index} has no identity")
            if resource_id in seen_ids:
                raise ValueError(
                    f"episode script {binding.script_file} has duplicate resource identity {resource_id!r}"
                )
            seen_ids.add(resource_id)
            typed_items.append(item)
        return cls(
            episode=binding.episode,
            script_file=binding.script_file,
            script_path=directory / binding.script_file,
            script=script,
            positions={item[id_field]: index for index, item in enumerate(typed_items)},
            by_id={item[id_field]: item for item in typed_items},
            items=tuple(typed_items),
            id_field=id_field,
            kind=kind,
        )

    def video_input(self, resource_id: str, *, record_gaps: bool) -> tuple[str, str] | None:
        item = self.by_id.get(resource_id)
        if item is None:
            return None
        if item.get("needs_replan") is True and not (
            record_gaps and replan_marked_only_for_mixed_speech(self.kind, item)
        ):
            return None
        assets = item.get("generated_assets")
        path = assets.get("video_clip") if isinstance(assets, Mapping) else None
        if not isinstance(path, str) or not path:
            return None
        return ("reference_videos" if self.kind == "video_units" else "videos", path)


@dataclass(frozen=True, slots=True)
class PersistedPresentationProof:
    frozen: SpeechPresentation
    preparation: SpeechPreparation
    frozen_presentation_basis: ArtifactBasis
    current_subtitle_basis: ArtifactBasis | None
    current_presentation_basis: ArtifactBasis | None
    admitted: bool = True


class PlannerInputObservation:
    """规划器私有的生成输入观测。

    观测按待提交的改名映射找到当前落盘位置、按规范路径作答，并为读到的每个依赖文件登记内容
    摘要，供激活的稳定性闸门复核。登记条目在激活模式下查本轮已规划的条目——清单此时尚未
    写入，本轮规划的结果就是即将提交的清单；提交后模式查磁盘上的清单，一次规划只读一份快照。
    """

    def __init__(self, planner: PlannerBase) -> None:
        self._planner = planner
        self.project_dir = planner.project_dir
        self._committed: Mapping[ArtifactKey, ArtifactManifestEntry] | None = None

    def observe(self, artifact_path: str) -> ObservedFile | None:
        planner = self._planner
        observation = planner.observe(planner._pending_source(artifact_path))
        if observation.blocker is not None or not observation.present:
            return None
        path = planner.project_dir.joinpath(*Path(observation.artifact_path).parts)
        return ObservedFile(
            artifact_path=planner._canonical_target(artifact_path, observation.artifact_path),
            path=path,
            content_digest=planner._track_dependency_digest(path),
        )

    def registered(self, key: ArtifactKey) -> ArtifactManifestEntry | None:
        planner = self._planner
        if planner._activation_mode:
            return planner.entries.get(key)
        if key in planner.pending_entries:
            return planner.pending_entries[key]
        if self._committed is None:
            snapshot = planner.manifest_snapshot
            self._committed = planner.adapter.snapshot_entries() if snapshot is None else snapshot.entries
        return self._committed.get(key)


class SharedVersionMetadata:
    """一次比对或对账内各 planner 共享的 ``versions/versions.json`` 解析结果。

    每个 planner 照常检查、读取并登记版本历史的字节；只有读到的字节与这里记下的完全相同时
    才复用解析结果，字节不同就重新解析并替换，因此文件被替换、删除或损坏后不会返回陈旧结果。
    解析结果是同一份对象，被所有使用方共享：使用方不得修改它，包括嵌套的版本记录。对外类型只标为
    ``Mapping``，只能约束顶层，嵌套结构靠这条约定保证。
    """

    __slots__ = ("_parsed", "_raw")

    def __init__(self) -> None:
        self._raw: bytes | None = None
        self._parsed: Mapping[str, Any] | None = None

    def parse(self, raw: bytes, decode: Callable[[bytes], Mapping[str, Any]]) -> Mapping[str, Any]:
        if self._parsed is not None and self._raw == raw:
            return self._parsed
        parsed = decode(raw)
        self._raw, self._parsed = raw, parsed
        return parsed


def same_present_file(first: ArtifactObservation, second: ArtifactObservation) -> bool:
    """远端缓存已清理时没有本地文件身份，不能按同一文件判定。"""
    return (
        first.file_stat is not None
        and second.file_stat is not None
        and os.path.samestat(first.file_stat, second.file_stat)
    )


def refusal_reason(refused: InputRefused) -> str:
    return "generation input refused: " + ", ".join(
        f"{gap.code}({gap.asset_type}: {gap.name})" if gap.asset_type else f"{gap.code}({gap.name})"
        for gap in refused.reasons
    )


class PlannerBase:
    """规划器公共初始化、分集加载、版本历史缓存与文件观察。"""

    def __init__(
        self,
        project_dir: Path,
        *,
        episode_scope: int | None = None,
        project_bytes: bytes | None = None,
        record_gaps: bool | None = None,
        allow_stale_formal_targets: bool = False,
        pending_renames: Mapping[str, str] | None = None,
        pending_entries: Mapping[ArtifactKey, ArtifactManifestEntry | None] | None = None,
        shared_versions: SharedVersionMetadata | None = None,
        runtime: RuntimePlanningContext | None = None,
        parsed_project: dict[str, Any] | None = None,
        manifest_snapshot: ArtifactManifestSnapshot | None = None,
        shared_observations: dict[str, ArtifactObservation] | None = None,
        adapter: ProjectArtifactManifestAdapter | None = None,
    ) -> None:
        self.project_dir = project_dir.resolve(strict=True)
        store = SQLiteHistory(self.project_dir)
        self.history_store = store if store.path.is_file() else None
        self._history_path = store.path
        self.adapter = (
            adapter
            if adapter is not None
            else ProjectArtifactManifestAdapter(self.project_dir, legacy_history=runtime.history if runtime else None)
        )
        self.project_path = self.project_dir / "project.json"
        self.pending_renames = dict(pending_renames or {})
        self.pending_entries = dict(pending_entries or {})
        self.manifest_snapshot = manifest_snapshot
        self.shared_observations: dict[str, ArtifactObservation] | None = shared_observations
        if episode_scope is not None and (type(episode_scope) is not int or episode_scope < 1):
            raise ValueError("episode scope must be a positive integer or null")
        self.episode_scope = episode_scope
        self.allow_stale_formal_targets = allow_stale_formal_targets
        self.runtime = runtime
        self.absent_paths: set[Path] = set()
        self.grid_records: frozenset[str] | None = None
        self.project_bytes = (
            self._read_required_control_file("project.json", "project.json")
            if project_bytes is None
            else bytes(project_bytes)
        )
        project = parsed_project if parsed_project is not None else self._parse_json(self.project_bytes, "project.json")
        if not isinstance(project, dict):
            raise ValueError("project.json must contain an object")
        self.project = cast(dict[str, Any], project)
        self.dependencies: dict[Path, bytes] = {}
        self.dependency_digests: dict[Path, str] = {}
        self.script_paths: list[Path] = []
        self.bindings: list[EpisodeBinding] = []
        self.episodes: list[EpisodeScriptInputs] = []
        self._bindings_loaded = False
        self._episodes_loaded = False
        self.entries: dict[ArtifactKey, ArtifactManifestEntry] = {}
        self.bases: dict[ArtifactKey, ArtifactBasis] = {}
        self.current_presentation_bases: dict[ArtifactKey, ArtifactBasis] = {}
        self.formal_paths: dict[ArtifactKey, str] = {}
        self.unselected_media_formal_paths: dict[ArtifactKey, str] = {}
        self._path_owners: dict[str, ArtifactKey] = {}
        self.skipped: list[MigrationSkippedArtifact] = []
        self._versions: Mapping[str, Any] | None = None
        self._shared_versions = shared_versions or SharedVersionMetadata()
        self._activation_mode = False
        self._planned: set[str] = set()
        self._resolved_keys: set[ArtifactKey] = set()
        if record_gaps is None and runtime is not None:
            record_gaps = runtime.record_gaps
        self._records_gaps = project_basis_records_gaps(self.project) if record_gaps is None else record_gaps
        self._unreadable_grid_ids: set[str] = set()
        self._grid_members: dict[
            tuple[int, str | None], dict[tuple[str, int, str], tuple[ArtifactKey, ArtifactBasis]]
        ] = {}
        self._digest_cache: dict[Path, str] = runtime.digest_cache if runtime is not None else {}
        self._selected_versions_cache: dict[tuple[str, str], Mapping[str, Any] | None] = {}
        self._proven_media_stats: dict[str, tuple[str, os.stat_result | None]] = {}
        self._preloaded_asset_versions: Mapping[str, Any] | None = None
        self._reference_expansion: ReferenceExpansionCache | None = None
        self._reference_fs_assets: MemoizedReferenceAssets | None = None
        self._reference_current_assets: MemoizedReferenceAssets | None = None
        self._reference_resolver_inspect_stack: ExitStack | None = None

    def _get_reference_expansion(self) -> ReferenceExpansionCache:
        if self.runtime is not None:
            return self.runtime.get_reference_expansion(self.project, self.project_dir)
        if self._reference_expansion is None:
            self._reference_expansion = ReferenceExpansionCache(self.project, self.project_dir)
        return self._reference_expansion

    def _get_filesystem_reference_assets(self) -> MemoizedReferenceAssets:
        if self.runtime is not None:
            return self.runtime.get_filesystem_reference_assets(self.project_dir)
        if self._reference_fs_assets is None:
            self._reference_fs_assets = MemoizedReferenceAssets(FilesystemReferenceAssets(self.project_dir))
        return self._reference_fs_assets

    def _get_current_reference_assets(self) -> MemoizedReferenceAssets:
        if self.runtime is not None:
            return self.runtime.get_current_reference_assets(self.project, self.project_dir)
        if self._reference_current_assets is None:
            from lib.artifacts.artifact_currency import active_artifact_currency_resolver
            from lib.script.reference_video.artifact_selection import CurrentReferenceAssets

            resolver = active_artifact_currency_resolver(self.project_dir, self.project)
            if self._reference_resolver_inspect_stack is not None:
                self._reference_resolver_inspect_stack.enter_context(resolver.batch_inspect())
            self._reference_current_assets = MemoizedReferenceAssets(
                CurrentReferenceAssets(self.project_dir, self.project, resolver=resolver)
            )
        return self._reference_current_assets

    def _reference_video_basis_caches(
        self, item: Mapping[str, Any]
    ) -> tuple[ReferenceExpansionCache, ReferenceAssetAvailability]:
        expansion = self._get_reference_expansion()
        resolved = resolve_reference_assets(
            self.project, self.project_dir, cast(dict[str, Any], item), expansion=expansion
        )
        if any(asset.fallback_path is not None for asset in resolved):
            return expansion, self._get_current_reference_assets()
        return expansion, self._get_filesystem_reference_assets()

    def load_episode_bindings(self) -> None:
        if self._bindings_loaded:
            return
        if self.runtime is not None:
            self._use_runtime_bindings(self.runtime.episode_bindings(self.project))
        else:
            self.bindings = _episode_bindings(self.project)
            self._bindings_loaded = True

    def _use_runtime_bindings(self, bindings: Mapping[int, EpisodeBinding]) -> None:
        if self.episode_scope is None:
            self.bindings = list(bindings.values())
        else:
            binding = bindings.get(self.episode_scope)
            self.bindings = [binding] if binding is not None else []
        self._bindings_loaded = True

    def load_episodes(self) -> None:
        if self._episodes_loaded:
            return
        self.load_episode_bindings()
        for binding in self.bindings:
            if self.episode_scope is not None and binding.episode != self.episode_scope:
                continue
            with self._episode_context(binding):
                self._load_episode(binding)
        if self.runtime is not None and self.episode_scope is not None and self.episodes:
            self.runtime.preload_episode_history(self.history_store, self.episodes[0])
        self._episodes_loaded = True

    @contextmanager
    def _episode_context(self, binding: EpisodeBinding) -> Generator[None]:
        """Name the episode and script a preflight rejection came from.

        Only active while planning a target state: the runtime resolve paths
        reuse the same loader and must keep raising their original exceptions.
        """

        if not self._activation_mode:
            yield
            return
        try:
            yield
        except ProjectMigrationError:
            raise
        except (ArtifactManifestError, ValueError) as exc:
            raise ProjectMigrationError(str(exc), episode=binding.episode, file=binding.script_file) from exc

    def _load_episode(self, binding: EpisodeBinding) -> None:
        observation = self.observe(binding.script_file)
        if observation.blocker is not None:
            raise ArtifactManifestError(observation.blocker.detail)
        if not observation.present:
            return
        raw_script = observation.content_bytes
        if raw_script is None:
            raw_script = self._read_dependency(binding.script_file, "episode script")
        episode = EpisodeScriptInputs.parse(self.project_dir, binding, raw_script)
        self.script_paths.append(episode.script_path)
        self.episodes.append(episode)
        self._record_formal_path(
            ArtifactKey.episode_script(binding.episode),
            observation.artifact_path,
        )

    def _skip(
        self,
        key: ArtifactKey,
        artifact_path: str,
        reason: str,
        *,
        category: SkippedArtifactCategory | None = None,
    ) -> None:
        """记一件没登记的产物；``category`` 为空表示依据算不出，只记账、不给用户看。"""

        self.skipped.append(
            MigrationSkippedArtifact.for_key(key, artifact_path=artifact_path, reason=reason, category=category)
        )

    def _skip_blocked(self, key: ArtifactKey, artifact_path: str, blocker: ArtifactBlocker) -> None:
        """文件在场却被拦下：只有文件本身读不出才进「未能带入」，符号链接、非普通文件只记账。"""

        category: SkippedArtifactCategory | None = "unreadable" if blocker.code == "artifact_unreadable" else None
        self._skip(key, artifact_path, blocker.detail, category=category)

    def _load_versions(
        self,
        keys: Iterable[tuple[str, str]],
        *,
        equivalent: bool = False,
        proof_version: int | None = None,
        selected_only: bool = False,
    ) -> Mapping[str, Any]:
        if self.runtime is not None:
            return self.runtime.selected_history(
                self.project_dir,
                self.adapter,
                self.history_store,
                keys,
                equivalent=equivalent,
                proof_version=proof_version,
            )
        if self.history_store is not None:
            store = self.history_store
            revision = store.revision()
            if self.dependencies.setdefault(store.path, revision) != revision:
                raise ArtifactManifestError("version history changed during planning")
            if equivalent:
                if selected_only and proof_version is None:
                    return _selected_equivalents(store, keys)
                return store.resources_by_equivalent(keys)
            if selected_only:
                return store.selected_resources(keys, proof_version=proof_version)
            return store.resources(keys)
        self.absent_paths.add(self._history_path)
        if self._versions is not None:
            return self._versions
        relative = "versions/versions.json"
        observation = self.observe(relative)
        if observation.blocker is not None:
            raise ArtifactManifestError(observation.blocker.detail)
        if not observation.present:
            self._versions = {}
            return self._versions
        raw = self._read_dependency(relative, "version metadata")
        self._versions = self._shared_versions.parse(raw, self._parse_versions)
        return self._versions

    @classmethod
    def _parse_versions(cls, raw: bytes) -> Mapping[str, Any]:
        parsed = cls._parse_json(raw, "version metadata")
        if not isinstance(parsed, dict):
            raise ValueError("version metadata must contain an object")
        return parsed

    def _add_if_present(self, key: ArtifactKey, artifact_path: str, basis: ArtifactBasis) -> None:
        existing_basis = self.bases.get(key)
        if existing_basis is not None and existing_basis != basis:
            raise ValueError(f"multiple canonical bases claim artifact key {key.encode()}")
        self.bases[key] = basis
        observation = self.observe(self._pending_source(artifact_path))
        if observation.blocker is not None and self._activation_mode:
            self._skip_blocked(key, artifact_path, observation.blocker)
            return
        if observation.blocker is not None or not observation.present:
            return
        canonical = self._canonical_target(artifact_path, observation.artifact_path)
        self._record_formal_path(key, canonical)
        if key.kind in _FORMAL_IMAGE_KINDS:
            self._track_dependency_digest(
                self.project_dir.joinpath(*Path(canonical).parts),
            )
        entry = ArtifactManifestEntry(
            artifact_path=canonical,
            basis_digest=basis.digest,
        )
        existing = self.entries.get(key)
        if existing is not None and existing != entry:
            raise ValueError(f"multiple canonical targets claim artifact key {key.encode()}")
        self.entries[key] = entry

    def _record_formal_path(self, key: ArtifactKey, artifact_path: str) -> None:
        """Remember a canonical present target independently from its current basis."""

        existing_path = self.formal_paths.get(key)
        if existing_path is not None and existing_path != artifact_path:
            raise ValueError(f"multiple canonical paths claim artifact key {key.encode()}")
        owner = self._path_owners.get(artifact_path)
        if owner is not None and owner != key:
            raise ValueError(
                f"formal artifact path is claimed by multiple keys: {artifact_path} ({owner.encode()}, {key.encode()})"
            )
        self.formal_paths[key] = artifact_path
        self._path_owners[artifact_path] = key

    def _visual_reference(
        self,
        *,
        path: Path,
        role: str,
        logical_type: str | None = None,
        logical_id: str | None = None,
        kind: str | None = None,
    ) -> VisualReference:
        """Freeze visual evidence once and reuse it for the activation stability gate."""

        return VisualReference(
            path=path,
            role=role,
            logical_type=logical_type,
            logical_id=logical_id,
            kind=kind,
            content_digest=self._track_dependency_digest(path),
        )

    def _track_dependency_digest(self, path: Path) -> str:
        cached = self._digest_cache.get(path)
        if cached is not None:
            self._remember_dependency_digest(path, cached)
            return cached
        try:
            digest = material_file_digest(path)
        except OSError as exc:
            raise ValueError(f"cannot read artifact activation dependency: {path}") from exc
        self._remember_dependency_digest(path, digest)
        return digest

    def _remember_dependency_digest(self, path: Path, digest: str) -> None:
        """Record an already-observed file digest for the final stability gate."""

        self._digest_cache.setdefault(path, digest)
        if self.runtime is not None:
            return
        previous = self.dependency_digests.setdefault(path, digest)
        if previous != digest:
            raise RuntimeError(f"artifact activation dependency changed during preflight: {path}")

    def _present_artifact(self, relative_path: str) -> ArtifactObservation | None:
        observation = self.observe(relative_path)
        return observation if observation.blocker is None and observation.present else None

    def _inspect_media_content(self, relative_path: str) -> ArtifactObservation:
        observation = self.adapter.inspect_artifact_content(relative_path)
        if self.runtime is None and observation.blocker is None and not observation.present:
            self.absent_paths.add(self.project_dir / observation.artifact_path)
        return observation

    def observe(self, relative_path: str) -> ArtifactObservation:
        """Inspect a formal path, through the owning resolver's request-scoped inspections when there is one."""

        snapshot = self.runtime.script_snapshot if self.runtime is not None else None
        if snapshot is not None and snapshot.artifact_path == relative_path:
            return snapshot
        if self.shared_observations is None:
            observation = self.adapter.inspect_artifact(relative_path)
        else:
            observation = self.shared_observations.get(relative_path)
            if observation is None:
                observation = self.shared_observations[relative_path] = self.adapter.inspect_artifact(relative_path)
        if self.runtime is None and observation.blocker is None and not observation.present:
            self.absent_paths.add(self.project_dir / observation.artifact_path)
        return observation

    def _read_required_control_file(self, relative_path: str, label: str) -> bytes:
        observation = self.adapter.inspect_artifact(relative_path)
        if observation.blocker is not None:
            raise ArtifactManifestError(observation.blocker.detail)
        if not observation.present:
            raise ValueError(f"{label} is missing")
        path = self.project_dir.joinpath(*Path(observation.artifact_path).parts)
        try:
            return path.read_bytes()
        except OSError as exc:
            raise ValueError(f"cannot read {label}") from exc

    def _pending_source(self, relative_path: str) -> str:
        """该规范路径当前的落盘位置：待改名输入仍在旧名下，其余原样返回。"""

        return self.pending_renames.get(relative_path, relative_path)

    def _canonical_target(self, relative_path: str, observed: str) -> str:
        """规划记下的落点：待改名输入按提交后的规范路径记，其余按实际观察到的路径记。"""

        return relative_path if relative_path in self.pending_renames else observed

    def _canonical_path(self, relative_path: str, observed: str) -> Path:
        """:meth:`_canonical_target` 的绝对路径形态。"""

        return self.project_dir.joinpath(*Path(self._canonical_target(relative_path, observed)).parts)

    def _read_dependency(self, relative_path: str, label: str) -> bytes:
        source = self._pending_source(relative_path)
        observation = self.adapter.inspect_artifact(source)
        if observation.blocker is not None:
            raise ArtifactManifestError(observation.blocker.detail)
        if not observation.present:
            raise ValueError(f"{label} is missing: {relative_path}")
        path = self.project_dir.joinpath(*Path(observation.artifact_path).parts)
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ValueError(f"cannot read {label}: {relative_path}") from exc
        if self.runtime is None:
            path = self._canonical_path(relative_path, observation.artifact_path)
            if self.dependencies.setdefault(path, raw) != raw:
                raise RuntimeError(f"artifact activation dependency changed during preflight: {path}")
        return raw

    @staticmethod
    def _parse_json(raw: bytes, label: str) -> object:
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise ValueError(f"{label} is not valid UTF-8 JSON") from exc

    def _episode_resources(self, kinds: tuple[str, ...]):
        for episode in self.episodes:
            for item in episode.items:
                for kind in kinds:
                    yield kind, str(item[episode.id_field])


def episode_scope_for_key(key: ArtifactKey) -> int | None:
    """Return the one episode whose control files may affect ``key``."""

    if key.kind in PROJECT_LEVEL_ARTIFACT_KINDS:
        return None
    episode = key.components[0]
    if type(episode) is not int:
        raise ValueError("episode artifact key has no positive episode identity")
    return episode


def inspect_registered_media(
    adapter: ProjectArtifactManifestAdapter,
    snapshot: ArtifactManifestSnapshot,
    key: ArtifactKey,
    path: str,
    observation: ArtifactObservation,
) -> tuple[ArtifactObservation, str | None]:
    entry = snapshot.entries.get(key)
    facts = entry.content if entry is not None and entry.artifact_path == path else None
    stat = observation.file_stat
    if facts is None or observation.blocker is not None or not observation.present or stat is None:
        return observation, None
    if (
        snapshot.file_stat is not None
        and facts.mtime_ns < snapshot.file_stat.st_mtime_ns
        and (stat.st_size, stat.st_mtime_ns) == (facts.size, facts.mtime_ns)
    ):
        return observation, facts.digest
    observation = adapter.inspect_artifact_content(path)
    return observation, facts.digest if observation.content_digest == facts.digest else None


def selected_media_record(resource: Mapping[str, Any]) -> Mapping[str, Any] | None:
    version = resource.get("current_version")
    records = resource.get("versions")
    if type(version) is not int or not isinstance(records, list):
        return None
    selected = [r for r in records if isinstance(r, Mapping) and r.get("version") == version]
    return selected[0] if len(selected) == 1 else None


def selected_storyboard_grid_membership(
    history: object, resource_id: str, artifact_path: str
) -> GridCellMembership | None:
    if not isinstance(history, Mapping) or artifact_path != resource_relative_path("storyboards", resource_id):
        return None
    record = selected_media_record(history)
    return parse_storyboard_grid_membership(resource_id, record) if record is not None else None


def normalize_script_binding(value: str) -> str:
    normalized = value.replace("\\", "/")
    normalized = normalized.removeprefix("scripts/")
    if not normalized or "/" in normalized or normalized in {".", ".."}:
        raise ValueError(f"invalid episode script binding: {value!r}")
    return f"scripts/{normalized}"


__all__ = [
    "ACTIVATION_SCHEMA_VERSIONS",
    "ARTIFACT_MANIFEST_SCHEMA_VERSION",
    "GRID_RECORD_RE",
    "_FORMAL_IMAGE_KINDS",
    "ArtifactTargetStatePlan",
    "EpisodeBinding",
    "EpisodeScriptInputs",
    "PersistedPresentationProof",
    "PlannerBase",
    "PlannerInputObservation",
    "RuntimePlanningContext",
    "SharedVersionMetadata",
    "_episode_bindings",
    "control_file_names",
    "episode_scope_for_key",
    "inspect_registered_media",
    "normalize_script_binding",
    "refusal_reason",
    "same_present_file",
    "selected_media_record",
    "selected_storyboard_grid_membership",
]
