"""资产设定图、分镜图与宫格图目标态规划。"""

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactKind,
    ArtifactManifestError,
)
from lib.artifacts.artifact_provenance import (
    build_episode_script_basis,
)
from lib.artifacts.generation_input import (
    DerivativeSheetInput,
    ImageGenerationInput,
    asset_sheet_input,
    asset_view_input,
    derivative_sheet_input,
    storyboard_image_input,
)
from lib.artifacts.input_gap import InputGap
from lib.artifacts.planner_context import (
    GRID_RECORD_RE,
    EpisodeScriptInputs,
    PlannerBase,
    PlannerInputObservation,
    control_file_names,
    normalize_script_binding,
    refusal_reason,
    same_present_file,
    selected_storyboard_grid_membership,
)
from lib.artifacts.version_manager import selected_manual_upload_snapshot
from lib.artifacts.visual_artifact_provenance import (
    GridStoryboardVisual,
    VisualReference,
    build_grid_composite_visual_basis,
    build_grid_member_storyboard_visual_basis,
    build_uploaded_asset_sheet_basis,
    build_uploaded_storyboard_basis,
    project_basis_records_asset_names,
    project_basis_style_description,
)
from lib.project.asset_derivatives import (
    derivative_artifact_id,
    derivative_artifact_key,
    derivative_resource_type,
    is_derivative_artifact_id,
    split_derivative_artifact_id,
)
from lib.project.asset_types import (
    ASSET_SPECS,
    DERIVATIVES_FIELD,
    AssetSpec,
    asset_name_comparison_key,
    resolve_asset_key,
)
from lib.project.asset_views import VIEWS_FIELD, AssetViewTarget, view_targets
from lib.project.project_migration_report import MigrationSkippedArtifact
from lib.project.resource_paths import resource_relative_path
from lib.references.reference_admission import SHEET_MISSING_CODE
from lib.references.reference_catalog import build_reference_catalog
from lib.script.grid.layout import grid_aspect_ratio_for
from lib.script.grid.models import GridGeneration
from lib.script.storyboard_sequence import get_storyboard_items


class AssetAndGridPlannerMixin(PlannerBase):
    """规划资产、结构化规划文件、分镜与宫格的目标态条目。"""

    def _plan_assets(self) -> None:
        """规划资产图与衍生资产图：每个本体先于它的衍生，激活模式下衍生能看到本轮已规划的本体。"""

        if "assets" in self._planned:
            return
        style = self.project.get("style", "")
        style_description = self.project.get("style_description", "")
        if not isinstance(style, str) or not isinstance(style_description, str):
            raise ValueError("project visual style fields must be strings")
        observation = PlannerInputObservation(self)
        validated_buckets: list[tuple[str, AssetSpec, list[tuple[str, Mapping[str, Any]]]]] = []
        asset_version_keys: list[tuple[str, str]] = []
        for asset_type, spec in ASSET_SPECS.items():
            bucket = self.project.get(spec.bucket_key, {})
            if not isinstance(bucket, Mapping):
                raise ValueError(f"project asset bucket {spec.bucket_key} must be an object")
            normalized_names: set[str] = set()
            entries: list[tuple[str, Mapping[str, Any]]] = []
            for raw_name, raw_entry in bucket.items():
                if not isinstance(raw_name, str) or not isinstance(raw_entry, Mapping):
                    raise ValueError(f"project asset bucket {spec.bucket_key} is malformed")
                name = asset_name_comparison_key(raw_name)
                if not name or name in normalized_names:
                    raise ValueError("project asset identities must be unique after normalization")
                normalized_names.add(name)
                entries.append((name, raw_entry))
                artifact_path = raw_entry.get(spec.sheet_field)
                if isinstance(artifact_path, str) and artifact_path:
                    asset_version_keys.append((spec.bucket_key, name))
                if spec.supports_derivatives:
                    table = raw_entry.get(DERIVATIVES_FIELD)
                    if isinstance(table, Mapping):
                        for raw_deriv_name, raw_derivative in table.items():
                            if not isinstance(raw_deriv_name, str) or not isinstance(raw_derivative, Mapping):
                                continue
                            derivative_name = asset_name_comparison_key(raw_deriv_name)
                            deriv_path = raw_derivative.get(spec.sheet_field)
                            if derivative_name and isinstance(deriv_path, str) and deriv_path:
                                asset_version_keys.append(
                                    (
                                        derivative_resource_type(spec.asset_type),
                                        derivative_artifact_id(name, derivative_name),
                                    )
                                )
            validated_buckets.append((asset_type, spec, entries))
        self._preloaded_asset_versions = (
            self._load_versions(asset_version_keys, equivalent=True, selected_only=True) if asset_version_keys else {}
        )
        try:
            for asset_type, spec, entries in validated_buckets:
                for name, raw_entry in entries:
                    self._plan_owner_sheet(asset_type, spec, name, raw_entry, observation, self.project)
                    self._plan_views(spec, name, None, raw_entry, observation)
                    if spec.supports_derivatives:
                        self._plan_asset_derivatives(spec, name, raw_entry, observation, self.project)
        finally:
            self._preloaded_asset_versions = None
        self._planned.add("assets")

    def _plan_views(
        self,
        spec: AssetSpec,
        owner: str,
        derivative: str | None,
        entry: Mapping[str, Any],
        observation: PlannerInputObservation,
    ) -> None:
        views = entry.get(VIEWS_FIELD)
        if not isinstance(views, Mapping) or not views:
            return
        for target in view_targets(spec.asset_type, owner, derivative):
            path = views.get(target.view_slot)
            if isinstance(path, str) and path == target.path:
                self._plan_generated_image(
                    target.artifact_key,
                    path,
                    lambda target=target: asset_view_input(self.project, target=target, observation=observation),
                    label="asset view",
                )

    def _plan_asset_key(self, key: ArtifactKey) -> None:
        if key.kind is ArtifactKind.ASSET_VIEW:
            target = AssetViewTarget.from_subject(*cast(tuple[str, str, str], key.components))
            try:
                entry = target.entry(self.project)
            except KeyError:
                return
            self._plan_views(
                ASSET_SPECS[target.asset_type],
                target.owner_key,
                target.derivative_key,
                entry,
                PlannerInputObservation(self),
            )
            return
        asset_type, asset_id = cast(tuple[str, str], key.components)
        spec = ASSET_SPECS[asset_type]
        owner, derivative = (
            split_derivative_artifact_id(asset_id)
            if spec.supports_derivatives and is_derivative_artifact_id(asset_id)
            else (asset_id, None)
        )
        bucket = self.project.get(spec.bucket_key)
        entry = self._asset_by_identity(bucket, owner)
        if entry is None:
            return
        observation = PlannerInputObservation(self)
        project = {**self.project, spec.bucket_key: {owner: entry}}
        if derivative is None:
            self._plan_owner_sheet(asset_type, spec, owner, entry, observation, project)
            return
        child = self._asset_by_identity(entry.get(DERIVATIVES_FIELD), derivative)
        if child is not None:
            narrowed = {**entry, DERIVATIVES_FIELD: {derivative: child}}
            project[spec.bucket_key] = {owner: narrowed}
            self._plan_asset_derivatives(spec, owner, narrowed, observation, project)

    def _asset_by_identity(self, bucket: object, identity: str) -> Mapping[str, Any] | None:
        if not isinstance(bucket, Mapping):
            return None
        entry = bucket.get(identity)
        if entry is None and self.runtime is not None:
            alias = self.runtime.asset_aliases.get(id(bucket), {}).get(identity)
            entry = bucket.get(alias) if alias is not None else None
        elif entry is None:
            entry = next(
                (
                    value
                    for name, value in bucket.items()
                    if isinstance(name, str) and asset_name_comparison_key(name) == identity
                ),
                None,
            )
        return entry if isinstance(entry, Mapping) else None

    def _plan_owner_sheet(
        self,
        asset_type: str,
        spec: AssetSpec,
        name: str,
        raw_entry: Mapping[str, Any],
        observation: PlannerInputObservation,
        project: Mapping[str, Any],
    ) -> None:
        artifact_path = raw_entry.get(spec.sheet_field)
        if isinstance(artifact_path, str) and artifact_path:
            key = ArtifactKey.asset_sheet(asset_type, name)
            uploaded_basis = self._uploaded_sheet_basis(asset_type, spec.bucket_key, name, artifact_path)
            if uploaded_basis is not None:
                self._add_if_present(key, artifact_path, uploaded_basis)
            else:
                self._plan_generated_image(
                    key,
                    artifact_path,
                    lambda asset_type=asset_type, name=name: asset_sheet_input(
                        project, asset_type=asset_type, name=name, observation=observation
                    ),
                    label="asset sheet",
                )

    def _uploaded_sheet_basis(
        self,
        asset_type: str,
        resource_type: str,
        resource_id: str,
        artifact_path: str,
    ) -> ArtifactBasis | None:
        """作为成品带入的资产图或衍生资产图按图本身投影依据；否则返回 ``None``，改按生成输入投影。

        作者上传与从资产库应用的图都以一条选中的手动上传版本记录为凭据，成立条件见
        ``_selected_upload_digest``。
        """

        versions = (
            self._preloaded_asset_versions
            if self._preloaded_asset_versions is not None
            else self._load_versions([(resource_type, resource_id)], equivalent=True, selected_only=True)
        )
        bucket = versions.get(resource_type)
        if not isinstance(bucket, Mapping):
            return None
        history_key = resolve_asset_key(bucket, resource_id)
        digest = self._selected_upload_digest(
            bucket.get(history_key) if history_key is not None else None, resource_type, artifact_path
        )
        if digest is None:
            return None
        return build_uploaded_asset_sheet_basis(asset_type=asset_type, content_digest=digest)

    def _selected_upload_digest(self, history: object, resource_type: str, artifact_path: str) -> str | None:
        """选中版本是与声明产物字节一致的手动上传时，返回上传字节的摘要；否则返回 ``None``。

        成立条件：该资源选中的版本记录是手动上传，且它的受管快照与声明的产物字节一致。外部
        替换了产物、或选中的是生成的版本，都不按上传依据判定。
        """

        snapshot_rel = selected_manual_upload_snapshot(history, resource_type)
        if snapshot_rel is None:
            return None
        artifact_source = self._pending_source(artifact_path)
        artifact_obs = self.adapter.inspect_artifact_content(artifact_source)
        if self.runtime is None and artifact_obs.blocker is None and not artifact_obs.present:
            self.absent_paths.add(self.project_dir / artifact_obs.artifact_path)
        if artifact_obs.blocker is not None or not artifact_obs.present or artifact_obs.content_digest is None:
            return None
        snapshot_obs = self.adapter.inspect_artifact_content(snapshot_rel)
        if self.runtime is None and snapshot_obs.blocker is None and not snapshot_obs.present:
            self.absent_paths.add(self.project_dir / snapshot_obs.artifact_path)
        if snapshot_obs.blocker is not None or not snapshot_obs.present or snapshot_obs.content_digest is None:
            return None
        artifact = self.project_dir.joinpath(*Path(artifact_obs.artifact_path).parts)
        snapshot = self.project_dir.joinpath(*Path(snapshot_obs.artifact_path).parts)
        if (
            artifact_obs.file_stat is not None
            and snapshot_obs.file_stat is not None
            and os.path.samestat(artifact_obs.file_stat, snapshot_obs.file_stat)
        ):
            return None
        if artifact_obs.file_stat is None and snapshot_obs.file_stat is None and same_present_file(artifact, snapshot):
            return None
        artifact_digest = artifact_obs.content_digest
        snapshot_digest = snapshot_obs.content_digest
        self._remember_dependency_digest(artifact, artifact_digest)
        self._remember_dependency_digest(snapshot, snapshot_digest)
        if artifact_digest != snapshot_digest:
            return None
        self._proven_media_stats[artifact_path] = (artifact_digest, artifact_obs.file_stat)
        if self.shared_observations is not None:
            self.shared_observations[artifact_source] = artifact_obs
            self.shared_observations[snapshot_rel] = snapshot_obs
        return artifact_digest

    def _plan_asset_derivatives(
        self,
        spec: AssetSpec,
        owner_name: str,
        entry: Mapping[str, Any],
        observation: PlannerInputObservation,
        project: Mapping[str, Any],
    ) -> None:
        """规划一个本体条目下全部衍生资产图的规范依据。

        生成的衍生图是对本体资产图的一次编辑，规范依据因此由「本体资产图的内容 + 变化描述」
        决定，不含项目画风。本体资产图重生成后其内容指纹改变，该本体下每一张生成的衍生图的
        登记依据随之与规范状态不符，即判过期。作为成品带入的衍生图按图本身投影依据，与本体
        资产图和描述无关。
        """
        table = entry.get(DERIVATIVES_FIELD)
        if not isinstance(table, Mapping):
            return
        for raw_name, raw_derivative in table.items():
            if not isinstance(raw_name, str) or not isinstance(raw_derivative, Mapping):
                continue
            derivative_name = asset_name_comparison_key(raw_name)
            artifact_path = raw_derivative.get(spec.sheet_field)
            if not derivative_name:
                continue
            if not isinstance(artifact_path, str) or not artifact_path:
                self._plan_views(spec, owner_name, derivative_name, raw_derivative, observation)
                continue
            key = derivative_artifact_key(spec.asset_type, owner_name, derivative_name)
            uploaded_basis = self._uploaded_sheet_basis(
                spec.asset_type,
                derivative_resource_type(spec.asset_type),
                derivative_artifact_id(owner_name, derivative_name),
                artifact_path,
            )
            if uploaded_basis is not None:
                self._add_if_present(key, artifact_path, uploaded_basis)
                self._plan_views(spec, owner_name, derivative_name, raw_derivative, observation)
                continue
            self._plan_generated_image(
                key,
                artifact_path,
                lambda derivative_name=derivative_name: derivative_sheet_input(
                    project,
                    asset_type=spec.asset_type,
                    owner=owner_name,
                    derivative=derivative_name,
                    observation=observation,
                ),
                label="derivative sheet",
            )
            self._plan_views(spec, owner_name, derivative_name, raw_derivative, observation)

    def _plan_generated_image(
        self,
        key: ArtifactKey,
        artifact_path: str,
        generation_input: Callable[[], ImageGenerationInput[Any]],
        *,
        label: str,
    ) -> None:
        """按生成输入投影期望依据，缺口记为缺席；结构损坏时不登记、进迁移报告。

        schema < 18 的口径下有缺口即不登记、进迁移报告。
        """

        try:
            assembled = generation_input()
            refusal = assembled.refusal
            if refusal is not None and not self._records_gaps:
                self._skip(key, artifact_path, refusal_reason(refusal))
                if self.allow_stale_formal_targets:
                    observed = self.observe(self._pending_source(artifact_path))
                    if observed.blocker is None and observed.present:
                        self._record_formal_path(key, self._canonical_target(artifact_path, observed.artifact_path))
                return
            basis = assembled.expected_basis()
            if key.kind is ArtifactKind.ASSET_SHEET and assembled.canvas_ratio != "16:9":
                registered = PlannerInputObservation(self).registered(key)
                if registered and registered.basis_digest != basis.digest:
                    # Match only an exact pre-portrait basis. Other changed inputs stay stale.
                    if isinstance(assembled, DerivativeSheetInput) and len(assembled.references) > 1:
                        # A single-reference model never consumed the optional face anchor.
                        primary_only = assembled.expected_basis(max_reference_images=1)
                        if registered.basis_digest == primary_only.digest:
                            basis = primary_only
                    legacy = replace(assembled, canvas_ratio="16:9").expected_basis(max_reference_images=1)
                    if registered.basis_digest == legacy.digest:
                        basis = legacy
        except (OSError, TypeError, ValueError) as exc:
            self._skip(key, artifact_path, f"invalid {label} generation input: {exc}")
            return
        self._add_if_present(key, artifact_path, basis)

    def _plan_structured_content(self) -> None:
        if "structured-content" in self._planned:
            return
        try:
            script_basis = build_episode_script_basis(project=self.project)
        except TypeError, ValueError:
            script_basis = None
        if script_basis is not None:
            for episode in self.episodes:
                self._add_if_present(
                    ArtifactKey.episode_script(episode.episode),
                    episode.script_file,
                    script_basis,
                )
        self._planned.add("structured-content")

    def _plan_storyboards(self, target: str | None = None) -> None:
        if "storyboards" in self._planned:
            return
        if self.project.get("generation_mode") != "storyboard":
            self._planned.add("storyboards")
            return
        style = self.project.get("style", "")
        style_description = self.project.get("style_description", "")
        if not isinstance(style, str) or not isinstance(style_description, str):
            raise ValueError("project storyboard style and style description must be strings")
        observation = PlannerInputObservation(self)
        if self.runtime is not None and self.runtime.catalog is None:
            self.runtime.catalog = build_reference_catalog(self.project)
        catalog = self.runtime.catalog if self.runtime is not None else build_reference_catalog(self.project)
        raw_histories = self._load_versions(
            [("storyboards", target)] if target is not None else self._episode_resources(("storyboards",)),
            selected_only=True,
        ).get("storyboards")
        storyboard_histories: Mapping[str, Any] = raw_histories if isinstance(raw_histories, Mapping) else {}
        for episode in self.episodes:
            storyboard_items, id_field, *_ = get_storyboard_items(episode.script)
            if target is not None:
                storyboard_items = [episode.by_id[target]] if storyboard_items and target in episode.by_id else []
            for item in storyboard_items:
                resource_id = str(item[id_field])
                assets = item.get("generated_assets")
                if not isinstance(assets, Mapping) or item.get("needs_replan") is True:
                    continue
                artifact_path = assets.get("storyboard_image")
                if not isinstance(artifact_path, str) or not artifact_path:
                    continue
                key = ArtifactKey.episode_storyboard(episode.episode, resource_id)
                history = storyboard_histories.get(resource_id)
                uploaded = self._selected_upload_digest(history, "storyboards", artifact_path)
                if uploaded is not None:
                    self._add_if_present(key, artifact_path, build_uploaded_storyboard_basis(content_digest=uploaded))
                    continue
                membership = selected_storyboard_grid_membership(history, resource_id, artifact_path)
                if membership is not None:
                    grid_members = self._grid_members_by_resource(
                        episode.episode, membership.grid_id if target is not None else None
                    )
                    grid_target = grid_members.get((membership.grid_id, membership.cell_index, resource_id))
                    if grid_target is not None:
                        key, basis = grid_target
                        self._add_if_present(key, artifact_path, basis)
                    elif membership.grid_id in self._unreadable_grid_ids:
                        self._skip(key, artifact_path, "grid record of this storyboard cannot be read")
                    continue
                self._plan_generated_image(
                    key,
                    artifact_path,
                    lambda episode=episode, resource_id=resource_id: storyboard_image_input(
                        self.project,
                        episode.script,
                        resource_id=resource_id,
                        observation=observation,
                        catalog=catalog,
                        item_index=episode.positions[resource_id],
                    ),
                    label="storyboard",
                )
        if target is None:
            self._planned.add("storyboards")

    def _grid_episode(self, grid: GridGeneration) -> EpisodeScriptInputs | None:
        return next(
            (
                candidate
                for candidate in self.episodes
                if candidate.episode == grid.episode
                and candidate.script_file == normalize_script_binding(grid.script_file)
            ),
            None,
        )

    def _plan_grids(self, grid_id: str | None = None) -> None:
        if "grids" in self._planned:
            return
        for grid in self.load_grid_records(grid_id):
            episode = self._grid_episode(grid)
            if (
                episode is None
                or (grid.status != "completed" and not self.allow_stale_formal_targets)
                or not grid.grid_image_path
            ):
                continue
            if grid.grid_image_path != resource_relative_path("grids", grid.id):
                continue
            members = self._grid_visual_members(grid, episode)
            grid_references = self._grid_references(grid)
            if members is None or grid_references is None:
                continue
            references, gaps = grid_references
            member_ratio = grid.video_aspect_ratio or self.project.get("aspect_ratio") or "9:16"
            if not isinstance(member_ratio, str):
                continue
            try:
                basis = build_grid_composite_visual_basis(
                    group_id=grid.id,
                    members=members,
                    rows=grid.rows,
                    columns=grid.cols,
                    style=str(self.project.get("style") or ""),
                    style_description=project_basis_style_description(self.project),
                    grid_aspect_ratio=grid_aspect_ratio_for(grid.rows, grid.cols, member_ratio),
                    references=references,
                    absent=gaps,
                    asset_names=project_basis_records_asset_names(self.project),
                )
            except OSError, TypeError, ValueError:
                continue
            self._add_if_present(ArtifactKey.episode_grid(grid.episode, grid.id), grid.grid_image_path, basis)
        if grid_id is None:
            self._planned.add("grids")

    def _grid_members_by_resource(
        self,
        episode_number: int,
        grid_id: str | None = None,
    ) -> dict[tuple[str, int, str], tuple[ArtifactKey, ArtifactBasis]]:
        cache_key = episode_number, grid_id
        if cache_key in self._grid_members:
            return self._grid_members[cache_key]
        result: dict[tuple[str, int, str], tuple[ArtifactKey, ArtifactBasis]] = {}
        for grid in self.load_grid_records(grid_id):
            if grid.episode != episode_number or not grid.split_at or not grid.grid_image_path:
                continue
            episode = self._grid_episode(grid)
            if episode is None:
                continue
            members = self._grid_visual_members(grid, episode)
            grid_references = self._grid_references(grid)
            composite_path = self._safe_present_path(grid.grid_image_path)
            if members is None or grid_references is None or composite_path is None:
                continue
            references, gaps = grid_references
            member_ratio = grid.video_aspect_ratio or self.project.get("aspect_ratio") or "9:16"
            if not isinstance(member_ratio, str):
                continue
            by_id = episode.by_id
            for frame in grid.frame_chain:
                resource_id = frame.next_scene_id
                if frame.frame_type not in {"first", "transition"} or not resource_id or frame.index >= len(members):
                    continue
                item = by_id.get(resource_id)
                if item is None or item.get("needs_replan") is True:
                    continue
                try:
                    composite_digest = self._track_dependency_digest(composite_path)
                    basis = build_grid_member_storyboard_visual_basis(
                        group_id=grid.id,
                        members=members,
                        cell_index=frame.index,
                        composite_image=composite_path,
                        rows=grid.rows,
                        columns=grid.cols,
                        style=str(self.project.get("style") or ""),
                        style_description=project_basis_style_description(self.project),
                        member_aspect_ratio=member_ratio,
                        references=references,
                        source_composite_digest=composite_digest,
                        absent=gaps,
                        asset_names=project_basis_records_asset_names(self.project),
                    )
                except OSError, TypeError, ValueError:
                    continue
                result[grid.id, frame.index, resource_id] = (
                    ArtifactKey.episode_storyboard(grid.episode, resource_id),
                    basis,
                )
        self._grid_members[cache_key] = result
        return result

    def _grid_visual_members(
        self,
        grid: GridGeneration,
        episode: EpisodeScriptInputs,
    ) -> tuple[GridStoryboardVisual, ...] | None:
        by_id = episode.by_id
        if len(set(grid.scene_ids)) != len(grid.scene_ids):
            return None
        members: list[GridStoryboardVisual] = []
        for resource_id in grid.scene_ids:
            item = by_id.get(resource_id)
            if item is None:
                return None
            try:
                members.append(
                    GridStoryboardVisual(
                        resource_id=resource_id,
                        image_prompt=item.get("image_prompt"),
                    )
                )
            except TypeError, ValueError:
                return None
        return tuple(members)

    def _grid_references(self, grid: GridGeneration) -> tuple[tuple[VisualReference, ...], tuple[InputGap, ...]] | None:
        """宫格记录冻结的参考图与读不到的那几张；读不到的记为缺口（schema < 18 时整张宫格不投影）。"""

        references: list[VisualReference] = []
        gaps: list[InputGap] = []
        for raw in grid.reference_images or []:
            path = self._safe_present_path(raw.path)
            if path is None:
                if not self._records_gaps:
                    return None
                gaps.append(InputGap(SHEET_MISSING_CODE, raw.ref_type, raw.name))
                continue
            try:
                references.append(
                    self._visual_reference(
                        path=path,
                        role="asset_sheet",
                        logical_type=raw.ref_type,
                        logical_id=raw.name,
                        kind=raw.kind,
                    )
                )
            except TypeError, ValueError:
                return None
        return tuple(references), tuple(gaps)

    def load_grid_records(self, grid_id: str | None = None) -> tuple[GridGeneration, ...]:
        if grid_id is not None:
            filename = f"{grid_id}.json"
            if not GRID_RECORD_RE.fullmatch(filename):
                return ()
            rel = f"grids/{filename}"
            observation = self.observe(rel)
            if observation.blocker is not None:
                raise ArtifactManifestError(observation.blocker.detail)
            return (self._load_grid_record(self.project_dir / rel, rel),) if observation.present else ()
        cached = getattr(self, "_grids", None)
        if cached is not None:
            return cast(tuple[GridGeneration, ...], cached)
        grids_dir = self.project_dir / "grids"
        loaded: list[GridGeneration] = []
        self.grid_records = control_file_names(grids_dir)
        for filename in sorted(self.grid_records):
            path = grids_dir / filename
            rel = path.relative_to(self.project_dir).as_posix()
            try:
                observation = self.observe(rel)
                blocker = observation.blocker
                if self._activation_mode and blocker is not None and blocker.code == "artifact_unreadable":
                    raise ValueError(blocker.detail)
                loaded.append(self._load_grid_record(path, rel))
            except ValueError:
                if not self._activation_mode:
                    raise
                grid_id = path.name.removesuffix(".json")
                self._unreadable_grid_ids.add(grid_id)
                self.skipped.append(
                    MigrationSkippedArtifact(
                        kind=ArtifactKind.EPISODE_GRID.value,
                        resource_id=grid_id,
                        artifact_path=rel,
                        reason=f"grid record {rel} cannot be read",
                        category="unreadable",
                    )
                )
        result = tuple(loaded)
        self._grids = result
        return result

    def _load_grid_record(self, path: Path, rel: str) -> GridGeneration:
        raw = self._read_dependency(rel, "grid record")
        parsed = self._parse_json(raw, f"grid record {rel}")
        if not isinstance(parsed, dict):
            raise ValueError(f"grid record {rel} must contain an object")
        try:
            grid = GridGeneration.from_dict(parsed)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"grid record {rel} is malformed") from exc
        if f"{grid.id}.json" != path.name:
            raise ValueError(f"grid record {rel} does not match its filename")
        return grid

    @staticmethod
    def _items_for(episode: EpisodeScriptInputs, target: str | None) -> Sequence[dict[str, Any]]:
        if target is None:
            return episode.items
        item = episode.by_id.get(target)
        return (item,) if item is not None else ()
