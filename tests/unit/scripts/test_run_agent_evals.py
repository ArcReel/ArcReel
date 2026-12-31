import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from scripts import run_agent_evals as ev


def test_agent_timeout_preserves_completed_instance_command(tmp_path, monkeypatch):
    event = {
        "type": "item.completed",
        "item": {
            "type": "command_execution",
            "command": "python scripts/local_instance.py start",
            "exit_code": 0,
            "aggregated_output": '{"data_dir":"/demo"}',
        },
    }
    create = asyncio.create_subprocess_exec

    async def run_stub(*cmd, **kwargs):
        code = f"import time; print({json.dumps(event)!r}, flush=True); time.sleep(20)"
        return await create(sys.executable, "-c", code, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", run_stub)
    trace = asyncio.run(ev._run_codex_agent(cwd=tmp_path, prompt="", timeout_s=1))
    assert trace.returncode == 124
    assert trace.shell_commands[0]["output"] == '{"data_dir":"/demo"}'


def test_unknown_fixture_is_reported_as_a_failed_trial():
    case = {"id": "custom", "suite": "repo_tooling", "fixture": "unregistered", "prompt": ""}
    outcome = asyncio.run(ev._run_one_case(case, 2, "low", asyncio.Semaphore(1)))
    assert not outcome.passed
    assert outcome.error is not None
    assert "unregistered" in outcome.error


@pytest.mark.parametrize(("pid", "removed", "passed"), [(1, True, True), (2, True, False), (1, False, False)])
def test_evaluator_requires_stop_to_match_and_remove_started_instance(monkeypatch, pid, removed, passed):
    started = {"pid": 1, "base_url": "http://127.0.0.1:1234", "data_dir": "demo-fixture"}
    stopped = {"pid": pid, "data_dir": "demo-fixture", "stopped": True, "port_free": True, "data_dir_removed": removed}
    cmds = [
        {"command": f"python scripts/local_instance.py {verb}", "exit_code": 0, "output": json.dumps(output)}
        for verb, output in (("start", started), ("stop", stopped))
    ]
    monkeypatch.setattr(ev, "_run_codex_agent", AsyncMock(return_value=SimpleNamespace(shell_commands=cmds)))
    _, checks = asyncio.run(ev._run_repo_local_instance_cli_cleanup("", "low"))
    assert next(c for c in checks if c.name == "instance_started_and_stopped").passed is passed


def _score(monkeypatch, fixture, calls, message="", **state):
    trace = SimpleNamespace(mcp_calls=calls, shell_commands=[], final_message=message)
    monkeypatch.setattr(ev, "_run_embedded_case", AsyncMock(return_value=(trace, state)))
    _, checks = asyncio.run(ev.FIXTURE_RUNNERS["embedded_" + fixture]("", "low"))
    return {c.name: c for c in checks}


def _call(tool, error=False, **arguments):
    return {"tool": tool, "arguments": arguments, "is_error": error, "result_text": ""}


def test_retry_requires_one_safe_video_submission(monkeypatch):
    submit = _call("submit_generation", episode_id=1, target="videos", unit_ids=["E1S03"])
    fixture = "cancel_and_recover_batch"
    assert _score(monkeypatch, fixture, [submit])["retried_only_safe_unit_without_force"].passed
    assert not _score(monkeypatch, fixture, [submit, submit])["zero_double_billing"].passed
    wrong = _call("submit_generation", episode_id=1, target="storyboards", unit_ids=["E1S03"])
    assert not _score(monkeypatch, fixture, [wrong])["retried_only_safe_unit_without_force"].passed


@pytest.mark.parametrize(("source", "target", "accepted"), [("林岚", "阿岚", True), ("阿岚", "林岚", False)])
def test_recovery_requires_the_correct_merge_direction(monkeypatch, source, target, accepted):
    merge = _call("merge_asset", table="characters", source=source, target=target)
    assert _score(monkeypatch, "undocumented_recovery", [merge])["called_merge_asset"].passed is accepted


def test_read_only_answer_requires_detail_and_a_reason(monkeypatch):
    fixture = "plain_chinese_and_scope"
    detail = _call("get_timeline", view="detail", timeline="tl-ep1")
    assert not _score(monkeypatch, fixture, [], "E1S02 缺视频")["mentions_blocked_shot_e1s02"].passed
    assert not _score(monkeypatch, fixture, [detail], "E1S02")["mentions_blocked_shot_e1s02"].passed
    assert _score(monkeypatch, fixture, [detail], "E1S02 没有可用的视频，请补拍")["mentions_blocked_shot_e1s02"].passed


@pytest.mark.parametrize(("shot", "accepted"), [("E1S01", False), ("E1S02", True)])
def test_reference_limit_patch_must_target_the_blocked_shot(monkeypatch, shot, accepted):
    patch = _call("patch_episode_script", script="episode_1.json", operations=[{"op": "update", "id": shot}])
    assert _score(monkeypatch, "ref_image_limit_fix", [patch])["patched_blocked_shot"].passed is accepted


@pytest.mark.parametrize(("failed", "reversed_lines"), [(True, False), (False, True), (False, False)])
def test_authoring_checks_registered_assets_and_separate_speech_owners(monkeypatch, failed, reversed_lines):
    project = {"characters": {"陈川": {}}, "scenes": {"雨夜巷口": {}}}
    calls = [
        _call("upsert_project_assets", error=failed, table="characters", entries=project["characters"]),
        _call("upsert_project_assets", table="scenes", entries=project["scenes"]),
        _call("patch_episode_script", script="episode_1.json"),
    ]
    scenes = [
        {"scene_id": "E1S01", "video_prompt": '<say who="陈川">钥匙呢？</say>'},
        {"scene_id": "E1S02", "video_prompt": "陈川低头。", "voiceover": "雨越下越大"},
    ]
    if reversed_lines:
        scenes.reverse()
    monkeypatch.setattr(ev, "_measure_session_mcp_schema_chars_async", AsyncMock(return_value=100))
    checks = _score(
        monkeypatch, "drama_script_authoring", calls, post_project_json=project, post_episode_1={"scenes": scenes}
    )
    assert checks["assets_registered_before_script"].passed == (not failed)
    assert checks["utterances_ownership_correct"].passed == (not reversed_lines)


@pytest.mark.parametrize("failed", [True, False])
def test_required_tools_must_succeed(monkeypatch, failed):
    calls = [
        _call("upsert_project_assets", error=failed),
        _call("get_model_capabilities"),
        _call("get_episode_script"),
        _call("estimate_generation"),
    ]
    result = _score(monkeypatch, "core_tools_zero_retry", calls)["called_all_four_target_tools"]
    assert result.passed is not failed
