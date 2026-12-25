"""资产文件指纹计算 — 基于 mtime 的内容寻址缓存支持"""

import os
from pathlib import Path
from stat import S_ISREG

_MEDIA_SUBDIRS = (
    "storyboards",
    "end_frames",
    "videos",
    "thumbnails",
    "characters",
    "scenes",
    "props",
    "products",
    "grids",
    "reference_videos",
    "audio",
    "bgm",
)

_MEDIA_SUBDIRS_SET = frozenset(_MEDIA_SUBDIRS)

_ROOT_MEDIA_SUFFIXES = frozenset((".png", ".jpg", ".jpeg", ".webp", ".mp4"))

_VERSIONS_DIR = "versions"


def _scan_media_tree(prefix: str, dir_path: str, fingerprints: dict[str, int]) -> None:
    """递归扫描一个媒体子目录下的全部文件，跳过任意层级的 ``versions/`` 与目录软链。

    深度不设限：角色衍生资产图落在 ``characters/derivatives/{本体}/{衍生}.png`` 这样的第三级。
    目录软链不下探——链接目标不是项目自己的媒体，且指向祖先时会一路递归到操作系统的软链
    解析上限才停；与 ``lib.agent.profile_manifest`` 的 ``os.walk(followlinks=False)`` 同口径。
    使用 ``os.scandir`` 复用 ``readdir`` 的 ``d_type`` 与 ``DirEntry.stat`` 缓存，避免逐项构造
    ``Path`` 对象与重复 ``stat`` / ``lstat`` 系统调用。
    """
    try:
        with os.scandir(dir_path) as entries:
            for entry in entries:
                name = entry.name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if name != _VERSIONS_DIR:
                            _scan_media_tree(f"{prefix}/{name}", entry.path, fingerprints)
                    elif entry.is_file(follow_symlinks=True):
                        fingerprints[f"{prefix}/{name}"] = entry.stat(follow_symlinks=True).st_mtime_ns
                except OSError:
                    continue
    except OSError:
        return


def compute_asset_fingerprints(project_path: Path, paths: set[str] | None = None) -> dict[str, int]:
    """
    扫描项目目录下所有媒体文件，返回 {相对路径: mtime_ns_int} 映射。

    mtime_ns 为纳秒级整数，用作 URL cache-bust 参数，精度高于秒级。
    对约 50 个文件，耗时 <1ms（仅读文件系统元数据）。
    """
    fingerprints: dict[str, int] = {}

    if paths is not None:
        root = project_path.resolve()
        for name in paths:
            relative = Path(name)
            if (
                not relative.parts
                or relative.parts[0] not in _MEDIA_SUBDIRS_SET
                or ".." in relative.parts
                or _VERSIONS_DIR in relative.parts
            ):
                continue
            file = root / relative
            try:
                if file.parent.resolve(strict=True) != file.parent or not file.resolve(strict=True).is_relative_to(
                    root
                ):
                    continue
                metadata = file.stat()
            except OSError, RuntimeError, ValueError:
                continue
            if S_ISREG(metadata.st_mode):
                fingerprints[name] = metadata.st_mtime_ns
        return fingerprints

    try:
        with os.scandir(project_path) as root_entries:
            for entry in root_entries:
                name = entry.name
                try:
                    if name in _MEDIA_SUBDIRS_SET and entry.is_dir(follow_symlinks=False):
                        _scan_media_tree(name, entry.path, fingerprints)
                    elif entry.is_file(follow_symlinks=True):
                        _, ext = os.path.splitext(name)
                        if ext.lower() in _ROOT_MEDIA_SUFFIXES:
                            fingerprints[name] = entry.stat(follow_symlinks=True).st_mtime_ns
                except OSError:
                    continue
    except OSError:
        return fingerprints

    return fingerprints
