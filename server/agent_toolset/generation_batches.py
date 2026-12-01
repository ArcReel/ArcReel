"""生成批次查询、取消与产物下载续传工具的声明。"""

from __future__ import annotations

from server.agent_toolset.declaration import BLOCKED, Exempt, ToolDeclaration
from server.tool_runtime import (
    GenerationBatchToolRequest,
    RetryTaskDownloadRequest,
    cancel_generation_batch,
    get_generation_batch,
    retry_task_download,
    retry_task_download_summary,
)

GET_GENERATION_BATCH = ToolDeclaration(
    name="get_generation_batch",
    description=(
        "查询生成批次状态、poll_after_seconds 与是否终结 done；done=true 时附终态 generation_result。"
        "批次不存在或不属于本项目返回 generation_batch_not_found。只读。"
    ),
    request_model=GenerationBatchToolRequest,
    migration=Exempt("只读：批次状态存于任务队列而非项目产物；迁移失败前已提交的批次仍须可查询。"),
    domain_key="generation_batch",
    handler=get_generation_batch,
)

CANCEL_GENERATION_BATCH = ToolDeclaration(
    name="cancel_generation_batch",
    description=(
        "取消批次中仍在排队的成员任务，返回 cancelled / skipped_running / skipped_terminal；"
        "运行中任务不可取消，重复调用安全。"
    ),
    request_model=GenerationBatchToolRequest,
    migration=Exempt("只撤销排队中的任务，不写项目产物；迁移失败时须能止损取消此前提交的批次。"),
    domain_key="generation_batch_cancellation",
    handler=cancel_generation_batch,
)

RETRY_TASK_DOWNLOAD = ToolDeclaration(
    name="retry_task_download",
    description=(
        "接续下载供应商侧已完成但取件失败（artifact_download_failed）的任务产物：严格仅接续取件，绝不新建付费生成。"
        "强制校验 task_id 归属当前项目；立即交由运行期下载器异步落盘，稍后刷新 get_workflow_plan 确认结果。"
    ),
    request_model=RetryTaskDownloadRequest,
    migration=BLOCKED,
    domain_key="task_download_retry",
    handler=retry_task_download,
    summary=retry_task_download_summary,
)

GENERATION_BATCH_TOOLS = (GET_GENERATION_BATCH, CANCEL_GENERATION_BATCH, RETRY_TASK_DOWNLOAD)

__all__ = [
    "CANCEL_GENERATION_BATCH",
    "GENERATION_BATCH_TOOLS",
    "GET_GENERATION_BATCH",
    "RETRY_TASK_DOWNLOAD",
]
