"""Agent 工具测试共享的装配、替身与 helper；``fake_ctx`` 等 fixture 在 ``tests/integration/server/conftest.py``。"""

import json
from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, Literal, overload

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from lib.config.resolver import ConfigResolver
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.generation.generation_queue import GenerationQueue, get_generation_queue
from lib.generation.generation_queue_client import batch_enqueue_and_wait
from lib.generation.generation_result import (
    GenerationBatchResult,
)
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.agent_toolset.declaration import AgentToolDeclaration, ToolDeclaration, invoke_declaration
from server.agent_toolset.envelope import json_value
from server.agent_toolset.toolset import AGENT_TOOLSET
from server.mcp.session_mcp import (
    SESSION_MCP_PATH,
    SessionMCPHost,
    SessionMCPTokenGrant,
    SessionMCPTokenRegistry,
)
from server.services.project import workflow_planner
from server.services.runtime import (
    BatchWaiter,
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
)
from server.text_generation import TextGenerationResult
from tests.factories import make_video_request_facts
from tests.fakes import FakeConfigResolver, use_text_generator


def read_generation_result(out: dict[str, Any] | ToolOutcome[Any]) -> GenerationBatchResult:
    """Read the structured contract out of a tool response, never its text."""

    if isinstance(out, ToolOutcome):
        assert isinstance(out.value, dict)
        return GenerationBatchResult.model_validate(out.value["generation_result"])
    return GenerationBatchResult.model_validate(out["generation_result"])


class ToolHarness:
    """一次 Agent 工具调用的装配：会话项目、调用方与 ``Services``；项目管理器、能力解析器与队列可换成替身。

    ``services`` 每次按当前属性重建，用例改了 ``config_resolver`` 等属性后下一次调用即生效。
    """

    def __init__(
        self,
        project_name: str,
        data_root: Path,
        pm: ProjectManager | None = None,
        *,
        config_resolver: ConfigResolver | None = None,
        caller: CallerContext | None = None,
        queue: GenerationQueue | None = None,
    ):
        self.project_name = project_name
        self.data_root = data_root
        self.pm: ProjectManager = pm if pm is not None else ProjectManager(data_root)
        self.config_resolver = config_resolver
        self.caller = caller or CallerContext(
            user_id=DEFAULT_USER_ID,
            source="session_mcp",
            batch_waiter=batch_enqueue_and_wait,
        )
        self.queue = queue or get_generation_queue()

    @property
    def project_path(self) -> Path:
        return self.pm.get_project_path(self.project_name)

    @property
    def scope(self) -> ProjectScope:
        return ProjectScope(project_name=self.project_name, data_root=self.data_root)

    @property
    def services(self) -> Services:
        return Services(
            projects=self.pm,
            workflow_planner=workflow_planner.get_workflow_planner(self.pm),
            capabilities=self.config_resolver or ConfigResolver(async_session_factory),
            queue=self.queue,
        )


@overload
async def run_declared_tool[ResultT](
    declaration: ToolDeclaration[Any, ResultT],
    ctx: ToolHarness,
    arguments: dict[str, Any],
    *,
    batch_waiter: BatchWaiter | None = None,
    **collaborators: Any,
) -> ToolOutcome[ResultT]: ...


@overload
async def run_declared_tool(
    declaration: str,
    ctx: ToolHarness,
    arguments: dict[str, Any],
    *,
    batch_waiter: BatchWaiter | None = None,
    **collaborators: Any,
) -> ToolOutcome[Any]: ...


async def run_declared_tool(
    declaration: ToolDeclaration[Any, Any] | str,
    ctx: ToolHarness,
    arguments: dict[str, Any],
    *,
    batch_waiter: BatchWaiter | None = None,
    **collaborators: Any,
) -> ToolOutcome[Any]:
    """经工具声明的共享入口（两宿主同一入口）调用，拿到 handler 的 ``ToolOutcome``。

    ``declaration`` 可传声明或工具名；未显式传入 ``batch_waiter`` 时沿用 ``ctx.caller`` 的等待语义；
    ``collaborators`` 作为 handler 的关键字参数注入领域协作者替身。
    """

    if isinstance(declaration, str):
        found = next(item for item in AGENT_TOOLSET if item.name == declaration)
        assert isinstance(found, ToolDeclaration), f"{declaration} 不作用于项目"
        declaration = found
    if collaborators:
        declaration = replace(declaration, handler=partial(declaration.handler, **collaborators))
    caller = replace(ctx.caller, batch_waiter=batch_waiter) if batch_waiter is not None else ctx.caller
    return await invoke_declaration(declaration, arguments, ctx.scope, caller, ctx.services)


def said(outcome: ToolOutcome[Any]) -> str:
    """结果的可读文本：失败时的 problem detail，文本生成的 message，其余为值的 JSON。"""

    if outcome.problem is not None:
        return outcome.problem.detail
    if isinstance(outcome.value, TextGenerationResult):
        return outcome.value.message
    return json.dumps(json_value(outcome.value), ensure_ascii=False)


def problem_of(outcome: ToolOutcome[Any]) -> ToolProblem:
    assert outcome.problem is not None, outcome.value
    return outcome.problem


async def run_generate_videos(
    ctx: ToolHarness,
    target: dict[str, Any],
    *,
    script: str = "episode_1.json",
    preview: bool = False,
    batch_waiter: BatchWaiter | None = None,
    **arguments: Any,
) -> ToolOutcome[Any]:
    """经工具声明预检或提交视频批次。"""

    return await run_declared_tool(
        "preview_video_generation" if preview else "submit_video_generation",
        ctx,
        {"script": script, "target": target, **arguments},
        batch_waiter=batch_waiter,
    )


CLAIMED_BASIS_DIGEST = "sha256-v1:" + "a" * 64


def fake_reference_projection(
    slot_for=None,
    calls: list[str] | None = None,
):
    """Agent 工具测试用的 in-process request projection adapter。"""

    async def _project(*, project, script, unit, options=None, **_kwargs):
        from lib.script.reference_video.request_projection import (
            ReferenceUnitRequestProjector,
            ResolvedReferenceAsset,
            unit_reference_declarations,
        )

        references = unit_reference_declarations(project, unit)
        generation_type = "r2v" if references else "i2v"
        if calls is not None:
            calls.append(generation_type)
        if slot_for is None:
            requested_seconds = int(unit.get("duration_seconds") or 8)
        else:
            requested_seconds = int(slot_for(None, unit).seconds)

        async def _request_facts(generation_type):
            return make_video_request_facts(
                route="reference_video",
                generation_type=generation_type,
                provider_id="fake",
                model_id=f"fake-{generation_type}",
                resolution="1080p",
                supported_durations=(requested_seconds,),
                allowed_durations=(requested_seconds,),
                max_reference_images=9,
                audio_switch_controllable=True,
            )

        class _Available:
            def is_available(self, asset):
                del asset
                return True

        resolved_assets = [
            ResolvedReferenceAsset(path=Path(f"{reference.type}/{reference.name}.png"), reference=reference)
            for reference in references
        ]
        return await ReferenceUnitRequestProjector(_request_facts, _Available()).project_current(
            project=project,
            script=script,
            unit=unit,
            resolved_assets=resolved_assets,
            options=options,
        )

    return _project


def fake_caps_resolver(**kwargs: Any) -> Any:
    """构造假能力解析器（见 ``tests.fakes.FakeConfigResolver``）。

    返回值按 ``Any`` 交出：注入点标注的是生产的 ``ConfigResolver``，替身只实现被调到的那几个
    方法，逐个调用点写类型豁免不如在这唯一的构造点交出去。
    """
    return FakeConfigResolver(**kwargs)


def use_fake_caps(fake_ctx: ToolHarness, **kwargs: Any) -> Any:
    """给这个会话装上假能力解析器并返回它。

    ``ToolHarness.config_resolver`` 经 ``Services.capabilities`` 透传给能力 dict 与图像能力的取值器（如
    ``get_video_capabilities`` 的能力载荷、图生图能力闸）。时长档位与声音档不经它：那些读视频请求
    事实，用例用 ``set_video_request_facts`` / ``video_request_facts`` 提供。
    """
    resolver = fake_caps_resolver(**kwargs)
    fake_ctx.config_resolver = resolver
    return resolver


def activate_unbound_project(fake_ctx: ToolHarness, *, generation_mode: str = "storyboard") -> None:
    project = fake_ctx.pm.project_payload
    project.update(
        {
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "content_mode": "narration",
            "generation_mode": generation_mode,
            "episodes": [],
        }
    )
    (fake_ctx.project_path / "project.json").write_text(json.dumps(project), encoding="utf-8")


def reference_video_script(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "content_mode": "narration",
        "episode": 1,
        "video_units": [
            {
                "unit_id": "E1U1",
                "text": "@张三 推门",
                "duration_seconds": 5,
            }
        ],
    }
    payload.update(overrides)
    return payload


def use_reference_route(fake_ctx: ToolHarness) -> None:
    """把 fake 项目切到参考生视频——生成模式是项目级事实，剧本不携带戳。"""
    fake_ctx.pm.project_payload["generation_mode"] = "reference_video"


def rv_generator_returning(
    units: list[dict], captured: dict[str, Any] | None = None, *, new_assets: list[dict] | None = None
):
    """构造返回指定扁平 units JSON 的假 TextGenerator.create（可选捕获 task_type / project_name）。"""

    class _FakeGenerator:
        async def generate(self, _request, project_name=None):
            if captured is not None:
                captured["generate_project_name"] = project_name

            class _R:
                text = json.dumps({"units": units, "new_assets": new_assets or []}, ensure_ascii=False)

            return _R()

    async def fake_create(task_type, project_name=None, **kwargs):
        if captured is not None:
            captured["task_type"] = task_type
            captured["create_project_name"] = project_name
            captured["purpose"] = kwargs.get("purpose")
        return _FakeGenerator()

    return fake_create


_RV_NOVEL = "张三在村口等人"


def _rv_project(fake_ctx: ToolHarness, generation_mode: str = "reference_video") -> None:
    """把项目声明成参考生视频路径。

    盘上的 project.json 与 pm 的内存视图同步。
    """
    fake_ctx.pm.project_payload["content_mode"] = "narration"
    fake_ctx.pm.project_payload["generation_mode"] = generation_mode
    (fake_ctx.project_path / "project.json").write_text(
        json.dumps(fake_ctx.pm.project_payload, ensure_ascii=False),
        encoding="utf-8",
    )


def rv_source(fake_ctx: ToolHarness) -> None:
    _rv_project(fake_ctx)
    src = fake_ctx.project_path / "source"
    src.mkdir(parents=True)
    (src / "episode_1.txt").write_text(_RV_NOVEL, encoding="utf-8")


def rv_unit(text: str, *, duration: int = 8, source_text: str = _RV_NOVEL) -> dict:
    """script_plan 的 LLM 产出形状：一层扁平（时长 + 原文锚 + 引用语法正文）。"""
    return {"duration_seconds": duration, "source_text": source_text, "text": text}


def rv_script_plan_path(fake_ctx: ToolHarness):
    return fake_ctx.project_path / "drafts" / "episode_1" / "script_plan_reference_units.json"


async def run_rv_split(
    fake_ctx: ToolHarness, monkeypatch, units: list[dict], *, new_assets: list[dict] | None = None, **caps_kwargs
) -> ToolOutcome[Any]:

    use_fake_caps(fake_ctx, **caps_kwargs)
    use_text_generator(monkeypatch, rv_generator_returning(units, new_assets=new_assets))
    return await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1})


def nr_source(fake_ctx: ToolHarness) -> None:
    _rv_project(fake_ctx, generation_mode="storyboard")
    src = fake_ctx.project_path / "source"
    src.mkdir(parents=True)
    (src / "episode_1.txt").write_text(_RV_NOVEL, encoding="utf-8")


def nr_generator_returning(
    segments: list[dict], captured: dict[str, Any] | None = None, *, new_assets: list[dict] | None = None
):
    """构造返回指定 segments JSON 的假 TextGenerator.create（可选捕获 task_type / project_name）。"""

    class _FakeGenerator:
        async def generate(self, _request, project_name=None):
            if captured is not None:
                captured["generate_project_name"] = project_name
                captured["response_schema"] = _request.response_schema

            class _R:
                text = json.dumps(
                    {"episode": 1, "segments": segments, "new_assets": new_assets or []}, ensure_ascii=False
                )

            return _R()

    async def fake_create(task_type, project_name=None, **kwargs):
        if captured is not None:
            captured["task_type"] = task_type
            captured["create_project_name"] = project_name
            captured["purpose"] = kwargs.get("purpose")
        return _FakeGenerator()

    return fake_create


def nr_segment(segment_id="E1S01", duration=4, novel_text="张三走向村口。", **extra):
    seg = {
        "segment_id": segment_id,
        "novel_text": novel_text,
        "duration_seconds": duration,
        "segment_break": False,
        "characters_in_segment": [],
        "scenes": [],
        "props": [],
    }
    seg.update(extra)
    return seg


_DRAMA_NOVEL = "三年后，阿离回到山门。"


def drama_scene(**overrides) -> dict:
    scene = {
        "scene_id": "E1S01",
        "duration_seconds": 4,
        "segment_break": False,
        "characters_in_scene": ["阿离"],
        "scenes": [],
        "props": [],
        "scene_description": "阿离站在山门前。",
        "utterances": [{"kind": "dialogue", "speaker": "阿离", "text": "我回来了。"}],
        "source_text": _DRAMA_NOVEL,
    }
    scene.update(overrides)
    return scene


@asynccontextmanager
async def session_mcp_client(
    *,
    project_name: str,
    data_root: Path,
    user_id: str = DEFAULT_USER_ID,
    role: Literal["main", "review"] = "main",
    declarations: Iterable[AgentToolDeclaration] | None = None,
    services_factory: Callable[[SessionMCPTokenGrant], Services] | None = None,
) -> AsyncGenerator[Client]:
    """Open an authenticated in-process MCP client against the real ``SessionMCPHost``."""
    registry = SessionMCPTokenRegistry()
    host_kwargs: dict[str, Any] = {"registry": registry, "services_factory": services_factory}
    if declarations is not None:
        host_kwargs["declarations"] = declarations
    host = SessionMCPHost(**host_kwargs)
    issued = registry.issue(
        session_id="sess-test",
        project_name=project_name,
        data_root=data_root,
        user_id=user_id,
        role=role,
    )
    async with (
        host.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=host),
            base_url="http://127.0.0.1",
            headers={"Authorization": f"Bearer {issued.token}", "Host": "127.0.0.1"},
            follow_redirects=True,
        ) as http_client,
        Client(streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=http_client)) as session,
    ):
        yield session
