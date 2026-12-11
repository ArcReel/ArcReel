"""分镜图按实际图像通道检查全部参考图，验证拒绝点、请求内容和产物依据。"""

import base64
import io

import httpx2
import pytest
from PIL import Image

from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.backends.image_errors import ImageCapabilityError
from lib.custom_provider import make_provider_id
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.project.project_manager import ProjectManager
from server.services.tasks import generation_context, generation_tasks
from tests.fakes import (
    bind_session_factory,
    hook_claim_recheck,
    use_generation_context,
    use_project_manager,
)
from tests.http_capture import capture_http
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    fake_resolve_ctx,
    mutate_project_json,
    seed_eight_reference_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")

ITEM_ID = "E1S02"
STORYBOARD_PAYLOAD = {"script_file": "episode_1.json", "prompt": "queued prompt"}
FAKE_BACKEND_MODEL = "gpt-image-2"


def _patch_execution(monkeypatch, pm: ProjectManager, generator: FakeGenerator, *, limit: int | None) -> None:
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, fake_resolve_ctx(generator, image_max_reference_images=limit))


class TestStoryboardReferenceLimit:
    @pytest.mark.parametrize(
        ("asset_type", "asset_name"),
        [
            pytest.param("prop", "玉佩", id="last-prop-reference"),
            pytest.param("scene", "祠堂", id="scene-reference"),
        ],
    )
    async def test_reference_deleted_before_submit_aborts(self, tmp_path, monkeypatch, asset_type, asset_name):
        """装配参考图的登记在提交前被删，复核照旧拦下，供应商未收到提交。"""
        pm, project_path = seed_eight_reference_project(tmp_path)
        generator = FakeGenerator(project_path)
        _patch_execution(monkeypatch, pm, generator, limit=8)
        hook_claim_recheck(
            monkeypatch,
            before=lambda: ProjectArtifactManifestAdapter(project_path).delete_entry(
                ArtifactKey.asset_sheet(asset_type, asset_name)
            ),
        )

        with pytest.raises(ValueError, match="no longer registered"):
            await generation_tasks.execute_storyboard_task("demo", ITEM_ID, STORYBOARD_PAYLOAD)

        assert generator.image_calls == []


class TestOpenRouterCatalogLimit:
    """真实 OpenRouter backend：上限按模型目录声明的 input_references 给出，编排层按该值拒绝超限请求。"""

    MODEL = "vendor/three-refs"
    BASE_URL = "https://openrouter.ai/api/v1"

    @pytest.fixture
    async def openrouter_provider_id(self, db_factory, monkeypatch):
        bind_session_factory(monkeypatch, db_factory)
        async with db_factory() as session:
            provider = await CustomProviderRepository(session).create_provider(
                display_name="OpenRouter",
                discovery_format="openai",
                base_url=self.BASE_URL,
                api_key="k",
                models=[
                    {
                        "model_id": self.MODEL,
                        "display_name": self.MODEL,
                        "endpoint": "openrouter-images",
                        "is_default": True,
                        "is_enabled": True,
                    }
                ],
            )
            await session.commit()
            provider_id = make_provider_id(provider.id)
        with generation_context.bind_backend_cache():
            yield provider_id

    async def test_three_reference_model_rejects_overflow_before_submission(
        self, tmp_path, monkeypatch, openrouter_provider_id
    ):
        pm, project_path = seed_eight_reference_project(tmp_path)
        mutate_project_json(
            project_path, lambda p: p.__setitem__("image_provider_i2i", f"{openrouter_provider_id}/{self.MODEL}")
        )
        use_project_manager(monkeypatch, pm)
        catalog = {
            "data": [
                {
                    "id": self.MODEL,
                    "supported_parameters": {"input_references": {"type": "range", "min": 0, "max": 3}},
                }
            ]
        }
        buffer = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
        image_b64 = base64.b64encode(buffer.getvalue()).decode("ascii")

        with capture_http() as router:
            models = router.get(f"{self.BASE_URL}/images/models").mock(return_value=httpx2.Response(200, json=catalog))
            route = router.post(f"{self.BASE_URL}/images").mock(
                return_value=httpx2.Response(200, json={"data": [{"b64_json": image_b64}]})
            )
            with pytest.raises(ImageCapabilityError) as caught:
                await generation_tasks.execute_storyboard_task("demo", ITEM_ID, STORYBOARD_PAYLOAD)
            assert caught.value.params["limit"] == 3
            assert not route.called
            assert models.call_count == 1
