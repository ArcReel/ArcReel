"""3D 导演台的项目级工具。提案只返回候选片场，唯一写入口是版本化草稿保存。"""

import asyncio
from collections.abc import Awaitable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.director.planning import TemplateName
from lib.i18n import _ as translate
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_manager import bind_project_manager
from server.agent_toolset.declaration import BLOCKED, ToolDeclaration
from server.services.director import planning, scenes
from server.services.runtime import (
    EPISODE_ID_DESCRIPTION,
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    tool_problem,
)


class GetDirectorSceneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    episode: PositiveEpisode = Field(description=EPISODE_ID_DESCRIPTION)
    resource_id: str = Field(description="正式剧本中的普通分镜 ID（segment_id 或 scene_id）")

    def shot(self, scope: ProjectScope) -> scenes.Shot:
        return scenes.Shot(scope.project_name, self.episode, self.resource_id)


class ProposeDirectorSceneRequest(GetDirectorSceneRequest):
    template: TemplateName = Field(
        description="免费模板：single 单人、dialogue 双人对话、reverse 越肩反打、trio 三人布局"
    )


class SaveDirectorDraftRequest(GetDirectorSceneRequest, scenes.SaveDraft):
    """沿用 Web 的完整草稿、绑定令牌和预期修订号校验。"""


async def _run[T](services: Services, operation: Awaitable[T]) -> ToolOutcome[T]:
    # 共享服务从当前上下文取项目管理器；会话授权的数据根可能与进程默认值不同。
    with bind_project_manager(services.projects):
        try:
            return ToolOutcome(value=await operation)
        except ApiError as exc:
            params: dict[str, Any] = exc.params
            return tool_problem(translate(exc.key, **params), code=exc.key, params=params or None)


async def get_director_scene(
    request: ToolRequest[GetDirectorSceneRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[scenes.DirectorState]:
    return await _run(services, asyncio.to_thread(scenes.read_state, request.value.shot(scope)))


async def propose_director_scene(
    request: ToolRequest[ProposeDirectorSceneRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[planning.Proposal]:
    args = request.value
    return await _run(
        services,
        asyncio.to_thread(
            planning.propose_director_scene, scope.project_name, args.episode, args.resource_id, template=args.template
        ),
    )


async def save_director_draft(
    request: ToolRequest[SaveDirectorDraftRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[scenes.DirectorState]:
    return await _run(services, run_sync_transaction(scenes.save_draft, request.value.shot(scope), request.value))


GET_DIRECTOR_SCENE = ToolDeclaration(
    name="get_director_scene",
    description="只读查询分镜的 3D 片场草稿、可用角色、画幅与已应用构图信息。保存草稿时须沿用本次的 revision 和 binding_token。",
    request_model=GetDirectorSceneRequest,
    migration=BLOCKED,
    domain_key="director_scene",
    handler=get_director_scene,
    read_only=True,
)

PROPOSE_DIRECTOR_SCENE = ToolDeclaration(
    name="propose_director_scene",
    description="用免费本地模板提出分镜的候选片场，不调用模型、不保存、不截图、不应用、不生成媒体。保存需另调 save_director_draft。",
    request_model=ProposeDirectorSceneRequest,
    migration=BLOCKED,
    domain_key="director_proposal",
    handler=propose_director_scene,
)

SAVE_DIRECTOR_DRAFT = ToolDeclaration(
    name="save_director_draft",
    description=(
        "只保存完整片场草稿 scene。expected_revision 和 binding_token 取自本次读取或提案返回的 revision 和 binding_token。"
        "冲突时重新读取并比对，不覆盖新编辑。不会截图、应用或生成媒体；应用须由用户在 Web 导演台预览确认。"
    ),
    request_model=SaveDirectorDraftRequest,
    migration=BLOCKED,
    domain_key="director_scene",
    handler=save_director_draft,
)

DIRECTOR_TOOLS = (GET_DIRECTOR_SCENE, PROPOSE_DIRECTOR_SCENE, SAVE_DIRECTOR_DRAFT)
