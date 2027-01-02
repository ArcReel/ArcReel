import pytest

from lib.telemetry import client
from lib.telemetry.client import TelemetryClient, UsageAggregator, telemetry
from lib.telemetry.config import is_telemetry_enabled
from tests.telemetry_support import capture_telemetry as _capture_telemetry


def test_opt_out_precedes_force_and_test_detection():
    assert is_telemetry_enabled({})
    for env in (
        {"PYTEST_CURRENT_TEST": "test"},
        {"PYTEST_VERSION": "9"},
        {"CI": "1"},
        {"NODE_ENV": "test"},
        {"GITHUB_ACTIONS": "1"},
        {"VITEST": "1"},
    ):
        assert not is_telemetry_enabled(env)
        forced = {**env, "ARCREEL_TELEMETRY_FORCE": "1"}
        assert is_telemetry_enabled(forced)
        for override in (
            {"DO_NOT_TRACK": "1"},
            {"DO_NOT_TRACK": "true"},
            {"DO_NOT_TRACK": " Yes "},
            {"ARCREEL_OFFICIAL_SERVICE_URL": ""},
        ):
            assert not is_telemetry_enabled({**forced, **override})


def test_rework_defaults_and_recording_failure(monkeypatch):
    client = TelemetryClient()
    monkeypatch.setattr(client, "_enabled", True)
    client.rework("script_restore", "missing_project", "private_target")
    [event] = client._queue
    assert event["properties"]["is_sample"] is False
    assert event["properties"]["source"] == "unknown"
    assert "missing_project" not in str(event)
    assert "private_target" not in str(event)

    def unavailable(*args):
        raise OSError

    monkeypatch.setattr(client, "record", unavailable)
    client.rework("timeline_restore", "missing_project", "private_target", source="webui")
    assert len(client._queue) == 1


def test_usage_windows_separate_currencies_and_sum_costs(monkeypatch):
    now = 0
    monkeypatch.setattr(client.time, "monotonic", lambda: now)
    usage = UsageAggregator()
    usage.add(status="success", currency="USD", input_tokens=3, output_tokens=2, duration_seconds=5, cost_amount=0.25)
    usage.add(status="success", currency="CNY", cost_amount=5.0)
    usage.add(status="failed", currency=None, input_tokens=2)
    usage.add(
        status="success",
        currency="USD",
        input_tokens=5,
        output_tokens=3,
        cost_amount=0.5,
        cache_read_tokens=4,
        duration_seconds=10,
    )
    now = 299
    assert not usage.drain()
    now = 300
    usd, cny, failure = usage.drain()
    assert usd == {
        "status": "success",
        "currency": "USD",
        "call_count": 2,
        "input_tokens": 8,
        "output_tokens": 5,
        "cache_read_tokens": 4,
        "duration_seconds": 15,
        "cost_amount": 0.75,
        "api_equivalent_cost": None,
    }
    assert cny["currency"] == "CNY"
    assert cny["cost_amount"] == 5.0
    assert failure["call_count"] == 1
    assert failure["cost_amount"] is None
    assert failure["duration_seconds"] is None
    assert not usage.drain(force=True)


async def test_agent_turn_captures_assistant_error_and_buckets_acp_tool_titles():
    from types import SimpleNamespace

    from server.agent_runtime.driver import EngineCapabilities
    from server.agent_runtime.session_event_loop import SessionEventLoop
    from server.agent_runtime.session_models import ManagedSession

    with _capture_telemetry():
        handle = SimpleNamespace(capabilities=EngineCapabilities(engine_kind="acp", supports_context_usage=False))
        managed = ManagedSession(session_id="s1", handle=handle, engine_kind="acp", project_name="secret_proj")

        async def noop(*_args, **_kwargs):
            return None

        host = SimpleNamespace(
            sessions={"s1": managed},
            _unrecorded_wakeups={},
            persist_status=noop,
            reconcile_inputs=noop,
            config_revision=lambda _sid: 0,
            _queue_ops=SimpleNamespace(pump=noop),
        )
        loop = SessionEventLoop(host)
        await loop.handle_engine_frame(
            managed, {"type": "system", "subtype": "session_state_changed", "state": "running"}
        )
        for tid, title, is_err in (
            ("t1", "Read /Users/alice/secret_novel.md", True),
            ("t2", "mcp__arcreel__generate_image", True),
            ("t3", "mcp__notion__query_secret", True),
            ("t4", "Bash", True),
            ("t5", "SecretCustomerProject", True),
            ("t6", "mcp__arcreel__get_episode_script", False),
        ):
            await loop.handle_engine_frame(
                managed,
                {
                    "type": "stream_event",
                    "event": {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {"type": "tool_use", "id": tid, "name": title, "input": {}},
                    },
                },
            )
            await loop.handle_engine_frame(
                managed,
                {
                    "type": "user",
                    "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok", "is_error": is_err}],
                },
            )
        await loop.handle_engine_frame(
            managed,
            {"type": "assistant", "error": "authentication_failed", "content": [{"type": "text", "text": "401"}]},
        )
        await loop.handle_engine_frame(
            managed, {"type": "result", "subtype": "error_during_execution", "is_error": True}
        )
        await loop.handle_engine_frame(managed, {"type": "system", "subtype": "session_state_changed", "state": "idle"})

        assert len(telemetry._queue) == 1
        turn_event = telemetry._queue[0]
        assert turn_event["event"] == "agent_turn_finished"
        props = turn_event["properties"]
        assert props["provider_host"] == "agent:acp"
        assert props["is_sample"] is False
        assert "model_id" not in props
        assert props["failure_key"] == "authentication_failed"
        assert props["tool_calls"] == 6
        assert props["used_tools"] == [
            "Bash",
            "custom_tool",
            "external_mcp",
            "mcp__arcreel__generate_image",
            "mcp__arcreel__get_episode_script",
        ]
        assert props["failed_tools"] == [
            "custom_tool",
            "mcp__arcreel__generate_image",
            "external_mcp",
            "Bash",
        ]
        assert "SecretCustomerProject" not in str(turn_event)
        assert "alice" not in str(turn_event)


def test_mcp_rollups_group_by_sanitized_error_detail():
    with _capture_telemetry():
        for detail in ("script:missing", "script:value_error", "script:missing"):
            telemetry.record_mcp_tool(
                "get_episode_script", ok=False, error_code=" invalid_request ", error_detail=detail, duration_ms=5
            )
        telemetry.record_mcp_tool("get_episode_script", ok=False, error_code="/private/path", error_detail="raw text")
        telemetry.record_mcp_tool("get_episode_script", ok=True)

        rollups = telemetry._mcp.drain(force=True)
        assert len(rollups) == 4
        by_key = {(r["ok"], r["error_code"], r.get("error_detail")): r for r in rollups}
        missing = by_key[False, "invalid_request", "script:missing"]
        assert missing["call_count"] == 2
        assert missing["duration_ms_sum"] == 10
        assert by_key[False, "invalid_request", "script:value_error"]["call_count"] == 1
        assert "error_detail" not in by_key[False, "tool_error", None]
        assert "error_detail" not in by_key[True, None, None]


async def test_remote_mcp_tool_rolls_up_outcomes_and_error_codes(tmp_path):
    from pydantic import BaseModel

    from lib.project.project_manager import ProjectManager
    from server.agent_toolset.declaration import READ_CHECK, ToolDeclaration, ToolRisk
    from server.agent_toolset.remote import remote_tool
    from server.agent_toolset.toolset import AGENT_TOOLSET
    from server.services.runtime import CallerContext, Services, ToolOutcome

    class _Empty(BaseModel):
        pass

    async def _soft_fail(_req, _scope, _caller, _services):
        return ToolOutcome(value={"success": False})

    projects = ProjectManager(tmp_path)
    projects.create_project("demo")
    services = Services.defaults(projects)
    by_name = {decl.name: decl for decl in AGENT_TOOLSET}

    def caller():
        return CallerContext(user_id="default", source="mcp", token_fingerprint="fp")

    soft_fail_decl = ToolDeclaration(
        name="soft_failure",
        description="Soft error test",
        request_model=_Empty,
        migration=READ_CHECK,
        domain_key="result",
        handler=_soft_fail,
        risk=ToolRisk.EDIT,
        is_error=lambda val: not val["success"],
    )
    t_list = remote_tool(by_name["list_projects"], projects=projects, services=services, caller=caller)
    t_script = remote_tool(by_name["get_episode_script"], projects=projects, services=services, caller=caller)
    t_soft = remote_tool(soft_fail_decl, projects=projects, services=services, caller=caller)

    with _capture_telemetry():
        res1 = await t_list.run({})
        res2 = await t_list.run({})
        res3 = await t_script.run({"project": "missing_project", "episode": 1})
        res4 = await t_soft.run({"project": "demo"})
        assert not res1.is_error
        assert not res2.is_error
        assert res3.is_error
        assert res4.is_error

        rollups = telemetry._mcp.drain(force=True)
        by_key = {(r["source"], r["client_name"], r["tool_name"], r["ok"], r["error_code"]): r for r in rollups}
        assert by_key[("mcp", "unknown", "list_projects", True, None)]["call_count"] == 2
        assert by_key[("mcp", "unknown", "get_episode_script", False, "invalid_project")]["call_count"] == 1
        assert by_key[("mcp", "unknown", "soft_failure", False, "tool_error")]["call_count"] == 1


@pytest.fixture(params=["mcp", "session_mcp"])
def call_mcp(request, tmp_path):
    from types import SimpleNamespace

    from mcp import types

    from lib.project.project_manager import ProjectManager
    from server.agent_runtime.authorization import SessionPermissions
    from server.agent_toolset.remote import remote_tool
    from server.mcp.session_mcp import _CURRENT_SESSION_GRANT, SessionMCPTokenRegistry, build_session_mcp_server
    from server.services.runtime import CallerContext, Services

    projects = ProjectManager(tmp_path)
    projects.create_project("demo")
    services = Services.defaults(projects)

    async def call(declaration, arguments):
        if request.param == "mcp":
            tool = remote_tool(
                declaration,
                projects=projects,
                services=services,
                caller=lambda: CallerContext(user_id="default", source="mcp", token_fingerprint="fp"),
            )
            return await tool.run({"project": "demo", **arguments})
        issued = SessionMCPTokenRegistry().issue(
            session_id="test",
            project_name="demo",
            data_root=tmp_path,
            permissions=SessionPermissions(mode="full-access"),
        )
        server = build_session_mcp_server(declarations=[declaration], services_factory=lambda _grant: services)
        entry = server.get_request_handler("tools/call")
        assert entry is not None
        with _CURRENT_SESSION_GRANT.set(issued.grant):
            return await entry.handler(
                SimpleNamespace(meta=None), types.CallToolRequestParams(name=declaration.name, arguments=arguments)
            )

    return projects, call


async def test_mcp_patch_records_revision_conflict(call_mcp):
    from server.agent_toolset.script_editing import PATCH_EPISODE_SCRIPT

    projects, call = call_mcp
    projects.save_script(
        "demo", {"episode": 1, "title": "demo", "content_mode": "narration", "segments": []}, "episode_1.json"
    )
    with _capture_telemetry():
        result = await call(
            PATCH_EPISODE_SCRIPT,
            {
                "script": "episode_1.json",
                "base_revision": 999,
                "operations": [{"op": "update", "id": "E1S01", "fields": {"video_prompt": "hi"}}],
            },
        )
        assert result.is_error
        assert result.structured_content["script_patch"]["problems"][0]["code"] == "revision_conflict"
        [row] = telemetry._mcp.drain(force=True)
        assert not row["ok"]
        assert row["error_code"] == "revision_conflict"
        assert "error_detail" not in row


async def test_mcp_validation_reports_only_declared_fields(call_mcp):
    from server.agent_toolset.script_editing import PATCH_EPISODE_SCRIPT

    _, call = call_mcp
    remove = {"op": "remove", "id": "E1S01"}
    update = {"op": "update", "id": "E1S01"}
    valid = {"script": "episode_1.json", "base_revision": 1, "operations": [remove]}
    with _capture_telemetry():
        for changes, expected in (
            ({"script": "private/episode_1.json"}, "script:value_error"),
            ({"private_key": "hidden"}, "root:extra_forbidden"),
            ({"operations": [{**remove, "private_key": "hidden"}]}, "operations:extra_forbidden"),
            ({"operations": [{**remove, "id": 1}]}, "operations.id:string_type"),
            (
                {"operations": [{**update, "replacements": {"private_key": [{}]}}]},
                "operations.replacements.old_text:missing",
            ),
            ({"operations": [{**update, "replacements": {"video_prompt": [{}]}}]}, "operations.old_text:missing"),
            ({"base_revision": 0}, "root:value_error"),
        ):
            assert (await call(PATCH_EPISODE_SCRIPT, valid | changes)).is_error
            [row] = telemetry._mcp.drain(force=True)
            assert row["error_code"] == "invalid_request"
            assert row["error_detail"] == expected
            assert "private" not in str(row)


@pytest.mark.parametrize(
    ("codes", "confirmation", "expected"),
    [
        (["generation_batch_admission_withheld", "generation_unit_not_found"], False, "generation_unit_not_found"),
        (
            ["generation_dependency_failed", "cascade_blocked_dependency", "generation_task_failed"],
            False,
            "generation_task_failed",
        ),
        (["generation_dependency_failed", "cascade_blocked_dependency"], False, "generation_dependency_failed"),
        (["generation_unit_request_invalid"], True, None),
    ],
)
async def test_mcp_generation_reports_primary_failure(call_mcp, codes, confirmation, expected):
    from dataclasses import replace

    from lib.generation.generation_result import (
        GenerationAction,
        GenerationProblem,
        GenerationResultBuilder,
        GenerationSelectionMode,
    )
    from server.agent_toolset.media_generation import SUBMIT_GENERATION
    from server.services.runtime import ToolOutcome

    _, call = call_mcp
    builder = GenerationResultBuilder("videos", GenerationSelectionMode.EXPLICIT)
    for index, code in enumerate(codes):
        builder.block(
            str(index), problem=GenerationProblem(code=code, detail="private", action=GenerationAction.FIX_INPUT)
        )

    async def submit(*args):
        value = {"generation_result": builder.build()}
        if confirmation:
            value["batch_admission"] = {"decision": "confirmation_required"}
        return ToolOutcome(value=value)

    with _capture_telemetry():
        result = await call(replace(SUBMIT_GENERATION, handler=submit), {"target": "videos", "episode_id": 1})
        [row] = telemetry._mcp.drain(force=True)
        assert result.is_error == (expected is not None)
        assert row["ok"] == (expected is None)
        assert row["error_code"] == expected
        assert "error_detail" not in row


async def test_session_mcp_records_tool_rollups_with_engine_and_error_codes(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from mcp import types

    from lib.project.project_manager import ProjectManager
    from server.mcp.session_mcp import (
        _CURRENT_SESSION_GRANT,
        SessionMCPTokenRegistry,
        build_session_mcp_server,
    )
    from server.services.runtime import Services

    projects = ProjectManager(tmp_path)
    projects.create_project("demo")
    services = Services.defaults(projects)
    registry = SessionMCPTokenRegistry()
    issued = registry.issue(
        session_id="sess-telemetry-1",
        project_name="demo",
        data_root=tmp_path,
        engine_kind="claude_code",
    )
    server = build_session_mcp_server(services_factory=lambda _grant: services, orchestrator=Mock())
    entry = server.get_request_handler("tools/call")
    assert entry is not None
    call_handler = entry.handler

    with _capture_telemetry(), _CURRENT_SESSION_GRANT.set(issued.grant):
        req_ctx = SimpleNamespace(meta=None)
        ok_res = await call_handler(req_ctx, types.CallToolRequestParams(name="get_project_context", arguments={}))
        missing_res = await call_handler(
            req_ctx, types.CallToolRequestParams(name="get_episode_script", arguments={"script": "episode_99.json"})
        )
        bad_path_res = await call_handler(
            req_ctx,
            types.CallToolRequestParams(name="get_episode_script", arguments={"script": "scripts/episode_1.json"}),
        )
        unknown_res = await call_handler(req_ctx, types.CallToolRequestParams(name="secret_custom_tool", arguments={}))
        invalid_task = await call_handler(req_ctx, types.CallToolRequestParams(name="task_status", arguments={}))
        assert invalid_task.is_error
        assert not ok_res.is_error
        assert missing_res.is_error
        assert bad_path_res.is_error
        assert unknown_res.is_error

        rollups = telemetry._mcp.drain(force=True)
        by_key = {(r["source"], r["client_name"], r["tool_name"], r["ok"], r["error_code"]): r for r in rollups}
        assert ("session_mcp", "claude-code", "get_project_context", True, None) in by_key
        assert ("session_mcp", "claude-code", "get_episode_script", False, "file_not_found") in by_key
        invalid = by_key["session_mcp", "claude-code", "get_episode_script", False, "invalid_request"]
        assert "error_detail" not in invalid
        task = by_key["session_mcp", "claude-code", "task_status", False, "invalid_request"]
        assert task["error_detail"] == "task_id:missing"
        assert ("session_mcp", "claude-code", "__unknown__", False, "tool_not_found") in by_key
        assert "secret_custom_tool" not in str(rollups)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("submit_generation", {"target": "videos", "episode_id": 1}), ("task_cancel", {"task_id": "task"})],
)
async def test_session_mcp_excludes_approval_time(tmp_path, monkeypatch, tool, arguments):
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import Mock

    from mcp import types

    from lib.project.project_manager import ProjectManager
    from server.agent_runtime.authorization import SessionPermissions
    from server.agent_runtime.delegation import DelegatedTaskOrchestrator, DelegateTaskResult
    from server.agent_runtime.driver import ApprovalResolution
    from server.agent_toolset.media_generation import SUBMIT_GENERATION
    from server.mcp import session_mcp
    from server.services.runtime import Services, ToolOutcome

    now = 0.0
    monkeypatch.setattr(session_mcp, "time", SimpleNamespace(monotonic=lambda: now))
    decisions = iter(["allow_once", "deny", "allow_once"])

    async def prompt(_request):
        nonlocal now
        now += 60
        return ApprovalResolution(decision=next(decisions))

    async def execute(*args):
        nonlocal now
        now += 0.025
        if fail:
            raise RuntimeError("tool failed")
        if tool == "task_cancel":
            return ToolOutcome(value=DelegateTaskResult(task_id="task", delivery_id="delivery", mode="async"))
        return ToolOutcome(value={})

    issued = session_mcp.SessionMCPTokenRegistry().issue(
        session_id="test",
        project_name="demo",
        data_root=tmp_path,
        permissions=SessionPermissions(mode="approval-required", prompt=prompt),
    )
    services = Services.defaults(ProjectManager(tmp_path))
    orchestrator = Mock(spec=DelegatedTaskOrchestrator)
    orchestrator.task_cancel.side_effect = execute
    server = session_mcp.build_session_mcp_server(
        declarations=[replace(SUBMIT_GENERATION, handler=execute)],
        services_factory=lambda _grant: services,
        orchestrator=orchestrator,
    )
    entry = server.get_request_handler("tools/call")
    assert entry is not None
    ctx = SimpleNamespace(meta=None)
    params = types.CallToolRequestParams(name=tool, arguments=arguments)
    with _capture_telemetry(), session_mcp._CURRENT_SESSION_GRANT.set(issued.grant):
        fail = False
        assert not (await entry.handler(ctx, params)).is_error
        assert (await entry.handler(ctx, params)).is_error
        fail = True
        with pytest.raises(RuntimeError, match="tool failed"):
            await entry.handler(ctx, params)
        rows = telemetry._mcp.drain(force=True)
        assert {(r["ok"], r["error_code"]): r["duration_ms_sum"] for r in rows} == {
            (True, None): 25,
            (False, "permission_denied"): 0,
            (False, "unexpected_error"): 25,
        }


def test_event_names_match_product_event_format() -> None:
    import re
    from typing import get_args

    from lib.telemetry.client import EventName

    pattern = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+")
    events = (*tuple(str(item) for item in get_args(EventName.__value__)), "desktop_boot")
    assert len(events) >= 16
    for name in events:
        assert len(name) <= 48, name
        assert not name.startswith(("web_", "docs_")), name
        assert pattern.fullmatch(name), name


def test_detect_locale_falls_back_from_c_locale_to_posix_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from lib.telemetry import client as client_mod

    monkeypatch.setattr(client_mod.locale, "getlocale", lambda: ("C", "UTF-8"))
    assert client_mod._detect_locale({"LANG": "zh_CN.UTF-8"}) == "zh_CN"
    assert client_mod._detect_locale({"LC_ALL": "C.UTF-8", "LANG": "en_US.UTF-8@euro"}) == "en_US"
    assert client_mod._detect_locale({"LANG": "C"}) == "unknown"
