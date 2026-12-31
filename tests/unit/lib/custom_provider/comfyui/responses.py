"""ComfyUI 图像与视频通道共用的 HTTP 响应。"""

from collections.abc import Sequence
from typing import Any


def completed_history(outputs: dict[str, Any]) -> dict[str, Any]:
    return {"status": {"completed": True, "status_str": "success"}, "outputs": outputs}


def queue_snapshot(*, running: Sequence[str] = (), pending: Sequence[str] = ()) -> dict[str, Any]:
    """``/queue`` 的形状：条目是 ``[序号, prompt_id, prompt, 待执行节点, 额外数据]``。"""
    return {
        "queue_running": [[index, job, {}, [], {}] for index, job in enumerate(running)],
        "queue_pending": [[index, job, {}, [], {}] for index, job in enumerate(pending)],
    }
