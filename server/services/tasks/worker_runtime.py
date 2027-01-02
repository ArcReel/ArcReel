"""进程内活跃 GenerationWorker 的运行期注册点。

FastAPI lifespan 在启动 worker 时登记、关停后清空；Agent 工具运行时经此访问当前活跃
worker 的真实下载续传能力（``retry_artifact_download``），确保嵌入式与远程 MCP 双宿主
共享同一运行期取件链路，不落成内存占位实现。
"""

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from lib.generation.generation_worker import GenerationWorker


class ArtifactDownloadRetrier(Protocol):
    """运行期产物续传下载器协议（由 GenerationWorker 实现）。"""

    async def retry_artifact_download(self, task_id: str) -> dict[str, Any]: ...


_active_generation_worker: GenerationWorker | None = None


def register_active_generation_worker(worker: GenerationWorker | None) -> None:
    """登记或清空当前进程活跃的 GenerationWorker。"""
    global _active_generation_worker
    _active_generation_worker = worker


def get_active_generation_worker() -> GenerationWorker | None:
    """返回当前进程活跃的 GenerationWorker；未启动或已关停时返回 None。"""
    return _active_generation_worker


__all__ = [
    "ArtifactDownloadRetrier",
    "get_active_generation_worker",
    "register_active_generation_worker",
]
