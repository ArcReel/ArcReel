from fastapi import FastAPI
from httpx2 import Response

from lib.custom_provider import make_provider_id
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.generation.generation_queue import GenerationQueue
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import generate
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import bind_session_factory, use_generation_queue, use_project_manager
from tests.speech_contract_cases import SpeechContractCase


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


async def configure_image_provider(session_factory, projects: ProjectManager, project_name: str) -> None:
    async with session_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Images",
            discovery_format="openai",
            base_url="https://api.example.com",
            api_key="test",
            models=[
                {
                    "model_id": "text-image",
                    "display_name": "Text image",
                    "endpoint": "openai-images-generations",
                    "entry_binding": "alibaba/wan2.7-image",
                },
                {
                    "model_id": "edit-image",
                    "display_name": "Edit image",
                    "endpoint": "openai-images-edits",
                    "entry_binding": "alibaba/wan2.7-image",
                    "multiplier": 2.0,
                },
            ],
        )
        provider_id = make_provider_id(provider.id)
        await session.commit()
    projects.update_project(
        project_name,
        lambda project: project.update(
            {
                "image_provider_t2i": f"{provider_id}/text-image",
                "image_provider_i2i": f"{provider_id}/edit-image",
            }
        ),
    )


def assert_mixed_speech_rejected(response: Response, case: SpeechContractCase) -> None:
    assert response.status_code == 409
    detail = response.json()["detail"]
    problem = detail["problems"][0]
    assert detail["allowed"] is False
    assert detail["unit_id"] == case.unit_id
    assert problem["code"] == "mixed_speech"
    assert [tuple(location["path"]) for location in problem["locations"]] == list(case.expected_locations)
    assert [location["line"] for location in problem["locations"]] == list(case.expected_lines)
    assert problem["reason"] == "character_and_narrator_mixed"
    assert problem["action"] == "replan_unit"
