"""3D 导演台：免费模板、只读检查与需创作者确认的文本提案。"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from lib.director.planning import TemplateName
from lib.director.scene import DirectorScene
from server.http.auth import reject_embedded_agent
from server.services.director import planning
from server.services.director.scenes import Shot

router = APIRouter(prefix="/projects/{project_name}/episodes/{episode}/shots/{resource_id}/director")
type Target = Annotated[Shot, Depends(Shot)]


class TemplateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    template: TemplateName


class ContinuityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scene: DirectorScene


@router.post("/propose")
async def propose_template(shot: Target, body: TemplateRequest) -> planning.Proposal:
    return await asyncio.to_thread(
        planning.propose_director_scene, shot.project_name, shot.episode, shot.resource_id, template=body.template
    )


@router.post("/continuity")
async def check_scene(shot: Target, body: ContinuityRequest) -> planning.Proposal:
    return await asyncio.to_thread(planning.inspect_scene, shot, body.scene)


@router.post("/propose/text", dependencies=[Depends(reject_embedded_agent)])
async def propose_text(shot: Target, body: planning.TextProposalRequest) -> planning.Proposal:
    return await planning.propose_with_text(shot, body)
