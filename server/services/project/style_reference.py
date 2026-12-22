"""项目风格参考图的路径和原子替换。"""

from pathlib import PurePosixPath

from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.infra.async_thread import run_sync_transaction
from lib.infra.image_utils import IMAGE_FILE_EXTENSIONS
from lib.material.formal_objects import formal_commit
from lib.material.project_media import (
    collect_displaced_media,
    commit_unversioned_media_bytes,
    ensure_project_media_store,
    remove_unversioned_media,
)
from lib.project.project_change_hints import emit_project_change_hint, project_change_source
from lib.project.project_manager import ProjectManager

PUBLIC_ROOT_MEDIA_STEM = "style_reference"


def is_style_reference_path(rel: object) -> bool:
    """判断项目内相对路径是否是根目录的风格参考图。"""
    if not isinstance(rel, str) or not rel or "/" in rel or "\\" in rel:
        return False
    name = PurePosixPath(rel)
    return name.stem == PUBLIC_ROOT_MEDIA_STEM and name.suffix.lower() in IMAGE_FILE_EXTENSIONS


async def save_style_reference(manager: ProjectManager, name: str, content: bytes, extension: str) -> str:
    rel = f"{PUBLIC_ROOT_MEDIA_STEM}{extension}"

    def select(project: dict) -> None:
        project.update(style_image=rel, style="", style_description="")
        project.pop("style_template_id", None)

    def save() -> None:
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
                commit_unversioned_media_bytes(root, rel, content, extension=extension)
                manager.update_project_locked(name, select)

    async with collect_displaced_media(), formal_commit(name):
        await run_sync_transaction(save)
    emit_project_change_hint(name, source="webui", changed_paths=[rel, ProjectManager.PROJECT_FILE])
    return rel
