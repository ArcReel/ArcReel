"""构图应用：上传和解码在锁外，准入锁 → 剧本锁 → 项目锁内复核并提交。"""

import asyncio
import hashlib
import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, Field

from lib.artifacts.generation_input import project_input_observation, storyboard_image_input
from lib.director.composition import CompositionMapping, CompositionRef, composition_image_path
from lib.director.scene import DirectorScene, scene_digest
from lib.director.store import Draft, managed_path
from lib.generation.generation_admission import generation_admission_lock
from lib.generation.generation_queue_client import get_active_tasks_for_resources
from lib.infra.api_errors import ApiError, ConflictError, NotFoundError, UnprocessableError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.content_digest import sha256_file
from lib.material.formal_objects import ObjectContentStorage, formal_commit
from lib.material.project_media import commit_unversioned_media_bytes, get_unversioned_media_locator
from lib.material.storage import ObjectLocator
from lib.material.work_files import ensure_work_file, hold_work_file
from lib.project.project_change_hints import project_change_source
from lib.script.script_batch_edit import script_revision
from server.services.admission.image_references import reference_image_limit
from server.services.director.scenes import (
    BoundScene,
    CameraSelection,
    DirectorState,
    Shot,
    read_state,
    require_enabled,
)

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 4096 * 4096


class ApplyRequest(CameraSelection):
    expected_script_fingerprint: str = Field(min_length=1, max_length=128)
    scene_digest: str = Field(min_length=1, max_length=128)


class Preview(BaseModel):
    mapping: list[CompositionMapping]
    reference_count: int
    max_reference_images: int | None
    model: str
    affected: list[str]
    warnings: list[str]


def _preview(shot: Shot, request: CameraSelection):
    with shot.open() as bound:
        _, mapping = bound.select(request)
        # 预估的是替换，而非在已应用构图上再加一张。内存快照不写回。
        bound.item.pop("composition_ref", None)
        assembled = storyboard_image_input(
            bound.project,
            bound.script,
            episode=shot.episode,
            resource_id=shot.resource_id,
            observation=project_input_observation(bound.store.root),
        )
        generated = bound.item.get("generated_assets") or {}
        affected = [key for key in ("storyboard_image", "video_clip") if generated.get(key)]
        return bound.project, bound.store.root, mapping, len(assembled.references) + 1, bool(assembled.gaps), affected


async def preview(shot: Shot, request: CameraSelection) -> Preview:
    project, root, mapping, count, incomplete, affected = await asyncio.to_thread(_preview, shot, request)
    limit, model = await reference_image_limit(shot.project_name, project, root)
    warnings = []
    if incomplete:
        warnings.append("director_preview_incomplete")
    if limit is not None and count > limit:
        warnings.append("director_preview_limit")
    if affected:
        warnings.append("director_preview_affected")
    return Preview(
        mapping=mapping,
        reference_count=count,
        max_reference_images=limit,
        model=model,
        affected=affected,
        warnings=warnings,
    )


def _validate_image(data: bytes, ratio: str) -> str:
    if len(data) > MAX_IMAGE_BYTES:
        raise ApiError("upload_too_large", status_code=413, max_mb=MAX_IMAGE_BYTES // (1024 * 1024))
    if not data.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82"):
        raise UnprocessableError("director_image_invalid")
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            width, height = image.size
            if width * height > MAX_PIXELS or max(width, height) > 8192:
                raise ApiError("director_image_invalid", status_code=413)
            x, y = map(int, ratio.split(":"))
            if width * y != height * x or getattr(image, "is_animated", False):
                raise UnprocessableError("director_image_invalid")
            image.verify()
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            image.load()
    except Image.DecompressionBombError as exc:
        raise ApiError("director_image_invalid", status_code=413) from exc
    except (OSError, ValueError, SyntaxError, EOFError) as exc:
        raise UnprocessableError("director_image_invalid") from exc
    return hashlib.sha256(data).hexdigest()


def _check(bound: BoundScene, request: ApplyRequest) -> tuple[Draft, list[CompositionMapping]]:
    draft, mapping = bound.select(request)
    if (
        scene_digest(draft.scene) != request.scene_digest
        or script_revision(bound.script) != request.expected_script_fingerprint
    ):
        raise ConflictError("director_conflict")
    return draft, mapping


@dataclass(frozen=True)
class _Upload:
    request: ApplyRequest
    content: bytes
    digest: str
    stored: ObjectLocator | None

    def publish(self, bound: BoundScene) -> None:
        root = bound.store.root
        relative = composition_image_path(self.digest)
        target = managed_path(root, relative)
        locator = get_unversioned_media_locator(root, relative)
        if target.exists() and sha256_file(target) != self.digest:
            raise ConflictError("director_snapshot_invalid")
        if locator:
            if locator.digest != self.digest:
                raise ConflictError("director_snapshot_invalid")
            if locator.stored or target.is_file():
                return
        commit_unversioned_media_bytes(
            root,
            relative,
            self.content,
            retain_stored=self.stored,
            retain_digest=self.digest,
        )


def _stage(shot: Shot, request: ApplyRequest, data: bytes, storage: ObjectContentStorage | None) -> _Upload:
    with shot.open(require_binding=True) as bound:
        _check(bound, request)
        digest = _validate_image(data, bound.ratio)
        stored = None
        if storage is not None:
            with tempfile.TemporaryDirectory(prefix="arcreel-director-") as folder:
                path = Path(folder) / "capture.png"
                path.write_bytes(data)
                stored = storage.persist_unversioned(bound.store.root, path, composition_image_path(digest)).stored
        return _Upload(request, data, digest, stored)


def _commit(shot: Shot, fingerprint: str, upload: _Upload | None) -> DirectorState:
    with project_change_source("webui"), shot.open(write=True) as bound:
        if script_revision(bound.script) != fingerprint:
            raise ConflictError("director_conflict")
        reference = None
        if upload is not None:
            require_enabled()
            request = upload.request
            draft, mapping = _check(bound, request)
            ref = CompositionRef(
                schema_version=1,
                scene_digest=request.scene_digest,
                image_digest=upload.digest,
                camera_id=request.camera_id,
                aspect_ratio=bound.ratio,
                mapping=mapping,
            )
            reference = ref.model_dump(mode="json")
            bound.store.publish_snapshot(draft.scene)
            upload.publish(bound)
            if draft.last_applied_digest != ref.scene_digest:
                draft.last_applied_digest = ref.scene_digest
                bound.store.write(draft)
        if bound.item.get("composition_ref") != reference:
            legacy = "created_at" not in (bound.script.get("metadata") or {})
            bound.manager.commit_composition_locked(
                shot.project_name, shot.filename, bound.script, bound.item, reference
            )
            if legacy:
                return read_state(shot)
        return bound.state()


async def _guarded_commit(shot: Shot, fingerprint: str, upload: _Upload | None) -> DirectorState:
    async with generation_admission_lock(
        project_name=shot.project_name,
        script_file=shot.filename,
        resource_id=shot.resource_id,
    ):
        if await get_active_tasks_for_resources(
            project_name=shot.project_name,
            task_type="storyboard",
            resource_ids=[shot.resource_id],
            script_file=shot.filename,
        ):
            raise ConflictError("director_in_flight")
        return await run_sync_transaction(_commit, shot, fingerprint, upload)


async def apply(shot: Shot, request: ApplyRequest, data: bytes) -> DirectorState:
    require_enabled()
    try:
        async with formal_commit(shot.project_name) as storage:
            upload = await run_sync_transaction(_stage, shot, request, data, storage)
            return await _guarded_commit(shot, request.expected_script_fingerprint, upload)
    except OSError as exc:
        raise ApiError("director_write_failed", status_code=500) from exc


async def remove(shot: Shot, fingerprint: str) -> DirectorState:
    try:
        return await _guarded_commit(shot, fingerprint, None)
    except OSError as exc:
        raise ApiError("director_write_failed", status_code=500) from exc


def applied(shot: Shot) -> tuple[DirectorScene, str] | None:
    with shot.open() as bound:
        ref = bound.applied
        if not ref:
            return None
        # 快照按原始内容验摘要。只在恢复用的内存副本中投影改名、合并后的身份。
        scene = bound.store.read_snapshot(ref.scene_digest)
        actors = {obj.id: obj for obj in scene.objects if obj.kind == "actor" and not obj.hidden}
        for binding in ref.mapping:
            actor = actors.get(binding.object_id)
            if not actor or not actor.asset or actor.proxy != binding.proxy:
                raise ConflictError("director_snapshot_invalid")
            actor.asset.name = binding.name
        return scene, ref.image_digest


def _image_location(shot: Shot, digest: str) -> tuple[Path, str, Path]:
    with shot.open() as bound:
        ref = bound.applied
        if not ref or digest != ref.image_digest:
            raise NotFoundError("director_snapshot_invalid")
        relative = composition_image_path(ref.image_digest)
        root = bound.store.root
        return root, relative, managed_path(root, relative)


async def image(shot: Shot, digest: str) -> bytes:
    root, relative, path = await asyncio.to_thread(_image_location, shot, digest)
    with hold_work_file(path):
        await ensure_work_file(root, relative)
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError as exc:
            raise NotFoundError("director_snapshot_invalid") from exc
    if hashlib.sha256(data).hexdigest() != digest:
        raise ConflictError("director_snapshot_invalid")
    return data
