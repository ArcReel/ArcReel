"""分镜尾帧快照的设置与清除服务层。

尾帧是分镜的用户意图持久属性（``end_frame_image``），不是运行时产出，故不进
``generated_assets``。设置的两条通道（上传任意图片 / 指定项目内已有图片的相对路径）
在这里汇成同一落点：归一为 PNG 后快照复制到 ``end_frames/scene_{id}.png``，剧本条目
只存该固定相对路径。源图与快照就此彻底解耦——源图重生成、版本回滚、删除都动不到
已定尾帧，结构上不存在悬空引用。

设置与清除先在剧本锁内修改字段，再在项目锁内提交剧本和媒体。媒体提交与回收站在
同一项目事务内记录文件及定位的变更，失败时在释放项目锁前回滚。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path

from lib.infra.async_thread import run_sync_transaction
from lib.infra.image_utils import normalize_storyboard_upload
from lib.infra.json_io import domain_error_on_value_error
from lib.infra.path_safety import PathTraversalError, safe_join
from lib.material.formal_objects import formal_commit, reconcile_and_collect, reconcile_project_references
from lib.material.project_media import (
    commit_unversioned_media_bytes,
    ensure_project_media_store,
    get_unversioned_media_locator,
)
from lib.material.work_files import local_work_files
from lib.project.media_trash import trash_end_frame
from lib.project.project_change_hints import ProjectChangeSource, project_change_source
from lib.project.project_manager import ProjectManager, get_project_manager, is_reference_video_project
from lib.project.resource_paths import END_FRAME_RESOURCE_TYPE, resource_relative_path
from lib.script.storyboard_sequence import find_storyboard_item, get_storyboard_items
from server.services.currency.upload_finalize import UPLOAD_IMAGE_MAX_BYTES

logger = logging.getLogger(__name__)


class EndFrameError(Exception):
    """尾帧操作的领域错误。路由层按 (status_code, key, params) 翻译为 HTTP 响应。"""

    def __init__(self, key: str, *, status_code: int = 400, **params: object):
        super().__init__(key)
        self.key = key
        self.status_code = status_code
        self.params = params


def _locate_shot(
    project_name: str,
    script_file: str,
    shot_id: str,
    *,
    projects: ProjectManager | None = None,
) -> Path:
    """校验该分镜可设尾帧，返回项目绝对路径；不可设时抛领域错误。

    参考生视频路径无首尾帧概念，一律拒绝。该判定按 project.json 的生成模式
    （``is_reference_video_project``）作出，不看剧本级 ``generation_mode`` 戳——ad 创作类型的
    剧本骨架不携带该戳（见 ``script_generator``），只看剧本会放过「ad + 参考生视频」组合，让用户
    设下一个生成时永不被消费的尾帧。各创作类型共用这一口径。
    """
    manager = projects or get_project_manager()
    try:
        project_path = manager.get_project_path(project_name)
    except FileNotFoundError as exc:
        raise EndFrameError("project_not_found", status_code=404, name=project_name) from exc
    except ValueError as exc:
        raise EndFrameError("invalid_project_name", status_code=400, name=project_name) from exc

    with domain_error_on_value_error(
        lambda _exc: EndFrameError("invalid_script_file", status_code=400, name=script_file),
        extra_passthrough=(UnicodeDecodeError,),
    ):
        script = manager.load_script(project_name, script_file)

    try:
        project = manager.load_project(project_name)
    except FileNotFoundError as exc:
        raise EndFrameError("project_not_found", status_code=404, name=project_name) from exc
    if is_reference_video_project(project):
        raise EndFrameError("end_frame_reference_video_unsupported")

    items, id_field, _, _, _ = get_storyboard_items(script)
    if find_storyboard_item(items, id_field, shot_id) is None:
        raise EndFrameError("segment_not_found", status_code=404, id=shot_id)
    return project_path


def _snapshot_target(project_path: Path, shot_id: str) -> tuple[Path, str]:
    """返回尾帧快照的 (绝对路径, 项目内相对路径)；shot_id 拼出的路径越界时抛领域错误。"""
    relative = resource_relative_path(END_FRAME_RESOURCE_TYPE, shot_id)
    try:
        target = safe_join(project_path, relative)
    except PathTraversalError as exc:
        raise EndFrameError("invalid_resource_id", resource_id=shot_id) from exc
    return target, relative


def _set_field(script: dict, shot_id: str, value: str | None) -> None:
    items, id_field, _, _, _ = get_storyboard_items(script)
    matched = find_storyboard_item(items, id_field, shot_id)
    if matched is None:
        raise EndFrameError("segment_not_found", status_code=404, id=shot_id)
    matched[0]["end_frame_image"] = value


def _write_snapshot_and_field(
    project_name: str,
    script_file: str,
    shot_id: str,
    png_bytes: bytes,
    relative: str,
    *,
    projects: ProjectManager | None = None,
    change_source: ProjectChangeSource = "webui",
) -> bool:
    """在剧本锁与项目锁临界区内完成「写字段 + 正式提交尾帧媒体」，与清除操作互斥。

    返回本次覆盖是否替换了原有的远端尾帧定位（供调用方在正式提交结算后回收零引用旧对象）。
    """
    manager = projects or get_project_manager()
    project_path = manager.get_project_path(project_name)
    replaced_remote = False

    def prepare_commit(_script: dict) -> Callable[[Path], None]:
        nonlocal replaced_remote
        previous = get_unversioned_media_locator(project_path, relative)
        replaced_remote = previous is not None and previous.stored is not None

        def commit_media(_output: Path) -> None:
            commit_unversioned_media_bytes(project_path, relative, png_bytes, extension=".png")

        return commit_media

    ensure_project_media_store(project_path)
    with (
        project_change_source(change_source),
        manager.locked_script(project_name, script_file, prepare_on_commit=prepare_commit) as script,
    ):
        _set_field(script, shot_id, relative)
    return replaced_remote


def _clear_snapshot_and_field(
    project_name: str,
    script_file: str,
    shot_id: str,
    target: Path,
    *,
    projects: ProjectManager | None = None,
    change_source: ProjectChangeSource = "webui",
) -> bool:
    """在剧本锁临界区内完成「置空字段 + 把尾帧移进项目回收站」，与设置操作互斥。

    同时核对磁盘文件与 ``media_locator``：即便远端尾帧的本地工作缓存已清理，清除时仍正常移入
    项目回收站并携带远端定位元数据。返回本次是否移除了远端尾帧定位。
    """
    manager = projects or get_project_manager()
    project_path = manager.get_project_path(project_name)
    relative = resource_relative_path(END_FRAME_RESOURCE_TYPE, shot_id)
    had_remote = False

    def prepare_trash(script: dict) -> Callable[[Path], None] | None:
        nonlocal had_remote
        locator = get_unversioned_media_locator(project_path, relative)
        had_remote = locator is not None and locator.stored is not None
        if locator is None and (not target.is_file() or target.is_symlink()):
            return None

        def record(_output: Path) -> None:
            trash_end_frame(project_path, ProjectManager.normalize_script_filename(script_file), shot_id, script)

        return record

    with (
        project_change_source(change_source),
        manager.locked_script(project_name, script_file, prepare_on_commit=prepare_trash) as script,
    ):
        _set_field(script, shot_id, None)
    return had_remote


def read_project_image(project_path: Path, source_path: str) -> bytes:
    """读取项目内已有图片的字节；路径越界、文件缺失或超限时抛领域错误。

    不限定来源子目录——分镜图 / 角色 / 场景 / 宫格切图都可直接选用，越界防护
    由 ``safe_join`` 统一负责（与 data_validator 的路径字段校验同口径）。

    读取按上传通道同一上限（``UPLOAD_IMAGE_MAX_BYTES``）有界读取，不整读入内存——
    项目内合法存在的大文件（如视频）被当作选图源时不至于无界内存占用。
    """
    normalized = source_path.strip().replace("\\", "/")
    if not normalized:
        raise EndFrameError("invalid_end_frame_source", path=source_path)
    try:
        resolved = safe_join(project_path, normalized)
    except PathTraversalError as exc:
        raise EndFrameError("invalid_end_frame_source", path=source_path) from exc
    if not resolved.is_file():
        raise EndFrameError("end_frame_source_not_found", status_code=404, path=normalized)
    with resolved.open("rb") as f:
        content = f.read(UPLOAD_IMAGE_MAX_BYTES + 1)
    if len(content) > UPLOAD_IMAGE_MAX_BYTES:
        raise EndFrameError(
            "end_frame_source_too_large", max_mb=UPLOAD_IMAGE_MAX_BYTES // (1024 * 1024), path=normalized
        )
    return content


async def _apply_snapshot(
    *,
    project_path: Path,
    project_name: str,
    script_file: str,
    shot_id: str,
    content: bytes,
    projects: ProjectManager | None = None,
    change_source: ProjectChangeSource = "webui",
) -> str:
    """两条设置通道的共同落点：归一为 PNG → 写固定路径 → 写回字段，返回相对路径。

    换图即原地覆盖同一路径：字段值不变，前端靠资产指纹 cache-bust。
    """
    _, relative = _snapshot_target(project_path, shot_id)

    try:
        png_bytes = await asyncio.to_thread(normalize_storyboard_upload, content)
    except ValueError as exc:
        raise EndFrameError("invalid_image_file") from exc

    async with formal_commit(project_name):
        replaced_remote = await run_sync_transaction(
            lambda: _write_snapshot_and_field(
                project_name,
                script_file,
                shot_id,
                png_bytes,
                relative,
                projects=projects,
                change_source=change_source,
            )
        )
    if replaced_remote:
        try:
            await reconcile_and_collect(project_name, project_path)
        except Exception:
            logger.warning("替换远端尾帧后回收旧正式对象失败 project=%s", project_name, exc_info=True)
    return relative


async def set_end_frame_from_bytes(
    *,
    project_name: str,
    script_file: str,
    shot_id: str,
    content: bytes,
    projects: ProjectManager | None = None,
    change_source: ProjectChangeSource = "webui",
) -> str:
    """上传通道：把上传的图片字节落成该分镜的尾帧快照。"""
    project_path = await run_sync_transaction(
        lambda: _locate_shot(project_name, script_file, shot_id, projects=projects)
    )
    return await _apply_snapshot(
        project_path=project_path,
        project_name=project_name,
        script_file=script_file,
        shot_id=shot_id,
        content=content,
        projects=projects,
        change_source=change_source,
    )


async def set_end_frame_from_project_image(
    *,
    project_name: str,
    script_file: str,
    shot_id: str,
    source_path: str,
    projects: ProjectManager | None = None,
    change_source: ProjectChangeSource = "webui",
) -> str:
    """项目内选图通道：读源图字节后走与上传完全相同的归一 + 正式提交落点。

    源图是缓存已清理的远端内容版本或无版本图片时，读取前先从对象存储取回并校验摘要；
    新尾帧按实例「新增图片保存位置」经正式提交保存到本地或对象存储。
    """
    project_path = await run_sync_transaction(
        lambda: _locate_shot(project_name, script_file, shot_id, projects=projects)
    )
    async with local_work_files(project_path, [source_path.strip().replace("\\", "/")]):
        content = await asyncio.to_thread(read_project_image, project_path, source_path)
    return await _apply_snapshot(
        project_path=project_path,
        project_name=project_name,
        script_file=script_file,
        shot_id=shot_id,
        content=content,
        projects=projects,
        change_source=change_source,
    )


async def clear_end_frame(
    *,
    project_name: str,
    script_file: str,
    shot_id: str,
    projects: ProjectManager | None = None,
    change_source: ProjectChangeSource = "webui",
) -> None:
    """清除分镜尾帧：在同一剧本锁临界区内把字段置空并把快照文件与定位移进项目回收站，与设置操作互斥。"""
    project_path = await run_sync_transaction(
        lambda: _locate_shot(project_name, script_file, shot_id, projects=projects)
    )
    target, _ = _snapshot_target(project_path, shot_id)
    had_remote = await run_sync_transaction(
        lambda: _clear_snapshot_and_field(
            project_name,
            script_file,
            shot_id,
            target,
            projects=projects,
            change_source=change_source,
        )
    )
    if had_remote:
        try:
            await reconcile_project_references(project_name, project_path)
        except Exception:
            logger.warning("尾帧移入回收站后重算正式对象引用失败 project=%s", project_name, exc_info=True)
