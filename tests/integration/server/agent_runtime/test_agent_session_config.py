"""ArcReel Agent 会话级凭证/模型/推理强度切换、隔离计费与生命周期语义集成测试。

复用 FakeSDKClient 与真实 AssistantService / SessionManager / OptionsAssembler / Ledger / DB，
守住 Spec #4245 / Issue #4249 的四类核心契约：
1. 多会话双凭证（同名模型、不同地址/密钥/倍率/绑定）并行完全隔离，绝不改全局 is_active；
   对话栏模型切换仅作用于主对话模型，子智能体等路由档位继续遵循该凭证配置。
2. 同凭证同推理强度走 SDK set_model() 热切，推理强度变更或跨凭证切换断开旧子进程并经
   resume 重连；失败保留旧状态且脱敏错误。
3. 已知模型三态推理强度求值、不兼容档位切模型时当场重置为默认并触发重连、未知模型保留
   显式选择；空闲/无排队消息门禁。
4. 默认配置演进、老会话恢复与分叉不污染新会话默认、历史老会话首次恢复一次性初始化、
   所引凭证被删阻断发送并引导重选。
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from arcreel_catalog_core import CatalogEntry, Meter, PriceRow, PriceTable, TextFacts
from lib.agent.session_config import (
    AgentSessionConfig,
    InvalidAgentCredentialSelectionError,
    MissingAgentCredentialError,
    UnsupportedAgentReasoningEffortError,
    resolve_agent_session_defaults,
    save_agent_session_defaults,
)
from lib.db.models.api_call import ApiCall
from lib.db.repositories.agent_credential_repo import AgentCredentialRepository
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.models import ContextUsageSnapshot
from server.agent_runtime.options_assembler import load_provider_env_overrides
from server.agent_runtime.service import AssistantService
from server.agent_runtime.session_manager import (
    AgentStartupError,
    SessionBusyError,
    SessionConfigSwitchError,
    SessionManager,
)
from server.agent_runtime.session_store import SessionMetaStore
from tests.catalog_support import catalog_of, install_catalog
from tests.fakes import (
    FakeSDKClient,
    ScriptedFrame,
    assistant_frame,
    bind_session_factory,
    command_lifecycle_frame,
    result_frame,
    system_frame,
    use_sdk_client,
)


def _price(input_rate: float, output_rate: float) -> PriceTable:
    return PriceTable(
        currency="USD",
        meters=(
            Meter(meter="uncached_input_tokens", dims=(), rows=(PriceRow(when={}, price=input_rate),)),
            Meter(meter="output_tokens", dims=(), rows=(PriceRow(when={}, price=output_rate),)),
        ),
    )


_MODEL_ALL_EFFORTS = CatalogEntry(
    maker="acme",
    name="shared-model",
    media_type="text",
    display_name="Shared Model",
    facts=TextFacts(reasoning_efforts=("off", "low", "medium", "high", "xhigh", "max")),
    price=_price(2.0, 10.0),
)

_MODEL_LIMITED_EFFORTS = CatalogEntry(
    maker="acme",
    name="limited-model",
    media_type="text",
    display_name="Limited Model",
    facts=TextFacts(reasoning_efforts=("low", "high")),
    price=_price(1.0, 5.0),
)

_MODEL_NO_EFFORTS = CatalogEntry(
    maker="acme",
    name="plain-model",
    media_type="text",
    display_name="Plain Model",
    facts=TextFacts(reasoning_efforts=()),
    price=_price(1.0, 5.0),
)

_MODEL_UNKNOWN_EFFORTS = CatalogEntry(
    maker="acme",
    name="unknown-effort-model",
    media_type="text",
    display_name="Unknown Effort Model",
    facts=TextFacts(reasoning_efforts=None),
    price=_price(3.0, 12.0),
)

_MODEL_ALT_PRICED = CatalogEntry(
    maker="acme",
    name="alt-priced-model",
    media_type="text",
    display_name="Alt Priced Model",
    facts=TextFacts(reasoning_efforts=("low", "high")),
    price=_price(10.0, 40.0),
)


@pytest.fixture
def session_config_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    install_catalog(
        monkeypatch,
        catalog_of(
            (
                _MODEL_ALL_EFFORTS,
                _MODEL_LIMITED_EFFORTS,
                _MODEL_NO_EFFORTS,
                _MODEL_UNKNOWN_EFFORTS,
                _MODEL_ALT_PRICED,
            ),
            {},
        ),
    )


def _request_frame(
    session_id: str, msg_id: str, model: str, input_tokens: int = 1_000, output: int = 100
) -> dict[str, Any]:
    return assistant_frame(
        {"type": "text", "text": "ok"},
        session_id=session_id,
        model=model,
        message_id=msg_id,
        usage={
            "input_tokens": input_tokens,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "output_tokens": output,
        },
    )


def _totals(input_tokens: int, output: int) -> dict[str, Any]:
    return {
        "inputTokens": input_tokens,
        "outputTokens": output,
        "cacheReadInputTokens": 0,
        "cacheCreationInputTokens": 0,
        "webSearchRequests": 0,
        "costUSD": 0.0,
    }


def _idle(session_id: str) -> dict[str, Any]:
    return system_frame("session_state_changed", state="idle", session_id=session_id)


class _SessionHarness:
    def __init__(
        self,
        service: AssistantService,
        factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.service = service
        self.manager = service.session_manager
        self.settled: dict[str, asyncio.Event] = {}
        schedule_cleanup = self.manager._schedule_cleanup

        def notify_settled(session_id: str) -> None:
            schedule_cleanup(session_id)
            self.settled.setdefault(session_id, asyncio.Event()).set()

        monkeypatch.setattr(self.manager, "_schedule_cleanup", notify_settled)
        self.factory = factory
        self.recorded_options: list[Any] = []
        self.clients: list[FakeSDKClient] = []
        self._next_clients: list[FakeSDKClient] = []

        def _client_factory(options: Any) -> FakeSDKClient:
            self.recorded_options.append(options)
            client = self._next_clients.pop(0) if self._next_clients else FakeSDKClient()
            self.clients.append(client)
            return client

        use_sdk_client(monkeypatch, _client_factory)

    def queue_client(self, client: FakeSDKClient) -> FakeSDKClient:
        self._next_clients.append(client)
        return client

    async def add_credential(
        self,
        name: str,
        *,
        base_url: str,
        api_key: str,
        model: str = "shared-model",
        subagent_model: str | None = None,
        multiplier: float = 1.0,
        tier_bindings: dict[str, str] | None = None,
        active: bool = False,
    ) -> int:
        async with self.factory() as session:
            repo = AgentCredentialRepository(session)
            cred = await repo.create(
                preset_id="__custom__",
                display_name=name,
                base_url=base_url,
                api_key=api_key,
                model=model,
                subagent_model=subagent_model,
                multiplier=multiplier,
                tier_bindings=tier_bindings,
            )
            if active:
                await repo.set_active(cred.id)
            await session.commit()
            return cred.id

    async def start_session(
        self,
        sdk_session_id: str,
        prompt: str,
        *,
        model_for_usage: str = "shared-model",
        credential_id_provided: bool = False,
        credential_id: int | None = None,
        model_provided: bool = False,
        model: str | None = None,
        reasoning_effort_provided: bool = False,
        reasoning_effort: str | None = None,
        settle: bool = True,
    ) -> FakeSDKClient:
        frames: list[ScriptedFrame] = [system_frame("init", session_id=sdk_session_id)]
        if settle:
            frames.extend(
                [
                    _request_frame(sdk_session_id, f"m-{sdk_session_id}-1", model_for_usage),
                    result_frame(
                        session_id=sdk_session_id,
                        uuid=f"r-{sdk_session_id}-1",
                        modelUsage={model_for_usage: _totals(1_000, 100)},
                    ),
                    _idle(sdk_session_id),
                ]
            )
        client = self.queue_client(FakeSDKClient(frames=frames))
        await self.service.send_or_create(
            "demo",
            prompt,
            credential_id_provided=credential_id_provided,
            credential_id=credential_id,
            model_provided=model_provided,
            model=model,
            reasoning_effort_provided=reasoning_effort_provided,
            reasoning_effort=reasoning_effort,
        )
        if settle:
            await self.wait_settled(sdk_session_id)
        return client

    async def wait_settled(self, sdk_session_id: str) -> None:
        async with asyncio.timeout(5):
            await self.settled.setdefault(sdk_session_id, asyncio.Event()).wait()

    async def api_calls(self, session_id: str) -> list[ApiCall]:
        async with self.factory() as session:
            stmt = select(ApiCall).where(ApiCall.session_id == session_id).order_by(ApiCall.id)
            return list((await session.execute(stmt)).scalars())


@pytest.fixture
async def session_config_harness(tmp_path, file_db_factory, monkeypatch: pytest.MonkeyPatch) -> Any:
    bind_session_factory(monkeypatch, file_db_factory)
    monkeypatch.setenv("ARCREEL_SDK_SESSION_STORE", "db")
    (DataRootLayout(tmp_path).projects_dir / "demo").mkdir(parents=True)
    meta_store = SessionMetaStore(session_factory=file_db_factory)
    event_log_store = EventLogStore(session_factory=file_db_factory)
    manager = SessionManager(
        project_root=tmp_path,
        data_root=tmp_path,
        meta_store=meta_store,
        event_log_store=event_log_store,
    )
    service = AssistantService(project_root=tmp_path)
    service.pm = ProjectManager(tmp_path)
    service.session_manager = manager
    service.meta_store = meta_store
    service.event_log_store = event_log_store
    service.session_branch._meta_store = meta_store
    h = _SessionHarness(service, file_db_factory, monkeypatch)
    try:
        yield h
    finally:
        await manager.shutdown_gracefully()


@pytest.mark.usefixtures("session_config_catalog")
class TestMultiSessionCredentialAndBillingIsolation:
    async def test_parallel_sessions_with_same_model_name_isolate_credentials_multipliers_and_active(
        self, session_config_harness: _SessionHarness
    ) -> None:
        cred_a = await session_config_harness.add_credential(
            "网关 A",
            base_url="https://gw-a.example",
            api_key="sk-a-secret",
            model="shared-model",
            subagent_model="sub-a-tier",
            multiplier=2.0,
            tier_bindings={"model": "acme/shared-model"},
            active=True,
        )
        cred_b = await session_config_harness.add_credential(
            "网关 B",
            base_url="https://gw-b.example",
            api_key="sk-b-secret",
            model="shared-model",
            subagent_model="sub-b-tier",
            multiplier=0.5,
            tier_bindings={"model": "acme/alt-priced-model"},
            active=False,
        )

        client_a = await session_config_harness.start_session(
            "sdk-iso-a", "会话A首轮", model_for_usage="shared-model", settle=False
        )
        client_b = await session_config_harness.start_session(
            "sdk-iso-b",
            "会话B首轮",
            model_for_usage="shared-model",
            credential_id_provided=True,
            credential_id=cred_b,
            settle=False,
        )
        assert session_config_harness.manager.sessions["sdk-iso-a"].status == "running"
        assert session_config_harness.manager.sessions["sdk-iso-b"].status == "running"

        client_a.push_frame(_request_frame("sdk-iso-a", "m-a-1", "shared-model"))
        client_b.push_frame(_request_frame("sdk-iso-b", "m-b-1", "shared-model"))
        client_b.push_frame(
            result_frame(
                session_id="sdk-iso-b",
                uuid="r-b-1",
                modelUsage={"shared-model": _totals(1_000, 100)},
            )
        )
        client_a.push_frame(
            result_frame(
                session_id="sdk-iso-a",
                uuid="r-a-1",
                modelUsage={"shared-model": _totals(1_000, 100)},
            )
        )
        client_b.push_frame(_idle("sdk-iso-b"))
        client_a.push_frame(_idle("sdk-iso-a"))
        await asyncio.gather(
            session_config_harness.wait_settled("sdk-iso-a"), session_config_harness.wait_settled("sdk-iso-b")
        )

        async with session_config_harness.factory() as db:
            active = await AgentCredentialRepository(db).get_active()
            assert active is not None
            assert active.id == cred_a

        opts_a, opts_b = session_config_harness.recorded_options[0], session_config_harness.recorded_options[1]
        assert opts_a.env["ANTHROPIC_BASE_URL"] == "https://gw-a.example"
        assert opts_a.env["ANTHROPIC_API_KEY"] == "sk-a-secret"
        assert opts_a.env["CLAUDE_CODE_SUBAGENT_MODEL"] == "sub-a-tier"
        assert opts_b.env["ANTHROPIC_BASE_URL"] == "https://gw-b.example"
        assert opts_b.env["ANTHROPIC_API_KEY"] == "sk-b-secret"
        assert opts_b.env["CLAUDE_CODE_SUBAGENT_MODEL"] == "sub-b-tier"

        base_cost_a = (1_000 * 2.0 + 100 * 10.0) / 1e6
        base_cost_b = (1_000 * 10.0 + 100 * 40.0) / 1e6
        (call_a,) = await session_config_harness.api_calls("sdk-iso-a")
        (call_b,) = await session_config_harness.api_calls("sdk-iso-b")
        assert call_a.provider == f"agent-{cred_a}"
        assert call_a.cost_amount == pytest.approx(base_cost_a * 2.0)
        assert call_b.provider == f"agent-{cred_b}"
        assert call_b.cost_amount == pytest.approx(base_cost_b * 0.5)

        env_after = await load_provider_env_overrides(credential_id=cred_a, main_model="limited-model")
        assert env_after["ANTHROPIC_MODEL"] == "limited-model"
        assert env_after["CLAUDE_CODE_SUBAGENT_MODEL"] == "sub-a-tier"


@pytest.mark.usefixtures("session_config_catalog")
class TestHotSwitchReconnectAndEffortReset:
    async def test_reconnect_rechecks_cli_activity_after_cleanup_cancellation(self, session_config_harness):
        h = session_config_harness
        await h.add_credential("A", base_url="https://gw.example", api_key="test", active=True)
        sid = "became-busy"
        client = await h.start_session(sid, "hello")
        managed = h.manager.sessions[sid]
        managed._cleanup_task.cancel()
        await asyncio.gather(managed._cleanup_task, return_exceptions=True)
        started = asyncio.Event()

        async def cleanup():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                managed.enter_running()

        managed._cleanup_task = asyncio.create_task(cleanup())
        async with asyncio.timeout(5):
            await started.wait()
            with pytest.raises(SessionBusyError):
                await h.service.update_session_config(
                    "demo", sid, reasoning_effort_provided=True, reasoning_effort="off"
                )
        assert h.manager.sessions[sid] is managed
        assert not client.disconnected

    async def test_send_waiting_on_retired_actor_delivers_to_new_connection(self, session_config_harness):
        h = session_config_harness
        await h.add_credential("A", base_url="https://gw.example", api_key="test", active=True)
        sid = "waiting-send"
        first = await h.start_session(sid, "first")
        managed = h.manager.sessions[sid]
        waiting = asyncio.Event()

        class SendLock(asyncio.Lock):
            async def acquire(self):
                if self.locked():
                    waiting.set()
                return await super().acquire()

        managed.send_lock = SendLock()
        second = h.queue_client(FakeSDKClient())
        async with asyncio.timeout(5):
            async with managed.send_lock:
                send = asyncio.create_task(h.manager.send_message(sid, "second"))
                await waiting.wait()
                await h.service.update_session_config(
                    "demo", sid, reasoning_effort_provided=True, reasoning_effort="off"
                )
            await send
        assert first.disconnected
        assert "second" not in first.sent_queries
        assert second.sent_queries == ["second"]

    async def test_default_write_failure_rolls_back_hot_switch_and_evicts_actor(
        self, session_config_harness, monkeypatch
    ):
        h = session_config_harness
        await h.add_credential("A", base_url="https://gw.example", api_key="test", active=True)
        sid = "rollback-model"
        client = await h.start_session(sid, "hello")
        managed = h.manager.sessions[sid]
        queue = managed.channel.subscribe()
        async with h.factory() as db:
            previous, _, _ = await resolve_agent_session_defaults(db)

        async def fail_after_defaults(db, config):
            await save_agent_session_defaults(db, config)
            raise RuntimeError("write failed")

        monkeypatch.setattr("server.agent_runtime.session_store.save_agent_session_defaults", fail_after_defaults)
        with pytest.raises(RuntimeError, match="write failed"):
            await h.service.update_session_config("demo", sid, model_provided=True, model="limited-model")
        assert client.set_model_calls == ["limited-model"]
        assert client.disconnected
        assert sid not in h.manager.sessions
        assert (await h.service.get_session(sid)).model == "shared-model"
        async with h.factory() as db:
            current, _, _ = await resolve_agent_session_defaults(db)
        assert current == previous
        assert all(queue.get_nowait()["type"] != "session_config" for _ in range(queue.qsize()))

    async def test_cancel_resumed_start_releases_session_and_channel(self, session_config_harness, monkeypatch):
        h = session_config_harness
        cred = await h.add_credential("A", base_url="https://gw.example", api_key="test", active=True)
        sid = "cancel-resume"
        await h.service.meta_store.create("demo", sid, credential_id=cred)
        starting = asyncio.Event()

        async def stalled_connect(client):
            starting.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(FakeSDKClient, "__aenter__", stalled_connect)
        task = asyncio.create_task(h.manager.get_or_connect(sid))
        async with asyncio.timeout(5):
            await starting.wait()
            managed = h.manager.sessions[sid]
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert sid not in h.manager.sessions
        assert sid not in h.manager._channels
        assert managed.actor.task.done()

    async def test_parallel_default_writes_keep_a_complete_configuration(self, session_config_harness):
        h = session_config_harness
        configs = [
            AgentSessionConfig(model="shared-model", reasoning_effort="low"),
            AgentSessionConfig(model="limited-model", reasoning_effort="high"),
        ]

        async def save(config):
            async with h.factory() as db:
                await save_agent_session_defaults(db, config)
                await db.commit()

        await asyncio.gather(*(save(config) for config in configs))
        async with h.factory() as db:
            current, _, _ = await resolve_agent_session_defaults(db)
        assert current in configs

    async def test_initialize_preserves_activity_time(self, session_config_harness):
        store = session_config_harness.service.meta_store
        before = await store.create("demo", "legacy-initialize")
        assert await store.update_config(
            before.id, credential_id=None, model="limited-model", reasoning_effort=None, only_if_uninitialized=True
        )
        after = await store.get(before.id)
        assert after.model == "limited-model"
        assert after.updated_at == before.updated_at

    async def test_hot_switch_same_cred_same_effort_and_preserves_state_on_failure(
        self, session_config_harness: _SessionHarness
    ) -> None:
        cred_a = await session_config_harness.add_credential(
            "网关 A",
            base_url="https://gw-a.example",
            api_key="sk-secret-token-123456",
            model="shared-model",
            active=True,
        )
        client1 = await session_config_harness.start_session("sdk-hot-1", "你好")

        res = await session_config_harness.service.update_session_config(
            "demo",
            "sdk-hot-1",
            model_provided=True,
            model="limited-model",
        )
        assert res["switch_mode"] == "hot"
        assert client1.disconnected is False
        assert client1.set_model_calls == ["limited-model"]
        assert res["session"]["model"] == "limited-model"
        assert res["session"]["credential_id"] == cred_a

        client1._set_model_error = RuntimeError("upstream failed with Authorization: Bearer sk-secret-token-123456")
        with pytest.raises(SessionConfigSwitchError) as exc_info:
            await session_config_harness.service.update_session_config(
                "demo",
                "sdk-hot-1",
                model_provided=True,
                model="unknown-effort-model",
            )
        assert "sk-secret-token-123456" not in str(exc_info.value)
        meta = await session_config_harness.service.get_session("sdk-hot-1")
        assert meta is not None
        assert meta.model == "limited-model"

    async def test_effort_change_and_credential_switch_reconnect_with_resume_and_rollback_on_failure(
        self, session_config_harness: _SessionHarness
    ) -> None:
        cred_a = await session_config_harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        cred_b = await session_config_harness.add_credential(
            "网关 B", base_url="https://gw-b.example", api_key="sk-b", model="shared-model", multiplier=0.5
        )
        client1 = await session_config_harness.start_session("sdk-recon-1", "首轮")
        assert session_config_harness.recorded_options[0].thinking is None
        assert session_config_harness.recorded_options[0].effort is None

        client2 = session_config_harness.queue_client(FakeSDKClient())
        await session_config_harness.service.meta_store.update_status("sdk-recon-1", "running")
        res_off = await session_config_harness.service.update_session_config(
            "demo", "sdk-recon-1", reasoning_effort_provided=True, reasoning_effort="off"
        )
        assert res_off["switch_mode"] == "reconnect"
        assert client1.disconnected is True
        opts_off = session_config_harness.recorded_options[-1]
        assert opts_off.resume == "sdk-recon-1"
        assert opts_off.thinking == {"type": "disabled"}
        assert opts_off.effort is None

        client3 = session_config_harness.queue_client(FakeSDKClient())
        res_xhigh = await session_config_harness.service.update_session_config(
            "demo", "sdk-recon-1", reasoning_effort_provided=True, reasoning_effort="xhigh"
        )
        assert res_xhigh["switch_mode"] == "reconnect"
        assert client2.disconnected is True
        opts_xhigh = session_config_harness.recorded_options[-1]
        assert opts_xhigh.resume == "sdk-recon-1"
        assert opts_xhigh.thinking is None
        assert opts_xhigh.effort == "xhigh"

        session_config_harness.queue_client(FakeSDKClient(connect_error=RuntimeError("resume failed")))
        with pytest.raises(AgentStartupError):
            await session_config_harness.service.update_session_config(
                "demo", "sdk-recon-1", credential_id_provided=True, credential_id=cred_b
            )
        assert client3.disconnected is True
        meta_after_fail = await session_config_harness.service.get_session("sdk-recon-1")
        assert meta_after_fail is not None
        assert meta_after_fail.credential_id == cred_a
        assert meta_after_fail.reasoning_effort == "xhigh"
        async with session_config_harness.factory() as db:
            defaults, _, _ = await resolve_agent_session_defaults(db)
            assert defaults.credential_id == cred_a
            assert defaults.reasoning_effort == "xhigh"

        from server.agent_runtime.models import ContextUsageSnapshot

        await session_config_harness.service.meta_store.update_context_usage(
            "sdk-recon-1",
            ContextUsageSnapshot(
                source="sdk_context_usage",
                model="shared-model",
                used_tokens=12_000,
                max_tokens=200_000,
                percentage=6.0,
            ),
        )
        await session_config_harness.manager.close_session("sdk-recon-1", reason="test cold eviction")
        assert "sdk-recon-1" not in session_config_harness.manager.sessions

        session_config_harness.queue_client(FakeSDKClient(connect_error=RuntimeError("cold resume failed")))
        with pytest.raises(AgentStartupError):
            await session_config_harness.service.update_session_config(
                "demo", "sdk-recon-1", credential_id_provided=True, credential_id=cred_b
            )
        cold_after_fail = await session_config_harness.service.get_session("sdk-recon-1")
        assert cold_after_fail is not None
        assert cold_after_fail.credential_id == cred_a
        assert cold_after_fail.reasoning_effort == "xhigh"
        assert cold_after_fail.context_usage is not None
        assert cold_after_fail.context_usage.used_tokens == 12_000
        async with session_config_harness.factory() as db:
            defaults_after_cold_fail, _, _ = await resolve_agent_session_defaults(db)
            assert defaults_after_cold_fail.credential_id == cred_a
            assert defaults_after_cold_fail.reasoning_effort == "xhigh"

        with pytest.raises(InvalidAgentCredentialSelectionError):
            await session_config_harness.service.update_session_config(
                "demo", "sdk-recon-1", credential_id_provided=True, credential_id=None
            )

    async def test_incompatible_effort_resets_to_default_on_known_model_and_preserves_on_unknown(
        self, session_config_harness: _SessionHarness
    ) -> None:
        await session_config_harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        await session_config_harness.start_session(
            "sdk-eff-1",
            "首轮",
            reasoning_effort_provided=True,
            reasoning_effort="max",
        )
        assert session_config_harness.recorded_options[0].effort == "max"

        res_unknown = await session_config_harness.service.update_session_config(
            "demo", "sdk-eff-1", model_provided=True, model="unlisted-custom-model"
        )
        assert res_unknown["switch_mode"] == "hot"
        assert res_unknown["reasoning_effort_reset"] is False
        assert res_unknown["session"]["reasoning_effort"] == "max"
        assert res_unknown["reasoning_efforts_known"] is False

        session_config_harness.queue_client(FakeSDKClient())
        res_limited = await session_config_harness.service.update_session_config(
            "demo", "sdk-eff-1", model_provided=True, model="limited-model"
        )
        assert res_limited["switch_mode"] == "reconnect"
        assert res_limited["reasoning_effort_reset"] is True
        assert res_limited["reasoning_effort_reset_from"] == "max"
        assert res_limited["session"]["reasoning_effort"] is None
        assert session_config_harness.recorded_options[-1].effort is None
        assert session_config_harness.recorded_options[-1].thinking is None

        with pytest.raises(UnsupportedAgentReasoningEffortError):
            await session_config_harness.service.update_session_config(
                "demo", "sdk-eff-1", reasoning_effort_provided=True, reasoning_effort="max"
            )

        res_plain = await session_config_harness.service.update_session_config(
            "demo", "sdk-eff-1", model_provided=True, model="plain-model"
        )
        assert res_plain["hide_reasoning_effort"] is True
        assert res_plain["allowed_reasoning_efforts"] == []

    async def test_busy_or_queued_session_rejects_switch(self, session_config_harness: _SessionHarness) -> None:
        await session_config_harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        client = await session_config_harness.start_session("sdk-busy-1", "进行中", settle=False)
        with pytest.raises(SessionBusyError):
            await session_config_harness.service.update_session_config(
                "demo", "sdk-busy-1", model_provided=True, model="limited-model"
            )

        client.push_frame(_idle("sdk-busy-1"))
        await session_config_harness.wait_settled("sdk-busy-1")
        managed = session_config_harness.manager.sessions["sdk-busy-1"]
        from server.agent_runtime.event_log import build_user_entry
        from server.agent_runtime.models import QueuedMessage

        managed.queued_messages.append(
            QueuedMessage(entry=build_user_entry([{"type": "text", "text": "q"}]), cli_uuid="u-q")
        )
        with pytest.raises(SessionBusyError):
            await session_config_harness.service.update_session_config(
                "demo", "sdk-busy-1", model_provided=True, model="limited-model"
            )


@pytest.mark.usefixtures("session_config_catalog")
class TestDefaultsLegacyBranchAndDeletedCredential:
    async def test_defaults_evolution_legacy_init_branch_inheritance_and_deleted_credential(
        self, session_config_harness: _SessionHarness
    ) -> None:
        cred_a = await session_config_harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        cred_b = await session_config_harness.add_credential(
            "网关 B", base_url="https://gw-b.example", api_key="sk-b", model="limited-model", multiplier=0.5
        )

        await session_config_harness.service.meta_store.create("demo", "sdk-legacy-old")

        await session_config_harness.start_session("sdk-s1", "首轮")
        session_config_harness.queue_client(FakeSDKClient())
        await session_config_harness.service.update_session_config(
            "demo",
            "sdk-s1",
            credential_id_provided=True,
            credential_id=cred_b,
            model_provided=True,
            model="limited-model",
            reasoning_effort_provided=True,
            reasoning_effort="high",
        )

        legacy_meta = await session_config_harness.service.get_session("sdk-legacy-old")
        assert legacy_meta is not None
        assert (legacy_meta.credential_id, legacy_meta.model, legacy_meta.reasoning_effort) == (
            cred_b,
            "limited-model",
            "high",
        )

        await session_config_harness.start_session("sdk-s2", "新会话2", model_for_usage="limited-model")
        meta_s2 = await session_config_harness.service.get_session("sdk-s2")
        assert meta_s2 is not None
        assert (meta_s2.credential_id, meta_s2.model, meta_s2.reasoning_effort) == (cred_b, "limited-model", "high")

        session_config_harness.queue_client(FakeSDKClient())
        await session_config_harness.service.update_session_config(
            "demo",
            "sdk-s1",
            credential_id_provided=True,
            credential_id=cred_a,
            model_provided=True,
            model="shared-model",
            reasoning_effort_provided=True,
            reasoning_effort="low",
        )
        legacy_again = await session_config_harness.service.get_session("sdk-legacy-old")
        assert legacy_again is not None
        assert (legacy_again.credential_id, legacy_again.model, legacy_again.reasoning_effort) == (
            cred_b,
            "limited-model",
            "high",
        )
        async with session_config_harness.factory() as db:
            defaults, _, _ = await resolve_agent_session_defaults(db)
            assert (defaults.credential_id, defaults.model, defaults.reasoning_effort) == (
                cred_a,
                "shared-model",
                "low",
            )

        async with session_config_harness.factory() as db:
            deleted = await AgentCredentialRepository(db).delete(cred_b)
            assert deleted is True
            await db.commit()

        meta_s2_missing = await session_config_harness.service.get_session("sdk-s2")
        assert meta_s2_missing is not None
        assert meta_s2_missing.credential_missing is True

        with pytest.raises(MissingAgentCredentialError):
            await session_config_harness.service.send_or_create("demo", "继续聊", session_id="sdk-s2")

        session_config_harness.queue_client(FakeSDKClient())
        await session_config_harness.service.update_session_config(
            "demo",
            "sdk-s2",
            credential_id_provided=True,
            credential_id=cred_a,
            model_provided=True,
            model="shared-model",
        )
        meta_s2_fixed = await session_config_harness.service.get_session("sdk-s2")
        assert meta_s2_fixed is not None
        assert meta_s2_fixed.credential_missing is False

    async def test_branch_inherits_origin_session_config_without_polluting_defaults(
        self, session_config_harness: _SessionHarness
    ) -> None:
        from uuid import uuid4

        from lib.agent.agent_session_store import make_project_key
        from lib.agent.agent_session_store.store import DbSessionStore
        from server.agent_runtime.event_log import EventLogService
        from server.agent_runtime.sdk_transcript_adapter import SdkTranscriptAdapter
        from server.agent_runtime.session_branch import SessionBranchService
        from tests.factories import make_sdk_transcript_entry

        cred_a = await session_config_harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        cred_b = await session_config_harness.add_credential(
            "网关 B", base_url="https://gw-b.example", api_key="sk-b", model="limited-model"
        )
        origin_id = str(uuid4())
        await session_config_harness.service.meta_store.create(
            "demo",
            origin_id,
            credential_id=cred_b,
            model="limited-model",
            reasoning_effort="high",
        )

        project_cwd = DataRootLayout(session_config_harness.service.data_root).projects_dir / "demo"
        transcript_store = DbSessionStore(session_config_harness.factory)
        u1, a1, u2, a2 = (f"m{i}-{uuid4().hex[:8]}" for i in range(4))
        await transcript_store.append(
            {"project_key": make_project_key(project_cwd), "session_id": origin_id},
            [
                make_sdk_transcript_entry(u1, None, "user", origin_id, "第一轮"),
                make_sdk_transcript_entry(a1, u1, "assistant", origin_id, "收到"),
                make_sdk_transcript_entry(u2, a1, "user", origin_id, "第二轮"),
                make_sdk_transcript_entry(a2, u2, "assistant", origin_id, "完成"),
            ],
        )
        await session_config_harness.service.event_log_store.record_user_message_link(origin_id, "entry-1", u1)
        await session_config_harness.service.event_log_store.record_user_message_link(origin_id, "entry-2", u2)

        branch_svc = SessionBranchService(
            store=transcript_store,
            meta_store=session_config_harness.service.meta_store,
            event_log=EventLogService(
                session_config_harness.service.event_log_store,
                SdkTranscriptAdapter(store=transcript_store),
            ),
            resolve_project_cwd=lambda name: (
                DataRootLayout(session_config_harness.service.data_root).projects_dir / name
            ),
        )
        original_usage = ContextUsageSnapshot(source="main_turn_fallback", used_tokens=17)
        await session_config_harness.service.meta_store.update_context_usage(origin_id, original_usage)
        branched = await branch_svc.branch(origin_id, "entry-2")
        assert branched.resumable is True
        original = await session_config_harness.service.meta_store.get(origin_id)
        assert original is not None
        assert original.context_usage == original_usage
        copied = await SdkTranscriptAdapter(store=transcript_store).read_raw_messages(branched.session_id, project_cwd)
        assert copied is not None
        assert [entry["type"] for entry in copied] == ["user", "assistant"]

        branched_meta = await session_config_harness.service.get_session(branched.session_id)
        assert branched_meta is not None
        assert (branched_meta.credential_id, branched_meta.model, branched_meta.reasoning_effort) == (
            cred_b,
            "limited-model",
            "high",
        )
        assert branched_meta.context_usage is None
        async with session_config_harness.factory() as db:
            defaults, _, _ = await resolve_agent_session_defaults(db)
            assert defaults.credential_id == cred_a
            assert defaults.reasoning_effort is None

    async def test_ambiguous_hot_switch_timeout_evicts_actor_and_delete_clears_revision(
        self, session_config_harness: _SessionHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await session_config_harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        sid = str(uuid4())
        client = await session_config_harness.start_session(sid, "hi")
        sdk_timeout = Exception("Control request timeout: set_model")
        sdk_timeout.__cause__ = TimeoutError("timed out")
        client._set_model_error = sdk_timeout

        with pytest.raises(SessionConfigSwitchError):
            await session_config_harness.service.update_session_config(
                "demo", sid, model_provided=True, model="limited-model"
            )
        assert client.disconnected is True
        assert sid not in session_config_harness.manager.sessions
        stored = await session_config_harness.service.meta_store.get(sid)
        assert stored is not None
        assert stored.model == "shared-model"

        session_config_harness.queue_client(FakeSDKClient(frames=[system_frame("init", session_id=sid)]))
        monkeypatch.setattr(
            session_config_harness.service,
            "get_session",
            AsyncMock(side_effect=RuntimeError("post-commit read failed")),
        )
        res = await session_config_harness.service.update_session_config(
            "demo", sid, model_provided=True, model="limited-model"
        )
        assert res["session"]["model"] == "limited-model"
        assert res["config_epoch"] == session_config_harness.manager.config_epoch
        assert session_config_harness.manager.config_revision(sid) >= 1

        await session_config_harness.service.delete_session(sid)
        assert session_config_harness.manager.config_revision(sid) == 0

    async def test_first_binding_evicts_env_actor_and_deleted_cred_preserves_idempotent_retry_and_blocks_send_now(
        self, session_config_harness: _SessionHarness
    ) -> None:
        h = session_config_harness
        sid = str(uuid4())
        env_client = await h.start_session(sid, "env-turn")
        assert not h.recorded_options[-1].env.get("ANTHROPIC_BASE_URL")

        cred_b = await h.add_credential(
            "网关 B", base_url="https://gw-b.example", api_key="sk-b", model="shared-model", active=True
        )
        bound_client = h.queue_client(FakeSDKClient(frames=[system_frame("init", session_id=sid)]))
        accepted = await h.service.send_or_create("demo", "bound-turn", session_id=sid, client_key="ck-keep")
        assert env_client.disconnected is True
        assert h.recorded_options[-1].env["ANTHROPIC_BASE_URL"] == "https://gw-b.example"
        assert accepted["queued_message"] is not None
        bound_client.push_frame(
            command_lifecycle_frame(bound_client.sent_messages[-1]["uuid"], "started", session_id=sid)
        )
        bound_client.push_frame(_idle(sid))
        await h.wait_settled(sid)

        unsent = await h.service.send_or_create("demo", "unsent-turn", session_id=sid)
        unsent_id = unsent["queued_message"]["id"]
        managed = h.manager.sessions[sid]
        queued_obj = managed.find_queued_message(message_id=unsent_id)
        assert queued_obj is not None
        queued_obj.state = "unsent"

        await h.add_credential(
            "网关 C", base_url="https://gw-c.example", api_key="sk-c", model="shared-model", active=True
        )
        async with h.factory() as db:
            await AgentCredentialRepository(db).delete(cred_b)
            await db.commit()

        retry = await h.service.send_or_create("demo", "bound-turn", session_id=sid, client_key="ck-keep")
        assert retry["entry"] is not None
        assert retry["queued_message"] is None

        with pytest.raises(MissingAgentCredentialError):
            await h.service.send_queued_message_now("demo", sid, unsent_id)


@pytest.mark.parametrize(
    "control",
    [
        "<command-name>/model</command-name>\n<command-message>model</command-message>\n<command-args>x</command-args>",
        "<local-command-caveat>local command</local-command-caveat>",
        "<local-command-stdout>Set model to `claude-opus-4-6`</local-command-stdout>",
        "<local-command-stderr>line 1\nline 2</local-command-stderr>",
    ],
)
def test_only_standalone_sdk_command_messages_are_filtered(control: str) -> None:
    from server.agent_runtime.event_log import SdkMessageNormalizer

    normalizer = SdkMessageNormalizer()
    block = {"type": "text", "text": control}
    for content in (control, [block]):
        assert normalizer.normalize({"type": "user", "content": content}) == []

    for content in (f"请解释 {control}", f"{control} 是什么意思？", [block, {"type": "text", "text": "请解释"}]):
        assert len(normalizer.normalize({"type": "user", "content": content})) == 1
    assert len(normalizer.normalize({"type": "assistant", "content": [block]})) == 1
