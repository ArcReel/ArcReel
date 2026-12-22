"""生成批次、活跃任务、单任务控制与项目费用工具的声明。"""

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from server.agent_toolset.declaration import BLOCKED, Exempt, ToolDeclaration, ToolRisk
from server.services.media.batch_submission import (
    GenerationBatchToolRequest,
    cancel_generation_batch,
    get_generation_batch,
)
from server.services.runtime import (
    CallerContext,
    NoArguments,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    json_value,
)
from server.services.tasks.task_operations import (
    ActiveTasksResult,
    CancelTaskRequest,
    CancelTaskResult,
    ProjectCostRequest,
    RetryTaskDownloadRequest,
    cancel_task,
    cancel_task_summary,
    get_project_cost,
    get_project_cost_summary,
    list_active_tasks,
    list_active_tasks_summary,
    retry_task_download,
    retry_task_download_summary,
)


class GenerationStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    batch_id: str | None = Field(
        default=None,
        min_length=1,
        description="取自 generation_batch.batch_id。省略时列出当前项目全部排队和运行中任务。",
    )


class CancelGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    batch_id: str | None = Field(default=None, min_length=1, description="要取消的生成批次 ID，只取消仍在排队的成员。")
    task_id: str | None = Field(default=None, min_length=1, description="要取消的单个排队任务 ID，与 batch_id 二选一。")

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if (self.batch_id is None) == (self.task_id is None):
            raise ValueError("batch_id 和 task_id 必须且只能提供一个")
        return self


async def get_generation_status(
    request: ToolRequest[GenerationStatusRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    if request.value.batch_id is None:
        return await list_active_tasks(ToolRequest(NoArguments()), scope, caller, services)
    batch = GenerationBatchToolRequest(batch_id=request.value.batch_id)
    return await get_generation_batch(ToolRequest(batch), scope, caller, services)


async def cancel_generation(
    request: ToolRequest[CancelGenerationRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    if request.value.task_id is not None:
        task = CancelTaskRequest(task_id=request.value.task_id)
        return await cancel_task(ToolRequest(task), scope, caller, services)
    assert request.value.batch_id is not None
    batch = GenerationBatchToolRequest(batch_id=request.value.batch_id)
    return await cancel_generation_batch(ToolRequest(batch), scope, caller, services)


GET_GENERATION_STATUS = ToolDeclaration(
    name="get_generation_status",
    risk=ToolRisk.READ_ONLY,
    description="省略 batch_id 查询在途任务。传 batch_id 查询本项目批次状态，done=true 时附终态 generation_result。",
    request_model=GenerationStatusRequest,
    migration=Exempt("只读任务队列，升级失败时仍可查询已提交任务。"),
    domain_key="generation_batch",
    handler=get_generation_status,
    summary=lambda value: list_active_tasks_summary(value) if isinstance(value, ActiveTasksResult) else None,
    projection=lambda value: {
        "active_tasks" if isinstance(value, ActiveTasksResult) else "generation_batch": json_value(value)
    },
)

CANCEL_GENERATION = ToolDeclaration(
    name="cancel_generation",
    risk=ToolRisk.EDIT,
    description="按批次或单个任务取消本项目的排队项，不能取消运行中的任务。重复调用安全。",
    request_model=CancelGenerationRequest,
    migration=Exempt("只撤销排队任务，升级失败时仍可取消。"),
    domain_key="generation_batch_cancellation",
    handler=cancel_generation,
    summary=lambda value: cancel_task_summary(value) if isinstance(value, CancelTaskResult) else None,
    projection=lambda value: {
        "task_cancellation" if isinstance(value, CancelTaskResult) else "generation_batch_cancellation": json_value(
            value
        )
    },
)

RETRY_TASK_DOWNLOAD = ToolDeclaration(
    name="retry_task_download",
    risk=ToolRisk.EDIT,
    description=(
        "接续下载供应商侧已完成但取件失败（artifact_download_failed）的任务产物：严格仅接续取件，绝不新建付费生成。"
        "强制校验 task_id 归属当前项目；立即交由运行期下载器异步落盘，稍后刷新 get_generation_status 确认结果。"
    ),
    request_model=RetryTaskDownloadRequest,
    migration=BLOCKED,
    domain_key="task_download_retry",
    handler=retry_task_download,
    summary=retry_task_download_summary,
)

GET_PROJECT_COST = ToolDeclaration(
    name="get_project_cost",
    risk=ToolRisk.READ_ONLY,
    description=(
        "查询当前项目的实际用量。view=summary（默认）汇总已结束的生成与 Agent 调用，金额按币种统计。"
        "view=usage 分页查询调用明细，可按供应商、模型、时间或镜头筛选。生成前的费用估算请用 estimate_generation。"
    ),
    request_model=ProjectCostRequest,
    migration=Exempt("只读：查询使用记录，不写项目产物、不签发写入凭据。"),
    domain_key="project_cost",
    handler=get_project_cost,
    summary=get_project_cost_summary,
)

GENERATION_BATCH_TOOLS = (
    GET_GENERATION_STATUS,
    CANCEL_GENERATION,
    RETRY_TASK_DOWNLOAD,
    GET_PROJECT_COST,
)
