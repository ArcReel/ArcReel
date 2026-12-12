"""定向工具的声明：制作计划、模型能力与统一提示词预览。"""

from pydantic import BaseModel

from lib.workflow.workflow_plan import WorkflowPlan, WorkflowPlanRequest
from server.agent_toolset.declaration import READ_CHECK, Exempt, ToolDeclaration, ToolRisk
from server.services.project.orientation import (
    ModelCapabilitiesRequest,
    PromptPreviewRequest,
    get_model_capabilities,
    get_prompt_preview,
    get_workflow_plan,
)


class WorkflowPlanOutput(BaseModel):
    workflow_plan: WorkflowPlan


GET_WORKFLOW_PLAN = ToolDeclaration(
    name="get_workflow_plan",
    risk=ToolRisk.READ_ONLY,
    description=(
        "读取项目权威制作计划：现状、操作准入 status.operations、步骤、阻断项、活动任务与建议 next_action。"
        "资产图与资产任务仅覆盖目标集引用资产（查全项目资产进度请用 get_asset_sheet_status）。"
        "只读；数据升级失败时仅报告 project_migration_failed。"
    ),
    request_model=WorkflowPlanRequest,
    output_model=WorkflowPlanOutput,
    migration=READ_CHECK,
    domain_key="workflow_plan",
    handler=get_workflow_plan,
)

GET_MODEL_CAPABILITIES = ToolDeclaration(
    name="get_model_capabilities",
    risk=ToolRisk.READ_ONLY,
    description=(
        "查询项目当前图像（t2i/i2i 参考图上限）、视频模型能力（支持时长、参考生视频与尾帧档位及项目偏好）、"
        "宫格能力（large_grid_allowed、max_cell_count 及可选单集 reference_inputs）"
        "与/或音频模型能力（TTS 能力与可用音色列表）。"
        "media_type 可选 image / video / grid / audio，省略时同时返回全部。只读，不向供应商发请求。"
    ),
    request_model=ModelCapabilitiesRequest,
    migration=Exempt("只读：查询模型能力与项目偏好，不读写产物清单、不签发写入凭据；迁移失败时仍须可用。"),
    domain_key="model_capabilities",
    handler=get_model_capabilities,
)

GET_PROMPT_PREVIEW = ToolDeclaration(
    name="get_prompt_preview",
    risk=ToolRisk.READ_ONLY,
    description=(
        "统一提示词预览：渲染目标最终送进图像/视频模型的逐字提示词（与真实生成同一渲染出口），不可用侧返回稳定 unavailable 原因码。"
        "支持 target_type=script_item（分镜/参考视频单元）、character / scene / prop / product（资产图）与 character_derivative（角色衍生图，可选传 description 草稿覆盖）。"
        "只读，不产生费用；升级失败时返回 project_migration_failed。"
    ),
    request_model=PromptPreviewRequest,
    migration=READ_CHECK,
    domain_key="prompt_preview",
    handler=get_prompt_preview,
)

ORIENTATION_TOOLS = (GET_WORKFLOW_PLAN, GET_MODEL_CAPABILITIES, GET_PROMPT_PREVIEW)

__all__ = [
    "GET_MODEL_CAPABILITIES",
    "GET_PROMPT_PREVIEW",
    "GET_WORKFLOW_PLAN",
    "ORIENTATION_TOOLS",
]
