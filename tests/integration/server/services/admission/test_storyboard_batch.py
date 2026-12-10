"""分镜图与分镜视频的集范围批量：选目标、跳过项、整批准入与提交，落在真实项目目录与真实队列上。"""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from lib.artifacts.artifact_currency import resolve_current_artifact_target
from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.db.base import DEFAULT_USER_ID
from lib.generation.generation_queue import GenerationQueue
from lib.generation.video_request_facts import VideoRequestCostFacts
from lib.project.project_manager import ProjectManager
from server.services.admission.cost_estimation import load_video_price_source, quote_video_request_from_price
from server.services.admission.storyboard_batch import (
    estimate_storyboard_video_batch_cost,
    load_storyboard_video_batch_plan,
)
from tests.factories import make_video_request_facts
from tests.fakes import bind_session_factory

PROJECT = "demo"


@pytest.fixture
def board_projects(tmp_path: Path) -> ProjectManager:
    manager = ProjectManager(tmp_path / "projects")
    manager.create_project(PROJECT)
    manager.create_project_metadata(PROJECT, "Demo", content_mode="narration")
    return manager


@pytest.fixture
async def board_queue(
    session_factory, board_projects: ProjectManager, monkeypatch: pytest.MonkeyPatch
) -> GenerationQueue:
    bind_session_factory(monkeypatch, session_factory)
    generation_queue = GenerationQueue(session_factory=session_factory, project_manager=board_projects)
    await generation_queue.acquire_or_renew_worker_lease(name="default", owner_id="worker-a", ttl_seconds=60)
    return generation_queue


def _segment(segment_id: str, **overrides: object) -> dict:
    segment: dict = {
        "segment_id": segment_id,
        "novel_text": "黄昏时分，风吹过村口。",
        "image_prompt": "村口黄昏",
        "video_prompt": {"action": "镜头平移", "camera_motion": "Pan", "ambiance_audio": "风声"},
        "duration_seconds": 4,
        "generated_assets": {},
    }
    segment.update(overrides)
    return segment


def _write_episode(board_projects: ProjectManager, segments: list[dict]) -> None:
    scripts = board_projects.get_project_path(PROJECT) / "scripts"
    scripts.mkdir(exist_ok=True)
    script = {"episode": 1, "title": "第一集", "content_mode": "narration", "segments": segments}
    (scripts / "episode_1.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    board_projects.add_episode(PROJECT, 1, "第一集", "scripts/episode_1.json")


def _write_media(board_projects: ProjectManager, relative_path: str) -> None:
    path = board_projects.get_project_path(PROJECT) / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(relative_path.encode("utf-8"))


def _claim_current(board_projects: ProjectManager, key: ArtifactKey) -> None:
    project_dir = board_projects.get_project_path(PROJECT)
    entry = resolve_current_artifact_target(project_dir, key)
    assert entry is not None
    ProjectArtifactManifestAdapter(project_dir).put_entry(key, entry)


def _with_storyboard(board_projects: ProjectManager, segment_id: str) -> dict:
    """带一张现行分镜图的分镜：图先落盘并登记，剧本随后写入。"""

    relative_path = f"storyboards/scene_{segment_id}.png"
    _write_media(board_projects, relative_path)
    return _segment(segment_id, generated_assets={"storyboard_image": relative_path})


def _claim_storyboards(board_projects: ProjectManager, *segment_ids: str) -> None:
    for segment_id in segment_ids:
        _claim_current(board_projects, ArtifactKey.episode_storyboard(1, segment_id))


async def test_video_batch_cost_sums_each_target_at_its_planned_duration(
    board_projects: ProjectManager, board_queue: GenerationQueue, session_factory
) -> None:
    short = _with_storyboard(board_projects, "E1S01")
    long = _with_storyboard(board_projects, "E1S02")
    long["duration_seconds"] = 8
    _write_episode(board_projects, [short, long])
    _claim_storyboards(board_projects, "E1S01", "E1S02")
    facts = make_video_request_facts()

    plan = await load_storyboard_video_batch_plan(
        board_projects,
        board_queue,
        project_name=PROJECT,
        episode_id=1,
        user_id=DEFAULT_USER_ID,
        video_request_facts=facts,
    )
    estimated = await estimate_storyboard_video_batch_cost(plan, session_factory)

    async with session_factory() as session:
        source = await load_video_price_source(session, facts.provider_id, facts.model_id)
    expected = [
        quote_video_request_from_price(
            VideoRequestCostFacts(facts, seconds, aspect_ratio=plan.video_aspect_ratio, has_first_frame=True), source
        )
        for seconds in (4, 8)
    ]
    short, long_ = (quote.amount for quote in expected)
    assert short is not None
    assert long_ is not None
    assert estimated.total == {expected[0].currency: pytest.approx(short + long_)}
    assert estimated.unpriced_count == 0
    assert long_ > short > 0


async def test_video_batch_cost_totals_the_priced_targets_and_counts_a_target_without_planned_duration(
    board_projects: ProjectManager, board_queue: GenerationQueue, session_factory
) -> None:
    planned = _with_storyboard(board_projects, "E1S01")
    unplanned = _with_storyboard(board_projects, "E1S02")
    unplanned.pop("duration_seconds")
    _write_episode(board_projects, [planned, unplanned])
    _claim_storyboards(board_projects, "E1S01", "E1S02")
    facts = make_video_request_facts()

    plan = await load_storyboard_video_batch_plan(
        board_projects,
        board_queue,
        project_name=PROJECT,
        episode_id=1,
        user_id=DEFAULT_USER_ID,
        video_request_facts=facts,
    )
    estimated = await estimate_storyboard_video_batch_cost(plan, session_factory)

    async with session_factory() as session:
        source = await load_video_price_source(session, facts.provider_id, facts.model_id)
    only = quote_video_request_from_price(
        VideoRequestCostFacts(facts, 4, aspect_ratio=plan.video_aspect_ratio, has_first_frame=True), source
    )
    assert only.amount is not None
    assert plan.target_ids == ["E1S01", "E1S02"]
    assert estimated.total == {only.currency: pytest.approx(only.amount)}
    assert estimated.unpriced_count == 1
    assert estimated.to_payload() == {"estimated_cost": estimated.total, "unpriced_count": 1}


async def test_video_batch_cost_counts_every_target_when_no_target_has_planned_duration(
    board_projects: ProjectManager, board_queue: GenerationQueue, session_factory
) -> None:
    unplanned = _with_storyboard(board_projects, "E1S01")
    unplanned.pop("duration_seconds")
    _write_episode(board_projects, [unplanned])
    _claim_storyboards(board_projects, "E1S01")

    plan = await load_storyboard_video_batch_plan(
        board_projects,
        board_queue,
        project_name=PROJECT,
        episode_id=1,
        user_id=DEFAULT_USER_ID,
        video_request_facts=make_video_request_facts(),
    )

    assert plan.target_ids == ["E1S01"]
    estimated = await estimate_storyboard_video_batch_cost(plan, session_factory)
    assert (estimated.total, estimated.unpriced_count) == ({}, 1)
    assert estimated.to_payload() == {"estimated_cost": None, "unpriced_count": 1}


async def test_video_batch_cost_counts_targets_whose_converted_meter_has_no_estimate(
    board_projects: ProjectManager, board_queue: GenerationQueue, session_factory
) -> None:
    """视频 token 需要按像素数换算；宽高比交给上游自适应时没有估算值，整批预估把这些目标列入未定价。"""

    first = _with_storyboard(board_projects, "E1S01")
    second = _with_storyboard(board_projects, "E1S02")
    _write_episode(board_projects, [first, second])
    _claim_storyboards(board_projects, "E1S01", "E1S02")
    facts = make_video_request_facts(provider_id="ark", model_id="doubao-seedance-2-0-260128", resolution="720p")

    plan = await load_storyboard_video_batch_plan(
        board_projects,
        board_queue,
        project_name=PROJECT,
        episode_id=1,
        user_id=DEFAULT_USER_ID,
        video_request_facts=facts,
    )
    adaptive = replace(plan, video_aspect_ratio="adaptive")

    priced = await estimate_storyboard_video_batch_cost(plan, session_factory)
    estimated = await estimate_storyboard_video_batch_cost(adaptive, session_factory)

    assert priced.unpriced_count == 0
    assert priced.total.get("CNY", 0) > 0
    assert (estimated.total, estimated.unpriced_count) == ({}, 2)
