"""项目根目录风格参考图路径判定与在途上传标记清理。"""

from pathlib import Path, PurePosixPath

from lib.infra.image_utils import IMAGE_FILE_EXTENSIONS

PUBLIC_ROOT_MEDIA_STEM = "style_reference"
STYLE_UPLOAD_MARKER = ".style-upload"


def is_style_reference_path(rel: object) -> bool:
    """判断项目内相对路径是否是根目录的风格参考图。"""
    if not isinstance(rel, str) or not rel or "/" in rel or "\\" in rel:
        return False
    name = PurePosixPath(rel)
    return name.stem == PUBLIC_ROOT_MEDIA_STEM and name.suffix.lower() in IMAGE_FILE_EXTENSIONS


def invalidate_pending_style_upload(project_dir: Path) -> None:
    """清除在途风格图上传标记（调用方持项目锁），使较早的慢分析请求在提交时判为已过时。"""
    marker = project_dir / STYLE_UPLOAD_MARKER
    marker.unlink(missing_ok=True)  # hard-delete: temp -- 风格配置更新时作废在途上传标记
