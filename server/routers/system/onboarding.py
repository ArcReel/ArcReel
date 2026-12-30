"""Onboarding 引导状态 APIs.

首次使用引导的「已看过」标记、引导进度事实、漏斗事件与示例项目。刻意与 `/system/config` 分开：
那条路由是配置面板的读写白名单，引导标记既不是用户可配置项，也不该被配置页的批量读写带上。

作用域：端点按「当前用户的引导状态」语义设计，身份走 `get_current_user` 解析；
标记本身今天落在实例级 `SystemSetting`（开源单用户形态）。将来引入多用户时，
替换下面的读写后端即可，端点契约不变。
"""

import asyncio
import json
from contextlib import suppress
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from lib.config.service import ConfigService
from lib.db import get_async_session
from lib.db.models import Agent, CustomProvider, ProviderCredential
from lib.db.models.session import AgentSession
from lib.db.models.task import Task
from lib.project.project_manager import get_project_manager
from lib.project.sample import is_onboarding_sample_project
from lib.telemetry.client import EventName, telemetry
from lib.telemetry.normalize import normalize_provider_host
from server.http.dependencies import get_config_service
from server.services.system.onboarding_sample import (
    ensure_onboarding_sample_project,
)

router = APIRouter()

ONBOARDING_SEEN_KEY = "onboarding_seen"
ONBOARDING_RECORDED_KEY = "onboarding_recorded_events"

_sample_lock = asyncio.Lock()
_event_lock = asyncio.Lock()

_EVENT_NAMES: dict[str, EventName] = {
    "exposed": "onboarding_exposed",
    "step_started": "onboarding_step_started",
    "step_completed": "onboarding_step_completed",
}


class OnboardingStatusResponse(BaseModel):
    seen: bool


class MarkOnboardingSeenRequest(BaseModel):
    action: Literal["completed", "skipped", "closed"] = "closed"


class OnboardingProgressResponse(BaseModel):
    sample_project: str | None
    first_project: str | None
    has_project: bool
    first_creation: bool


OnboardingStep = Literal["provider", "agent", "project"]


class OnboardingEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["exposed", "step_started", "step_completed"]
    step: OnboardingStep | None = None

    @model_validator(mode="after")
    def _step_matches_event(self) -> OnboardingEventRequest:
        if (self.event == "exposed") != (self.step is None):
            raise ValueError("step is required for step events and forbidden for exposed")
        return self


class ExternalLinkEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Literal["provider_key", "provider_site", "docs", "community"]
    surface: Literal["settings", "onboarding"]
    target_host: str = Field(
        max_length=253, pattern=r"^([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$"
    )

    @field_validator("target_host")
    @classmethod
    def public_host(cls, value: str) -> str:
        host = value.lower()
        if host == "docs.arc-reel.com":
            return host
        normalized = normalize_provider_host(f"https://{host}")
        if normalized in {"invalid", "local_or_intranet", "loopback", "private_ip", "public_ip"}:
            raise ValueError("Expected a public hostname")
        return normalized


class SampleProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locale: Literal["en", "zh", "ru", "vi"] = "en"


class SampleProjectResponse(BaseModel):
    name: str
    created: bool


async def _read_seen(svc: ConfigService) -> bool:
    return await svc.get_setting(ONBOARDING_SEEN_KEY) == "true"


@router.get("/onboarding/status", response_model=OnboardingStatusResponse)
async def get_onboarding_status(
    svc: Annotated[ConfigService, Depends(get_config_service)],
) -> OnboardingStatusResponse:
    """引导是否已看过。未设置视为未看过 —— 前端据此决定是否自动弹出。"""
    return OnboardingStatusResponse(seen=await _read_seen(svc))


@router.post("/onboarding/seen", response_model=OnboardingStatusResponse)
async def mark_onboarding_seen(
    svc: Annotated[ConfigService, Depends(get_config_service)],
    session: AsyncSession = Depends(get_async_session),
    body: Annotated[MarkOnboardingSeenRequest | None, Body()] = None,
) -> OnboardingStatusResponse:
    """标记引导已看过。幂等 —— 跳过/看完/关闭三条退出路径都打到这里。"""
    was_seen = await _read_seen(svc)
    await svc.set_setting(ONBOARDING_SEEN_KEY, "true")
    await session.commit()
    if not was_seen and telemetry.enabled:
        with suppress(Exception):
            providers = await session.scalar(
                select(func.count(ProviderCredential.id)).where(ProviderCredential.is_active)
            )
            custom = await session.scalar(select(func.count(CustomProvider.id)))
            agents = await session.scalar(select(func.count(Agent.id)))
            telemetry.record(
                "onboarding_closed",
                {
                    "exit_action": body.action if body is not None else "closed",
                    "configured_providers_count": (providers or 0) + (custom or 0),
                    "configured_agents_count": agents,
                },
            )
    return OnboardingStatusResponse(seen=True)


@router.get("/onboarding/progress", response_model=OnboardingProgressResponse)
async def get_onboarding_progress(
    session: AsyncSession = Depends(get_async_session),
) -> OnboardingProgressResponse:
    """第三个里程碑的服务端事实：按项目元数据区分示例与真实项目，并核验首次创作动作。"""
    manager = get_project_manager()

    def _scan() -> tuple[str | None, list[str]]:
        if not manager.projects_dir.exists():
            return None, []
        all_projects = manager.list_projects()
        samples: list[str] = []
        real_projects: list[str] = []
        for name in all_projects:
            if is_onboarding_sample_project(manager, name):
                samples.append(name)
            else:
                real_projects.append(name)
        sample_name = min(samples) if samples else None
        return sample_name, real_projects

    sample, projects = await asyncio.to_thread(_scan)
    first_creation = False
    if projects:
        task = await session.scalar(
            select(Task.task_id)
            .where(
                Task.project_name.in_(projects),
                Task.scope_kind == "project",
                Task.task_type != "voice_sample",
                ~Task.task_type.startswith("render_"),
            )
            .limit(1)
        )
        agent_session = None
        if task is None:
            agent_session = await session.scalar(
                select(AgentSession.id).where(AgentSession.project_name.in_(projects)).limit(1)
            )
        first_creation = task is not None or agent_session is not None
    return OnboardingProgressResponse(
        sample_project=sample,
        first_project=projects[0] if projects else None,
        has_project=bool(projects),
        first_creation=first_creation,
    )


@router.post("/external-link/event", status_code=204)
async def record_external_link(req: ExternalLinkEventRequest) -> Response:
    if telemetry.enabled:
        with suppress(Exception):
            telemetry.record("external_link_opened", req.model_dump())
    return Response(status_code=204)


@router.post("/onboarding/event", status_code=204)
async def record_onboarding_event(
    req: OnboardingEventRequest,
    svc: Annotated[ConfigService, Depends(get_config_service)],
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    """记录引导漏斗事件。曝光与里程碑完成按实例只记一次，避免每次加载重放已完成的里程碑。"""
    name = _EVENT_NAMES[req.event]
    if req.event == "step_started":
        telemetry.record(name, {"step": req.step})
        return Response(status_code=204)
    key = req.event if req.step is None else f"{req.event}:{req.step}"
    async with _event_lock:
        raw = await svc.get_setting(ONBOARDING_RECORDED_KEY)
        try:
            recorded = set(json.loads(raw)) if raw else set()
        except ValueError:
            recorded = set()
        if key in recorded:
            return Response(status_code=204)
        await svc.set_setting(ONBOARDING_RECORDED_KEY, json.dumps(sorted(recorded | {key})))
        await session.commit()
    telemetry.record(name, {"step": req.step} if req.step else {})
    return Response(status_code=204)


@router.post("/onboarding/sample-project", response_model=SampleProjectResponse)
async def open_sample_project(
    body: Annotated[SampleProjectRequest | None, Body()] = None,
) -> SampleProjectResponse:
    """打开示例项目。已存在且带示例标记时复用；否则以四语零成本模板创建真实可编辑项目。"""
    async with _sample_lock:
        result = await ensure_onboarding_sample_project(
            get_project_manager(),
            locale=(body or SampleProjectRequest()).locale,
        )
    telemetry.record("onboarding_sample_opened", {"created": result.created})
    return SampleProjectResponse(name=result.name, created=result.created)
