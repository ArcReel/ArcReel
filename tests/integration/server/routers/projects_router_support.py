"""server.routers.projects.projects 测试共享的真实项目构建与 client helper。"""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.backends.providers import CallStatus
from lib.db.models.api_call import ApiCall
from lib.db.repositories.session_repo import SessionRepository
from lib.db.repositories.task_repo import TaskRepository
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.projects import projects
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import bind_session_factory, use_project_manager


def create_real_project(
    pm: ProjectManager,
    name: str = "ready",
    *,
    title: str = "Ready",
    style: str = "Anime",
    content_mode: str = "drama",
    generation_mode: str = "storyboard",
    aspect_ratio: str = "9:16",
    extras: dict[str, Any] | None = None,
    episodes: list[dict[str, Any]] | None = None,
    scripts: dict[str, dict[str, Any]] | None = None,
    narration: dict[str, Any] | None = None,
    target_duration: int | None = None,
    brief: str | None = None,
    overview: dict[str, Any] | None = None,
    characters: dict[str, Any] | None = None,
) -> Path:
    """在真实 ``ProjectManager`` 下落盘项目与剧本，供路由集成测试共用。"""
    pm.create_project(name, content_mode=content_mode)
    meta_extras = {"generation_mode": generation_mode, **(extras or {})}
    pm.create_project_metadata(
        name,
        title=title,
        style=style,
        content_mode=content_mode,
        aspect_ratio=aspect_ratio,
        extras=meta_extras,
        narration=narration,
        target_duration=target_duration,
        brief=brief,
    )
    if episodes is not None or overview is not None or characters is not None:

        def _patch(project: dict[str, Any]) -> None:
            if episodes is not None:
                project["episodes"] = episodes
            if overview is not None:
                project["overview"] = overview
            if characters is not None:
                project["characters"] = characters

        pm.update_project(name, _patch)
    for filename, payload in (scripts or {}).items():
        pm.save_script(name, payload, filename)
    return pm.get_project_path(name)


def build_projects_client(monkeypatch, pm: ProjectManager, summaries=None, *, session_factory=None) -> TestClient:
    """挂接真实 ``ProjectManager``（及可选 ``session_factory`` / ``summaries``）的 projects 路由客户端。"""
    use_project_manager(monkeypatch, pm)
    if session_factory is not None:
        bind_session_factory(monkeypatch, session_factory)

    app = FastAPI()
    if summaries is not None:
        app.dependency_overrides[projects.get_project_summary_service] = lambda: summaries
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(projects.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(projects.self_auth_router, prefix="/api/v1")
    register_error_handlers(app)
    return TestClient(app, raise_server_exceptions=False)


def override(client: TestClient, dependency: Callable[..., Any], provider: Callable[..., Any]) -> None:
    """给 ``build_projects_client`` 建好的 app 补挂依赖覆盖（``TestClient.app`` 的静态类型只是裸 ASGI 可调用）。"""
    cast(FastAPI, client.app).dependency_overrides[dependency] = provider


async def seed_project_records(db_factory) -> dict[str, str]:
    """给项目 demo 留下排队中与执行中的任务各一个、一条有费用的调用记录和一个助手会话，返回两个任务的 id。"""
    async with db_factory() as session:
        repo = TaskRepository(session)
        queued = await repo.enqueue(
            project_name="demo", task_type="storyboard", media_type="image", resource_id="E1S01"
        )
        running = await repo.enqueue(project_name="demo", task_type="video", media_type="video", resource_id="E1S02")
        claimed = await repo.claim_next("video")
        assert (claimed or {})["task_id"] == running["task_id"]
        session.add(
            ApiCall(
                project_name="demo",
                call_type="video",
                model="veo",
                provider="gemini",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
                cost_amount=1.5,
                currency="USD",
                segment_id="E1S02",
                task_id=running["task_id"],
            )
        )
        await session.commit()
        await SessionRepository(session).create("demo", "sdk-old-demo", title="旧会话")
    return {"queued": queued["task_id"], "running": running["task_id"]}
