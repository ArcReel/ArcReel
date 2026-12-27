import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from arcreel_catalog_core import DecisionFacts
from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.backends.decision_backends import BinaryAnswer, BinaryQuestion, DecisionResponse, DecisionUsage, ScoreAnswer
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import Task
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.db.repositories.task_repo import TaskRepository
from lib.generation.generation_queue import GenerationQueue, claimed_media_task
from lib.generation.result_sink import CandidatePick, SelectionSuperseded, candidate_pick
from lib.infra.media_probe import probe_video_frame_times
from lib.project.project_change_hints import register_project_change_batch_listener
from lib.telemetry.client import TelemetryClient
from lib.video_review.signals import VideoSignals, detect_signals
from lib.video_runtime.decision import EffectiveDecisionTarget
from server.services.currency.resource_versions import ListResourceVersionsRequest, list_resource_versions
from server.services.decision_service import DecisionService
from server.services.media_evaluation.coordinator import PostGenerationCoordinator
from server.services.media_evaluation.post_generation import best_candidate, evaluate_media
from server.services.media_evaluation.rubrics import evaluation_record
from server.services.media_evaluation.trim_rescue import windows
from server.services.project.project_retirement import retiring_project
from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest
from tests.factories import image_bytes, make_test_video_with_audio_tail
from tests.fakes import use_project_manager
from tests.http_capture import capture_http
from tests.integration.server.services.tasks.generation_tasks_support import seed_real_task_project


def response(**probabilities):
    return DecisionResponse(
        {
            "quality": ScoreAnswer(4),
            "visual_defect": BinaryAnswer(0.01),
            **{key: BinaryAnswer(value) for key, value in probabilities.items()},
        },
        DecisionUsage(),
    )


@pytest.mark.parametrize(("before", "expected"), [(0.20, 2.958), (0.93, 3.791)])
def test_transition_before_cut_requires_independent_confirmation(before, expected):
    signals = VideoSignals(5, (), (), (3.83,), audio_state="absent")
    answers = response(
        visual_defect=0.98,
        opening_body_intact=0.85,
        tail_only_decay=0.92,
        broken_00=0.01,
        broken_01=0.02,
        broken_02=0.10,
        broken_03=0.55,
        broken_04=0.95,
        before_cut_intact=before,
    )
    record = evaluation_record(
        answers, signals, mode="native_visual", model="m", dialogue=[], pts=[i / 24 for i in range(120)]
    )
    assert record.verdict == "trim_recoverable"
    assert record.tags == ("tail_decay",)
    assert record.recommended_out_sec == expected


@pytest.mark.parametrize(("end", "expected"), [(2.71, 2.96), (2.711, None), (None, None), (5, None)])
def test_every_sound_track_gets_a_tail_margin(end, expected):
    signals = VideoSignals(5, (), (), (), end, "sound")
    answers = response(
        visual_defect=0.98,
        opening_body_intact=0.85,
        tail_only_decay=0.92,
        broken_00=0.01,
        broken_01=0.02,
        broken_02=0.10,
        broken_03=0.91,
        broken_04=0.95,
    )
    record = evaluation_record(
        answers, signals, mode="native_av", model="m", dialogue=[], pts=[i / 25 for i in range(125)]
    )
    assert record.recommended_out_sec == expected
    assert record.verdict == ("trim_recoverable" if expected else "defect")


def test_question_windows_and_missing_required_audio():
    assert windows(1.99) == windows(60.01) == []
    assert windows(2.49) == [(0, 1), (1, 2.49)]
    assert len(windows(10)) == 10
    assert windows(26.5) == [(21.5, 22.5), (22.5, 23.5), (23.5, 24.5), (24.5, 25.5), (25.5, 26.5)]
    signals = VideoSignals(5, (), (), (), audio_state="silent")
    record = evaluation_record(
        response(visual_defect=0.9, opening_body_intact=0.9, tail_only_decay=0.01),
        signals,
        mode="contact_sheet",
        model="m",
        dialogue=["line"],
        pts=[],
    )
    assert record.tags == ("dialogue_cutoff", "visual_defect")
    assert record.recommended_out_sec is None


@pytest.mark.parametrize(
    ("video", "audio", "mode"),
    [(False, False, "contact_sheet"), (True, False, "native_visual"), (True, True, "native_av")],
)
async def test_video_adapts_to_the_target_without_leaking_local_measurements(tmp_path, video, audio, mode):
    clip = tmp_path / "clip.mp4"
    await asyncio.to_thread(make_test_video_with_audio_tail, clip, video_duration_sec=5, audio_duration_sec=5)
    service = AsyncMock()

    async def decide(request, **kwargs):
        return response(
            **{k: 0.99 if k == "opening_body_intact" else 0.01 for k in request.questions if k != "quality"}
        )

    service.decide.side_effect = decide
    target = EffectiveDecisionTarget(
        "provider", "model", "endpoint", DecisionFacts(image_input=True, video_input=video, audio_input=audio)
    )
    record = await evaluate_media(
        service,
        target,
        clip,
        video=True,
        dialogue=["line one"],
        task=Task(resource_id="E1S01"),
        mark_sending=AsyncMock(return_value=True),
    )
    assert record
    assert record.input_mode == mode
    assert record.verdict == "pass"
    service.decide.assert_awaited_once()
    assert service.decide.await_args.kwargs["expected_target"] == target
    request = service.decide.await_args.args[0]
    assert all(key not in request.shared_text for key in ('"cuts"', '"freeze"', '"black"', "last_sound", "last_speech"))
    assert ("line one" in request.shared_text) == audio
    assert ("dialogue_cutoff" in request.questions) == audio
    assert all(isinstance(q, BinaryQuestion) for k, q in request.questions.items() if k != "quality")
    (slot,) = request.media_slots
    if not video:
        assert len(request.questions) == 4
        assert slot.data.startswith(b"\xff\xd8")
    else:
        assert len(request.questions) == 9 + int(audio)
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
        return response(visual_defect=0.96)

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
        assert record.verdict == "defect"
        assert any(change.get("fields") == ["evaluation", "materials"] for change in events)
        vm.dismiss_evaluation("storyboards", "E1S01", version)
        assert not vm.put_evaluation_once("storyboards", "E1S01", version, record)
        assert vm.get_evaluation("storyboards", "E1S01", version).dismissed
    else:
        assert vm.get_evaluation("storyboards", "E1S01", version) is None


async def test_startup_reconciles_disk_without_rebilling_and_closes_group(tmp_path, monkeypatch, file_db_factory):
    pm, root = seed_real_task_project(tmp_path, seed_files=False)
    use_project_manager(monkeypatch, pm)
    vm = VersionManager(root)
    path = root / "source.png"
    path.write_bytes(image_bytes(1))
    version = vm.add_version("storyboards", "E1S01", "test", path)
    vm.put_evaluation_once(
        "storyboards", "E1S01", version, MediaEvaluationRecord(verdict="pass", tags=(), confidence=1, score=3)
    )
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
    for index, verdict, score in [(2, "defect", 5), (0, "trim_recoverable", 4), (1, "pass", 3)]:
        file = tmp_path / "candidate.png"
        file.write_bytes(image_bytes(index + 1))
        with claimed_media_task.set(
            {"candidate_group_id": "g", "candidate_index": index, "batch_id": "b", "queued_at": queued.isoformat()}
        ):
            paid = vm.commit_staged_paid_version(
                *key, "prompt", staged_file=file, current_file=current, select_current=True
            )
        record = MediaEvaluationRecord(
            verdict=verdict,
            score=score,
            confidence=1,
            tags=(),
            recommended_out_sec=2 if verdict == "trim_recoverable" else None,
        )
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
    vm.dismiss_evaluation(*key, winner)
    evaluation = vm.get_evaluation(*key, winner)
    assert evaluation
    assert evaluation.dismissed
    assert evaluation.auto_selected is not manual


def test_telemetry_only_enqueues_anonymous_boolean_feedback(monkeypatch):
    monkeypatch.setattr("lib.telemetry.client.is_telemetry_enabled", lambda: True)
    client = TelemetryClient()
    client.media_evaluation(auto_pick_kept=False, eval_flagged_picked=True)
    client.media_evaluation(trim_rescue_applied=True)
    assert [e["properties"] for e in client._queue] == [
        {"auto_pick_kept": False, "eval_flagged_picked": True},
        {"trim_rescue_applied": True},
    ]
    monkeypatch.setattr("lib.telemetry.client.is_telemetry_enabled", lambda: False)
    disabled = TelemetryClient()
    disabled.media_evaluation(auto_pick_kept=True)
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
                "verdict": "pass",
                "tags": [],
                "confidence": None,
                "score": score,
                "low_confidence": True,
            },
        }
        for v, score in [(1, 3), (2, 3.15)]
    ]
    history = {"versions": rows}
    assert best_candidate(tasks, history) is None
    rows[1]["evaluation"]["score"] = 3.16
    assert best_candidate(tasks, history) == 2
    rows[0]["evaluation"]["low_confidence"] = False
    assert best_candidate(tasks, history) == 1
    for field, value in [("model", "different"), ("input_mode", "contact_sheet"), ("rubric_version", 1)]:
        rows[1]["evaluation"][field] = value
        assert best_candidate(tasks, history) is None
        rows[1]["evaluation"][field] = rows[0]["evaluation"].get(field, 2)
    rows[0]["evaluation"].update(verdict="trim_recoverable", recommended_out_sec=2)
    assert best_candidate(tasks, history) == 1
    rows[1]["evaluation"].update(low_confidence=False, score=2)
    assert best_candidate(tasks, history) == 2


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
    vm.put_evaluation_once(*key, v, MediaEvaluationRecord(verdict="pass", tags=(), score=3, confidence=1))
    identity = current.stat().st_ino
    with candidate_pick.set(CandidatePick("g", queued)):
        vm.restore_version(*key, v, current)
        with pytest.raises(SelectionSuperseded):
            vm.restore_version(*key, v, current)
    assert current.stat().st_ino == identity
    assert vm.get_evaluation(*key, v).auto_selected


def test_video_snapshot_uses_frozen_speech_or_marks_unknown(tmp_path):
    from server.services.media_evaluation.post_generation import SavedMedia
    from tests.factories import add_typed_video_version

    version = add_typed_video_version(tmp_path, "videos", "S1")
    task = Task(media_type="video")
    media = SavedMedia(tmp_path, task, "videos", "S1", version, False)
    assert media.snapshot(tmp_path / "narration.mp4") == []
    VersionManager(tmp_path).update_version_metadata("videos", "S1", version, artifact_video_currency=None)
    assert media.snapshot(tmp_path / "unknown.mp4") is None


@pytest.mark.parametrize(
    ("audio_state", "mode", "dialogue", "expected"),
    [
        ("silent", "native_av", ["line"], None),
        ("unknown", "native_visual", None, None),
        ("sound", "native_visual", ["line"], None),
        ("sound", "native_visual", [], 3.76),
        ("absent", "contact_sheet", [], None),
        ("absent", "native_visual", [], 3.76),
    ],
)
def test_terminal_freeze_requires_verified_audio_coverage(audio_state, mode, dialogue, expected):
    from lib.video_review.signals import TimeSpan

    signals = VideoSignals(5, (), (TimeSpan(3.8, 5),), (), 2.5 if audio_state == "sound" else None, audio_state)
    answers = response(
        visual_defect=0.95,
        opening_body_intact=0.9,
        tail_only_decay=0.95,
        broken_00=0,
        broken_01=0,
        broken_02=0,
        broken_03=0.5,
        broken_04=1,
    )
    record = evaluation_record(
        answers, signals, mode=mode, model="m", dialogue=dialogue, pts=[i / 25 for i in range(125)]
    )
    assert record.recommended_out_sec == expected


async def test_two_receipts_for_one_version_share_one_paid_decision(tmp_path, monkeypatch, file_db_factory):
    pm, root = seed_real_task_project(tmp_path, seed_files=False)
    use_project_manager(monkeypatch, pm)
    path = root / "source.png"
    path.write_bytes(image_bytes(1))
    version = VersionManager(root).add_version("storyboards", "E1S01", "test", path)
    service = AsyncMock()
    service.current_target.return_value = EffectiveDecisionTarget("p", "m", "e", DecisionFacts(image_input=True))
    entered = asyncio.Event()
    release = asyncio.Event()

    async def decide(request, **kwargs):
        assert request.media_slots[0].slot_id == "image"
        assert set(request.questions) == {"quality", "visual_defect"}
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
    record = MediaEvaluationRecord(verdict="defect", tags=("visual_defect",), score=1, confidence=1, dismissed=True)
    task = {"scope_kind": scope}
    assert await MaterialSink.set_evaluation(tmp_path, task, item.id, record)
    assert not await MaterialSink.set_evaluation(
        tmp_path, task, item.id, record.model_copy(update={"dismissed": False})
    )
    if scope == "global":
        async with bound_db_factory() as session:
            params = (await MaterialRepository(session).get(item.id)).generation_params
    else:
        params = read_index(tmp_path)[0].generation_params
    assert params
    assert params["prompt"] == "frozen"
    assert params["evaluation"]["dismissed"]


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
    with capture_http() as router:
        route = router.post("https://relay.test/v1/systemone").respond(
            json={
                "answers": {"quality": {"score": 3}, "visual_defect": {"probability": 0.01}},
                "usage": {"input_tokens": 1},
            }
        )
        record = await evaluate_media(
            service,
            target,
            path,
            video=False,
            dialogue=[],
            task=Task(resource_id="E1S01", user_id=DEFAULT_USER_ID),
            mark_sending=AsyncMock(return_value=True),
        )
    assert record
    assert record.verdict == "pass"
    assert record.score == 3
    assert sorted(list(json.loads(call.request.content)["questions"]) for call in route.calls) == [
        ["quality"],
        ["visual_defect"],
    ]


@pytest.mark.parametrize("query_fails", [False, True])
async def test_version_history_survives_unavailable_evaluation_metadata(
    tmp_path, file_db_factory, monkeypatch, query_fails
):
    projects, root = seed_real_task_project(tmp_path, seed_files=False)
    versions = VersionManager(root)
    versions.add_version("videos", "E1S01", "first", evaluation={"verdict": "unknown"} if not query_fails else None)
    versions.add_version(
        "videos", "E1S01", "second", evaluation={"verdict": "pass", "score": 4, "confidence": 1, "tags": []}
    )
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
        assert second.evaluation["verdict"] == "pass"
