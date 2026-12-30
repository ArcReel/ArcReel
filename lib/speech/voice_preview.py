"""角色试听任务的私有参考录音副本。仅在任务提交失败或终态提交后删除。"""

import tempfile
from pathlib import Path

from lib.infra.path_safety import safe_join

REFERENCE_MAX_BYTES = 5 * 1024 * 1024
REFERENCE_MIME = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".flac": "audio/flac"}
_PREVIEWS = ".voice-previews"


def stage_voice_upload(project_dir: Path, suffix: str, content: bytes) -> str:
    staging = safe_join(project_dir, _PREVIEWS)
    if staging != project_dir.resolve() / _PREVIEWS or suffix not in REFERENCE_MIME:
        raise ValueError("Invalid voice preview path")
    staging.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=staging, suffix=suffix, delete=False) as file:
        file.write(content)
        return f"{_PREVIEWS}/{Path(file.name).name}"


def staged_voice_path(project_dir: Path, relative: str) -> Path:
    path = safe_join(project_dir, relative)
    if path.parent != project_dir.resolve() / _PREVIEWS or path.suffix not in REFERENCE_MIME:
        raise ValueError("Invalid voice preview path")
    return path


def discard_voice_upload(project_dir: Path, relative: str) -> None:
    staged_voice_path(project_dir, relative).unlink(missing_ok=True)
