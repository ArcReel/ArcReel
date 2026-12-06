"""分镜图与分镜视频的集范围批量：选目标、跳过项、整批准入与提交，落在真实项目目录与真实队列上。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from lib.artifacts.artifact_currency import resolve_current_artifact_target
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestEntry, ProjectArtifactManifestAdapter
from lib.db.base import DEFAULT_USER_ID
from lib.generation.batch_admission import BatchAdmissionDecision
from lib.generation.generation_queue import GenerationQueue
from lib.generation.video_request_facts import VideoRequestCostFacts
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_manager import ProjectManager
from server.services.admission.cost_estimation import load_video_price_source, quote_video_request_from_price
from server.services.admission.storyboard_batch import (
    BatchSkip,
    BatchSkipReason,
    StoryboardBatchEpisodeNotFound,
    StoryboardBatchRouteMismatch,
    estimate_storyboard_video_batch_cost,
    load_storyboard_image_batch_plan,
    load_storyboard_video_batch_plan,
    storyboard_image_prompt,
    submit_storyboard_image_batch,
    submit_storyboard_video_batch,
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
async def zero_reference_model(board_projects, session_factory, configure_storyboard_image_model):
    model_key, model_id = await configure_storyboard_image_model(session_factory, limit=0)
    board_projects.update_project(PROJECT, lambda project: project.update(image_provider_i2i=model_key))
    return model_id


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


def _claim_stale(board_projects: ProjectManager, key: ArtifactKey, relative_path: str) -> None:
    ProjectArtifactManifestAdapter(board_projects.get_project_path(PROJECT)).put_entry(
        key, ArtifactManifestEntry(artifact_path=relative_path, basis_digest=f"sha256-v1:{'a' * 64}")
    )


def _with_storyboard(board_projects: ProjectManager, segment_id: str) -> dict:
    """带一张现行分镜图的分镜：图先落盘并登记，剧本随后写入。"""

    relative_path = f"storyboards/scene_{segment_id}.png"
    _write_media(board_projects, relative_path)
    return _segment(segment_id, generated_assets={"storyboard_image": relative_path})


def _claim_storyboards(board_projects: ProjectManager, *segment_ids: str) -> None:
    for segment_id in segment_ids:
        _claim_current(board_projects, ArtifactKey.episode_storyboard(1, segment_id))


class TestStoryboardImagePrompt:
    def test_structured_prompt_carries_one_style_line(self) -> None:
        segment = {
            "segment_id": "E1S01",
            "image_prompt": {
                "scene": "村口黄昏",
                "composition": {"shot_type": "Medium Shot", "lighting": "暖光", "ambiance": "薄雾"},
            },
        }
        out = storyboard_image_prompt(segment, "真人电视剧风格", "Soft light", "segment_id")

        assert out.count("Style:") == 1
        assert out.startswith("Style: 真人电视剧风格\nVisual style: Soft light")

    def test_unstructured_prompt_keeps_one_style_line(self) -> None:
        segment = {"segment_id": "E1S02", "image_prompt": "村口黄昏的长镜头"}
        out = storyboard_image_prompt(segment, "真人电视剧风格", "", "segment_id")

        assert out.count("Style:") == 1
        assert "\n\n村口黄昏的长镜头\n\n" in out
        assert out.endswith("\n\nAvoid: 水印、多余文字、Logo")

    def test_missing_prompt_is_refused(self) -> None:
        with pytest.raises(ValueError, match="E1S03"):
            storyboard_image_prompt({"segment_id": "E1S03", "image_prompt": None}, "", "", "segment_id")


async def test_image_batch_targets_segments_without_a_usable_storyboard(
    board_projects: ProjectManager, board_queue: GenerationQueue
) -> None:
    done = _with_storyboard(board_projects, "E1S01")
    stale = _with_storyboard(board_projects, "E1S02")
    _write_episode(
        board_projects,
        [
            done,
            stale,
            _segment("E1S03"),
            _segment("E1S04", image_prompt=None),
            _segment("E1S05", characters_in_segment=["无名氏"]),
            _segment("E1S06", segment_break=True),
        ],
    )
    _claim_storyboards(board_projects, "E1S01")
    _claim_stale(board_projects, ArtifactKey.episode_storyboard(1, "E1S02"), "storyboards/scene_E1S02.png")

    _loaded, plan = await load_storyboard_image_batch_plan(
        board_projects, board_queue, project_name=PROJECT, episode_id=1, user_id=DEFAULT_USER_ID
    )

    assert plan.new_task_ids == ["E1S03", "E1S06"]
    assert plan.skips == (
        BatchSkip("E1S04", BatchSkipReason.MISSING_PROMPT),
        BatchSkip("E1S05", BatchSkipReason.REFERENCE_UNAVAILABLE),
    )
    assert dict(plan.lanes) == {"E1S03": "i2i", "E1S06": "t2i"}


async def test_image_batch_counts_planned_previous_storyboard_and_submits_other_shots(
    board_projects, board_queue, zero_reference_model
):
    _write_episode(board_projects, [_segment("E1S01"), _segment("E1S02"), _segment("E1S03", segment_break=True)])
    _, plan = await load_storyboard_image_batch_plan(
        board_projects, board_queue, project_name=PROJECT, episode_id=1, user_id=DEFAULT_USER_ID
    )
    assert plan.new_task_ids == ["E1S01", "E1S03"]
    problem = next(item.problem for item in plan.preflight.items if item.unit_id == "E1S02")
    assert problem.code == "image_reference_images_exceeded"
    assert problem.params == {
        "model": zero_reference_model,
        "limit": 0,
        "count": 1,
        "names": "E1S01",
        "previous_storyboard": "E1S01",
    }
    _, enqueued, _ = await submit_storyboard_image_batch(
        plan, project_name=PROJECT, queue=board_queue, source="webui", user_id=DEFAULT_USER_ID
    )
    assert [task.resource_id for task in enqueued] == ["E1S01", "E1S03"]


async def test_image_batch_reports_a_segment_already_generating_and_submits_the_rest(
    board_projects: ProjectManager, board_queue: GenerationQueue
) -> None:
    _write_episode(board_projects, [_segment("E1S01"), _segment("E1S02"), _segment("E1S03", segment_break=True)])
    await board_queue.enqueue_task(
        project_name=PROJECT,
        task_type="storyboard",
        media_type="image",
        resource_id="E1S01",
        payload={"prompt": "村口黄昏"},
        script_file="episode_1.json",
        source="webui",
        user_id=DEFAULT_USER_ID,
    )

    _loaded, plan = await load_storyboard_image_batch_plan(
        board_projects, board_queue, project_name=PROJECT, episode_id=1, user_id=DEFAULT_USER_ID
    )
    assert plan.new_task_ids == ["E1S02", "E1S03"]
    assert plan.skips == (BatchSkip("E1S01", BatchSkipReason.GENERATING),)

    batch, enqueued, failures = await submit_storyboard_image_batch(
        plan, project_name=PROJECT, queue=board_queue, source="webui", user_id=DEFAULT_USER_ID
    )

    assert failures == []
    assert {task.resource_id for task in enqueued} == {"E1S01", "E1S02", "E1S03"}
    assert next(task for task in enqueued if task.resource_id == "E1S01").deduped
    assert [member.unit_id for member in batch.members] == ["E1S01", "E1S02", "E1S03"]


async def test_image_batch_counts_active_previous_even_when_it_cannot_join_the_batch(
    board_projects, board_queue, zero_reference_model
):
    _write_episode(board_projects, [_segment("E1S01", image_prompt=None), _segment("E1S02")])
    await board_queue.enqueue_task(
        project_name=PROJECT,
        task_type="storyboard",
        media_type="image",
        resource_id="E1S01",
        payload={"prompt": "村口黄昏"},
        script_file="episode_1.json",
        source="webui",
        user_id=DEFAULT_USER_ID,
    )

    _, plan = await load_storyboard_image_batch_plan(
        board_projects, board_queue, project_name=PROJECT, episode_id=1, user_id=DEFAULT_USER_ID
    )

    assert plan.task_specs(source="webui") == []
    problem = next(item.problem for item in plan.preflight.items if item.unit_id == "E1S02")
    assert problem is not None
    assert problem.code == "image_reference_images_exceeded"
    assert problem.params == {
        "model": zero_reference_model,
        "limit": 0,
        "count": 1,
        "names": "E1S01",
        "previous_storyboard": "E1S01",
    }


@pytest.mark.parametrize("finish_before_query", [True, False], ids=["before-probe", "after-probe"])
async def test_image_batch_counts_previous_that_finishes_during_queue_probe(
    board_projects, board_queue, monkeypatch, finish_before_query, zero_reference_model
):
    target = _segment("E1S02")
    _write_episode(board_projects, [_segment("E1S01"), target])
    previous = await board_queue.enqueue_task(
        project_name=PROJECT,
        task_type="storyboard",
        media_type="image",
        resource_id="E1S01",
        payload={"prompt": "村口黄昏"},
        script_file="episode_1.json",
        source="webui",
        user_id=DEFAULT_USER_ID,
    )
    assert await board_queue.claim_next_task("image")
    original_probe = board_queue.get_active_tasks_for_resources

    def commit_previous():
        first = _with_storyboard(board_projects, "E1S01")
        _write_episode(board_projects, [first, target])
        _claim_storyboards(board_projects, "E1S01")

    async def finish_previous():
        await run_sync_transaction(commit_previous)
        assert await board_queue.mark_task_succeeded(previous["task_id"], {"file_path": "storyboards/scene_E1S01.png"})

    async def probe(**kwargs):
        if finish_before_query:
            await finish_previous()
        active = await original_probe(**kwargs)
        if not finish_before_query:
            await finish_previous()
        return active

    monkeypatch.setattr(board_queue, "get_active_tasks_for_resources", probe)
    _, plan = await load_storyboard_image_batch_plan(
        board_projects, board_queue, project_name=PROJECT, episode_id=1, user_id=DEFAULT_USER_ID
    )

    assert plan.task_specs(source="webui") == []
    assert [item.unit_id for item in plan.preflight.skipped] == ["E1S01"]
    problem = next(item.problem for item in plan.preflight.items if item.unit_id == "E1S02")
    assert problem is not None
    assert problem.code == "image_reference_images_exceeded"
    assert problem.params == {
        "model": zero_reference_model,
        "limit": 0,
        "count": 1,
        "names": "E1S01",
        "previous_storyboard": "E1S01",
    }


async def test_image_batch_rejects_an_unknown_episode_and_a_reference_project(
    board_projects: ProjectManager, board_queue: GenerationQueue
) -> None:
    _write_episode(board_projects, [_segment("E1S01")])
    with pytest.raises(StoryboardBatchEpisodeNotFound):
        await load_storyboard_image_batch_plan(
            board_projects, board_queue, project_name=PROJECT, episode_id=9, user_id=DEFAULT_USER_ID
        )

    board_projects.update_project(PROJECT, lambda project: project.update({"generation_mode": "reference_video"}))
    with pytest.raises(StoryboardBatchRouteMismatch):
        await load_storyboard_image_batch_plan(
            board_projects, board_queue, project_name=PROJECT, episode_id=1, user_id=DEFAULT_USER_ID
        )


async def test_video_batch_submits_only_the_half_that_has_storyboards(
    board_projects: ProjectManager, board_queue: GenerationQueue
) -> None:
    first, second = _with_storyboard(board_projects, "E1S01"), _with_storyboard(board_projects, "E1S02")
    _write_episode(board_projects, [first, second, _segment("E1S03"), _segment("E1S04")])
    _claim_storyboards(board_projects, "E1S01", "E1S02")

    plan = await load_storyboard_video_batch_plan(
        board_projects,
        board_queue,
        project_name=PROJECT,
        episode_id=1,
        user_id=DEFAULT_USER_ID,
        video_request_facts=make_video_request_facts(),
    )

    assert plan.target_ids == ["E1S01", "E1S02"]
    assert plan.skips == (
        BatchSkip("E1S03", BatchSkipReason.MISSING_STORYBOARD),
        BatchSkip("E1S04", BatchSkipReason.MISSING_STORYBOARD),
    )
    assert plan.admission.decision is BatchAdmissionDecision.ADMITTED

    batch, enqueued, failures = await submit_storyboard_video_batch(
        plan, project_name=PROJECT, queue=board_queue, source="webui", user_id=DEFAULT_USER_ID
    )

    assert failures == []
    assert sorted(task.resource_id for task in enqueued) == ["E1S01", "E1S02"]
    assert [member.unit_id for member in batch.members] == ["E1S01", "E1S02"]
    tasks = await board_queue.get_active_tasks_for_resources(
        project_name=PROJECT,
        task_type="video",
        resource_ids=["E1S01", "E1S02", "E1S03"],
        script_file="episode_1.json",
        user_id=DEFAULT_USER_ID,
    )
    assert sorted(task["resource_id"] for task in tasks) == ["E1S01", "E1S02"]


async def test_video_batch_leaves_stale_videos_out_and_lists_prompt_and_generating_skips(
    board_projects: ProjectManager, board_queue: GenerationQueue
) -> None:
    stale = _with_storyboard(board_projects, "E1S01")
    stale["generated_assets"]["video_clip"] = "videos/scene_E1S01.mp4"
    _write_media(board_projects, "videos/scene_E1S01.mp4")
    no_prompt = _with_storyboard(board_projects, "E1S02")
    no_prompt["video_prompt"] = None
    busy = _with_storyboard(board_projects, "E1S03")
    _write_episode(board_projects, [stale, no_prompt, busy])
    _claim_storyboards(board_projects, "E1S01", "E1S02", "E1S03")
    _claim_stale(board_projects, ArtifactKey.episode_video(1, "E1S01"), "videos/scene_E1S01.mp4")
    await board_queue.enqueue_task(
        project_name=PROJECT,
        task_type="video",
        media_type="video",
        resource_id="E1S03",
        payload={"prompt": "镜头平移"},
        script_file="episode_1.json",
        source="webui",
        user_id=DEFAULT_USER_ID,
    )

    plan = await load_storyboard_video_batch_plan(
        board_projects,
        board_queue,
        project_name=PROJECT,
        episode_id=1,
        user_id=DEFAULT_USER_ID,
        video_request_facts=make_video_request_facts(),
    )

    assert plan.target_ids == []
    assert plan.skips == (
        BatchSkip("E1S02", BatchSkipReason.MISSING_PROMPT),
        BatchSkip("E1S03", BatchSkipReason.GENERATING),
    )


async def test_video_batch_is_refused_whole_when_one_target_fails_admission(
    board_projects: ProjectManager, board_queue: GenerationQueue
) -> None:
    board_projects.add_character(PROJECT, "Alice", "勇敢的少女")
    healthy = _with_storyboard(board_projects, "E1S01")
    gap = _with_storyboard(board_projects, "E1S02")
    _write_episode(board_projects, [healthy, gap])
    _claim_storyboards(board_projects, "E1S01", "E1S02")
    with board_projects.locked_script(PROJECT, "episode_1.json") as script:
        script["segments"][1]["characters_in_segment"] = ["Alice"]

    plan = await load_storyboard_video_batch_plan(
        board_projects,
        board_queue,
        project_name=PROJECT,
        episode_id=1,
        user_id=DEFAULT_USER_ID,
        video_request_facts=make_video_request_facts(),
    )

    assert plan.admission.decision is BatchAdmissionDecision.BLOCKED
    refused = {unit.unit_id: [problem.code for problem in unit.problems] for unit in plan.admission.tickets}
    assert refused["E1S02"] == ["reference_asset_missing"]
    with pytest.raises(ValueError, match="整批准入未通过"):
        await submit_storyboard_video_batch(
            plan, project_name=PROJECT, queue=board_queue, source="webui", user_id=DEFAULT_USER_ID
        )
    tasks = await board_queue.get_active_tasks_for_resources(
        project_name=PROJECT,
        task_type="video",
        resource_ids=["E1S01", "E1S02"],
        script_file="episode_1.json",
        user_id=DEFAULT_USER_ID,
    )
    assert tasks == []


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


async def test_video_batch_blocks_pending_authoring_even_when_video_prompt_is_non_empty(
    board_projects: ProjectManager, board_queue: GenerationQueue
) -> None:
    """分镜图生视频批量规划中，pending_authoring=True 的分镜即使 video_prompt 非空也硬阻断整批。"""

    healthy = _with_storyboard(board_projects, "E1S01")
    pending = _with_storyboard(board_projects, "E1S02")
    pending["video_prompt"] = "碰巧非空的视频提示词"
    pending["pending_authoring"] = True
    _write_episode(board_projects, [healthy, pending])
    _claim_storyboards(board_projects, "E1S01", "E1S02")

    plan = await load_storyboard_video_batch_plan(
        board_projects,
        board_queue,
        project_name=PROJECT,
        episode_id=1,
        user_id=DEFAULT_USER_ID,
        video_request_facts=make_video_request_facts(),
    )

    assert plan.admission.decision is BatchAdmissionDecision.BLOCKED
    refused = {unit.unit_id: [problem.code for problem in unit.problems] for unit in plan.admission.tickets}
    assert refused["E1S02"] == ["script_prompt_pending"]
    with pytest.raises(ValueError, match="整批准入未通过"):
        await submit_storyboard_video_batch(
            plan, project_name=PROJECT, queue=board_queue, source="webui", user_id=DEFAULT_USER_ID
        )
    tasks = await board_queue.get_active_tasks_for_resources(
        project_name=PROJECT,
        task_type="video",
        resource_ids=["E1S01", "E1S02"],
        script_file="episode_1.json",
        user_id=DEFAULT_USER_ID,
    )
    assert tasks == []
