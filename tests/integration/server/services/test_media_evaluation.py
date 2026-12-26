import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from arcreel_catalog_core import DecisionFacts
from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.backends.decision_backends import ChoiceAnswer, DecisionResponse, DecisionUsage, ScoreAnswer
from lib.db.models.task import Task
from lib.generation.generation_queue import claimed_media_task
from lib.generation.result_sink import CandidatePick, SelectionSuperseded, candidate_pick
from lib.project.project_change_hints import register_project_change_batch_listener
from lib.telemetry.client import TelemetryClient
from lib.video_review.signals import VideoSignals
from lib.video_runtime.decision import EffectiveDecisionTarget
from server.services.media_evaluation.post_generation import best_candidate, evaluate_media, evaluate_saved
from server.services.media_evaluation.rubrics import evaluation_record
from tests.factories import image_bytes, make_signal_clip
from tests.fakes import use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import seed_real_task_project


def response(defect="pass", confidence=0.99):
    return DecisionResponse(
        {
            "quality": ScoreAnswer(4),
            "defect": ChoiceAnswer(defect, confidence),
            "decay_start_sec": ChoiceAnswer("4.0", 0.98),
        },
        DecisionUsage(),
    )


@pytest.mark.parametrize(
    ("end", "dialogue", "expected"),
    [(3.75, True, 4.0), (3.751, True, None), (None, True, None), (None, False, 4.0), (5, False, 4.0)],
)
def test_tail_rescue_needs_an_intact_body_and_dialogue_margin(end, dialogue, expected):
    signals = VideoSignals(5, (), (), (), end)
    record = evaluation_record(response("tail_decay"), signals, has_dialogue=dialogue)
    assert record
    assert record.recommended_out_sec == expected
    assert record.verdict == ("trim_recoverable" if expected else "defect")
    cutoff = evaluation_record(response("dialogue_cutoff"), signals, has_dialogue=True)
    assert cutoff
    assert cutoff.verdict == "defect"
    assert cutoff.recommended_out_sec is None
    assert evaluation_record(response("tail_decay", 0.52), signals, has_dialogue=dialogue) is None


@pytest.mark.parametrize(("video", "audio"), [(False, False), (True, False), (True, True)])
async def test_video_adapts_to_the_target_and_supplies_local_measurements(tmp_path, video, audio):
    clip = tmp_path / "clip.mp4"
    await asyncio.to_thread(make_signal_clip, clip)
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
        dialogue=["line one"],
        project="demo",
        resource_id="E1S01",
        version=1,
        user_id="user",
    )
    assert record
    assert record.verdict == "pass"
    assert service.decide.await_args.kwargs["expected_target"] == target
    request = service.decide.await_args.args[0]
    assert "last_speech_end_seconds" in request.shared_text
    assert "line one" in request.shared_text
    assert request.media_slots[0].kind == ("video" if video else "image")
    if not video:
        assert request.media_slots[0].data.startswith(b"\xff\xd8")


@pytest.mark.parametrize("failure", [None, "blocked", "timeout", "500", "off"])
async def test_saved_image_broadcasts_only_persisted_evaluations(tmp_path, monkeypatch, failure):
    pm, root = seed_real_task_project(tmp_path, seed_files=False)
    use_project_manager(monkeypatch, pm)
    vm = VersionManager(root)
    path = root / "source.png"
    path.write_bytes(image_bytes(7))
    version = vm.add_version("storyboards", "E1S01", "test", path)
    service = AsyncMock()
    service.current_target.return_value = (
        None if failure == "off" else EffectiveDecisionTarget("p", "m", "e", DecisionFacts(image_input=True))
    )
    if failure is None:
        service.decide.return_value = response("visual_defect")
    elif failure == "blocked":
        service.decide.return_value = DecisionResponse({}, DecisionUsage(), "blocked")
    elif failure == "timeout":

        async def hang(*args, **kwargs):
            await asyncio.Event().wait()

        service.decide.side_effect = hang
    else:
        service.decide.side_effect = RuntimeError("500")
    result = {"version": version, "resource_type": "storyboards", "resource_id": "E1S01"}
    events = []

    def on_change(project, source, changes):
        events.extend((project, source, change["entity_type"], change["action"]) for change in changes)

    unregister = register_project_change_batch_listener(on_change)
    try:
        await evaluate_saved(service, {"project_name": "demo"}, result)
    finally:
        unregister()
    assert service.decide.await_count == (0 if failure == "off" else 1)
    evaluation = vm.get_evaluation("storyboards", "E1S01", version)
    if failure is None:
        assert evaluation
        assert evaluation.verdict == "defect"
        assert events == [("demo", "worker", "project", "updated")]
    else:
        assert evaluation is None
        assert not events
    snapshot = vm.get_current_record("storyboards", "E1S01")
    assert snapshot
    assert (root / snapshot["file"]).read_bytes() == path.read_bytes()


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
