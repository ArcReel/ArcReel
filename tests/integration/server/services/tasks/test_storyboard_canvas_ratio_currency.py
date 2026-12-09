"""分镜图画布比例：执行器登记的依据与目标态规划器重建的依据走同一条项目比例规则，生成后判 current。"""

import pytest

from lib.artifacts.artifact_activation import active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus
from server.services.tasks import generation_tasks
from tests.fakes import use_generation_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    fake_resolve_ctx,
    mutate_project_json,
    seed_real_task_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")

ITEM_ID = "E1S02"
ARTIFACT_PATH = f"storyboards/scene_{ITEM_ID}.png"


@pytest.mark.parametrize(
    ("content_mode", "aspect_ratio", "expected_ratio"),
    [
        pytest.param("drama", None, "16:9", id="drama-missing-ratio"),
        pytest.param("narration", {"storyboards": "4:3", "videos": "9:16"}, "4:3", id="per-resource-ratio"),
        pytest.param("narration", {"videos": "16:9"}, "9:16", id="per-resource-ratio-without-storyboards"),
    ],
)
async def test_generated_storyboard_is_current_against_the_target_state(
    tmp_path, monkeypatch, content_mode, aspect_ratio, expected_ratio
):
    pm, project_path = seed_real_task_project(tmp_path, register_sheets=True)

    def _set_ratio(project: dict) -> None:
        project["content_mode"] = content_mode
        if aspect_ratio is None:
            project.pop("aspect_ratio", None)
        else:
            project["aspect_ratio"] = aspect_ratio

    mutate_project_json(project_path, _set_ratio)
    generator = FakeGenerator(project_path)
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, fake_resolve_ctx(generator))

    await generation_tasks.execute_storyboard_task(
        "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": "queued prompt"}
    )

    assert generator.image_calls[0]["aspect_ratio"] == expected_ratio
    resolver = active_artifact_currency_resolver(project_path, pm.load_project("demo"))
    comparison = resolver.compare(ArtifactKey.episode_storyboard(1, ITEM_ID), artifact_path=ARTIFACT_PATH)
    assert comparison.status is ArtifactStatus.CURRENT
