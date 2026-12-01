from __future__ import annotations

import json
from pathlib import Path

import pytest

from lib.project.project_manager import ProjectManager
from lib.workflow.workflow_plan import build_workflow_plan
from lib.workflow.workflow_state import WorkflowStateService
from tests.factories import register_project_sources


def _make_project(tmp_path: Path, content_mode: str, generation_mode: str = "storyboard") -> ProjectManager:
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    extras = {"generation_mode": generation_mode, "grid_storyboard": False}
    if content_mode == "ad":
        pm.create_project_metadata("demo", "Demo", "", content_mode, extras=extras, target_duration=30)
    else:
        pm.create_project_metadata("demo", "Demo", "", content_mode, extras=extras)
    return pm


@pytest.mark.parametrize(
    ("content_mode", "generation_mode", "expected_kind", "expected_artifact"),
    [
        ("drama", "storyboard", "drama", "drafts/episode_1/script_plan_normalized_script.json"),
        ("narration", "storyboard", "narration", "drafts/episode_1/script_plan_segments.json"),
        ("drama", "reference_video", "reference_video", "drafts/episode_1/script_plan_reference_units.json"),
        ("narration", "reference_video", "reference_video", "drafts/episode_1/script_plan_reference_units.json"),
    ],
)
def test_prepare_script_plan_returns_host_agnostic_args_for_episodic_modes(
    tmp_path: Path,
    content_mode: str,
    generation_mode: str,
    expected_kind: str,
    expected_artifact: str,
) -> None:
    pm = _make_project(tmp_path, content_mode, generation_mode=generation_mode)
    register_project_sources(pm, "demo", own_episodes=("第一集原文",))

    status = WorkflowStateService(pm).get_status("demo", 1)
    plan = build_workflow_plan(status)

    assert plan.next_action.type == "prepare_script_plan"
    assert plan.next_action.args == {
        "episode_id": 1,
        "script_plan_kind": expected_kind,
        "required_artifact": expected_artifact,
    }
    assert "preprocessor" not in json.dumps(plan.model_dump(mode="json"))


@pytest.mark.parametrize("generation_mode", ["storyboard", "reference_video"])
def test_ad_mode_never_routes_to_prepare_script_plan_or_preprocessor(
    tmp_path: Path,
    generation_mode: str,
) -> None:
    pm = _make_project(tmp_path, "ad", generation_mode=generation_mode)
    pm.update_project("demo", lambda project: project.update({"brief": "新品推广短片"}))

    status = WorkflowStateService(pm).get_status("demo", 1)
    plan = build_workflow_plan(status)

    assert status.operations["prepare_script_plan"].state == "not_applicable"
    assert plan.next_action.type == "generate_script"
    assert plan.next_action.args == {"episode_id": 1}
    assert "preprocessor" not in json.dumps(plan.model_dump(mode="json"))
