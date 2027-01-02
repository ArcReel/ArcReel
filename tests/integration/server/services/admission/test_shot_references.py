import json
from types import SimpleNamespace
from typing import Any

import pytest

from lib.artifacts.artifact_activation import active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.generation_input import project_input_observation, storyboard_image_input
from lib.config.resolver import ConfigResolver
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import batch_enqueue_only
from server.services.admission.storyboard_batch import plan_storyboard_image_batch
from server.services.media.generation import GenerationRequest, estimate_generation
from server.services.runtime import CallerContext, ProjectScope, ToolRequest
from server.services.tasks.generation_tasks import execute_storyboard_task
from tests.fakes import use_generation_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    fake_resolve_ctx,
    register_stale_visual_claim,
    seed_current_storyboard,
    seed_real_task_project,
)


@pytest.fixture
def boards(tmp_path, db_factory, monkeypatch):
    async def available(*args):
        return None

    async def limit(*args):
        return 1, "test/model"

    monkeypatch.setattr("server.services.admission.storyboard_batch.image_lane_problem", available)
    monkeypatch.setattr("server.services.admission.storyboard_batch.reference_image_limit", limit)
    script = {
        "episode": 1,
        "segments": [
            {"segment_id": "E1S03", "image_prompt": "反打", "shot_reference": {"episode": 1, "shot_id": "E1S02"}},
            {"segment_id": "E1S02", "image_prompt": "近景", "shot_reference": {"episode": 1, "shot_id": "E1S01"}},
            {"segment_id": "E1S01", "image_prompt": "全景"},
        ],
    }
    pm, root = seed_real_task_project(tmp_path, script=script)
    project = pm.load_project("demo")

    async def plan(ids=None):
        return await plan_storyboard_image_batch(
            project_name="demo",
            project=project,
            script=script,
            script_file="episode_1.json",
            episode=1,
            resolver=active_artifact_currency_resolver(root, project),
            project_path=root,
            capabilities=ConfigResolver(db_factory),
            requested_ids=ids,
        )

    return pm, root, project, script, plan


@pytest.mark.usefixtures("bound_db_factory")
async def test_chain_waits_for_fresh_image_then_cascades_failure(boards, db_factory, monkeypatch):
    pm, root, _, _, plan = boards
    batch = await plan()
    assert batch.target_ids == ["E1S01", "E1S02", "E1S03"]
    assert batch.lanes == {"E1S01": "t2i", "E1S02": "i2i", "E1S03": "i2i"}
    queue = GenerationQueue(session_factory=db_factory, project_manager=pm)
    tasks, errors = await batch_enqueue_only(
        project_name="demo", specs=batch.task_specs(source="webui"), require_worker=False, queue=queue
    )
    assert not errors
    first = await queue.claim_next_task("image")
    assert first
    assert first["resource_id"] == "E1S01"
    assert await queue.claim_next_task("image") is None
    seed_current_storyboard(root)
    await queue.mark_task_succeeded(first["task_id"], {})
    second = await queue.claim_next_task("image")
    assert second
    assert second["resource_id"] == "E1S02"

    class FailingGenerator(FakeGenerator):
        async def generate_image_async(self, **kwargs):
            self.image_calls.append(kwargs)
            raise RuntimeError("provider error")

    generator = FailingGenerator(root)
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, fake_resolve_ctx(generator, image_max_reference_images=1))
    with pytest.raises(RuntimeError, match="provider error"):
        await execute_storyboard_task("demo", "E1S02", second["payload"])
    (call,) = generator.image_calls
    assert list(call["reference_sources"].values()) == [root / "storyboards/scene_E1S01.png"]
    prompt = call["prompt"]
    assert all(
        word in prompt for word in ("图1", "光影", "色调", "服装", "道具", "空间", "构图与机位以本镜描述为准", "近景")
    )
    await queue.mark_task_failed(second["task_id"], "provider error")
    assert await queue.claim_next_task("image") is None
    third = await queue.get_task(tasks[2].task_id)
    assert third
    assert third["status"] == "failed"
    assert "cascade_blocked_dependency" in third["error_message"]


async def test_blocked_parent_and_cycles_never_submit_descendants(boards):
    _, _, _, script, plan = boards
    script["segments"][2]["image_prompt"] = None
    blocked = await plan()
    assert not blocked.target_ids
    assert {i.unit_id: i.problem.code for i in blocked.preflight.items} == {
        "E1S01": "script_prompt_pending",
        "E1S02": "generation_dependency_failed",
        "E1S03": "generation_dependency_failed",
    }
    script["segments"][2].update(image_prompt="全景", shot_reference={"episode": 1, "shot_id": "E1S03"})
    cycle = await plan()
    assert not cycle.target_ids
    assert {i.problem.code for i in cycle.preflight.items} == {"shot_reference_cycle"}


async def test_cross_episode_uses_only_an_existing_bound_image(boards):
    _, root, project, script, plan = boards
    project["episodes"].append({"episode": 2, "script_file": "scripts/other.json"})
    script["segments"][0]["shot_reference"] = {"episode": 2, "shot_id": "E2S01"}
    other = root / "scripts/other.json"
    row = {"segment_id": "E2S01"}

    def save():
        other.write_text(json.dumps({"episode": 2, "segments": [row]}))

    save()
    missing = await plan(["E1S03"])
    assert not missing.target_ids
    assert missing.preflight.items[0].problem.code == "shot_reference_image_missing"
    path = "storyboards/scene_E2S01.png"
    (root / path).write_bytes(b"image")
    row["generated_assets"] = {"storyboard_image": path}
    save()
    register_stale_visual_claim(root, ArtifactKey.episode_storyboard(2, "E2S01"), path)
    ready = await plan(["E1S03"])
    assert ready.target_ids == ["E1S03"]
    assert not ready.dependencies
    image = storyboard_image_input(project, script, resource_id="E1S03", observation=project_input_observation(root))
    assert image.references[0].visual.path == root / path
    row["shot_reference"] = {"episode": 1, "shot_id": "E1S03"}
    save()
    assert (await plan(["E1S03"])).preflight.items[0].problem.code == "shot_reference_cycle"
    other.write_text(json.dumps({"episode": 2, "segments": []}))
    assert (await plan(["E1S03"])).preflight.items[0].problem.code == "shot_reference_missing"


@pytest.mark.usefixtures("bound_db_factory")
async def test_estimate_blocks_dependents_of_generating_parent(boards, db_factory):
    pm, root, _, _, plan = boards
    batch = await plan(["E1S01"])
    queue = GenerationQueue(session_factory=db_factory, project_manager=pm)
    _, errors = await batch_enqueue_only(
        project_name="demo", specs=batch.task_specs(source="webui"), require_worker=False, queue=queue
    )
    assert not errors
    fake_services: Any = SimpleNamespace(
        projects=pm, sessions=db_factory, queue=queue, capabilities=ConfigResolver(db_factory)
    )
    args = GenerationRequest.model_validate({"target": "storyboards", "episode_id": 1})
    outcome = await estimate_generation(
        ToolRequest(args),
        ProjectScope(project_name="demo", data_root=root.parent),
        CallerContext(source="webui", user_id="default"),
        fake_services,
    )
    assert outcome.problem is None
    assert isinstance(outcome.value, dict)
    assert outcome.value["targets"] == []
    assert {item["unit_id"]: item["reason"] for item in outcome.value["skipped"]} == {
        "E1S01": "generating",
        "E1S02": "generation_dependency_failed",
        "E1S03": "generation_dependency_failed",
    }
    seed_current_storyboard(root)
    only_child = GenerationRequest.model_validate({"target": "storyboards", "episode_id": 1, "unit_ids": ["E1S02"]})
    child_outcome = await estimate_generation(
        ToolRequest(only_child),
        ProjectScope(project_name="demo", data_root=root.parent),
        CallerContext(source="webui", user_id="default"),
        fake_services,
    )
    assert child_outcome.problem is None
    assert isinstance(child_outcome.value, dict)
    assert child_outcome.value["targets"] == []
    assert {item["unit_id"]: item["reason"] for item in child_outcome.value["skipped"]} == {
        "E1S02": "generation_dependency_failed",
    }
