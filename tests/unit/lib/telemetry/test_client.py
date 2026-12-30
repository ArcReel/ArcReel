import asyncio
from uuid import UUID, uuid4

import httpx2
import pytest

from lib.market.official_service import EntryRef, OfficialServiceGateway
from lib.telemetry import client
from lib.telemetry.client import TelemetryClient, UsageAggregator
from lib.telemetry.config import is_telemetry_enabled
from lib.telemetry.normalize import anon_ref
from tests.http_capture import capture_http, request_json

pytestmark = pytest.mark.unit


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


async def test_wire_batches_drop_failures_and_flush_remaining_events(db_factory, monkeypatch):
    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    monkeypatch.setenv("ARCREEL_OFFICIAL_SERVICE_URL", "https://official.test/")
    gateway = OfficialServiceGateway(db_factory)
    started = asyncio.Event()

    async def snapshot():
        started.set()
        return {"db_dialect": "sqlite"}

    async with httpx2.AsyncClient() as network:
        monkeypatch.setattr(client, "get_http_client", lambda: network)
        with capture_http() as remote:
            route = remote.post("https://official.test/api/v1/telemetry/batch").mock(
                side_effect=[httpx2.Response(500), httpx2.ReadTimeout("timeout"), httpx2.Response(204)]
            )
            sender = TelemetryClient()
            await sender.start(snapshot, gateway.get_or_create_instance_id)
            await asyncio.wait_for(started.wait(), 2)
            identity = await gateway.get_or_create_instance_id()
            assert sender.anon_ref("project") == anon_ref(identity, "project")
            assert sender.provider_host(None, "https://us-api.relay-hub.ai/v1") == "relay-hub.ai"
            assert sender.provider_host("openai") == "official:openai"
            for i in range(101):
                sender.record("project_created", {"index": i, "invalid.key": "bad", "x": ["a" * 150] * 24, "other": {}})
            assert not route.called
            await sender.stop()
            batches = [request_json(call.request)["events"] for call in route.calls]
            assert [len(batch) for batch in batches] == [50, 50, 2]
            assert route.calls[0].request.headers["X-ArcReel-Instance"] == identity
            assert batches[0][0]["event"] == "instance_started"
            last = batches[-1][-1]
            assert UUID(last["event_id"]).version == 4
            props = last["properties"]
            assert props["index"] == 100
            assert props["x"] == ["a" * 128] * 20
            assert {"app_version", "runtime_mode", "os", "arch", "locale"} <= props.keys()
            assert "other" not in props
            assert "invalid.key" not in props


async def test_passive_install_opt_out_preserves_seed_and_active_backfill(db_factory, monkeypatch):
    seed = str(uuid4())
    monkeypatch.setenv("ARCREEL_INSTANCE_ID_SEED", seed)
    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    async with httpx2.AsyncClient() as network:
        gateway = OfficialServiceGateway(db_factory, base_url="https://official.test", http_client=lambda: network)
        ref = EntryRef("endpoint", "github:ArcReel/arcreel-market@HEAD", "example")
        with capture_http() as remote:
            route = remote.post("https://official.test/api/v1/market/installs").respond(204)
            await gateway.report_install(ref, version="1", app_version="1")
            assert not route.called
            active = await gateway.require()
            await active.report_install(ref, version="1", app_version="1")
            assert route.calls[0].request.headers["X-ArcReel-Instance"] == seed
            monkeypatch.setenv("ARCREEL_INSTANCE_ID_SEED", str(uuid4()))
            assert await gateway.get_or_create_instance_id() == seed


async def test_committed_queue_and_usage_events_exclude_private_inputs(bound_db_factory, generation_queue, monkeypatch):
    from lib.backends.providers import CallStatus
    from lib.db.base import DEFAULT_USER_ID
    from lib.db.models.credential import ProviderCredential
    from lib.db.repositories.usage_repo import SettlementInput, UsageRepository
    from lib.generation.spec import GenerationSpec
    from lib.telemetry.client import telemetry
    from server.telemetry_snapshot import instance_snapshot

    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    monkeypatch.setenv("ARCREEL_OFFICIAL_SERVICE_URL", "https://official.test")
    async with bound_db_factory() as session:
        session.add(
            ProviderCredential(
                provider="openai", name="private", is_active=True, base_url="https://private.relay-hub.ai/v1"
            )
        )
        await session.commit()
    gateway = OfficialServiceGateway(bound_db_factory)
    ready = asyncio.Event()

    async def snapshot():
        facts = await instance_snapshot()
        ready.set()
        return facts

    async with httpx2.AsyncClient() as network:
        monkeypatch.setattr(client, "get_http_client", lambda: network)
        with capture_http() as remote:
            route = remote.post("https://official.test/api/v1/telemetry/batch").respond(204)
            await telemetry.start(snapshot, gateway.get_or_create_instance_id)
            try:
                await asyncio.wait_for(ready.wait(), 3)
                spec = GenerationSpec(
                    scope_kind="global",
                    task_type="free_image",
                    media_type="image",
                    model="openai/mask-rcnn",
                    prompt="private",
                    count=2,
                )
                receipt = await generation_queue.submit_free(spec, DEFAULT_USER_ID, "req1", source="mcp")
                await generation_queue.submit_free(spec, DEFAULT_USER_ID, "req1", source="mcp")
                await generation_queue.cancel_task(receipt["task_id"])
                async with bound_db_factory() as session:
                    repo = UsageRepository(session)
                    call = await repo.start_call(
                        project_name="private", call_type="text", provider="openai", model="mask-rcnn", prompt="private"
                    )
                    await repo.finish_call(
                        call,
                        status=CallStatus.SUCCESS,
                        settlement=SettlementInput(input_tokens=10, cost_amount=5.0, currency="CNY"),
                    )
            finally:
                await telemetry.stop()
            assert b"private" not in b"".join(call.request.content for call in route.calls)
            events = [e for call in route.calls for e in request_json(call.request)["events"]]
            assert [e["event"] for e in events] == [
                "instance_started",
                "batch_submitted",
                "task_finished",
                "usage_rollup",
            ]
            instance, batch, task, rollup = [e["properties"] for e in events]
            assert instance["active_provider_hosts"] == ["relay-hub.ai"]
            assert batch["is_sample"] is False
            assert batch["submitted_count"] == batch["candidate_count"] == 2
            assert task["status"] == "cancelled"
            assert task["model_id"] == rollup["model_id"] == "mask-rcnn"
            assert task["provider_host"] == rollup["provider_host"] == "relay-hub.ai"
            assert rollup["currency"] == "CNY"
            assert rollup["cost_amount"] == 5.0
            assert rollup["input_tokens"] == 10


async def test_runtime_backoff_drains_expired_usage_window_without_spinning(db_factory, monkeypatch):
    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    monkeypatch.setenv("ARCREEL_OFFICIAL_SERVICE_URL", "https://official.test")
    gateway = OfficialServiceGateway(db_factory)
    attempts = 0
    ready = asyncio.Event()

    async def flaky_snapshot():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("db warming")
        ready.set()
        return {"db_dialect": "sqlite"}

    async with httpx2.AsyncClient() as network:
        monkeypatch.setattr(client, "get_http_client", lambda: network)
        with capture_http() as remote:
            route = remote.post("https://official.test/api/v1/telemetry/batch").mock(
                side_effect=[httpx2.Response(503), httpx2.Response(202)]
            )
            sender = TelemetryClient()
            await sender.start(flaky_snapshot, gateway.get_or_create_instance_id)
            for i in range(26):
                sender.record("project_created", {"index": i})
            await sender.flush()
            assert route.call_count == 1
            # Simulate 5-minute usage window expiring while still inside the 60s HTTP backoff.
            sender.record_usage(
                provider="openai",
                model="gpt-5",
                call_type="text",
                billing_mode="metered",
                status="success",
                currency="USD",
                cost_amount=0.1,
            )
            sender._usage.deadline = client.time.monotonic() - 1.0
            flush_entries = 0
            orig_flush = sender.flush

            async def counted_flush(*, force: bool = False) -> None:
                nonlocal flush_entries
                flush_entries += 1
                await orig_flush(force=force)

            monkeypatch.setattr(sender, "flush", counted_flush)
            sender._wake.set()
            await asyncio.wait_for(ready.wait(), 2)
            await asyncio.sleep(0.05)
            # Worker must drain the expired usage window once and sleep, never busy-spin.
            assert flush_entries == 1
            assert sender._usage.deadline > client.time.monotonic() + 200
            assert route.call_count == 1
            await sender.stop()
            assert route.call_count == 2
            delivered = [e["event"] for e in request_json(route.calls[1].request)["events"]]
            assert delivered[0] == "project_created"
            assert "instance_started" in delivered
            assert "usage_rollup" in delivered


async def test_agent_usage_under_expire_on_commit_and_market_slug_isolation(bound_db_factory, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from lib.agent.pricing import AgentPricing
    from lib.backends.providers import CallPurpose, CallStatus, make_provider_id
    from lib.billing.metering import Usage, token_usage
    from lib.custom_provider import make_endpoint_key
    from lib.db.base import DEFAULT_USER_ID
    from lib.db.models.agent import Agent
    from lib.db.models.custom_endpoint import CustomEndpoint
    from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
    from lib.db.models.market_installation import MarketInstallation
    from lib.db.repositories.usage_repo import AgentModelCall, SettlementInput, UsageRepository
    from lib.i18n.display_names import agent_provider_id
    from lib.market.installations import definition_digest
    from lib.telemetry.client import telemetry
    from server.telemetry_snapshot import instance_snapshot

    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    monkeypatch.setenv("ARCREEL_OFFICIAL_SERVICE_URL", "https://official.test")
    strict_factory = async_sessionmaker(bound_db_factory.kw["bind"], expire_on_commit=True)

    definition = {"version": 1, "kind": "http"}
    digest = definition_digest(definition)
    async with strict_factory() as session:
        agent = Agent(display_name="Claude OAuth", engine_kind="claude_code", source_kind="oauth")
        cp = CustomProvider(
            display_name="Relay", discovery_format="openai", base_url="https://api.relay-hub.ai/v1", api_key="secret"
        )
        ep_official = CustomEndpoint(
            display_name="Official", schema_version="1.0.0", kind="custom", media_type="image", definition=definition
        )
        ep_private = CustomEndpoint(
            display_name="Private", schema_version="1.0.0", kind="custom", media_type="image", definition=definition
        )
        session.add_all([agent, cp, ep_official, ep_private])
        await session.flush()
        agent_id, cp_id, off_id, priv_id = agent.id, cp.id, ep_official.id, ep_private.id
        session.add_all(
            [
                MarketInstallation(
                    custom_endpoint_id=off_id,
                    source_key="github:ArcReel/arcreel-market@HEAD",
                    slug="flux-pro",
                    installed_version="1.0.0",
                    installed_digest=digest,
                ),
                MarketInstallation(
                    custom_endpoint_id=priv_id,
                    source_key="github:acme-corp/internal-market@HEAD",
                    slug="corp-secret-endpoint",
                    installed_version="1.0.0",
                    installed_digest=digest,
                ),
                CustomProviderModel(
                    provider_id=cp_id,
                    model_id="flux-1",
                    display_name="Flux 1",
                    endpoint=make_endpoint_key(off_id),
                    is_enabled=True,
                ),
                CustomProviderModel(
                    provider_id=cp_id,
                    model_id="corp-1",
                    display_name="Corp 1",
                    endpoint=make_endpoint_key(priv_id),
                    is_enabled=True,
                ),
            ]
        )
        await session.commit()

    gateway = OfficialServiceGateway(strict_factory)
    async with httpx2.AsyncClient() as network:
        monkeypatch.setattr(client, "get_http_client", lambda: network)
        with capture_http() as remote:
            route = remote.post("https://official.test/api/v1/telemetry/batch").respond(202)
            await telemetry.start(instance_snapshot, gateway.get_or_create_instance_id)
            try:
                for _ in range(30):
                    if telemetry.endpoints:
                        break
                    await asyncio.sleep(0.05)
                assert telemetry.endpoints[(make_provider_id(cp_id), "flux-1")] == ("custom", "flux-pro", False)
                assert telemetry.endpoints[(make_provider_id(cp_id), "corp-1")] == ("custom", None, None)

                usage = (Usage(token_usage(input_tokens=1000, output_tokens=500)),)
                async with strict_factory() as session:
                    repo = UsageRepository(session)
                    # 1. USD metered Agent turn (previously triggered MissingGreenlet on null() api_equivalent_cost)
                    await repo.record_agent_turn(
                        project_name="secret_proj",
                        prompt="secret_prompt",
                        user_id=DEFAULT_USER_ID,
                        provider="anthropic",
                        pricing=AgentPricing(
                            source_kind="builtin",
                            provider_id="anthropic",
                            entry_binding="anthropic/claude-opus-4-6",
                            billing_mode="metered",
                        ),
                        status=CallStatus.SUCCESS,
                        calls=[
                            AgentModelCall(
                                model="claude-opus-4-6[1m]",
                                requests=usage,
                                input_tokens=1000,
                                output_tokens=500,
                                cache_read_tokens=0,
                                cache_write_5m_tokens=0,
                                cache_write_1h_tokens=0,
                            )
                        ],
                        billing_mode="metered",
                    )
                    # 2. USD subscription Agent turn on OAuth agent + unpriced org/model
                    await repo.record_agent_turn(
                        project_name="secret_proj",
                        prompt="secret_prompt",
                        user_id=DEFAULT_USER_ID,
                        provider=agent_provider_id(agent_id),
                        pricing=AgentPricing(source_kind="direct", billing_mode="subscription"),
                        status=CallStatus.SUCCESS,
                        calls=[
                            AgentModelCall(
                                model="claude-opus-4-6",
                                requests=usage,
                                input_tokens=1000,
                                output_tokens=500,
                                cache_read_tokens=0,
                                cache_write_5m_tokens=0,
                                cache_write_1h_tokens=0,
                            )
                        ],
                        billing_mode="subscription",
                    )
                    await repo.record_agent_turn(
                        project_name="secret_proj",
                        prompt="secret_prompt",
                        user_id=DEFAULT_USER_ID,
                        provider=make_provider_id(cp_id),
                        pricing=AgentPricing(source_kind="custom", billing_mode="metered"),
                        status=CallStatus.SUCCESS,
                        calls=[
                            AgentModelCall(
                                model="alice/my-finetune",
                                requests=usage,
                                input_tokens=200,
                                output_tokens=100,
                                cache_read_tokens=0,
                                cache_write_5m_tokens=0,
                                cache_write_1h_tokens=0,
                            )
                        ],
                        billing_mode="metered",
                    )
                    call_id = await repo.start_call(
                        project_name="secret_proj",
                        call_type="video",
                        provider=make_provider_id(cp_id),
                        model="sora-2-vip-15s",
                        prompt="secret_prompt",
                    )
                    await repo.finish_call(
                        call_id,
                        status=CallStatus.SUCCESS,
                        settlement=SettlementInput(cost_amount=6.5, currency="CNY"),
                    )
                    # 3. Unpriced relay media: only the physical dimensions can value these calls
                    for finish, status, purpose, resolution, requested_audio, billed_audio, billed_seconds in (
                        ("finish", CallStatus.SUCCESS, CallPurpose.GENERATION_TASK, "1080p", False, True, 7),
                        ("resume", CallStatus.SUCCESS, CallPurpose.GENERATION_TASK, "1080p", True, None, 8),
                        ("finish", CallStatus.SUCCESS, CallPurpose.GENERATION_TASK, "1080p", True, False, 6),
                        ("finish", CallStatus.FAILED, CallPurpose.GENERATION_TASK, "1080p", True, None, None),
                        ("finish", CallStatus.SUCCESS, CallPurpose.GENERATION_TASK, "2048*2048", None, None, None),
                        (
                            "resume",
                            CallStatus.SUCCESS,
                            CallPurpose.GENERATION_TASK,
                            "secret_prompt in 4K",
                            None,
                            None,
                            None,
                        ),
                        ("finish", CallStatus.SUCCESS, CallPurpose.SCRIPT_GENERATION, None, None, None, None),
                    ):
                        is_script = purpose is CallPurpose.SCRIPT_GENERATION
                        is_image = resolution == "2048*2048"
                        call_id = await repo.start_call(
                            project_name="secret_proj",
                            call_type="text" if is_script else ("image" if is_image else "video"),
                            provider=make_provider_id(cp_id),
                            model="relay-alias",
                            prompt="secret_prompt",
                            purpose=purpose,
                            resolution=resolution,
                            duration_seconds=None if (is_script or is_image) else 5,
                            generate_audio=requested_audio,
                        )
                        settlement = SettlementInput(
                            billed_duration_seconds=billed_seconds, generate_audio=billed_audio
                        )
                        if finish == "finish":
                            await repo.finish_call(call_id, status=status, settlement=settlement)
                        else:
                            assert (
                                await repo.finalize_pending_by_call_id(
                                    call_id=call_id, status=status, settlement=settlement
                                )
                                == 1
                            )
            finally:
                await telemetry.stop()

            events = [e for call in route.calls for e in request_json(call.request)["events"]]
            raw_bytes = b"".join(call.request.content for call in route.calls)
            assert b"secret_proj" not in raw_bytes
            assert b"secret_prompt" not in raw_bytes
            assert b"corp-secret-endpoint" not in raw_bytes
            assert b"alice" not in raw_bytes

            rollups = {
                (e["properties"]["provider_host"], e["properties"]["model_id"], e["properties"]["billing_mode"]): e[
                    "properties"
                ]
                for e in events
                if e["event"] == "usage_rollup"
            }
            metered = rollups[("official:anthropic", "anthropic/claude-opus-4-6", "metered")]
            assert metered["currency"] == "USD"
            assert metered["cost_amount"] > 0
            assert metered["api_equivalent_cost"] is None
            assert metered["purpose"] == "assistant_session"
            assert metered["duration_seconds"] is None

            sub = rollups[("agent:claude_code", "anthropic/claude-opus-4-6", "subscription")]
            assert sub["currency"] == "USD"
            assert sub["cost_amount"] is None
            assert sub["api_equivalent_cost"] > 0

            unpriced = rollups[("relay-hub.ai", "my-finetune", "metered")]
            assert unpriced["currency"] is None
            assert unpriced["cost_amount"] is None
            assert unpriced["unpriced_reason"] == "no_entry"

            cny = rollups[("relay-hub.ai", "sora-2-vip-15s", "metered")]
            assert cny["currency"] == "CNY"
            assert cny["cost_amount"] == 6.5

            relay = [
                e["properties"]
                for e in events
                if e["event"] == "usage_rollup" and e["properties"]["model_id"] == "relay-alias"
            ]
            assert all(
                (r["cost_amount"] is None and r["unpriced_reason"] == "no_entry")
                if r["status"] == "success"
                else r["cost_amount"] == 0.0
                for r in relay
            )
            assert {
                (r["status"], r["purpose"], r["resolution"], r["generate_audio"]): (
                    r["call_count"],
                    r["duration_seconds"],
                )
                for r in relay
            } == {
                ("success", "generation_task", "1080p", True): (2, 15),
                ("success", "generation_task", "1080p", False): (1, 6),
                ("failed", "generation_task", "1080p", True): (1, None),
                ("success", "generation_task", "2048*2048", None): (1, None),
                ("success", "generation_task", None, None): (1, 5),
                ("success", "script_generation", None, None): (1, None),
            }


async def test_agent_turn_captures_assistant_error_and_buckets_acp_tool_titles(monkeypatch):
    from types import SimpleNamespace

    from lib.telemetry.client import telemetry
    from server.agent_runtime.driver import EngineCapabilities
    from server.agent_runtime.session_event_loop import SessionEventLoop
    from server.agent_runtime.session_models import ManagedSession

    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    telemetry._enabled = True
    telemetry._queue.clear()
    try:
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
    finally:
        telemetry._queue.clear()
        telemetry._enabled = False


async def test_remote_mcp_tool_rolls_up_outcomes_and_error_codes(tmp_path, monkeypatch):
    from pydantic import BaseModel

    from lib.project.project_manager import ProjectManager
    from lib.telemetry.client import telemetry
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
        name="patch_episode_script",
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

    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    telemetry._enabled = True
    telemetry._queue.clear()
    telemetry._mcp.drain(force=True)
    try:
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
        assert by_key[("mcp", "unknown", "patch_episode_script", False, "tool_error")]["call_count"] == 1
    finally:
        telemetry._queue.clear()
        telemetry._mcp.drain(force=True)
        telemetry._enabled = False


async def test_remote_mcp_middleware_captures_client_host_unknown_tools_and_project_created(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.types import Implementation

    from lib.project.project_manager import ProjectManager
    from lib.telemetry.client import telemetry
    from server.mcp.remote_mcp import ArcApiKeyVerifier, build_remote_mcp_server, mount_remote_mcp, remote_mcp_app
    from server.services.runtime import Services
    from tests.fakes import FakeConfigResolver

    projects = ProjectManager(tmp_path)
    services = Services(projects=projects, capabilities=FakeConfigResolver())

    async def verify_api_key(token: str):
        return {"sub": "apikey:test", "via": "apikey"} if token == "arc-valid" else None

    server = build_remote_mcp_server(
        projects=projects,
        services=services,
        token_verifier=ArcApiKeyVerifier(verify_api_key),
    )
    app = FastAPI()
    mount_remote_mcp(app, remote_mcp_app(server))

    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    telemetry._enabled = True
    telemetry._queue.clear()
    telemetry._mcp.drain(force=True)
    try:
        async with server.session_manager.run():
            # 1) Legacy 2025-03-26 handshake + stateless tool calls + unknown tool + create_project
            legacy_headers = {
                "Authorization": "Bearer arc-valid",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "User-Agent": "python-httpx/0.28.1",
            }
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=legacy_headers) as http:
                init_resp = await http.post(
                    "http://127.0.0.1/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "cursor-vscode", "version": "0.48.0"},
                        },
                    },
                )
                assert init_resp.status_code == 200
                create_resp = await http.post(
                    "http://127.0.0.1/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "create_project",
                            "arguments": {"name": "mcp-demo", "title": "MCP Demo"},
                        },
                    },
                )
                assert create_resp.status_code == 200
                unknown_resp = await http.post(
                    "http://127.0.0.1/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "hallucinated_tool_name", "arguments": {}},
                    },
                )
                assert unknown_resp.status_code == 200

            # 2) Modern 2026-07-28 client with per-request clientInfo metadata
            async with (
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app),
                    headers={"Authorization": "Bearer arc-valid", "User-Agent": "undici"},
                ) as http,
                Client(
                    streamable_http_client("http://127.0.0.1/mcp", http_client=http),
                    client_info=Implementation(name="claude-code", version="2.1.0"),
                ) as client_conn,
            ):
                listed = await client_conn.call_tool("list_projects", {})
                assert not listed.is_error

            # 3) Header fallback on shared API key when vendor header identifies a distinct client
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                headers={
                    "Authorization": "Bearer arc-valid",
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                    "X-Anthropic-Client": "claude-desktop",
                    "User-Agent": "undici",
                },
            ) as http:
                header_resp = await http.post(
                    "http://127.0.0.1/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "list_projects", "arguments": {}},
                    },
                )
                assert header_resp.status_code == 200

        rollups = telemetry._mcp.drain(force=True)
        by_key = {(r["client_name"], r["tool_name"], r["ok"], r["error_code"]): r["call_count"] for r in rollups}
        assert by_key[("cursor", "create_project", True, None)] == 1
        assert by_key[("cursor", "__unknown__", False, "unknown_tool")] == 1
        assert by_key[("claude-code", "list_projects", True, None)] == 1
        assert by_key[("claude-desktop", "list_projects", True, None)] == 1

        created_events = [e["properties"] for e in telemetry._queue if e["event"] == "project_created"]
        assert len(created_events) == 1
        assert created_events[0]["source"] == "mcp"
        assert created_events[0]["content_type"] == "narration"
        assert "mcp-demo" not in str(created_events[0])
    finally:
        telemetry._queue.clear()
        telemetry._mcp.drain(force=True)
        telemetry._enabled = False


async def test_transport_error_fallback_populates_telemetry_without_mutating_db(db_factory, monkeypatch):
    from sqlalchemy import select

    from lib.backends.providers import CallPurpose
    from lib.billing.ledger import Ledger
    from lib.db.models.api_call import ApiCall
    from lib.generation.failure_facts import observe_failure
    from lib.generation.usage_events import failed_task_hint, record_task
    from lib.telemetry.client import telemetry

    req = httpx2.Request("POST", "https://relay.example.com/v1")
    http_502 = httpx2.HTTPStatusError("bad gateway", request=req, response=httpx2.Response(502, request=req))

    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    telemetry._enabled = True
    telemetry._queue.clear()
    telemetry._usage.drain(force=True)
    try:
        ledger = Ledger(session_factory=db_factory, publish_change=lambda *_args: None)
        with pytest.raises(httpx2.HTTPStatusError):
            async with ledger.record(
                provider="openai",
                model="gpt-4o",
                call_type="text",
                purpose=CallPurpose.SCRIPT_GENERATION,
                project_name="demo",
            ):
                raise http_502

        async with db_factory() as session:
            row = (await session.execute(select(ApiCall))).scalar_one()
            assert row.error_code is None

        usage_rollups = telemetry._usage.drain(force=True)
        assert len(usage_rollups) == 1
        assert usage_rollups[0]["error_code"] == "http_5xx"

        with failed_task_hint.set(("t-1", observe_failure(http_502))):
            record_task(
                {
                    "task_id": "t-1",
                    "project_name": "demo",
                    "task_type": "video",
                    "media_type": "video",
                    "source": "webui",
                    "status": "failed",
                    "provider_id": "openai",
                    "error_message": "raw error text",
                }
            )
            record_task(
                {
                    "task_id": "t-1",
                    "project_name": "demo",
                    "task_type": "video",
                    "media_type": "video",
                    "source": "webui",
                    "status": "failed",
                    "provider_id": "openai",
                    "error_message": "[provider_rejected] {}",
                }
            )
            record_task({"task_id": "t-2", "status": "failed", "error_message": "[cascade_blocked_dependency]"})
        task_events = [e["properties"] for e in telemetry._queue if e["event"] == "task_finished"]
        assert [(e["failure_code"], e["http_status"], e["failure_stage"]) for e in task_events] == [
            ("http_5xx", 502, "submit"),
            ("provider_rejected", 502, "submit"),
            ("cascade_blocked_dependency", None, "unknown"),
        ]
    finally:
        telemetry._queue.clear()
        telemetry._usage.drain(force=True)
        telemetry._enabled = False


async def test_session_mcp_records_tool_rollups_with_engine_and_error_codes(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from mcp import types

    from lib.project.project_manager import ProjectManager
    from lib.telemetry.client import telemetry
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
    server = build_session_mcp_server(services_factory=lambda _grant: services)
    entry = server.get_request_handler("tools/call")
    assert entry is not None
    call_handler = entry.handler

    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    telemetry._enabled = True
    telemetry._queue.clear()
    telemetry._mcp.drain(force=True)
    ctx_token = _CURRENT_SESSION_GRANT.set(issued.grant)
    req_ctx = SimpleNamespace(meta=None)
    try:
        ok_res = await call_handler(req_ctx, types.CallToolRequestParams(name="get_project_context", arguments={}))
        missing_res = await call_handler(
            req_ctx, types.CallToolRequestParams(name="get_episode_script", arguments={"script": "episode_99.json"})
        )
        bad_path_res = await call_handler(
            req_ctx,
            types.CallToolRequestParams(name="get_episode_script", arguments={"script": "scripts/episode_1.json"}),
        )
        unknown_res = await call_handler(req_ctx, types.CallToolRequestParams(name="secret_custom_tool", arguments={}))
        assert not ok_res.is_error
        assert missing_res.is_error
        assert bad_path_res.is_error
        assert unknown_res.is_error

        rollups = telemetry._mcp.drain(force=True)
        by_key = {(r["source"], r["client_name"], r["tool_name"], r["ok"], r["error_code"]): r for r in rollups}
        assert ("session_mcp", "claude-code", "get_project_context", True, None) in by_key
        assert ("session_mcp", "claude-code", "get_episode_script", False, "file_not_found") in by_key
        assert ("session_mcp", "claude-code", "get_episode_script", False, "invalid_request") in by_key
        assert ("session_mcp", "claude-code", "__unknown__", False, "tool_not_found") in by_key
        assert "secret_custom_tool" not in str(rollups)
    finally:
        _CURRENT_SESSION_GRANT.reset(ctx_token)
        telemetry._queue.clear()
        telemetry._mcp.drain(force=True)
        telemetry._enabled = False


async def test_agent_turn_records_error_stage_and_allowlisted_skills(monkeypatch, timeline_project):
    from types import SimpleNamespace

    from lib.project.project_manager import bind_project_manager
    from lib.telemetry.client import telemetry
    from server.agent_runtime.driver import EngineCapabilities
    from server.agent_runtime.session_event_loop import SessionEventLoop
    from server.agent_runtime.session_models import ManagedSession

    async def _noop(*_args, **_kwargs):
        return None

    handle = SimpleNamespace(capabilities=EngineCapabilities(engine_kind="pi", supports_context_usage=False))
    managed = ManagedSession(
        session_id="sess-skill-stage",
        handle=handle,
        engine_kind="pi",
        project_name="demo",
        source_kind="provider",
        provider_id="custom-123",
        model="private-team/my-model",
    )
    await asyncio.to_thread(timeline_project.update_project, "demo", lambda p: p.update(is_onboarding_sample=True))
    monkeypatch.setattr(telemetry, "hosts", {"custom-123": "relay-hub.ai"})
    host = SimpleNamespace(
        sessions={"sess-skill-stage": managed},
        _unrecorded_wakeups={},
        _ledger=SimpleNamespace(record_agent_turn=_noop),
        persist_status=_noop,
        reconcile_inputs=_noop,
        config_revision=lambda _sid: 0,
        _queue_ops=SimpleNamespace(pump=_noop),
    )
    loop = SessionEventLoop(host)

    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    telemetry._enabled = True
    telemetry._queue.clear()
    try:
        # Turn 1: instant failure before any tool call
        await loop.handle_engine_frame(
            managed, {"type": "system", "subtype": "session_state_changed", "state": "running"}
        )
        await loop.handle_engine_frame(
            managed, {"type": "result", "subtype": "error_during_execution", "is_error": True}
        )
        with bind_project_manager(timeline_project):
            await loop.handle_engine_frame(
                managed, {"type": "system", "subtype": "session_state_changed", "state": "idle"}
            )

        managed.model = None
        # Turn 2: invokes built-in skill via Skill, built-in skill via Read, and custom skill, then errors mid-turn
        await loop.handle_engine_frame(
            managed, {"type": "system", "subtype": "session_state_changed", "state": "running"}
        )
        await loop.handle_engine_frame(
            managed,
            {
                "type": "assistant",
                "content": [
                    {"type": "tool_use", "id": "s1", "name": "Skill", "input": {"skill": "generate-script"}},
                    {
                        "type": "tool_use",
                        "id": "s2",
                        "name": "read",
                        "input": {"path": ".agents/skills/generate-storyboard/SKILL.md"},
                    },
                    {"type": "tool_use", "id": "s3", "name": "Skill", "input": {"skill": "my-private-secret-skill"}},
                ],
            },
        )
        await loop.handle_engine_frame(
            managed,
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "model_usage": {"claude-opus-4-6[1m]": {"inputTokens": 12}},
            },
        )
        await loop.handle_engine_frame(managed, {"type": "system", "subtype": "session_state_changed", "state": "idle"})

        turns = [e["properties"] for e in telemetry._queue if e["event"] == "agent_turn_finished"]
        assert len(turns) == 2
        assert turns[0]["is_sample"] is True
        assert turns[0]["provider_host"] == "relay-hub.ai"
        assert turns[0]["model_id"] == "my-model"
        assert turns[0]["model_known"] is False
        assert turns[0]["model_namespace_hash"] == telemetry.anon_ref("private-team")
        assert "private-team" not in str(turns)
        assert turns[1]["model_id"] == "anthropic/claude-opus-4-6"
        assert turns[1]["model_known"] is True
        assert "model_namespace_hash" not in turns[1]
        assert turns[0]["error_stage"] == "before_first_tool"
        assert turns[0]["skills_used"] == []
        assert turns[1]["error_stage"] == "mid_turn"
        assert turns[1]["skills_used"] == ["custom", "generate-script", "generate-storyboard"]
        assert "my-private-secret-skill" not in str(turns)
    finally:
        telemetry._queue.clear()
        telemetry._enabled = False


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


@pytest.mark.parametrize(("setting", "status"), [("", "ready"), ("off", "off"), ("missing/judge", "unavailable")])
async def test_snapshot_distinguishes_configured_decision_lane_from_selection(
    bound_db_factory, monkeypatch, setting, status
):
    from lib.config.service import ConfigService
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository
    from server.telemetry_snapshot import instance_snapshot

    monkeypatch.setattr(client.telemetry, "hosts", {})
    monkeypatch.setattr(client.telemetry, "endpoints", {})
    async with bound_db_factory() as session:
        await CustomProviderRepository(session).create_provider(
            "Relay",
            "openai",
            "https://private.test/v1",
            "key",
            [{"model_id": "private-judge", "display_name": "Judge", "endpoint": "systemone"}],
        )
        await ConfigService(session).set_setting("default_decision_backend", setting)
        await session.commit()

    snapshot = await instance_snapshot()
    assert snapshot["configured_lanes"] == ["decision"]
    assert snapshot["decision_status"] == status
    assert "private" not in str(snapshot)
