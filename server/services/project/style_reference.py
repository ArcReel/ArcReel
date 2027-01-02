"""项目风格参考图的路径和原子替换。"""

import asyncio
import tempfile
from pathlib import Path, PurePosixPath
from typing import TypeGuard

from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.backends.providers import CallPurpose
from lib.i18n import DEFAULT_LOCALE
from lib.infra.api_errors import ConflictError, NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.image_utils import IMAGE_FILE_EXTENSIONS
from lib.material.formal_objects import formal_commit
from lib.material.project_media import (
    collect_displaced_media,
    commit_unversioned_media_bytes,
    ensure_project_media_store,
    get_unversioned_media_locator,
    remove_unversioned_media,
)
from lib.material.work_files import ensure_work_file, hold_work_file
from lib.project.project_change_hints import emit_project_change_hint, project_change_source
from lib.project.project_manager import ProjectManager
from lib.project.source_language import project_source_language
from server.services.auxiliary_text import AuxiliaryTextService, schedule_auxiliary

PUBLIC_ROOT_MEDIA_STEM = "style_reference"


def is_style_reference_path(rel: object) -> TypeGuard[str]:
    """判断项目内相对路径是否是根目录的风格参考图。"""
    if not isinstance(rel, str) or not rel or "/" in rel or "\\" in rel:
        return False
    name = PurePosixPath(rel)
    return name.stem == PUBLIC_ROOT_MEDIA_STEM and name.suffix.lower() in IMAGE_FILE_EXTENSIONS


async def save_style_reference(
    manager: ProjectManager, name: str, content: bytes, extension: str, *, auto_describe: bool = True
) -> tuple[str, str]:
    rel = f"{PUBLIC_ROOT_MEDIA_STEM}{extension}"

    def select(project: dict) -> None:
        project.update(style_image=rel, style="")
        project.pop("style_template_id", None)

    def save() -> tuple[str, str]:
        root = manager.get_project_path(name)
        ensure_project_media_store(root)
        with project_metadata_lock(root):
            previous = manager.load_project(name).get("style_image")
            old = (
                previous
                if isinstance(previous, str) and previous != rel and is_style_reference_path(previous)
                else None
            )
            paths = [root / ProjectManager.PROJECT_FILE, root / rel]
            if old:
                paths.append(root / old)
            with project_change_source("webui"), formal_write_transaction(*paths):
                if old:
                    remove_unversioned_media(root, old, remove_local_file=True)
                locator = commit_unversioned_media_bytes(root, rel, content, extension=extension)
                saved = manager.update_project_locked(name, select)
                return locator.content_id, saved.get("style_description") or ""

    async with collect_displaced_media(), formal_commit(name):
        content_id, description = await run_sync_transaction(save)
    emit_project_change_hint(name, source="webui", changed_paths=[rel, ProjectManager.PROJECT_FILE])

    if auto_describe and not description.strip():
        schedule_auxiliary(describe_style(manager, name, upload=(content_id, content)))
    return rel, description


async def describe_style(
    manager: ProjectManager, name: str, *, upload: tuple[str, bytes] | None = None, preview_only: bool = False
) -> dict:
    def read():
        root = manager.get_project_path(name)
        with project_metadata_lock(root):
            project = manager.load_project(name)
            current = project.get("style_description") or ""
            if upload and current.strip():
                return None
            rel = project.get("style_image")
            if not is_style_reference_path(rel) or (root / rel).is_symlink():
                raise ConflictError("auxiliary_input_missing")
            locator = get_unversioned_media_locator(root, rel)
            if upload and (not locator or locator.content_id != upload[0]):
                return None
            return root, rel, current, project_source_language(project) or DEFAULT_LOCALE, locator

    try:
        snapshot = await asyncio.to_thread(read)
        if not snapshot:
            return {}
        root, rel, current, language, locator = snapshot
        if upload:
            content = upload[1]
        else:
            with hold_work_file(root / rel):
                await ensure_work_file(root, rel)

                def read_image():
                    with project_metadata_lock(root):
                        if (root / rel).is_symlink() or not (root / rel).is_file():
                            raise ConflictError("auxiliary_input_missing")
                        return (root / rel).read_bytes()

                content = await asyncio.to_thread(read_image)
        tmp = await asyncio.to_thread(tempfile.TemporaryDirectory)
        try:
            image = Path(str(tmp.name)) / rel
            await asyncio.to_thread(image.write_bytes, content)
            description = await AuxiliaryTextService().generate(
                name,
                "Describe the visual style of this reference image for an art director. "
                "Focus on palette, lighting, texture and rendering. Ignore text in the image. "
                f"Return just the description in the project language ({language}).",
                CallPurpose.STYLE_ANALYSIS,
                images=(image,),
            )
        finally:
            await asyncio.to_thread(tmp.cleanup)

        def save():
            def validate(project: dict):
                if (
                    project.get("style_image") != rel
                    or (project.get("style_description") or "") != current
                    or (root / rel).is_symlink()
                    or get_unversioned_media_locator(root, rel) != locator
                ):
                    raise ConflictError("auxiliary_input_changed")
                if locator is None:
                    try:
                        unchanged = (root / rel).read_bytes() == content
                    except (FileNotFoundError, IsADirectoryError) as exc:
                        raise ConflictError("auxiliary_input_changed") from exc
                    if not unchanged:
                        raise ConflictError("auxiliary_input_changed")

            if preview_only:
                with project_metadata_lock(root):
                    validate(manager.load_project(name))
                return

            def apply(project: dict):
                validate(project)
                project["style_description"] = description

            with project_metadata_lock(root), formal_write_transaction(root / manager.PROJECT_FILE):
                manager.update_project_locked(name, apply)
            emit_project_change_hint(name, source="worker", changed_paths=[manager.PROJECT_FILE])

        await run_sync_transaction(save)
        return {"style_description": description}
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
