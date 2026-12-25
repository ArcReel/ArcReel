from fastapi import FastAPI

from lib.generation.generation_queue import GenerationQueue
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import generate
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import bind_session_factory, use_generation_queue, use_project_manager


def build_generation_app(
    monkeypatch, pm: ProjectManager, db_factory, *, queue: GenerationQueue | None = None, user_id: str = "default"
) -> tuple[FastAPI, GenerationQueue]:
    queue = queue or GenerationQueue(session_factory=db_factory, project_manager=pm)
    bind_session_factory(monkeypatch, db_factory)
    use_project_manager(monkeypatch, pm)
    use_generation_queue(monkeypatch, queue)
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id=user_id, sub="testuser", role="admin")
    app.include_router(generate.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app, queue
