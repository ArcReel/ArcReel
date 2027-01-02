"""随包 ffmpeg 的唯一查找器。

固定使用 ``imageio-ffmpeg`` wheel 自带的 ffmpeg：不看系统 PATH、不读 ``IMAGEIO_FFMPEG_EXE``、
不提供路径配置，所有环境用同一个构建。仓库内调用 ffmpeg 的地方都经 :func:`ffmpeg_executable`
取用它；它不带 ffprobe，媒体探测见 :mod:`lib.infra.media_probe`。
"""

import contextlib
import importlib.resources
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path

from imageio_ffmpeg import binaries

logger = logging.getLogger(__name__)

_SELF_CHECK_TIMEOUT_SECONDS = 30.0

VersionRunner = Callable[[Path], "subprocess.CompletedProcess[bytes]"]


class FfmpegUnavailableError(RuntimeError):
    """随包 ffmpeg 在当前环境不可用；消息即不可用原因。"""


@dataclass(frozen=True, slots=True)
class FfmpegStatus:
    """随包 ffmpeg 的自检结论。``unavailable_reason`` 为 None 即可用。"""

    executable: Path | None
    version: str | None
    unavailable_reason: str | None

    @property
    def available(self) -> bool:
        return self.unavailable_reason is None


def _run_version(executable: Path) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [str(executable), "-version"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_SELF_CHECK_TIMEOUT_SECONDS,
        check=False,
    )


def inspect_bundled_ffmpeg(binaries_dir: Path, *, run_version: VersionRunner = _run_version) -> FfmpegStatus:
    """在 ``binaries_dir`` 中定位随包 ffmpeg 并运行 ``-version`` 自检。

    imageio-ffmpeg 的平台 wheel 在该目录只放当前平台的一个 ``ffmpeg-*`` 可执行文件；
    sdist 安装或不受支持的平台没有这个文件。
    """
    candidates = sorted(entry for entry in binaries_dir.iterdir() if entry.name.startswith("ffmpeg-"))
    if len(candidates) != 1:
        return FfmpegStatus(None, None, "imageio-ffmpeg 未附带当前平台的 ffmpeg 可执行文件")
    executable = candidates[0]
    try:
        result = run_version(executable)
    except (OSError, subprocess.SubprocessError) as exc:
        return FfmpegStatus(executable, None, f"随包 ffmpeg 无法运行：{exc}")
    if result.returncode != 0:
        return FfmpegStatus(executable, None, f"随包 ffmpeg 自检失败：退出码 {result.returncode}")
    lines = result.stdout.decode(errors="replace").splitlines()
    return FfmpegStatus(executable, lines[0].strip() if lines else None, None)


class FfmpegRuntime:
    """Owns the cached bundled-ffmpeg self-check result for one runtime lifecycle."""

    def __init__(
        self,
        *,
        binaries_dir: Path | Callable[[], Path] | None = None,
        run_version: VersionRunner | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._binaries_dir = binaries_dir
        self._run_version = run_version
        self._status: FfmpegStatus | None = None

    def status(self) -> FfmpegStatus:
        with self._lock:
            if self._status is None:
                resolved_dir = (
                    self._binaries_dir
                    if isinstance(self._binaries_dir, Path)
                    else self._binaries_dir()
                    if self._binaries_dir is not None
                    else Path(str(importlib.resources.files(binaries)))
                )
                runner = _run_version if self._run_version is None else self._run_version
                self._status = inspect_bundled_ffmpeg(resolved_dir, run_version=runner)
            return self._status


from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container, set_runtime_container

_FFMPEG_RUNTIME_SLOT = "ffmpeg_runtime"


def get_ffmpeg_runtime() -> FfmpegRuntime:
    """Return the active :class:`FfmpegRuntime` container."""
    return get_runtime_container(_FFMPEG_RUNTIME_SLOT, FfmpegRuntime)


def set_ffmpeg_runtime(runtime: FfmpegRuntime) -> FfmpegRuntime:
    """Install *runtime* as the active ffmpeg runtime and return the previous one."""
    return set_runtime_container(_FFMPEG_RUNTIME_SLOT, runtime, FfmpegRuntime)


@contextlib.contextmanager
def bind_ffmpeg_runtime(runtime: FfmpegRuntime | None = None) -> Generator[FfmpegRuntime]:
    """Bind an isolated :class:`FfmpegRuntime` for the duration of the block."""
    next_runtime = runtime if runtime is not None else FfmpegRuntime()
    with bind_runtime_containers({_FFMPEG_RUNTIME_SLOT: next_runtime}):
        yield next_runtime


def ffmpeg_status() -> FfmpegStatus:
    """随包 ffmpeg 的自检结论；首次调用时自检一次，结论在当前生命周期容器内固定。

    桌面端在首次取用时自检，独立服务在启动时自检。成片渲染据此报明不可用原因。
    """
    return get_ffmpeg_runtime().status()


def ffmpeg_executable() -> str:
    """随包 ffmpeg 的可执行文件路径。

    Raises:
        FfmpegUnavailableError: 自检未通过，消息为不可用原因。
    """
    status = ffmpeg_status()
    if status.executable is None or status.unavailable_reason is not None:
        raise FfmpegUnavailableError(status.unavailable_reason or "随包 ffmpeg 不可用")
    return str(status.executable)


def ensure_agent_ffmpeg(bin_dir: Path) -> None:
    """Publish the bundled executable under the command name expected by Agent scripts."""
    source = Path(ffmpeg_executable()).resolve()
    target = bin_dir / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if target.exists() and target.samefile(source):
        return
    bin_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=bin_dir) as staging:
        pending = Path(staging) / target.name
        if os.name == "nt":
            try:
                pending.hardlink_to(source)
            except OSError:
                if (
                    target.is_file()
                    and target.stat().st_size == source.stat().st_size
                    and target.stat().st_mtime_ns == source.stat().st_mtime_ns
                ):
                    return
                shutil.copy2(source, pending)
        else:
            pending.symlink_to(source)
        pending.replace(target)


def local_file_input(path: Path) -> list[str]:
    """把 ``path`` 作为本地文件输入的 ffmpeg 参数。

    输入经 ``file:`` 协议打开并限定 ``-protocol_whitelist file``：媒体文件可能嵌套
    HLS/RTMP 等播放列表引用，限定后 ffmpeg 不跟随其中的协议发起网络请求。
    """
    return ["-protocol_whitelist", "file", "-i", f"file:{path}"]


def log_ffmpeg_status() -> FfmpegStatus:
    """执行自检并记录结论，供服务启动时调用。"""
    status = ffmpeg_status()
    if status.available:
        logger.info("随包 ffmpeg 可用：%s（%s）", status.version, status.executable)
    else:
        logger.warning("随包 ffmpeg 不可用：%s", status.unavailable_reason)
    return status
