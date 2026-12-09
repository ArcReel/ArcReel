"""资产设定图、结构化脚本规划、分镜图与宫格图目标态规划。"""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactKind,
    ArtifactManifestError,
)
from lib.artifacts.artifact_provenance import (
    build_ad_episode_script_basis,
    build_episode_script_basis,
    build_script_plan_basis,
    decode_script_plan_source,
)
from lib.artifacts.generation_input import (
    ImageGenerationInput,
    asset_sheet_input,
    derivative_sheet_input,
    storyboard_image_input,
)
from lib.artifacts.input_gap import InputGap
from lib.artifacts.planner_context import (
    _GRID_RECORD_RE,
    EpisodeScriptInputs,
    PlannerBase,
    _EpisodeBinding,
    _PlannerInputObservation,
    _refusal_reason,
    _same_present_file,
    control_file_names,
    normalize_script_binding,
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
    visual_file_digest,
)
from lib.episode.episode_paths import episode_source_relpath
from lib.episode.episode_sources import SOURCE_ORIGIN_FIELD, SourceOrigin, episode_entry, episode_source_origin
from lib.project.asset_derivatives import (
    DERIVATIVE_ASSET_TYPE,
    derivative_artifact_id,
    derivative_artifact_key,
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
from lib.project.project_migration_report import MigrationSkippedArtifact
from lib.project.resource_paths import CHARACTER_DERIVATIVE_RESOURCE_TYPE, resource_relative_path
from lib.references.reference_admission import SHEET_MISSING_CODE
from lib.references.reference_catalog import build_reference_catalog
from lib.script import script_review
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
        observation = _PlannerInputObservation(self)
        for asset_type, spec in ASSET_SPECS.items():
            bucket = self.project.get(spec.bucket_key, {})
            if not isinstance(bucket, Mapping):
                raise ValueError(f"project asset bucket {spec.bucket_key} must be an object")
            normalized_names: set[str] = set()
            for raw_name, raw_entry in bucket.items():
                if not isinstance(raw_name, str) or not isinstance(raw_entry, Mapping):
                    raise ValueError(f"project asset bucket {spec.bucket_key} is malformed")
                name = asset_name_comparison_key(raw_name)
                if not name or name in normalized_names:
                    raise ValueError("project asset identities must be unique after normalization")
                normalized_names.add(name)
                self._plan_owner_sheet(asset_type, spec, name, raw_entry, observation, self.project)
                if spec.supports_derivatives:
                    self._plan_asset_derivatives(spec, name, raw_entry, observation, self.project)
        self._planned.add("assets")

    def _plan_asset_key(self, key: ArtifactKey) -> None:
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
        observation = _PlannerInputObservation(self)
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
        observation: _PlannerInputObservation,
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

        bucket = self._load_versions([(resource_type, resource_id)], equivalent=True).get(resource_type)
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
        artifact = self._safe_present_path(self._pending_source(artifact_path))
        snapshot = self._safe_present_path(snapshot_rel)
        if artifact is None or snapshot is None:
            return None
        try:
            if _same_present_file(artifact, snapshot):
                return None
            artifact_digest = visual_file_digest(artifact)
            snapshot_digest = visual_file_digest(snapshot)
        except OSError:
            return None
        self._remember_dependency_digest(artifact, artifact_digest)
        self._remember_dependency_digest(snapshot, snapshot_digest)
        if artifact_digest != snapshot_digest:
            return None
        return artifact_digest

    def _plan_asset_derivatives(
        self,
        spec: AssetSpec,
        owner_name: str,
        entry: Mapping[str, Any],
        observation: _PlannerInputObservation,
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
            if not derivative_name or not isinstance(artifact_path, str) or not artifact_path:
                continue
            key = derivative_artifact_key(owner_name, derivative_name)
            uploaded_basis = self._uploaded_sheet_basis(
                DERIVATIVE_ASSET_TYPE,
                CHARACTER_DERIVATIVE_RESOURCE_TYPE,
                derivative_artifact_id(owner_name, derivative_name),
                artifact_path,
            )
            if uploaded_basis is not None:
                self._add_if_present(key, artifact_path, uploaded_basis)
                continue
            self._plan_generated_image(
                key,
                artifact_path,
                lambda derivative_name=derivative_name: derivative_sheet_input(
                    project, owner=owner_name, derivative=derivative_name, observation=observation
                ),
                label="derivative sheet",
            )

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
                self._skip(key, artifact_path, _refusal_reason(refusal))
                if self.allow_stale_formal_targets:
                    observed = self.observe(self._pending_source(artifact_path))
                    if observed.blocker is None and observed.present:
                        self._record_formal_path(key, self._canonical_target(artifact_path, observed.artifact_path))
                return
            basis = assembled.expected_basis()
        except (OSError, TypeError, ValueError) as exc:
            self._skip(key, artifact_path, f"invalid {label} generation input: {exc}")
            return
        self._add_if_present(key, artifact_path, basis)

    def _plan_structured_content(self) -> None:
        if "structured-content" in self._planned:
            return
        if self.project.get("content_mode") == "ad":
            for episode in self.episodes:
                try:
                    script_basis = build_ad_episode_script_basis(episode.episode, project=self.project)
                except TypeError, ValueError:
                    continue
                self._add_if_present(
                    ArtifactKey.episode_script(episode.episode),
                    episode.script_file,
                    script_basis,
                )
            self._planned.add("structured-content")
            return
        if self.project.get("content_mode") not in {"narration", "drama"}:
            self._planned.add("structured-content")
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

    def _plan_script_plans(self) -> None:
        for binding in self.bindings:
            if self.episode_scope is None or binding.episode == self.episode_scope:
                self._plan_one_script_plan(binding)

    def _plan_one_script_plan(self, binding: _EpisodeBinding) -> None:
        if self.project.get("content_mode") not in {"narration", "drama"}:
            return
        script_plan_path = script_review.script_plan_path(self.project_dir, self.project, binding.episode)
        if script_plan_path is None:
            return
        script_plan_rel = script_plan_path.relative_to(self.project_dir).as_posix()
        observation = self.observe(self._pending_source(script_plan_rel))
        script_plan_key = ArtifactKey.episode_script_plan(binding.episode)
        if observation.blocker is not None and self._activation_mode:
            self._skip_blocked(script_plan_key, script_plan_rel, observation.blocker)
            return
        if observation.blocker is not None or not observation.present:
            return
        try:
            script_plan_raw = self._read_dependency(script_plan_rel, "formal script_plan")
            self._parse_json(script_plan_raw, f"formal script_plan {script_plan_rel}")
        except ValueError:
            if not self._activation_mode:
                raise
            self._skip(script_plan_key, script_plan_rel, "script_plan draft cannot be read", category="unreadable")
            return
        entry = episode_entry(self.project, binding.episode)
        if entry is not None and SOURCE_ORIGIN_FIELD in entry and episode_source_origin(entry) is SourceOrigin.NONE:
            return
        source_rel = episode_source_relpath(binding.episode)
        source_observation = self.observe(source_rel)
        if source_observation.blocker is None and source_observation.present:
            source_raw = self._read_dependency(source_rel, "episode source")
            try:
                source_content = decode_script_plan_source(source_raw)
            except UnicodeDecodeError as exc:
                if not self._activation_mode:
                    raise ValueError(f"episode source {source_rel} is not UTF-8") from exc
                self._skip(script_plan_key, script_plan_rel, f"episode source {source_rel} is not UTF-8")
                return
            try:
                script_plan_basis = build_script_plan_basis(
                    source_content,
                    episode=binding.episode,
                    project=self.project,
                )
            except TypeError, ValueError:
                pass
            else:
                self._add_if_present(script_plan_key, script_plan_rel, script_plan_basis)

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
        observation = _PlannerInputObservation(self)
        if self.runtime is not None and self.runtime.catalog is None:
            self.runtime.catalog = build_reference_catalog(self.project)
        catalog = self.runtime.catalog if self.runtime is not None else build_reference_catalog(self.project)
        raw_histories = self._load_versions(
            [("storyboards", target)] if target is not None else self._episode_resources(("storyboards",))
        ).get("storyboards")
        storyboard_histories: Mapping[str, Any] = raw_histories if isinstance(raw_histories, Mapping) else {}
        for episode in self.episodes:
            storyboard_items, id_field, *_ = get_storyboard_items(episode.script)
            if target is not None:
                storyboard_items = [episode.by_id[target]] if storyboard_items and target in episode.by_id else []
            grid_members = self._grid_members_by_resource(episode.episode) if target is None else {}
            for item in storyboard_items:
                resource_id = str(item[id_field])
                assets = item.get("generated_assets")
                if not isinstance(assets, Mapping) or item.get("needs_replan") is True:
                    continue
                artifact_path = assets.get("storyboard_image")
                if not isinstance(artifact_path, str) or not artifact_path:
                    continue
                key = ArtifactKey.episode_storyboard(episode.episode, resource_id)
                uploaded = self._selected_upload_digest(
                    storyboard_histories.get(resource_id), "storyboards", artifact_path
                )
                if uploaded is not None:
                    self._add_if_present(key, artifact_path, build_uploaded_storyboard_basis(content_digest=uploaded))
                    continue
                if assets.get("grid_id") is not None or assets.get("grid_cell_index") is not None:
                    if target is not None and isinstance(grid_id := assets.get("grid_id"), str):
                        grid_members = self._grid_members_by_resource(episode.episode, grid_id)
                    grid_target = grid_members.get(resource_id)
                    if grid_target is not None:
                        key, basis = grid_target
                        self._add_if_present(key, artifact_path, basis)
                    elif assets.get("grid_id") in self._unreadable_grid_ids:
                        self._skip(key, artifact_path, "grid record of this storyboard cannot be read")
                    continue
                self._plan_generated_image(
                    key,
                    artifact_path,
                    lambda episode=episode, resource_id=resource_id: storyboard_image_input(
                        self.project,
                        episode.script,
                        episode=episode.episode,
                        resource_id=resource_id,
                        observation=observation,
                        catalog=catalog,
                        item_index=episode.positions[resource_id],
                    ),
                    label="storyboard",
                )
        if target is None:
            self._planned.add("storyboards")

    def _plan_grids(self, grid_id: str | None = None) -> None:
        if "grids" in self._planned:
            return
        for grid in self.load_grid_records(grid_id):
            episode = next(
                (
                    candidate
                    for candidate in self.episodes
                    if candidate.episode == grid.episode
                    and candidate.script_file == normalize_script_binding(grid.script_file)
                ),
                None,
            )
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
    ) -> dict[str, tuple[ArtifactKey, ArtifactBasis]]:
        cache_key = episode_number, grid_id
        if cache_key in self._grid_members:
            return self._grid_members[cache_key]
        result: dict[str, tuple[ArtifactKey, ArtifactBasis]] = {}
        for grid in self.load_grid_records(grid_id):
            if grid.episode != episode_number or not grid.split_at or not grid.grid_image_path:
                continue
            episode = next(
                (
                    candidate
                    for candidate in self.episodes
                    if candidate.episode == grid.episode
                    and candidate.script_file == normalize_script_binding(grid.script_file)
                ),
                None,
            )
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
                if item is None:
                    continue
                assets = item.get("generated_assets")
                if (
                    not isinstance(assets, Mapping)
                    or assets.get("grid_id") != grid.id
                    or assets.get("grid_cell_index") != frame.index
                    or item.get("needs_replan") is True
                ):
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
                result[resource_id] = (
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
                        video_prompt=item.get("video_prompt"),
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
                        kind="sheet",
                    )
                )
            except TypeError, ValueError:
                return None
        return tuple(references), tuple(gaps)

    def load_grid_records(self, grid_id: str | None = None) -> tuple[GridGeneration, ...]:
        if grid_id is not None:
            filename = f"{grid_id}.json"
            if not _GRID_RECORD_RE.fullmatch(filename):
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
