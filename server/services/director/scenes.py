"""从正式分集账本解析片场归属。只读不取会创建文件的写锁。"""

import os
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lib.artifacts.video_visual_provenance import resolve_video_aspect_ratio
from lib.director.composition import CompositionMapping, CompositionRef
from lib.director.imports import validate_environment_files
from lib.director.lifecycle import binding_token
from lib.director.scene import DirectorScene, scene_digest
from lib.director.store import DirectorStore, Draft
from lib.episode.episode_paths import episode_script_filename
from lib.infra.api_errors import ApiError, ConflictError, NotFoundError, UnprocessableError
from lib.project.asset_types import asset_name_comparison_key
from lib.project.project_manager import ProjectManager, get_project_manager
from lib.project.script_store import (
    find_episode,
    grid_storyboard_enabled,
    is_episode_number,
    resolve_episode_script_binding,
)
from lib.references.reference_catalog import build_reference_catalog
from lib.script.script_batch_edit import script_revision
from lib.script.script_editor import ScriptEditError
from lib.script.script_skeleton import resolve_script_kind
from lib.script.storyboard_sequence import get_storyboard_items


def _enabled() -> bool:
    return os.getenv("ARCREEL_DIRECTOR_ENABLED", "1").strip() != "0"


def require_enabled() -> None:
    if not _enabled():
        raise ApiError("director_disabled", status_code=403)


class DraftVersion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(ge=0)
    binding_token: str = Field(min_length=1, max_length=128)


class SaveDraft(DraftVersion):
    scene: DirectorScene


class CameraSelection(DraftVersion):
    camera_id: str = Field(min_length=1, max_length=64)


class DirectorState(BaseModel):
    enabled: bool = Field(default_factory=_enabled, exclude_if=lambda value: value)
    aspect_ratio: str
    binding_token: str
    revision: int
    scene: DirectorScene | None
    scene_digest: str | None
    assets: list[str]
    invalid_assets: list[str]
    applied: CompositionRef | None
    script_fingerprint: str


@dataclass(frozen=True)
class Shot:
    project_name: str
    episode: int
    resource_id: str

    @property
    def filename(self) -> str:
        if not is_episode_number(self.episode):
            raise NotFoundError("script_item_not_found", id=self.resource_id)
        return episode_script_filename(self.episode)

    @contextmanager
    def open(self, *, write: bool = False, require_binding: bool = False) -> Generator[BoundScene]:
        pm = get_project_manager()
        try:
            root = pm.get_project_path(self.project_name)
            store = DirectorStore(root, self.episode, self.resource_id)
            if write:
                with pm.locked_project_script_snapshot(self.project_name, self.filename) as (project, script):
                    yield self._resolve(pm, store, project, script, require_binding=True)
            else:
                project = pm.load_project(self.project_name)
                script = pm.load_script_readonly(self.project_name, self.filename)
                yield self._resolve(pm, store, project, script, require_binding=require_binding)
        except FileNotFoundError as exc:
            raise NotFoundError("script_item_not_found", id=self.resource_id) from exc

    def _resolve(
        self, pm: ProjectManager, store: DirectorStore, project: dict, script: dict, *, require_binding: bool
    ) -> BoundScene:
        entry = find_episode(project, self.episode)
        if not entry or not is_episode_number(entry.get("episode")):
            raise NotFoundError("script_item_not_found", id=self.resource_id)
        if (
            not resolve_episode_script_binding(project, self.episode, self.filename, require_indexed=True)
            or not is_episode_number(script.get("episode"))
            or script["episode"] != self.episode
        ):
            if require_binding:
                raise ConflictError("director_conflict")
            raise NotFoundError("script_item_not_found", id=self.resource_id)
        if (
            project.get("generation_mode") != "storyboard"
            or grid_storyboard_enabled(project)
            or project.get("content_mode") not in ("narration", "drama")
            or script.get("content_mode") == "ad"
            or resolve_script_kind(script) not in ("segments", "scenes")
        ):
            raise UnprocessableError("director_unsupported")
        try:
            items, id_field, char_field, *_ = get_storyboard_items(script)
        except ScriptEditError as exc:
            raise UnprocessableError("director_unsupported") from exc
        matches = [item for item in items if isinstance(item, dict) and item.get(id_field) == self.resource_id]
        if not matches:
            raise NotFoundError("script_item_not_found", id=self.resource_id)
        if len(matches) != 1 or not char_field:
            raise ConflictError("director_conflict")
        item = matches[0]
        generated = item.get("generated_assets") or {}
        if not isinstance(generated, dict) or generated.get("grid_id"):
            raise UnprocessableError("director_unsupported")
        token = binding_token(
            self.project_name,
            project,
            self.episode,
            self.filename,
            script,
            id_field,
            self.resource_id,
            store.binding_epoch(),
        )
        names = item.get(char_field, [])
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise UnprocessableError("director_unsupported")
        registered = build_reference_catalog(project).reference_names("character")
        names = list(dict.fromkeys(asset_name_comparison_key(name) for name in names))
        return BoundScene(
            pm,
            store,
            project,
            script,
            item,
            token,
            store.read(token),
            [name for name in names if name in registered],
            [name for name in names if name not in registered],
        )


@dataclass
class BoundScene:
    manager: ProjectManager
    store: DirectorStore
    project: dict[str, Any]
    script: dict[str, Any]
    item: dict[str, Any]
    token: str
    draft: Draft | None
    assets: list[str]
    missing: list[str]

    @property
    def ratio(self) -> str:
        return resolve_video_aspect_ratio(self.project, "storyboards")

    @property
    def applied(self) -> CompositionRef | None:
        if "composition_ref" not in self.item:
            return None
        try:
            return CompositionRef.model_validate(self.item["composition_ref"])
        except ValidationError as exc:
            raise ConflictError("director_snapshot_invalid") from exc

    def invalid_assets(self, scene: DirectorScene | None) -> list[str]:
        invalid = dict.fromkeys(self.missing)
        if scene:
            for obj in scene.objects:
                if obj.asset and (obj.asset.type != "character" or obj.asset.name not in self.assets):
                    invalid[obj.asset.name] = None
        return list(invalid)

    def state(self) -> DirectorState:
        scene = self.draft.scene if self.draft else None
        return DirectorState(
            aspect_ratio=self.ratio,
            binding_token=self.token,
            revision=self.draft.revision if self.draft else 0,
            scene=scene,
            scene_digest=scene_digest(scene) if scene else None,
            assets=self.assets,
            invalid_assets=self.invalid_assets(scene),
            applied=self.applied,
            script_fingerprint=script_revision(self.script),
        )

    def check_version(self, request: DraftVersion) -> None:
        if request.binding_token != self.token or request.expected_revision != (
            self.draft.revision if self.draft else 0
        ):
            raise ConflictError("director_conflict")

    def select(self, request: CameraSelection) -> tuple[Draft, list[CompositionMapping]]:
        self.check_version(request)
        draft = self.draft
        if draft is None or not any(camera.id == request.camera_id for camera in draft.scene.cameras):
            raise UnprocessableError("director_camera_invalid")
        if draft.scene.aspect_ratio != self.ratio:
            raise UnprocessableError("director_image_invalid")
        validate_environment_files(self.store.root, draft.scene.environment)
        if invalid := self.invalid_assets(draft.scene):
            raise UnprocessableError("director_assets_invalid", names=", ".join(invalid))
        actors = [obj for obj in draft.scene.objects if obj.kind == "actor" and not obj.hidden]
        if len({actor.proxy.lower() for actor in actors}) != len(actors):
            raise UnprocessableError("director_proxy_invalid")
        mapping = [
            CompositionMapping(object_id=actor.id, proxy=actor.proxy, name=actor.asset.name)
            for actor in actors
            if actor.asset
        ]
        return draft, mapping


def read_state(shot: Shot) -> DirectorState:
    with shot.open() as bound:
        return bound.state()


def save_draft(shot: Shot, request: SaveDraft) -> DirectorState:
    require_enabled()
    with shot.open(write=True) as bound:
        bound.check_version(request)
        if request.scene.aspect_ratio != bound.ratio:
            raise UnprocessableError("director_image_invalid")
        validate_environment_files(bound.store.root, request.scene.environment)
        bound.draft = Draft(
            episode=shot.episode,
            resource_id=shot.resource_id,
            binding_token=bound.token,
            revision=request.expected_revision + 1,
            scene=request.scene,
            last_applied_digest=bound.draft.last_applied_digest if bound.draft else None,
        )
        result = bound.state()
        bound.store.write(bound.draft)
        return result
