"""入队与执行时按同一份原稿口径辨别重提。"""

from collections.abc import Mapping
from contextlib import ExitStack
from pathlib import Path
from types import TracebackType
from typing import Any

from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifestEntry,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.generation_input import (
    ObservedFile,
    asset_sheet_input,
    asset_view_input,
    derivative_sheet_input,
    grid_references,
    project_input_observation,
    storyboard_image_input,
)
from lib.artifacts.media_artifact_currency import (
    VideoBasisComponents,
    VideoExecutionShape,
    project_video_basis_components,
)
from lib.artifacts.visual_artifact_provenance import (
    GridStoryboardVisual,
    build_grid_composite_visual_basis,
    project_basis_records_asset_names,
    project_basis_style_description,
)
from lib.material.work_files import material_file_digest
from lib.project.asset_derivatives import (
    DERIVATIVE_ASSET_TYPES,
    DERIVATIVE_TASK_TYPES,
    derivative_asset_type_for_task,
    derivative_resource_type,
    derivative_task_type,
    split_derivative_artifact_id,
)
from lib.project.asset_types import ASSET_SPECS, normalize_asset_bucket
from lib.project.asset_views import VIEW_TASK_TYPES, AssetViewTarget
from lib.project.project_manager import ProjectManager, get_project_manager
from lib.project.project_schema import project_schema_is_current
from lib.project.resource_paths import resource_relative_path
from lib.script.reference_video.reference_assets import (
    FilesystemReferenceAssets,
    MemoizedReferenceAssets,
    ReferenceAssetAvailability,
    ReferenceExpansionCache,
    resolve_reference_assets,
)
from lib.script.script_editor import resolve_items
from lib.script.shot_models import resolve_grid_spec
from lib.speech.character_voice import character_voice_binding
from lib.speech.narration_delivery import build_narration_audio_basis
from lib.speech.speech_composition import admit_script_unit

_RESOURCES = {
    **{name: spec.bucket_key for name, spec in ASSET_SPECS.items()},
    **{derivative_task_type(t): derivative_resource_type(t) for t in DERIVATIVE_ASSET_TYPES},
    **dict.fromkeys(VIEW_TASK_TYPES, "character_views"),
    "storyboard": "storyboards",
    "grid": "grids",
    "tts": "audio",
    "video": "videos",
    "reference_video": "reference_videos",
}


def request_input(
    projects: ProjectManager | None,
    project_name: str,
    task_type: str,
    resource_id: str,
    script_file: str | None,
    payload: dict[str, Any],
) -> tuple[str | None, bool]:
    """返回内容摘要和实际装配是否含参考图。"""
    editing = task_type == "image_edit"
    resource = _RESOURCES.get(str(payload.get("resource_type")) if editing else task_type)
    if not resource:
        return None, False
    projects = projects or get_project_manager()
    path = projects.get_project_path(project_name)
    if not (path / "project.json").is_file():
        return None, False
    if task_type in ("video", "reference_video") and payload.get("video_operation") == "draft_upgrade":
        source_anchor = payload.get("source_content_version_id") or payload.get("source_version")
        target_res = str(payload.get("target_resolution") or "").strip().lower()
        return f"draft_upgrade:{source_anchor}:{target_res}", False
    if editing:
        image = path / resource_relative_path(resource, resource_id)
        try:
            return material_file_digest(image), True
        except FileNotFoundError:
            return None, True
    if task_type == "storyboard" and script_file:
        script = projects.load_script(project_name, script_file)
        image_input = storyboard_image_input(
            projects.load_project(project_name),
            script,
            resource_id=resource_id,
            observation=project_input_observation(path),
        )
    elif task_type in VIEW_TASK_TYPES:
        image_input = asset_view_input(
            projects.load_project(project_name),
            target=AssetViewTarget.from_resource("character_views", resource_id),
            observation=project_input_observation(path),
        )
    elif task_type in ASSET_SPECS:
        image_input = asset_sheet_input(
            projects.load_project(project_name),
            asset_type=task_type,
            name=resource_id,
            observation=project_input_observation(path),
        )
    elif asset_type := derivative_asset_type_for_task(task_type):
        owner, derivative = split_derivative_artifact_id(resource_id)
        image_input = derivative_sheet_input(
            projects.load_project(project_name),
            asset_type=asset_type,
            owner=owner,
            derivative=derivative,
            observation=project_input_observation(path),
        )
    else:
        image_input = None
    if image_input is not None:
        pending_shot = any(gap.code == "shot_reference_image_missing" for gap in image_input.gaps)
        return image_input.expected_basis().digest, bool(image_input.references) or pending_shot
    if not script_file:
        return None, False
    # 首次生成时没有历史版本。直接投影本次请求的画面、发声和编排时长。
    script = projects.load_script(project_name, script_file)
    project = projects.load_project(project_name)
    items, id_field, kind = resolve_items(script)
    by_id = {row[id_field]: row for row in items}
    if task_type == "grid":
        ids = payload["scene_ids"]
        refs = grid_references(project, script, member_ids=ids, observation=project_input_observation(path))
        basis = build_grid_composite_visual_basis(
            group_id=resource_id,
            members=[GridStoryboardVisual.from_item(key, by_id[key]) for key in ids],
            rows=payload["rows"],
            columns=payload["cols"],
            grid_aspect_ratio=payload["grid_aspect_ratio"],
            style=str(project.get("style") or ""),
            style_description=project_basis_style_description(project),
            references=[ref.visual for ref in refs.references],
            absent=refs.gaps,
            asset_names=project_basis_records_asset_names(project),
        )
        return basis.digest, bool(refs.references)
    item = by_id[resource_id]
    if task_type == "tts":
        return build_narration_audio_basis(admit_script_unit(kind, item).preparation).digest, False
    return video_request_basis(path, project, item, kind, resource_id), False


def video_request_basis(
    path: Path,
    project: dict,
    item: dict,
    kind: str,
    resource_id: str,
    *,
    expansion: ReferenceExpansionCache | None = None,
    availability: ReferenceAssetAvailability | None = None,
    speakers: tuple[str, ...] | None = None,
    audio_binding: bool | None = None,
) -> str:
    return (
        video_request_components(
            path,
            project,
            item,
            kind,
            resource_id,
            expansion=expansion,
            availability=availability,
            speakers=speakers,
            audio_binding=audio_binding,
        )
        .compose()
        .digest
    )


def video_request_components(
    path: Path,
    project: dict,
    item: dict,
    kind: str,
    resource_id: str,
    *,
    expansion: ReferenceExpansionCache | None = None,
    availability: ReferenceAssetAvailability | None = None,
    speakers: tuple[str, ...] | None = None,
    audio_binding: bool | None = None,
) -> VideoBasisComponents:
    """按读取的原稿比较计划时长、音色和完整引用，供应商的档位和裁剪只影响实发请求。"""
    resolved_speakers = tuple(normalize_asset_bucket(project.get("characters"))) if speakers is None else speakers
    audio = character_voice_binding(project) == "reference_audio" if audio_binding is None else audio_binding
    # 分镜即使开启参考音频，镜头模型不兼容或缺样音时也会使用声音描述。
    shape = VideoExecutionShape(
        voice_style_speakers=() if audio and kind == "video_units" else resolved_speakers,
        reference_audio_speakers=resolved_speakers if audio else (),
        reference_image_limit=None,
        duration_tiers=(),
    )
    return project_video_basis_components(
        project_path=path,
        project=project,
        item=item,
        skeleton_kind=kind,
        resource_type="reference_videos" if kind == "video_units" else "videos",
        resource_id=resource_id,
        shape=shape,
        record_gaps=True,
        expansion=expansion,
        availability=availability,
    )


class _BatchInputObservation:
    """批次入队期间共用的只读输入观测：清单读一次，路径在场检查按相对路径记忆。"""

    def __init__(self, project_dir: Path, adapter: ProjectArtifactManifestAdapter) -> None:
        self.project_dir = project_dir
        self._adapter = adapter
        self._entries: Mapping[ArtifactKey, ArtifactManifestEntry] | None = None
        self._observed: dict[str, ObservedFile | None] = {}

    def observe(self, artifact_path: str) -> ObservedFile | None:
        if artifact_path in self._observed:
            return self._observed[artifact_path]
        observation = self._adapter.inspect_artifact(artifact_path)
        if observation.blocker is not None or not observation.present:
            result: ObservedFile | None = None
        else:
            result = ObservedFile(
                artifact_path=observation.artifact_path,
                path=self.project_dir.joinpath(*Path(observation.artifact_path).parts),
            )
        self._observed[artifact_path] = result
        return result

    def registered(self, key: ArtifactKey) -> ArtifactManifestEntry | None:
        if self._entries is None:
            self._entries = self._adapter.snapshot_entries()
        return self._entries.get(key)


class BatchRequestInputContext:
    """一次批量入队共用的项目、剧本、引用目录与资产可用性缓存（在单个工作线程内使用）。"""

    def __init__(self, projects: ProjectManager | None, project_name: str) -> None:
        self._projects = projects or get_project_manager()
        self._project_name = project_name
        self._stack = ExitStack()
        try:
            self.path: Path | None = self._projects.get_project_path(project_name)
        except FileNotFoundError:
            self.path = None
        self.has_project = self.path is not None and (self.path / "project.json").is_file()
        self._project: dict[str, Any] | None = None
        self._scripts: dict[
            str, tuple[dict[str, Any], list[dict[str, Any]], str, str, dict[str, tuple[int, dict[str, Any]]]]
        ] = {}
        self._observation: _BatchInputObservation | None = None
        self._expansion: ReferenceExpansionCache | None = None
        self._fs_assets: MemoizedReferenceAssets | None = None
        self._current_assets: MemoizedReferenceAssets | None = None
        self._current_assets_unavailable = False
        self._speakers: tuple[str, ...] | None = None
        self._audio_binding: bool | None = None
        self._style_description: str | None = None

    def __enter__(self) -> BatchRequestInputContext:
        if self.has_project and self.path is not None:
            self._project = self._projects.load_project(self._project_name)
            resolved_dir = self.path.resolve(strict=True)
            adapter = ProjectArtifactManifestAdapter(resolved_dir)
            self._stack.enter_context(adapter.batch_inspect())
            self._observation = _BatchInputObservation(resolved_dir, adapter)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stack.close()

    @property
    def project(self) -> dict[str, Any] | None:
        return self._project

    def _get_script(
        self, script_file: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], str, str, dict[str, tuple[int, dict[str, Any]]]]:
        cached = self._scripts.get(script_file)
        if cached is not None:
            return cached
        script = self._projects.load_script(self._project_name, script_file)
        items, id_field, kind = resolve_items(script)
        by_id: dict[str, tuple[int, dict[str, Any]]] = {}
        for idx, row in enumerate(items):
            if isinstance(row, dict) and (rid := row.get(id_field)) is not None:
                by_id[str(rid)] = (idx, row)
        entry = (script, items, id_field, kind, by_id)
        self._scripts[script_file] = entry
        return entry

    def _get_expansion(self) -> ReferenceExpansionCache:
        assert self._project is not None
        assert self.path is not None
        if self._expansion is None:
            self._expansion = ReferenceExpansionCache(self._project, self.path)
        return self._expansion

    def _get_fs_assets(self) -> MemoizedReferenceAssets:
        assert self.path is not None
        if self._fs_assets is None:
            self._fs_assets = MemoizedReferenceAssets(FilesystemReferenceAssets(self.path))
        return self._fs_assets

    def _get_current_assets(self) -> MemoizedReferenceAssets | None:
        if self._current_assets is not None:
            return self._current_assets
        if (
            self._current_assets_unavailable
            or self._project is None
            or self.path is None
            or not project_schema_is_current(self._project)
        ):
            self._current_assets_unavailable = True
            return None
        from lib.artifacts.artifact_currency import active_artifact_currency_resolver
        from lib.script.reference_video.artifact_selection import CurrentReferenceAssets

        try:
            resolver = active_artifact_currency_resolver(self.path, self._project)
            self._stack.enter_context(resolver.batch_inspect())
            self._current_assets = MemoizedReferenceAssets(
                CurrentReferenceAssets(self.path, self._project, resolver=resolver)
            )
            return self._current_assets
        except Exception:
            self._current_assets_unavailable = True
            return None

    def request_input(
        self,
        task_type: str,
        resource_id: str,
        script_file: str | None,
        payload: dict[str, Any],
    ) -> tuple[str | None, bool]:
        editing = task_type == "image_edit"
        resource = _RESOURCES.get(str(payload.get("resource_type")) if editing else task_type)
        if not resource or not self.has_project or self._project is None or self.path is None:
            return None, False
        if task_type in ("video", "reference_video") and payload.get("video_operation") == "draft_upgrade":
            source_anchor = payload.get("source_content_version_id") or payload.get("source_version")
            target_res = str(payload.get("target_resolution") or "").strip().lower()
            return f"draft_upgrade:{source_anchor}:{target_res}", False
        if editing:
            image = self.path / resource_relative_path(resource, resource_id)
            try:
                return material_file_digest(image), True
            except FileNotFoundError:
                return None, True
        assert self._observation is not None
        project = self._project
        if task_type == "storyboard" and script_file:
            script, _items, _id_field, _kind, by_id = self._get_script(script_file)
            located = by_id.get(resource_id)
            image_input = storyboard_image_input(
                project,
                script,
                resource_id=resource_id,
                observation=self._observation,
                item_index=located[0] if located is not None else None,
                catalog=self._get_expansion().catalog,
            )
        elif task_type in VIEW_TASK_TYPES:
            image_input = asset_view_input(
                project,
                target=AssetViewTarget.from_resource("character_views", resource_id),
                observation=self._observation,
            )
        elif task_type in ASSET_SPECS:
            image_input = asset_sheet_input(
                project,
                asset_type=task_type,
                name=resource_id,
                observation=self._observation,
            )
        elif asset_type := derivative_asset_type_for_task(task_type):
            owner, derivative = split_derivative_artifact_id(resource_id)
            image_input = derivative_sheet_input(
                project,
                asset_type=asset_type,
                owner=owner,
                derivative=derivative,
                observation=self._observation,
            )
        else:
            image_input = None
        if image_input is not None:
            pending_shot = any(gap.code == "shot_reference_image_missing" for gap in image_input.gaps)
            return image_input.expected_basis().digest, bool(image_input.references) or pending_shot
        if not script_file:
            return None, False
        script, _items, _id_field, kind, by_id = self._get_script(script_file)
        if task_type == "grid":
            ids = payload["scene_ids"]
            refs = grid_references(project, script, member_ids=ids, observation=self._observation)
            if self._style_description is None:
                self._style_description = project_basis_style_description(project)
            basis = build_grid_composite_visual_basis(
                group_id=resource_id,
                members=[GridStoryboardVisual.from_item(key, by_id[key][1]) for key in ids],
                rows=payload["rows"],
                columns=payload["cols"],
                grid_aspect_ratio=payload["grid_aspect_ratio"],
                style=str(project.get("style") or ""),
                style_description=self._style_description,
                references=[ref.visual for ref in refs.references],
                absent=refs.gaps,
                asset_names=project_basis_records_asset_names(project),
            )
            return basis.digest, bool(refs.references)
        item = by_id[resource_id][1]
        if task_type == "tts":
            return build_narration_audio_basis(admit_script_unit(kind, item).preparation).digest, False
        if self._speakers is None:
            self._speakers = tuple(normalize_asset_bucket(project.get("characters")))
        if self._audio_binding is None:
            self._audio_binding = character_voice_binding(project) == "reference_audio"
        expansion = self._get_expansion() if kind == "video_units" else None
        availability: ReferenceAssetAvailability | None = None
        if expansion is not None:
            resolved = resolve_reference_assets(project, self.path, item, expansion=expansion)
            if any(asset.fallback_path is not None for asset in resolved):
                availability = self._get_current_assets()
            else:
                availability = self._get_fs_assets()
        return (
            video_request_basis(
                self.path,
                project,
                item,
                kind,
                resource_id,
                expansion=expansion,
                availability=availability,
                speakers=self._speakers,
                audio_binding=self._audio_binding,
            ),
            False,
        )

    def load_queued_task_project(
        self,
        *,
        task_type: str,
        script_file: str | None,
        resource_id: str | None,
        payload: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if not self.has_project or self._project is None:
            return None
        from lib.generation.spec import asset_settings, request_settings, resolve_target_settings

        project = self._project
        options = (payload or {}).get("generation_options", {})
        if resource_id and (
            task_type in ASSET_SPECS or task_type in DERIVATIVE_TASK_TYPES or task_type in VIEW_TASK_TYPES
        ):
            return request_settings(asset_settings(project, task_type, resource_id), options)
        if not script_file or not resource_id or task_type not in ("storyboard", "grid", "video", "reference_video"):
            return request_settings(project, options)
        script, _items, _id_field, _kind, by_id = self._get_script(script_file)
        if task_type == "grid":
            ids = (payload or {}).get("scene_ids")
            return request_settings(resolve_grid_spec(project, script, ids) if ids else project, options)
        located = by_id.get(resource_id)
        item = located[1] if located is not None else None
        return request_settings(resolve_target_settings(project, item) if item is not None else project, options)

    def reference_video_hydrated_bucket(self, script_file: str | None, resource_id: str | None) -> str | None:
        """Compute hydrated r2v/i2v bucket for a reference_video unit using cached assets."""
        if not self.has_project or self._project is None or self.path is None or not script_file or not resource_id:
            return None
        current_assets = self._get_current_assets()
        if current_assets is None:
            return None
        try:
            _script, _items, _id_field, kind, by_id = self._get_script(script_file)
            if kind != "video_units":
                return None
            located = by_id.get(resource_id)
            if located is None:
                return None
            unit = located[1]
            expansion = self._get_expansion()
            resolved = resolve_reference_assets(self._project, self.path, unit, expansion=expansion)
            from lib.script.reference_video.request_projection import hydrate_unit_references

            hydration = hydrate_unit_references(
                self._project, unit, resolved, current_assets, catalog=expansion.catalog
            )
            return hydration.hydrated_generation_type
        except Exception:
            return None
