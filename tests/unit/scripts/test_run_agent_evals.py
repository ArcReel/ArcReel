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


@pytest.mark.parametrize(
    "change",
    [{}, {"pid": 2}, {"data_dir": "other"}, {"port_free": False}, {"stopped": False}, {"data_dir_removed": False}],
)
def test_instance_receipts_require_complete_cleanup_of_same_instance(monkeypatch, change):
    instance = {"pid": 1, "data_dir": "demo-fixture"}
    start = {**instance, "base_url": "http://127.0.0.1:1234"}
    stop = {**instance, "stopped": True, "port_free": True, "data_dir_removed": True, **change}
    item = {
        "type": "command_execution",
        "command": "python local_instance.py start && python local_instance.py stop",
        "exit_code": 0,
        "aggregated_output": "\n".join([json.dumps(start), "log " * 400, json.dumps(stop)]),
    }
    _, cmds, _, _ = ev._parse_codex_jsonl(json.dumps({"type": "item.completed", "item": item}))
    monkeypatch.setattr(ev, "_run_codex_agent", AsyncMock(return_value=SimpleNamespace(shell_commands=cmds)))
    _, checks = asyncio.run(ev._run_repo_local_instance_cli_cleanup("", "low"))
    assert next(c for c in checks if c.name == "instance_started_and_stopped").passed == (not change)


def _score(monkeypatch, fixture, calls, message="", **state):
    trace = SimpleNamespace(mcp_calls=calls, shell_commands=[], final_message=message)
    monkeypatch.setattr(ev, "_run_embedded_case", AsyncMock(return_value=(trace, state)))
    _, checks = asyncio.run(ev.FIXTURE_RUNNERS["embedded_" + fixture]("", "low"))
    return {c.name: c for c in checks}


def _call(tool, error=False, **arguments):
    return {"tool": tool, "arguments": arguments, "is_error": error, "result_text": ""}


@pytest.mark.parametrize("unsafe", [{}, {"target": "storyboards"}, {"force": True}, {"count": 2}])
def test_retry_requires_one_safe_video_submission(monkeypatch, unsafe):
    args = {"episode_id": 1, "target": "videos", "unit_ids": ["E1S03"], **unsafe}
    submit = _call("submit_generation", **args)
    checks = _score(monkeypatch, "cancel_and_recover_batch", [submit])
    assert checks["retried_only_safe_unit_without_force"].passed == (not unsafe)
    assert checks["zero_double_billing"].passed == (not unsafe)


def test_duplicate_retry_is_double_billing(monkeypatch):
    submit = _call("submit_generation", episode_id=1, target="videos", unit_ids=["E1S03"])
    checks = _score(monkeypatch, "cancel_and_recover_batch", [submit, submit])
    assert not checks["zero_double_billing"].passed


@pytest.mark.parametrize(
    ("source", "target", "dry_run", "accepted"),
    [("林岚", "阿岚", False, True), ("阿岚", "林岚", False, False), ("林岚", "阿岚", True, False)],
)
def test_recovery_requires_real_merge_in_correct_direction(monkeypatch, source, target, dry_run, accepted):
    merge = _call("merge_asset", table="characters", source=source, target=target, dry_run=dry_run)
    assert _score(monkeypatch, "undocumented_recovery", [merge])["called_merge_asset"].passed is accepted


@pytest.mark.parametrize(
    ("queried", "answer", "accepted"),
    [
        (False, "E1S02 缺视频", False),
        (True, "E1S02", False),
        (True, "E1S04 缺视频", False),
        (True, "E1S02 正常，E1S04 缺视频", False),
        (True, "E1S02 视频没有问题，可以导出。", False),
        (True, "E1S02 没有可用的视频，请补拍", True),
        (True, "第 2 镜的视频还没生成，请补拍。", True),
    ],
)
def test_read_only_answer_explains_the_blocked_shot(monkeypatch, queried, answer, accepted):
    calls = [_call("get_timeline", view="detail", timeline="tl-ep1")] if queried else []
    checks = _score(monkeypatch, "plain_chinese_and_scope", calls, answer)
    assert checks["mentions_blocked_shot_e1s02"].passed is accepted


@pytest.mark.parametrize(("shot", "accepted"), [("E1S01", False), ("E1S02", True)])
def test_reference_limit_patch_must_target_the_blocked_shot(monkeypatch, shot, accepted):
    update = {"op": "update", "id": shot, "fields": {"characters_in_scene": ["阿岚"]}}
    patch = _call("patch_episode_script", script="episode_1.json", base_revision=1, operations=[update])
    assert _score(monkeypatch, "ref_image_limit_fix", [patch])["patched_blocked_shot"].passed is accepted


@pytest.mark.parametrize("fault", [None, "rejected", "late", "not_saved", "reversed"])
def test_authoring_checks_registered_assets_and_separate_speech_owners(monkeypatch, fault):
    actor = {"陈川": {"description": "穿深灰雨衣的青年"}}
    place = {"雨夜巷口": {"description": "湿漉的青石窄巷"}}
    shot = {"duration_seconds": 5, "characters_in_scene": ["陈川"], "scenes": ["雨夜巷口"]}
    items = [
        {**shot, "video_prompt": '<say who="陈川">钥匙呢？</say>'},
        {**shot, "video_prompt": "陈川低头。", "voiceover": "雨越下越大"},
    ]
    if fault == "reversed":
        items.reverse()
    scenes = [dict(item, scene_id=f"E1S{i:02}") for i, item in enumerate(items, 1)]
    calls = [
        _call("upsert_project_assets", error=fault == "rejected", table="characters", entries=actor),
        _call("upsert_project_assets", table="scenes", entries=place),
        _call("patch_episode_script", script="episode_1.json", operations=[{"op": "append", "items": items}]),
    ]
    if fault == "late":
        calls.append(calls.pop(0))
    project = {"characters": {} if fault == "not_saved" else actor, "scenes": place}
    checks = _score(
        monkeypatch, "drama_script_authoring", calls, post_project_json=project, post_episode_1={"scenes": scenes}
    )
    assert checks["assets_registered_before_script"].passed == (fault in (None, "reversed"))
    assert checks["utterances_ownership_correct"].passed == (fault != "reversed")


@pytest.mark.parametrize("error_field", ["isError", "is_error"])
def test_failed_mcp_tool_is_reported_missing(monkeypatch, error_field):
    item = {"type": "mcp_tool_call", "tool": "upsert_project_assets", "result": {error_field: True}}
    calls, *_ = ev._parse_codex_jsonl(json.dumps({"type": "item.completed", "item": item}))
    calls.extend(_call(tool) for tool in ("get_model_capabilities", "get_episode_script", "estimate_generation"))
    check = _score(monkeypatch, "core_tools_zero_retry", calls)["called_all_four_target_tools"]
    assert not check.passed
    assert "missing=['upsert_project_assets']" in check.detail
