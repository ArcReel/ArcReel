import asyncio
from unittest.mock import AsyncMock

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.subscriptions import ToolsListChanged
from pydantic import ValidationError

from arcreel_catalog_core import DecisionFacts
from lib.backends.decision_backends import BinaryAnswer, ChoiceAnswer, DecisionResponse, DecisionUsage, ScoreAnswer
from lib.infra.env_init import PROJECT_ROOT
from lib.infra.media_probe import probe_media
from lib.video_runtime.decision import EffectiveDecisionTarget
from server.agent_runtime.session_models import build_append_system_prompt
from server.agent_toolset.media_evaluation import EvaluateMediaRequest
from server.mcp.remote_mcp import build_remote_mcp_server, notify_tools_changed
from server.mcp.session_mcp import SessionMCPHost, SessionMCPLoopbackServer
from server.services import decision_service
from tests.factories import image_bytes, make_test_clip
from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool, session_mcp_client
from tests.integration.server.services.tasks.generation_tasks_support import seed_real_task_project

VIDEO = {"kind": "target", "resource_type": "video", "resource_id": "E1S01"}
PLOT = {"plot": {"kind": "binary", "instructions": "Does the action match the script?"}}


def model(**kwargs):
    return EffectiveDecisionTarget("test", "decision", "mock", DecisionFacts(**kwargs))


@pytest.fixture
def project(tmp_path, monkeypatch):
    pm, root = seed_real_task_project(tmp_path, seed_files=False)
    make_test_clip(root / "videos/scene_E1S01.mp4", size="160x90", fps=12, seconds=1, tone=True)
    service = AsyncMock()
    monkeypatch.setattr(decision_service, "active", service)
    (root / "audio").mkdir(exist_ok=True)
    (root / "audio/segment_E1S01.wav").write_bytes(b"audio")
    return ToolHarness("demo", pm.data_root, pm), service


async def test_discovery_tracks_modalities_and_stale_calls_are_refused(project):
    ctx, service = project
    remote = build_remote_mcp_server(projects=ctx.pm)
    async with session_mcp_client(project_name="demo", data_root=ctx.data_root) as session:
        for target in (
            None,
            model(image_input=True, question_kinds=("binary",)),
            model(image_input=True, video_input=True, audio_input=True),
        ):
            service.current_target.return_value = target
            for external, tools in [(False, (await session.list_tools()).tools), (True, await remote.list_tools())]:
                evaluation = next((t for t in tools if t.name == "evaluate_media"), None)
                if target is None:
                    assert evaluation is None
                    continue
                assert evaluation
                assert evaluation.annotations
                assert evaluation.annotations.read_only_hint
                schema = evaluation.input_schema
                assert ("project" in schema["required"]) == external
                assert schema["properties"]["targets"]["maxItems"] == 32
                kinds = schema["properties"]["questions"]["additionalProperties"]["discriminator"]["mapping"]
                assert tuple(kinds) == target.capabilities.question_kinds
                assert ("audio" in evaluation.description) == target.capabilities.audio_input
                assert ("联系表" in evaluation.description) == (not target.capabilities.video_input)
        service.current_target.return_value = None
        result = await session.call_tool("evaluate_media", {"targets": [VIDEO], "questions": PLOT})
        assert result.structured_content["problem"]["code"] == "decision_unavailable"
        service.decide.assert_not_awaited()


@pytest.mark.local_port
async def test_invalidate_broadcasts_list_changed(tmp_path):
    service = decision_service.DecisionService(on_change=notify_tools_changed)
    host = SessionMCPHost()
    token = host.registry.issue(session_id="listen", project_name="demo", data_root=tmp_path)
    async with (
        SessionMCPLoopbackServer(host).run() as loopback,
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token.token}"}, trust_env=False) as http,
        Client(streamable_http_client(loopback.url, http_client=http)) as client,
        client.listen(tools_list_changed=True) as events,
    ):
        service.invalidate()
        assert isinstance(await asyncio.wait_for(anext(events), 5), ToolsListChanged)


async def test_mixed_material_and_target_keep_their_own_answers(project, bound_db_factory):
    ctx, service = project
    service.current_target.return_value = model(image_input=True, video_input=True, audio_input=True)
    await asyncio.to_thread((ctx.project_path / "ref.png").write_bytes, image_bytes(2))
    material = await run_declared_tool("import_material", ctx, {"local_path": "ref.png"})
    targets = [{"kind": "material", "material_id": material.value.id}, VIDEO]
    service.decide.return_value = DecisionResponse(
        {"t1_plot": BinaryAnswer(0.9), "t2_plot": BinaryAnswer(0.2)}, DecisionUsage()
    )
    result = await run_declared_tool("evaluate_media", ctx, {"targets": targets, "questions": PLOT})
    assert [item["answers"]["plot"]["probability"] for item in result.value["items"]] == [0.9, 0.2]
    sent = service.decide.await_args.args[0]
    assert [q.media_ids for q in sent.questions.values()] == [(slot.slot_id,) for slot in sent.media_slots]


@pytest.mark.parametrize(("video", "audio"), [(False, False), (True, False), (True, True)])
async def test_video_adaptation_and_named_answers(project, video, audio):
    ctx, service = project
    service.current_target.return_value = model(image_input=True, video_input=video, audio_input=audio)
    questions = {
        **PLOT,
        "side": {"kind": "choice", "instructions": "Direction?", "choices": {"L": "Left", "R": "Right"}},
        "quality": {"kind": "score", "instructions": "Rate", "levels": ["bad", "good"]},
    }
    service.decide.return_value = DecisionResponse(
        {"t1_plot": BinaryAnswer(0.81), "t1_side": ChoiceAnswer("L", 0.97), "t1_quality": ScoreAnswer(1)},
        DecisionUsage(),
    )
    outcome = await run_declared_tool(
        "evaluate_media", ctx, {"targets": [VIDEO], "questions": questions, "context": "A turns left"}
    )
    assert not outcome.problem
    row = outcome.value["items"][0]
    assert row["signals"]["duration_seconds"] > 0
    assert row["answers"]["plot"]["probability"] == 0.81
    assert row["answers"]["side"]["choice"] == "L"
    assert row["answers"]["quality"]["score"] == 1
    sent = service.decide.await_args.args[0]
    assert "A turns left" in sent.shared_text
    assert row["signals"]["audio_state"] == "sound"
    assert "audio_state" not in sent.shared_text
    assert ("Video audio unavailable" in sent.shared_text) == (not audio)
    slot = sent.media_slots[0]
    if not video:
        assert slot.kind == "image"
        assert slot.data.startswith(b"\xff\xd8")
    else:
        assert slot.kind == "video"
        path = slot.data
        if not audio:
            path = ctx.project_path / "silent.mp4"
            await asyncio.to_thread(path.write_bytes, slot.data)
        assert ((await probe_media(path)).first_stream("audio") is not None) == audio


async def test_missing_audio_is_reported_before_sending_any_targets(project):
    ctx, service = project
    service.current_target.return_value = model(audio_input=True)
    audio = {**VIDEO, "resource_type": "audio"}
    result = await run_declared_tool(
        "evaluate_media", ctx, {"targets": [audio, {**audio, "resource_id": "E1S02"}], "questions": PLOT}
    )
    assert result.problem
    assert result.problem.code == "invalid_request"
    assert "目标 2" in result.problem.detail
    service.decide.assert_not_awaited()


async def test_reject_unsupported_inputs_and_questions(project):
    ctx, service = project
    service.current_target.return_value = model(image_input=True, question_kinds=("binary",))
    audio = {**VIDEO, "resource_type": "audio"}
    for args in [
        {"targets": [audio], "questions": PLOT},
        {"targets": [VIDEO], "questions": {"q": {"kind": "score", "instructions": "rate", "levels": ["poor", "good"]}}},
    ]:
        result = await run_declared_tool("evaluate_media", ctx, args)
        assert result.problem
        assert result.problem.code == "invalid_request"
    service.decide.assert_not_awaited()
    service.current_target.return_value = model(audio_input=True)
    service.decide.return_value = DecisionResponse({"t1_plot": BinaryAnswer(0.72)}, DecisionUsage())
    allowed = await run_declared_tool("evaluate_media", ctx, {"targets": [audio], "questions": PLOT})
    assert allowed.value["items"][0]["answers"]["plot"]["probability"] == 0.72
    service.current_target.return_value = model()
    medialess = await run_declared_tool("evaluate_media", ctx, {"targets": [VIDEO], "questions": PLOT})
    assert medialess.problem
    assert medialess.problem.code == "decision_unavailable"
    with pytest.raises(ValidationError):
        EvaluateMediaRequest.model_validate({"targets": [VIDEO] * 33, "questions": PLOT})


def test_prompt_only_adds_rework_policy_for_visual_decisions(tmp_path):
    def prompt(target):
        return build_append_system_prompt(
            project_name="demo", project_cwd=tmp_path, data_root=tmp_path, locale="zh", decision_target=target
        )

    guidance = ("evaluate_media", "0-100", "auto_selected", "low_confidence", "evaluation_state", "selection_state")
    for target in [None, model(audio_input=True)]:
        text = prompt(target)
        assert not any(term in text for term in guidance)
    for target in [model(image_input=True), model(video_input=True)]:
        text = prompt(target)
        assert all(term in text for term in guidance)
        assert "coverage" in text
        assert "pending" in text
        assert "inspect_media" in text
        assert "one autonomous rework per target per user delegation" in text


def test_builtin_profile_does_not_assume_visual_decisions():
    profile = PROJECT_ROOT / "agent_runtime_profile"
    agents_md = (profile / "AGENTS.md").read_text(encoding="utf-8")
    assert "每个目标最多自主返工 1 次" in agents_md
    for path in [profile / "AGENTS.md", *profile.glob(".agents/skills/*/SKILL*.md")]:
        text = path.read_text(encoding="utf-8")
        assert not any(term in text for term in ("evaluate_media", "auto_selected", "low_confidence")), path
