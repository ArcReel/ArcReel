import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from arcreel_catalog_core import DecisionFacts
from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.backends.decision_backends import DecisionResponse, DecisionUsage, ScoreAnswer, ScoreQuestion
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import Task
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.db.repositories.task_repo import TaskRepository
from lib.generation.generation_queue import GenerationQueue, claimed_media_task
from lib.generation.result_sink import CandidatePick, SelectionSuperseded, candidate_pick
from lib.infra.media_probe import probe_video_frame_times
from lib.project.project_change_hints import register_project_change_batch_listener
from lib.telemetry.client import TelemetryClient, telemetry
from lib.video_review.signals import VideoSignals, detect_signals
from lib.video_runtime.decision import EffectiveDecisionTarget
from server.services.currency.resource_versions import ListResourceVersionsRequest, list_resource_versions
from server.services.decision_service import DecisionService
from server.services.media_evaluation.coordinator import PostGenerationCoordinator
from server.services.media_evaluation.post_generation import (
    EvaluationGrounding,
    SavedMedia,
    evaluate_media,
    rank_candidates,
    select_candidate,
)
from server.services.media_evaluation.rubrics import evaluation_record, evaluation_request
from server.services.project.project_retirement import retiring_project
from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest
from tests.factories import image_bytes, make_test_video_with_audio_tail
from tests.fakes import use_project_manager
from tests.http_capture import capture_http
from tests.integration.server.services.tasks.generation_tasks_support import seed_real_task_project


def response(integrity: float = 4, fulfillment: float | None = 4):
    answers = {"integrity": ScoreAnswer(integrity, 0.8)}
    if fulfillment is not None:
        answers["fulfillment"] = ScoreAnswer(fulfillment, 0.54)
    return DecisionResponse(answers, DecisionUsage())


def best_candidate(tasks: list[Task], history: dict) -> int | None:
    ranking = rank_candidates(tasks, history)
    return ranking.winner if ranking else None


@pytest.mark.parametrize(
    ("integrity", "fulfillment", "score"),
    [
        (4, 4, 100),
        (3, 3, 75),
        (2, 2, 50),
        (4, 0, 30),
        (0, 4, 35),
        (8, -2, 30),
        (3, None, 75),
    ],
)
def test_score_rewards_both_integrity_and_fulfillment(integrity, fulfillment, score):
    record = evaluation_record(
        response(integrity, fulfillment),
        None,
        EvaluationGrounding("material", {}),
        mode="image",
        model="m",
        audio_disabled=False,
    )
    assert record.score == score
    assert record.confidence == (0.8 if fulfillment is None else 0.54)
    assert record.low_confidence == (fulfillment is not None)
    assert record.evidence
    assert record.evidence["scores"]["integrity"] == integrity


def test_promptless_material_only_asks_about_intrinsic_quality():
    from lib.backends.decision_backends import DecisionMediaSlot

    request = evaluation_request(
        DecisionMediaSlot("image", "image", b"jpeg", "image/jpeg"),
        EvaluationGrounding("material", {"aspect_ratio": "1:1"}),
        mode="image",
        resolution=None,
        audio_disabled=False,
    )
    assert list(request.questions) == ["integrity"]


@pytest.mark.parametrize(
    ("params", "state", "score"),
    [
        ({}, "missing", 35),
        ({"generate_audio": True}, "missing", 35),
        ({"generate_audio": False}, "disabled", 100),
        ({"generation_options": {"generate_audio": False}}, "disabled", 100),
    ],
)
@pytest.mark.parametrize("audio_state", ["absent", "silent"])
async def test_missing_expected_dialogue_caps_score_unless_disabled(
    tmp_path, monkeypatch, params, state, score, audio_state
):
    from server.services.media_evaluation import post_generation

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    monkeypatch.setattr(post_generation, "probe_video_frame_times", AsyncMock(return_value=[0, 1]))
    monkeypatch.setattr(
        "lib.video_review.signals.detect_signals",
        AsyncMock(return_value=VideoSignals(2, (), (), (), audio_state=audio_state)),
    )
    target = EffectiveDecisionTarget("p", "m", "e", DecisionFacts(video_input=True, audio_input=True))
    service = AsyncMock()
    service.decide.return_value = response()
    record = await evaluate_media(
        service,
        target,
        clip,
        video=True,
        task=Task(payload_json=params),
        grounding=EvaluationGrounding(
            "video_storyboard", {"visual_prompt": "Run"}, speech_mode="character_speech", dialogue=["Come here"]
        ),
        mark_sending=AsyncMock(return_value=True),
    )
    assert record
    assert record.score == score
    assert record.coverage == {"speech_state": state, "audio_state": audio_state, "references_attached": "0"}
    assert ("Come here" in service.decide.await_args.args[0].shared_text) == (
        audio_state == "silent" and state != "disabled"
    )


async def test_no_score_capability_skips_before_read_or_billing(tmp_path):
    service = AsyncMock()
    target = EffectiveDecisionTarget("p", "m", "e", DecisionFacts(image_input=True, question_kinds=("binary",)))
    assert (
        await evaluate_media(
            service,
            target,
            tmp_path / "missing",
            video=False,
            grounding=EvaluationGrounding("material", {}),
            task=Task(),
            mark_sending=AsyncMock(),
        )
        is None
    )
    service.decide.assert_not_called()


@pytest.mark.parametrize(
    ("video", "audio", "mode"),
    [(False, False, "contact_sheet"), (True, False, "native_visual"), (True, True, "native_av")],
)
async def test_video_adapts_to_the_target_without_leaking_local_measurements(tmp_path, video, audio, mode):
    clip = tmp_path / "clip.mp4"
    await asyncio.to_thread(make_test_video_with_audio_tail, clip, video_duration_sec=5, audio_duration_sec=5)
    service = AsyncMock()

    service.decide.return_value = response()
    target = EffectiveDecisionTarget(
        "provider", "model", "endpoint", DecisionFacts(image_input=True, video_input=video, audio_input=audio)
    )
    record = await evaluate_media(
        service,
        target,
        clip,
        video=True,
        grounding=EvaluationGrounding(
            "video_storyboard", {"visual_prompt": "Run."}, speech_mode="character_speech", dialogue=["line one"]
        ),
        task=Task(resource_id="E1S01"),
        mark_sending=AsyncMock(return_value=True),
    )
    assert record
    assert record.input_mode == mode
    assert record.score == 100
    assert record.coverage
    assert record.coverage["speech_state"] == ("checked" if audio else "unchecked")
    service.decide.assert_awaited_once()
    assert service.decide.await_args.kwargs["expected_target"] == target
    request = service.decide.await_args.args[0]
    assert all(key not in request.shared_text for key in ('"cuts"', '"freeze"', '"black"', "last_sound", "last_speech"))
    assert ("line one" in request.shared_text) == audio
    assert set(request.questions) == {"integrity", "fulfillment"}
    assert all(isinstance(q, ScoreQuestion) for q in request.questions.values())
    (slot,) = request.media_slots
    if not video:
        assert slot.data.startswith(b"\xff\xd8")
    else:
        times = await probe_video_frame_times(slot.data)
        assert (await detect_signals(slot.data, times)).audio_state == ("sound" if audio else "absent")


async def running_image(factory):
    async with factory() as session:
        repo = TaskRepository(session)
        receipt = await repo.enqueue(
            project_name="demo", task_type="storyboard", media_type="image", resource_id="E1S01"
        )
        assert await repo.claim_next("image")
        return receipt["task_id"]


@pytest.mark.parametrize("outcome", ["recorded", "retired", "rollback", "failed", "off", "blocked"])
async def test_saved_image_releases_generation_and_observers_without_cancelling_http(
    tmp_path, monkeypatch, file_db_factory, outcome
):
    pm, root = seed_real_task_project(tmp_path, seed_files=False)
    use_project_manager(monkeypatch, pm)
    vm = VersionManager(root)
    path = root / "source.png"
    path.write_bytes(image_bytes(7))
    version = vm.add_version("storyboards", "E1S01", "test", path)
    service = AsyncMock()
    service.current_target.return_value = (
        None if outcome == "off" else EffectiveDecisionTarget("p", "m", "e", DecisionFacts(image_input=True))
    )
    sending = asyncio.Event()
    release = asyncio.Event()

    async def decide(request, **kwargs):
        sending.set()
        await release.wait()
        if outcome == "failed":
            raise RuntimeError("500")
        if outcome == "blocked":
            return DecisionResponse({}, DecisionUsage(), "blocked")
        return response(4, 0)

    service.decide.side_effect = decide
    coordinator = PostGenerationCoordinator(service, file_db_factory)
    queue = GenerationQueue(session_factory=file_db_factory)
    task_id = await running_image(file_db_factory)
    events = []
    unregister = register_project_change_batch_listener(lambda project, source, changes: events.extend(changes))
    await coordinator.start()
    try:
        result = {"resource_type": "storyboards", "resource_id": "E1S01", "version": version}
        assert await queue.mark_task_succeeded(task_id, result) == 1
        assert await queue.mark_task_succeeded(task_id, result) == 0
        now = asyncio.get_running_loop().time
        if outcome != "off":
            await asyncio.wait_for(sending.wait(), 3)
            assert not await coordinator.wait_for_batch("demo", [task_id], [], now() + 0.01)
            async with file_db_factory() as session:
                row = await session.get(Task, task_id)
                assert row
                assert row.status == "succeeded"
                assert row.eval_state == "sending"
            if outcome == "retired":
                async with asyncio.timeout(2), retiring_project(file_db_factory, root) as tombstone:
                    root.rename(root.with_name(tombstone))
            if outcome == "rollback":
                with pytest.raises(ValueError, match="aborted"):
                    async with retiring_project(file_db_factory, root):
                        raise ValueError("aborted")
        release.set()
        assert await coordinator.wait_for_batch("demo", [task_id], [], now() + 3)
    finally:
        release.set()
        await coordinator.stop()
        unregister()
    assert service.decide.await_count == (0 if outcome == "off" else 1)
    async with file_db_factory() as session:
        row = await session.get(Task, task_id)
        assert row
        assert row.eval_state == {
            "retired": "skipped",
            "rollback": "recorded",
            "off": "skipped",
            "blocked": "skipped",
        }.get(outcome, outcome)
    if outcome == "retired":
        assert not root.exists()
    elif outcome in ("recorded", "rollback"):
        record = vm.get_evaluation("storyboards", "E1S01", version)
        assert record
        assert record.score == 30
        assert any(change.get("fields") == ["evaluation", "materials"] for change in events)
        assert not vm.put_evaluation_once("storyboards", "E1S01", version, record)
        assert vm.get_evaluation("storyboards", "E1S01", version) == record
    else:
        assert vm.get_evaluation("storyboards", "E1S01", version) is None


async def test_startup_reconciles_disk_without_rebilling_and_closes_group(
    tmp_path, monkeypatch, file_db_factory, evaluation_events
):
    pm, root = seed_real_task_project(tmp_path, seed_files=False)
    use_project_manager(monkeypatch, pm)
    vm = VersionManager(root)
    path = root / "source.png"
    path.write_bytes(image_bytes(1))
    version = vm.add_version("storyboards", "E1S01", "test", path)
    vm.put_evaluation_once("storyboards", "E1S01", version, MediaEvaluationRecord(score=75))
    async with file_db_factory() as session:
        repo = TaskRepository(session)
        await repo.enqueue(
            project_name="demo", task_type="storyboard", media_type="image", resource_id="E1S01", count=2
        )
        group = list(await session.scalars(select(Task).order_by(Task.candidate_index)))
        assert [item.pick_state for item in group] == ["waiting", None]
        for i in range(2):
            task = await repo.claim_next("image")
            assert task
            await repo.mark_succeeded(
                task["task_id"], {"resource_type": "storyboards", "resource_id": "E1S01", "version": i + 1}
            )
        assert [item.eval_state for item in group] == ["queued", "queued"]
        group[0].pick_state = "picking"
        group[0].eval_state = "sending"
        await session.commit()
    service = AsyncMock()
    coordinator = PostGenerationCoordinator(service, file_db_factory)
    await coordinator.start()
    try:
        assert await coordinator.wait_for_batch(
            "demo", [], [group[0].candidate_group_id], asyncio.get_running_loop().time() + 3
        )
    finally:
        await coordinator.stop()
    async with file_db_factory() as session:
        states = list(await session.scalars(select(Task).order_by(Task.candidate_index)))
        assert sorted(item.eval_state for item in states) == ["interrupted", "recorded"]
        assert states[0].pick_state == "unchanged"
    service.decide.assert_not_called()
    (event,) = evaluation_events()
    assert (event["phase"], event["skip_reason"], event["top_score"]) == ("ranked", "incomplete_group", None)


@pytest.mark.parametrize("manual", [True, False])
@pytest.mark.parametrize("sqlite", [True, False])
def test_candidate_selection_rechecks_manual_choice_under_the_restore_lock(tmp_path, manual, sqlite):
    vm = VersionManager(tmp_path)
    if sqlite:
        vm.enable_sqlite_history()
    current = tmp_path / "storyboards" / "scene_E1S01.png"
    queued = datetime.now(UTC)
    tasks = []
    key = ("storyboards", "E1S01")
    for index, score in [(2, 35), (0, 50), (1, 90)]:
        file = tmp_path / "candidate.png"
        file.write_bytes(image_bytes(index + 1))
        with claimed_media_task.set(
            {"candidate_group_id": "g", "candidate_index": index, "batch_id": "b", "queued_at": queued.isoformat()}
        ):
            paid = vm.commit_staged_paid_version(
                *key, "prompt", staged_file=file, current_file=current, select_current=True
            )
        record = MediaEvaluationRecord(score=score)
        vm.set_evaluation(*key, paid.version, record)
        tasks.append(Task(candidate_group_id="g", status="succeeded", result_json={"version": paid.version}))
    history = vm.get_versions(*key)
    assert history["current_version"] == 1
    tasks[-1].status = "running"
    assert best_candidate(tasks, history) is None
    tasks[-1].status = "failed"
    assert best_candidate(tasks, history) == 2
    tasks[-1].status = "succeeded"
    winner = best_candidate(tasks, history)
    assert winner == 3
    if manual:
        vm.restore_version(*key, 2, current)
    with candidate_pick.set(CandidatePick("g", queued)):
        if manual:
            with pytest.raises(SelectionSuperseded):
                vm.restore_version(*key, winner, current)
        else:
            vm.restore_version(*key, winner, current)
    assert vm.get_current_version(*key) == (2 if manual else 3)
    assert current.read_bytes() == image_bytes(1 if manual else 2)
    evaluation = vm.get_evaluation(*key, winner)
    assert evaluation
    assert evaluation.auto_selected is not manual


def test_telemetry_feedback_defaults_and_opt_out(monkeypatch):
    monkeypatch.setattr("lib.telemetry.client.is_telemetry_enabled", lambda: True)
    client = TelemetryClient()
    client.media_evaluation(auto_pick_kept=False)
    client.media_evaluation()
    assert [e["properties"] for e in client._queue] == [{"phase": "feedback", "auto_pick_kept": False}]
    monkeypatch.setattr("lib.telemetry.client.is_telemetry_enabled", lambda: False)
    disabled = TelemetryClient()
    disabled.media_evaluation(auto_pick_kept=True)
    disabled.media_evaluation(phase="scored", score=100)
    assert not disabled._queue


def test_candidate_rank_uses_only_comparable_rubrics_and_preserves_uncertain_ties():
    tasks = [Task(candidate_group_id="g", status="succeeded", result_json={"version": v}) for v in (1, 2)]
    rows = [
        {
            "version": v,
            "candidate_group_id": "g",
            "candidate_index": v - 1,
            "evaluation": {
                "model": "m",
                "input_mode": "image",
                "confidence": None,
                "score": score,
                "low_confidence": True,
            },
        }
        for v, score in [(1, 70), (2, 74)]
    ]
    history = {"versions": rows}
    assert best_candidate(tasks, history) is None
    rows[1]["evaluation"]["score"] = 75
    assert best_candidate(tasks, history) == 2
    rows[0]["evaluation"]["low_confidence"] = False
    assert best_candidate(tasks, history) == 1
    for field, value in [("model", "different"), ("input_mode", "contact_sheet"), ("rubric_version", 1)]:
        rows[1]["evaluation"][field] = value
        assert best_candidate(tasks, history) is None
        rows[1]["evaluation"][field] = rows[0]["evaluation"].get(field, 3)
    rows[1]["evaluation"].update(low_confidence=False, score=70)
    assert best_candidate(tasks, history) == 1
    rows[0]["evaluation"].update(score=49)
    assert best_candidate(tasks, history) == 2
    rows[1]["evaluation"].update(coverage={"speech_state": "missing"})
    assert best_candidate(tasks, history) is None

    rows[0]["evaluation"] = {
        "model": "m",
        "input_mode": "image",
        "confidence": None,
        "score": 30,
        "low_confidence": True,
    }
    rows[1]["evaluation"] = {
        "model": "m",
        "input_mode": "image",
        "confidence": None,
        "score": 90,
        "low_confidence": True,
    }
    assert best_candidate(tasks, history) == 2
    rows[0]["evaluation"]["score"] = 48
    rows[1]["evaluation"]["score"] = 52
    assert best_candidate(tasks, history) is None

    rows[0]["evaluation"] = {"model": "m", "input_mode": "image", "confidence": 1, "score": 85, "low_confidence": False}
    rows[1]["evaluation"] = None
    assert best_candidate(tasks, history) is None

    tasks3 = [Task(candidate_group_id="g", status="succeeded", result_json={"version": v}) for v in (1, 2, 3)]
    rows3 = [
        {
            "version": v,
            "candidate_group_id": "g",
            "candidate_index": v - 1,
            "evaluation": {"model": "m", "input_mode": "image", "confidence": None, "score": s, "low_confidence": True},
        }
        for v, s in [(1, 55), (2, 88), (3, 90)]
    ]
    assert best_candidate(tasks3, {"versions": rows3}) is None
    rows3[2]["evaluation"]["score"] = 93
    assert best_candidate(tasks3, {"versions": rows3}) == 3


@pytest.mark.parametrize("sqlite", [True, False])
def test_winning_current_candidate_is_marked_without_replacing_file(tmp_path, sqlite):
    vm = VersionManager(tmp_path)
    if sqlite:
        vm.enable_sqlite_history()
    current = tmp_path / "storyboards" / "scene_E1S01.png"
    current.parent.mkdir(exist_ok=True)
    current.write_bytes(image_bytes(1))
    key = ("storyboards", "E1S01")
    queued = datetime.now(UTC)
    v = vm.add_version(*key, "prompt", current, candidate_group_id="g", candidate_index=0, group_auto_selected=True)
    vm.put_evaluation_once(*key, v, MediaEvaluationRecord(score=75))
    identity = current.stat().st_ino
    with candidate_pick.set(CandidatePick("g", queued)):
        vm.restore_version(*key, v, current)
        with pytest.raises(SelectionSuperseded):
            vm.restore_version(*key, v, current)
    assert current.stat().st_ino == identity
    assert vm.get_evaluation(*key, v).auto_selected


async def test_video_snapshot_uses_frozen_speech_or_marks_unknown(tmp_path):
    from tests.factories import add_typed_video_version

    version = add_typed_video_version(tmp_path, "videos", "S1")
    task = Task(media_type="video")
    media = SavedMedia(tmp_path, task, "videos", "S1", version, None)
    caps = DecisionFacts(video_input=True)
    grounding = await media.snapshot(tmp_path / "narration.mp4", caps)
    assert grounding.dialogue == []
    assert grounding.speech_mode == "narrator_voiceover"
    assert grounding.intent["visual_prompt"] == "Run."
    assert grounding.intent["request_duration_seconds"] == 4
    VersionManager(tmp_path).update_version_metadata("videos", "S1", version, artifact_video_currency=None)
    fallback = await media.snapshot(tmp_path / "unknown.mp4", caps)
    assert fallback.dialogue is None
    assert fallback.intent["visual_prompt"] == "typed video"


async def test_two_receipts_for_one_version_share_one_paid_decision(
    tmp_path, monkeypatch, file_db_factory, evaluation_events
):
    pm, root = seed_real_task_project(tmp_path, seed_files=False)
    use_project_manager(monkeypatch, pm)
    path = root / "source.png"
    path.write_bytes(image_bytes(1))
    version = VersionManager(root).add_version("storyboards", "E1S01", "private prompt", path)
    service = AsyncMock()
    service.current_target.return_value = EffectiveDecisionTarget(
        "private-provider", "private-org/ep-secret", "e", DecisionFacts(image_input=True)
    )
    entered = asyncio.Event()
    release = asyncio.Event()

    async def decide(request, **kwargs):
        assert request.media_slots[0].slot_id == "image"
        assert set(request.questions) == {"integrity", "fulfillment"}
        assert "storyboard" in request.shared_text
        entered.set()
        await release.wait()
        return response()

    service.decide.side_effect = decide
    coordinator = PostGenerationCoordinator(service, file_db_factory)
    queue = GenerationQueue(session_factory=file_db_factory)
    result = {"resource_type": "storyboards", "resource_id": "E1S01", "version": version}
    await coordinator.start()
    try:
        first = await running_image(file_db_factory)
        await queue.mark_task_succeeded(first, result)
        await asyncio.wait_for(entered.wait(), 3)
        second = await running_image(file_db_factory)
        await queue.mark_task_succeeded(second, result)
        release.set()
        assert await coordinator.wait_for_batch("demo", [first, second], [], asyncio.get_running_loop().time() + 3)
        service.decide.assert_awaited_once()
        async with file_db_factory() as session:
            assert list(await session.scalars(select(Task.eval_state))) == ["recorded", "recorded"]
    finally:
        release.set()
        await coordinator.stop()
    assert evaluation_events() == [
        {
            "phase": "scored",
            "project_hash": telemetry.anon_ref("demo"),
            "target_hash": telemetry.anon_ref("E1S01"),
            "candidate_group_hash": None,
            "resource_type": "storyboards",
            "purpose": "storyboard",
            "input_mode": "image",
            "provider_host": "unset",
            "model_id": "custom_redacted",
            "model_known": False,
            "score": 100,
            "integrity_level": 4,
            "fulfillment_level": 4,
            "low_confidence": True,
            "speech_state": None,
            "references_attached": 0,
        }
    ]


@pytest.mark.parametrize("scope", ["project", "global"])
async def test_material_writeback_preserves_first_decision(tmp_path, bound_db_factory, scope):
    from lib.db.repositories.material_repo import MaterialRepository
    from lib.generation.result_sink import MaterialSink
    from lib.material.global_materials import create_global_material_from_file
    from lib.material.materials import create_project_material_from_file, read_index

    source = tmp_path / "still.png"
    source.write_bytes(image_bytes(2))
    create = create_global_material_from_file if scope == "global" else create_project_material_from_file
    item = await create(tmp_path, source, source_kind="generated", generation_params={"prompt": "frozen"})
    media = SavedMedia(tmp_path, Task(scope_kind=scope), "", item.id, 1, item)
    assert (await media.snapshot(tmp_path / "snapshot.png", DecisionFacts(image_input=True))).intent == {
        "prompt": "frozen"
    }
    record = MediaEvaluationRecord(score=21)
    task = {"scope_kind": scope}
    assert await MaterialSink.set_evaluation(tmp_path, task, item.id, record)
    assert not await MaterialSink.set_evaluation(tmp_path, task, item.id, record.model_copy(update={"score": 99}))
    if scope == "global":
        async with bound_db_factory() as session:
            params = (await MaterialRepository(session).get(item.id)).generation_params
    else:
        params = read_index(tmp_path)[0].generation_params
    assert params
    assert params["prompt"] == "frozen"
    assert params["evaluation"]["score"] == 21


@pytest.mark.parametrize("pick", [False, True])
async def test_terminal_commit_retries_without_repeating_work(file_db_factory, monkeypatch, pick):
    task_id = await running_image(file_db_factory)
    async with file_db_factory() as session:
        task = await session.get(Task, task_id)
        assert task
        if pick:
            task.pick_state = "picking"
        else:
            task.eval_state = "sending"
        await session.commit()

    failed_session = file_db_factory()
    monkeypatch.setattr(failed_session, "commit", AsyncMock(side_effect=OperationalError(None, None, OSError("busy"))))
    sessions = iter([failed_session])
    coordinator = PostGenerationCoordinator(AsyncMock(), lambda: next(sessions, None) or file_db_factory())
    work = AsyncMock(return_value="selected" if pick else "recorded")
    monkeypatch.setattr(coordinator, "_pick" if pick else "_evaluate", work)
    async with asyncio.timeout(3):
        await coordinator._process(task, pick)
    work.assert_awaited_once()
    async with file_db_factory() as session:
        row = await session.get(Task, task_id)
        assert row
        assert (row.pick_state if pick else row.eval_state) == ("selected" if pick else "recorded")


async def test_single_question_endpoint_evaluates_the_whole_image_rubric(tmp_path, db_factory):
    async with db_factory() as session:
        await CustomProviderRepository(session).create_provider(
            "Relay",
            "openai",
            "https://relay.test/v1",
            "key",
            [
                {
                    "model_id": "judge",
                    "display_name": "Judge",
                    "endpoint": "systemone",
                    "capability_overrides": {"max_questions_per_request": 1},
                }
            ],
        )
        await session.commit()
    service = DecisionService(db_factory)
    target = await service.current_target()
    assert target
    assert target.capabilities.max_questions_per_request == 1
    path = tmp_path / "image.png"
    path.write_bytes(image_bytes(7))

    def answer(request: httpx2.Request) -> httpx2.Response:
        [question] = json.loads(request.content)["questions"]
        score = {"integrity": 4, "fulfillment": 0}[question]
        return httpx2.Response(200, json={"answers": {question: {"score": score}}, "usage": {"input_tokens": 1}})

    with capture_http() as router:
        route = router.post("https://relay.test/v1/systemone").mock(side_effect=answer)
        record = await evaluate_media(
            service,
            target,
            path,
            video=False,
            grounding=EvaluationGrounding("storyboard", {"image_prompt": "Run."}),
            task=Task(resource_id="E1S01", user_id=DEFAULT_USER_ID),
            mark_sending=AsyncMock(return_value=True),
        )
    assert record
    assert record.score == 30
    assert record.evidence
    assert record.evidence["scores"] == {"integrity": 4, "fulfillment": 0}
    assert sorted(list(json.loads(call.request.content)["questions"]) for call in route.calls) == [
        ["fulfillment"],
        ["integrity"],
    ]


@pytest.mark.parametrize("query_fails", [False, True])
async def test_version_history_survives_unavailable_evaluation_metadata(
    tmp_path, file_db_factory, monkeypatch, query_fails
):
    projects, root = seed_real_task_project(tmp_path, seed_files=False)
    versions = VersionManager(root)
    versions.add_version("videos", "E1S01", "first", evaluation={"score": 101} if not query_fails else None)
    versions.add_version("videos", "E1S01", "second", evaluation={"score": 92, "confidence": 1})
    session = file_db_factory()
    if query_fails:
        monkeypatch.setattr(session, "execute", AsyncMock(side_effect=OperationalError(None, None, OSError("busy"))))
    outcome = await list_resource_versions(
        ToolRequest(ListResourceVersionsRequest(resource_type="video", resource_id="E1S01")),
        ProjectScope("demo", tmp_path),
        CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp"),
        Services(projects=projects, capabilities=AsyncMock(), sessions=lambda: session),
    )
    assert outcome.problem is None
    assert outcome.value is not None
    assert outcome.value.current_version == 2
    first, second = sorted(outcome.value.versions, key=lambda entry: entry.version)
    assert first.prompt == "first"
    assert not first.is_current
    assert first.evaluation is first.evaluation_state is first.selection_state is None
    assert second.is_current
    assert second.prompt == "second"
    if query_fails:
        assert second.evaluation is second.evaluation_state is second.selection_state is None
    else:
        assert second.evaluation_state == "recorded"
        assert second.evaluation
        assert second.evaluation["score"] == 92


@pytest.mark.parametrize("sqlite", [True, False])
async def test_scores_frozen_storyboard_against_numbered_snapshot_within_image_budget(tmp_path, sqlite):
    from io import BytesIO

    from PIL import Image

    from lib.artifacts.visual_artifact_provenance import VisualReference, build_storyboard_image_visual_basis

    vm = VersionManager(tmp_path)
    if sqlite:
        vm.enable_sqlite_history()
    refs = []
    for kind, name, color in [("scene", "Room", "green"), ("character", "Alice", "red")]:
        source = tmp_path / f"{kind}s" / f"{name}.png"
        source.parent.mkdir()
        Image.new("RGB", (1280, 720), color).save(source)
        vm.add_version(f"{kind}s", name, "sheet", source)
        refs.append(VisualReference(source, "asset_sheet", kind, name))
    basis = build_storyboard_image_visual_basis(
        resource_id="S1", image_prompt="图2 walks through 图1", style="oil", aspect_ratio="16:9", references=refs
    )
    target_file = tmp_path / "image.png"
    Image.new("RGB", (1280, 720), "white").save(target_file)
    version = vm.add_version(
        "storyboards", "S1", "rendered prompt", target_file, artifact_image_basis=basis.to_evidence_dict()
    )
    vm.add_version("storyboards", "S1", "later prompt", target_file)
    refs[1].path.write_bytes(image_bytes(0))
    task = Task(resource_id="S1")
    media = SavedMedia(tmp_path, task, "storyboards", "S1", version, None)
    caps = DecisionFacts(
        image_input=True, max_images_per_question=4, max_images_per_request=2, question_kinds=("score",)
    )
    path = tmp_path / "copy.png"
    grounding = await media.snapshot(path, caps)
    service = AsyncMock()
    service.decide.return_value = response(4, 0)
    record = await evaluate_media(
        service,
        EffectiveDecisionTarget("p", "m", "e", caps),
        path,
        video=False,
        grounding=grounding,
        task=task,
        mark_sending=AsyncMock(return_value=True),
    )
    assert record
    assert record.score == 30
    assert record.coverage == {"references_attached": "1"}
    request = service.decide.await_args.args[0]
    assert request.questions["integrity"].media_ids == ("image",)
    assert request.questions["fulfillment"].media_ids is None
    target, ref = request.media_slots
    assert ref.slot_id == "ref_2"
    assert Image.open(BytesIO(target.data)).width == 768
    thumbnail = Image.open(BytesIO(ref.data))
    assert thumbnail.width == 320
    assert thumbnail.getchannel("R").getextrema()[0] > 240
    intent = json.loads(request.shared_text.splitlines()[-1])["intent"]
    assert intent["image_prompt"] == "图2 walks through 图1"
    assert intent["reference_slots"] == {"ref_2": "图2 character"}
    assert intent["style"] == "oil"


async def test_edit_uses_only_instruction_and_matching_sibling_bytes(tmp_path):
    from io import BytesIO

    from PIL import Image

    from lib.artifacts.visual_artifact_provenance import VisualReference, build_storyboard_image_visual_basis

    vm = VersionManager(tmp_path)
    source = tmp_path / "image.png"
    Image.new("RGB", (1024, 1024), "red").save(source)
    vm.add_version("storyboards", "S1", "Original storyboard", source)
    basis = build_storyboard_image_visual_basis(
        resource_id="S1",
        image_prompt="Original storyboard",
        style="watercolor",
        aspect_ratio="1:1",
        references=[VisualReference(source, "edit_source")],
    )
    source.write_bytes(image_bytes(3))
    version = vm.add_version(
        "storyboards", "S1", "Change only the hat", source, artifact_image_basis=basis.to_evidence_dict()
    )
    media = SavedMedia(tmp_path, Task(task_type="image_edit"), "storyboards", "S1", version, None)
    caps = DecisionFacts(image_input=True)
    grounding = await media.snapshot(tmp_path / "copy.png", caps)
    assert grounding.purpose == "image_edit"
    assert grounding.intent == {"edit_instruction": "Change only the hat", "aspect_ratio": "1:1"}
    ((slot, _, data),) = grounding.references
    assert slot == "edit_source"
    assert Image.open(BytesIO(data)).width == 768
    first = vm.get_versions("storyboards", "S1")["versions"][0]
    (tmp_path / first["file"]).write_bytes(image_bytes(4))
    assert (await media.snapshot(tmp_path / "copy.png", caps)).references == ()


async def test_numbered_original_without_version_is_verified_and_confined_to_project(tmp_path):
    from lib.artifacts.visual_artifact_provenance import VisualReference, build_storyboard_image_visual_basis

    root = tmp_path / "project"
    root.mkdir()
    original = root / "original.png"
    original.write_bytes(image_bytes(160))
    (root / "project.json").write_text(json.dumps({"products": {"Bottle": {"reference_images": ["original.png"]}}}))
    basis = build_storyboard_image_visual_basis(
        resource_id="S1",
        image_prompt="图1",
        style="",
        aspect_ratio="1:1",
        references=[VisualReference(original, "source", "product", "Bottle", kind="original")],
    )
    target = root / "target.png"
    target.write_bytes(image_bytes(25))
    version = VersionManager(root).add_version(
        "storyboards", "S1", "render", target, artifact_image_basis=basis.to_evidence_dict()
    )
    media = SavedMedia(root, Task(), "storyboards", "S1", version, None)
    caps = DecisionFacts(image_input=True, max_images_per_question=2)
    copy = tmp_path / "copy.png"
    assert (await media.snapshot(copy, caps)).references[0][0] == "ref_1"
    outside = original.rename(tmp_path / "outside.png")
    original.symlink_to(outside)
    assert (await media.snapshot(copy, caps)).references == ()


async def test_video_uses_frozen_frames_and_dialogue_with_native_image_budget(tmp_path):
    from dataclasses import replace

    from lib.artifacts.artifact_manifest import ArtifactBasis, compose_video_artifact_basis
    from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
    from lib.artifacts.visual_artifact_provenance import build_storyboard_video_artifact_visual_basis
    from tests.factories import add_typed_video_version

    vm = VersionManager(tmp_path)
    for shot, shade in [("S1", 10), ("S2", 250)]:
        source = tmp_path / f"{shot}.png"
        source.write_bytes(image_bytes(shade))
        vm.add_version("storyboards", shot, "", source)
    version = add_typed_video_version(tmp_path, "videos", "S1")
    facts = VideoArtifactCurrencyFacts.from_dict(
        vm.get_version_metadata("videos", "S1", version, "artifact_video_currency")
    )
    visual = build_storyboard_video_artifact_visual_basis(
        resource_id="S1",
        visual_prompt="Run.",
        aspect_ratio="16:9",
        storyboard_image=tmp_path / "S1.png",
        end_frame_image=tmp_path / "S2.png",
    )
    speech = ArtifactBasis.build(
        "artifact-speech/video",
        kind_version=1,
        inputs={
            "mode": "character_speech",
            "utterances": [{"speaker": "Alice", "text": "Wait!"}],
            "voices": [{"speaker": "Alice", "voice_style": "", "reference_audio_digest": None}],
        },
    )
    facts = replace(
        facts,
        visual_basis=visual,
        speech_basis=speech,
        video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=facts.duration_basis),
    )
    vm.update_version_metadata("videos", "S1", version, artifact_video_currency=facts.to_dict())
    media = SavedMedia(tmp_path, Task(), "videos", "S1", version, None)
    caps = DecisionFacts(video_input=True, image_input=True, max_images_per_question=2)
    copy = tmp_path / "copy.mp4"
    native = await media.snapshot(copy, caps)
    assert native.dialogue == ["Wait!"]
    assert [slot for slot, _, _ in native.references] == ["start_frame", "end_frame"]
    sheet = await media.snapshot(copy, replace(caps, video_input=False))
    assert [slot for slot, _, _ in sheet.references] == ["start_frame"]
    assert not (await media.snapshot(copy, replace(caps, image_input=False))).references


@pytest.mark.parametrize(
    ("scores", "reason"),
    [
        ((80, 90), None),
        ((80, 84), "uncertain_tie"),
        ((35, 45), "below_floor"),
        ((80, 90), "manual_superseded"),
        ((80, 90), "incomparable_group"),
    ],
)
async def test_candidate_group_reports_ranking_once(
    tmp_path, monkeypatch, bound_db_factory, evaluation_events, scores, reason
):
    pm, root = seed_real_task_project(tmp_path, seed_files=False)
    use_project_manager(monkeypatch, pm)
    vm = VersionManager(root)
    current = root / "storyboards" / "scene_E1S01.png"
    key = ("storyboards", "E1S01")
    queued = datetime.now(UTC)
    tasks = []
    for index, score in enumerate(scores):
        file = root / "candidate.png"
        file.write_bytes(image_bytes(index + 1))
        with claimed_media_task.set(
            {
                "candidate_group_id": "private-group",
                "candidate_index": index,
                "batch_id": "b",
                "queued_at": queued.isoformat(),
            }
        ):
            paid = vm.commit_staged_paid_version(
                *key, "private prompt", staged_file=file, current_file=current, select_current=True
            )
        model = "other/judge" if index and reason == "incomparable_group" else "openai/ep-private"
        vm.set_evaluation(
            *key, paid.version, MediaEvaluationRecord(score=score, low_confidence=True, model=model, input_mode="image")
        )
        tasks.append(
            Task(
                project_name="demo",
                user_id=DEFAULT_USER_ID,
                candidate_group_id="private-group",
                status="succeeded",
                queued_at=queued,
                result_json={"resource_type": key[0], "resource_id": key[1], "version": paid.version},
            )
        )
    if reason == "manual_superseded":
        vm.restore_version(*key, 1, current)
    assert await select_candidate(tasks) is (reason is None)
    if reason is None:
        assert vm.get_current_version(*key) == 2
        assert not await select_candidate(tasks)
    (event,) = evaluation_events()
    assert event["phase"] == "ranked"
    assert event["project_hash"] == telemetry.anon_ref("demo")
    assert event["target_hash"] == telemetry.anon_ref("E1S01")
    assert event["resource_type"] == "storyboards"
    assert event["candidate_group_hash"] == telemetry.anon_ref("private-group")
    assert event["candidate_count"] == 2
    assert event["auto_selected"] is (reason is None)
    assert event["skip_reason"] == reason
    assert (event["top_score"], event["runner_up_score"], event["score_spread"]) == (
        scores[1],
        scores[0],
        scores[1] - scores[0],
    )
    assert event["low_confidence"] is True
    assert "private" not in str(event)
    if reason == "incomparable_group":
        assert "model_id" not in event
        assert "input_mode" not in event
    else:
        assert (event["input_mode"], event["provider_host"], event["model_id"]) == (
            "image",
            "official:openai",
            "custom_redacted",
        )


@pytest.mark.parametrize(("asset_type", "expects_anchor"), [("character", True), ("scene", False)])
def test_derivative_evaluation_uses_parent_sheet_and_distinguishes_character_anchor(
    tmp_path, monkeypatch, bound_db_factory, asset_type, expects_anchor
):
    from lib.backends.decision_backends import DecisionMediaSlot
    from tests.integration.server.derivative_sheet_support import run_derivative_generation, seed_derivative_project

    pm, root = seed_derivative_project(tmp_path, asset_type=asset_type, owner="Base", derivative="View")
    run_derivative_generation(pm, root, monkeypatch, asset_type=asset_type, owner="Base", derivative="View")
    media = SavedMedia(root, Task(), f"{asset_type}_derivatives", "Base/View", 1, None)
    path = tmp_path / "target.png"
    grounding = asyncio.run(media.snapshot(path, DecisionFacts(image_input=True, max_images_per_question=4)))
    assert grounding.purpose == f"{asset_type}_derivative"
    assert [key for key, _, _ in grounding.references] == ["base"]
    request = evaluation_request(
        DecisionMediaSlot("image", "image", path, "image/png"),
        grounding,
        mode="image",
        audio_disabled=False,
        resolution=None,
    )
    integrity = request.questions["integrity"]
    assert isinstance(integrity, ScoreQuestion)
    assert ("character anchor sheet" in integrity.instructions) == expects_anchor


async def test_character_view_pack_evaluates_all_slots_in_one_request_with_anchor(
    tmp_path, monkeypatch, bound_db_factory
):
    from lib.artifacts.visual_artifact_provenance import VisualReference
    from lib.backends.decision_backends import DecisionMediaSlot
    from lib.project.asset_views import AssetViewTarget, build_asset_view_basis
    from lib.project.project_manager import ProjectManager
    from server.routers.projects.versions import asset_evaluations
    from server.services.currency.upload_finalize import install_manual_asset_sheet_upload
    from server.services.tasks.asset_view_tasks import view_commit_callback
    from tests.integration.server.derivative_sheet_support import solid_png_bytes

    pm = ProjectManager(tmp_path)
    use_project_manager(monkeypatch, pm)
    pm.create_project("demo")
    pm.add_character("demo", "Alice", "Museum conservator in navy trench coat")
    root = pm.get_project_path("demo")
    install_manual_asset_sheet_upload(
        project_manager=pm,
        project_name="demo",
        asset_type="character",
        name="Alice",
        sheet_path="characters/Alice.png",
        content=solid_png_bytes((30, 60, 120)),
        original_filename="front.png",
    )
    vm = VersionManager(root)
    anchor_ref = VisualReference(
        path=root / "characters/Alice.png",
        role="asset_sheet",
        logical_type="character",
        logical_id="Alice",
        kind="sheet",
    )
    committed = []
    for slot, color in (("closeup", (200, 120, 90)), ("side", (90, 180, 120)), ("back", (120, 90, 190))):
        target = AssetViewTarget("character", "Alice", None, slot)
        staged = tmp_path / f"{slot}.png"
        staged.write_bytes(solid_png_bytes(color))
        activate = view_commit_callback(
            target=target,
            project_name="demo",
            project_manager=pm,
            prompt=f"view {slot}",
            versions=vm,
            task_id=None,
            basis=build_asset_view_basis(target, "Museum conservator in navy trench coat", anchor_ref),
            outcome_box=[],
        )
        version = activate(staged, root / target.path, {})
        committed.append(
            {
                "slot": slot,
                "resource_type": target.resource_type,
                "resource_id": target.resource_id,
                "version": version,
            }
        )

    now = datetime.now(UTC)
    async with bound_db_factory() as session:
        session.add(
            Task(
                task_id="view-pack-1",
                task_type="character_view_pack",
                media_type="image",
                project_name="demo",
                resource_id="Alice/base/closeup",
                payload_json={"prompt": "pack"},
                status="running",
                queued_at=now,
                updated_at=now,
                user_id=DEFAULT_USER_ID,
            )
        )
        await session.flush()
        repo = TaskRepository(session)
        await repo.mark_succeeded(
            "view-pack-1",
            {
                "resource_type": "character_views",
                "resource_id": "Alice/base/closeup",
                "version": 1,
                "views": {entry["slot"]: f"characters/views/Alice/base/{entry['slot']}.png" for entry in committed},
                "committed_views": committed,
            },
            expected_project_name="demo",
        )

    target_model = EffectiveDecisionTarget(
        "openai", "gpt-eval", "e", DecisionFacts(image_input=True, max_images_per_question=4, max_images_per_request=4)
    )
    service = AsyncMock(spec=DecisionService)
    service.current_target.return_value = target_model
    service.decide.return_value = DecisionResponse(
        {
            "closeup_integrity": ScoreAnswer(4, 0.9),
            "closeup_fulfillment": ScoreAnswer(4, 0.9),
            "side_integrity": ScoreAnswer(3, 0.8),
            "side_fulfillment": ScoreAnswer(3, 0.8),
            "back_integrity": ScoreAnswer(2, 0.85),
            "back_fulfillment": ScoreAnswer(1, 0.85),
        },
        DecisionUsage(),
    )
    coordinator = PostGenerationCoordinator(service, session_factory=bound_db_factory)
    async with bound_db_factory() as session:
        task = (await session.scalars(select(Task).where(Task.task_id == "view-pack-1"))).one()
        assert task.eval_state == "queued"
        task.eval_state = "preparing"
        await session.commit()

    # Before evaluation completes, all three committed views report pending via /asset-evaluations.
    pending_flags = await asset_evaluations("demo")
    for slot in ("closeup", "side", "back"):
        assert pending_flags[f"Alice/base/{slot}"] == [
            {"resource_type": "character_views", "version": 1, "evaluation_state": "pending"}
        ]

    state = await coordinator._evaluate(task)
    assert state == "recorded"
    assert service.decide.await_count == 1
    req = service.decide.await_args.args[0]
    assert [s.slot_id for s in req.media_slots] == ["view_closeup", "view_side", "view_back", "anchor"]
    assert set(req.questions) == {
        "closeup_integrity",
        "closeup_fulfillment",
        "side_integrity",
        "side_fulfillment",
        "back_integrity",
        "back_fulfillment",
    }
    assert req.questions["back_fulfillment"].media_ids == ("view_back", "anchor")
    assert "rear/back" in req.questions["back_fulfillment"].instructions

    closeup_eval = vm.get_evaluation("character_views", "Alice/base/closeup", 1)
    side_eval = vm.get_evaluation("character_views", "Alice/base/side", 1)
    back_eval = vm.get_evaluation("character_views", "Alice/base/back", 1)
    assert closeup_eval
    assert closeup_eval.score == 100
    assert closeup_eval.coverage == {"references_attached": "1", "view_slot": "closeup"}
    assert side_eval
    assert side_eval.score == 75
    assert back_eval
    assert back_eval.score == 32
    scored_flags = await asset_evaluations("demo")
    assert scored_flags["Alice/base/closeup"][0]["score"] == 100
    assert scored_flags["Alice/base/side"][0]["score"] == 75
    assert scored_flags["Alice/base/back"][0]["score"] == 32

    # Single-view snapshot also grounds against the primary front anchor using the asset_view rubric.
    single_media = SavedMedia(root, Task(), "character_views", "Alice/base/side", 1, None)
    single_path = tmp_path / "single-side.png"
    single_grounding = await single_media.snapshot(
        single_path, DecisionFacts(image_input=True, max_images_per_question=4)
    )
    assert single_grounding.purpose == "asset_view"
    assert single_grounding.intent["view_slot"] == "side"
    assert [key for key, _, _ in single_grounding.references] == ["anchor"]
    single_req = evaluation_request(
        DecisionMediaSlot("image", "image", single_path, "image/png"),
        single_grounding,
        mode="image",
        audio_disabled=False,
        resolution=None,
    )
    assert set(single_req.questions) == {"integrity", "fulfillment"}
    assert "90-degree side-profile" in single_req.questions["fulfillment"].instructions
