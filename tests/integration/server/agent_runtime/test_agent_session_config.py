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
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from arcreel_catalog_core import CatalogEntry, Meter, PriceRow, PriceTable, TextFacts
from lib.agent.session_config import (
    MissingAgentCredentialError,
    UnsupportedAgentReasoningEffortError,
    resolve_agent_session_defaults,
)
from lib.db.models.api_call import ApiCall
from lib.db.repositories.agent_credential_repo import AgentCredentialRepository
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from server.agent_runtime.event_log import EventLogStore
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


@pytest.fixture
def session_config_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    install_catalog(
        monkeypatch,
        catalog_of(
            (_MODEL_ALL_EFFORTS, _MODEL_LIMITED_EFFORTS, _MODEL_NO_EFFORTS, _MODEL_UNKNOWN_EFFORTS),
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


def _started(session_id: str) -> Callable[[FakeSDKClient], dict[str, Any]]:
    return lambda client: command_lifecycle_frame(client.sent_messages[-1]["uuid"], "started", session_id=session_id)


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
                tier_bindings=tier_bindings,  # type: ignore[arg-type]  # 测试用例使用字符串键字典构造绑定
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
            while True:
                managed = self.manager.sessions.get(sdk_session_id)
                if managed is not None and managed.status != "running":
                    break
                await asyncio.sleep(0.01)

    async def api_calls(self, session_id: str) -> list[ApiCall]:
        async with self.factory() as session:
            stmt = select(ApiCall).where(ApiCall.session_id == session_id).order_by(ApiCall.id)
            return list((await session.execute(stmt)).scalars())


@pytest.fixture
async def harness(tmp_path, file_db_factory, monkeypatch: pytest.MonkeyPatch) -> Any:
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
        self, harness: _SessionHarness
    ) -> None:
        cred_a = await harness.add_credential(
            "网关 A",
            base_url="https://gw-a.example",
            api_key="sk-a-secret",
            model="shared-model",
            subagent_model="sub-a-tier",
            multiplier=2.0,
            active=True,
        )
        cred_b = await harness.add_credential(
            "网关 B",
            base_url="https://gw-b.example",
            api_key="sk-b-secret",
            model="shared-model",
            subagent_model="sub-b-tier",
            multiplier=0.5,
            active=False,
        )

        await harness.start_session("sdk-iso-a", "会话A首轮", model_for_usage="shared-model")
        await harness.start_session(
            "sdk-iso-b",
            "会话B首轮",
            model_for_usage="shared-model",
            credential_id_provided=True,
            credential_id=cred_b,
        )

        async with harness.factory() as db:
            active = await AgentCredentialRepository(db).get_active()
            assert active is not None
            assert active.id == cred_a

        opts_a, opts_b = harness.recorded_options[0], harness.recorded_options[1]
        assert opts_a.env["ANTHROPIC_BASE_URL"] == "https://gw-a.example"
        assert opts_a.env["ANTHROPIC_API_KEY"] == "sk-a-secret"
        assert opts_a.env["CLAUDE_CODE_SUBAGENT_MODEL"] == "sub-a-tier"
        assert opts_b.env["ANTHROPIC_BASE_URL"] == "https://gw-b.example"
        assert opts_b.env["ANTHROPIC_API_KEY"] == "sk-b-secret"
        assert opts_b.env["CLAUDE_CODE_SUBAGENT_MODEL"] == "sub-b-tier"

        base_cost = (1_000 * 2.0 + 100 * 10.0) / 1e6
        (call_a,) = await harness.api_calls("sdk-iso-a")
        (call_b,) = await harness.api_calls("sdk-iso-b")
        assert call_a.provider == f"agent-{cred_a}"
        assert call_a.cost_amount == pytest.approx(base_cost * 2.0)
        assert call_b.provider == f"agent-{cred_b}"
        assert call_b.cost_amount == pytest.approx(base_cost * 0.5)

        env_after = await load_provider_env_overrides(credential_id=cred_a, main_model="limited-model")
        assert env_after["ANTHROPIC_MODEL"] == "limited-model"
        assert env_after["CLAUDE_CODE_SUBAGENT_MODEL"] == "sub-a-tier"


@pytest.mark.usefixtures("session_config_catalog")
class TestHotSwitchReconnectAndEffortReset:
    async def test_hot_switch_same_cred_same_effort_and_preserves_state_on_failure(
        self, harness: _SessionHarness
    ) -> None:
        cred_a = await harness.add_credential(
            "网关 A",
            base_url="https://gw-a.example",
            api_key="sk-secret-token-123456",
            model="shared-model",
            active=True,
        )
        client1 = await harness.start_session("sdk-hot-1", "你好")

        res = await harness.service.update_session_config(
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
            await harness.service.update_session_config(
                "demo",
                "sdk-hot-1",
                model_provided=True,
                model="unknown-effort-model",
            )
        assert "sk-secret-token-123456" not in str(exc_info.value)
        meta = await harness.service.get_session("sdk-hot-1")
        assert meta is not None
        assert meta.model == "limited-model"

    async def test_effort_change_and_credential_switch_reconnect_with_resume_and_rollback_on_failure(
        self, harness: _SessionHarness
    ) -> None:
        cred_a = await harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        cred_b = await harness.add_credential(
            "网关 B", base_url="https://gw-b.example", api_key="sk-b", model="shared-model", multiplier=0.5
        )
        client1 = await harness.start_session("sdk-recon-1", "首轮")
        assert harness.recorded_options[0].thinking is None
        assert harness.recorded_options[0].effort is None

        client2 = harness.queue_client(FakeSDKClient())
        res_off = await harness.service.update_session_config(
            "demo", "sdk-recon-1", reasoning_effort_provided=True, reasoning_effort="off"
        )
        assert res_off["switch_mode"] == "reconnect"
        assert client1.disconnected is True
        opts_off = harness.recorded_options[-1]
        assert opts_off.resume == "sdk-recon-1"
        assert opts_off.thinking == {"type": "disabled"}
        assert opts_off.effort is None

        client3 = harness.queue_client(FakeSDKClient())
        res_xhigh = await harness.service.update_session_config(
            "demo", "sdk-recon-1", reasoning_effort_provided=True, reasoning_effort="xhigh"
        )
        assert res_xhigh["switch_mode"] == "reconnect"
        assert client2.disconnected is True
        opts_xhigh = harness.recorded_options[-1]
        assert opts_xhigh.resume == "sdk-recon-1"
        assert opts_xhigh.thinking is None
        assert opts_xhigh.effort == "xhigh"

        harness.queue_client(FakeSDKClient(connect_error=RuntimeError("resume failed")))
        with pytest.raises(AgentStartupError):
            await harness.service.update_session_config(
                "demo", "sdk-recon-1", credential_id_provided=True, credential_id=cred_b
            )
        assert client3.disconnected is True
        meta_after_fail = await harness.service.get_session("sdk-recon-1")
        assert meta_after_fail is not None
        assert meta_after_fail.credential_id == cred_a
        assert meta_after_fail.reasoning_effort == "xhigh"
        async with harness.factory() as db:
            defaults, _, _ = await resolve_agent_session_defaults(db)
            assert defaults.credential_id == cred_a
            assert defaults.reasoning_effort == "xhigh"

    async def test_incompatible_effort_resets_to_default_on_known_model_and_preserves_on_unknown(
        self, harness: _SessionHarness
    ) -> None:
        await harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        await harness.start_session(
            "sdk-eff-1",
            "首轮",
            reasoning_effort_provided=True,
            reasoning_effort="max",
        )
        assert harness.recorded_options[0].effort == "max"

        res_unknown = await harness.service.update_session_config(
            "demo", "sdk-eff-1", model_provided=True, model="unlisted-custom-model"
        )
        assert res_unknown["switch_mode"] == "hot"
        assert res_unknown["reasoning_effort_reset"] is False
        assert res_unknown["session"]["reasoning_effort"] == "max"
        assert res_unknown["reasoning_efforts_known"] is False

        harness.queue_client(FakeSDKClient())
        res_limited = await harness.service.update_session_config(
            "demo", "sdk-eff-1", model_provided=True, model="limited-model"
        )
        assert res_limited["switch_mode"] == "reconnect"
        assert res_limited["reasoning_effort_reset"] is True
        assert res_limited["reasoning_effort_reset_from"] == "max"
        assert res_limited["session"]["reasoning_effort"] is None
        assert harness.recorded_options[-1].effort is None
        assert harness.recorded_options[-1].thinking is None

        with pytest.raises(UnsupportedAgentReasoningEffortError):
            await harness.service.update_session_config(
                "demo", "sdk-eff-1", reasoning_effort_provided=True, reasoning_effort="max"
            )

        res_plain = await harness.service.update_session_config(
            "demo", "sdk-eff-1", model_provided=True, model="plain-model"
        )
        assert res_plain["hide_reasoning_effort"] is True
        assert res_plain["allowed_reasoning_efforts"] == []

    async def test_busy_or_queued_session_rejects_switch(self, harness: _SessionHarness) -> None:
        await harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        client = await harness.start_session("sdk-busy-1", "进行中", settle=False)
        with pytest.raises(SessionBusyError):
            await harness.service.update_session_config(
                "demo", "sdk-busy-1", model_provided=True, model="limited-model"
            )

        client.push_frame(_idle("sdk-busy-1"))
        await harness.wait_settled("sdk-busy-1")
        managed = harness.manager.sessions["sdk-busy-1"]
        from server.agent_runtime.event_log import build_user_entry
        from server.agent_runtime.models import QueuedMessage

        managed.queued_messages.append(
            QueuedMessage(entry=build_user_entry([{"type": "text", "text": "q"}]), cli_uuid="u-q")
        )
        with pytest.raises(SessionBusyError):
            await harness.service.update_session_config(
                "demo", "sdk-busy-1", model_provided=True, model="limited-model"
            )


@pytest.mark.usefixtures("session_config_catalog")
class TestDefaultsLegacyBranchAndDeletedCredential:
    async def test_defaults_evolution_legacy_init_branch_inheritance_and_deleted_credential(
        self, harness: _SessionHarness
    ) -> None:
        cred_a = await harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        cred_b = await harness.add_credential(
            "网关 B", base_url="https://gw-b.example", api_key="sk-b", model="limited-model", multiplier=0.5
        )

        await harness.service.meta_store.create("demo", "sdk-legacy-old")

        await harness.start_session("sdk-s1", "首轮")
        harness.queue_client(FakeSDKClient())
        await harness.service.update_session_config(
            "demo",
            "sdk-s1",
            credential_id_provided=True,
            credential_id=cred_b,
            model_provided=True,
            model="limited-model",
            reasoning_effort_provided=True,
            reasoning_effort="high",
        )

        legacy_meta = await harness.service.get_session("sdk-legacy-old")
        assert legacy_meta is not None
        assert (legacy_meta.credential_id, legacy_meta.model, legacy_meta.reasoning_effort) == (
            cred_b,
            "limited-model",
            "high",
        )

        await harness.start_session("sdk-s2", "新会话2", model_for_usage="limited-model")
        meta_s2 = await harness.service.get_session("sdk-s2")
        assert meta_s2 is not None
        assert (meta_s2.credential_id, meta_s2.model, meta_s2.reasoning_effort) == (cred_b, "limited-model", "high")

        harness.queue_client(FakeSDKClient())
        await harness.service.update_session_config(
            "demo",
            "sdk-s1",
            credential_id_provided=True,
            credential_id=cred_a,
            model_provided=True,
            model="shared-model",
            reasoning_effort_provided=True,
            reasoning_effort="low",
        )
        legacy_again = await harness.service.get_session("sdk-legacy-old")
        assert legacy_again is not None
        assert (legacy_again.credential_id, legacy_again.model, legacy_again.reasoning_effort) == (
            cred_b,
            "limited-model",
            "high",
        )
        async with harness.factory() as db:
            defaults, _, _ = await resolve_agent_session_defaults(db)
            assert (defaults.credential_id, defaults.model, defaults.reasoning_effort) == (
                cred_a,
                "shared-model",
                "low",
            )

        async with harness.factory() as db:
            deleted = await AgentCredentialRepository(db).delete(cred_b)
            assert deleted is True
            await db.commit()

        meta_s2_missing = await harness.service.get_session("sdk-s2")
        assert meta_s2_missing is not None
        assert meta_s2_missing.credential_missing is True

        with pytest.raises(MissingAgentCredentialError):
            await harness.service.send_or_create("demo", "继续聊", session_id="sdk-s2")

        harness.queue_client(FakeSDKClient())
        await harness.service.update_session_config(
            "demo",
            "sdk-s2",
            credential_id_provided=True,
            credential_id=cred_a,
            model_provided=True,
            model="shared-model",
        )
        meta_s2_fixed = await harness.service.get_session("sdk-s2")
        assert meta_s2_fixed is not None
        assert meta_s2_fixed.credential_missing is False

    async def test_branch_inherits_origin_session_config_without_polluting_defaults(
        self, harness: _SessionHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cred_a = await harness.add_credential(
            "网关 A", base_url="https://gw-a.example", api_key="sk-a", model="shared-model", active=True
        )
        cred_b = await harness.add_credential(
            "网关 B", base_url="https://gw-b.example", api_key="sk-b", model="limited-model"
        )
        await harness.service.meta_store.create(
            "demo",
            "sdk-origin",
            credential_id=cred_b,
            model="limited-model",
            reasoning_effort="high",
        )

        from server.agent_runtime.session_branch import SessionBranchService

        class _StubStore:
            async def get_session_messages(self, *_args: Any, **_kwargs: Any) -> list[Any]:
                return []

            async def list_subkeys(self, *_args: Any, **_kwargs: Any) -> list[str]:
                return []

            async def append(self, *_args: Any, **_kwargs: Any) -> None:
                return None

            async def delete(self, *_args: Any, **_kwargs: Any) -> None:
                return None

        class _StubEventLog:
            async def resolve_user_message_anchor(self, *_args: Any, **_kwargs: Any) -> str:
                return "anchor-uuid-1"

        async def _fake_copy(*_args: Any, **_kwargs: Any):
            from types import SimpleNamespace

            return SimpleNamespace(entries_copied=0, subagent_subpaths=[])

        monkeypatch.setattr("server.agent_runtime.session_branch.copy_session_prefix", _fake_copy)
        branch_svc = SessionBranchService(
            store=_StubStore(),  # type: ignore[arg-type]  # 测试仅需最小 store 替身
            meta_store=harness.service.meta_store,
            event_log=_StubEventLog(),  # type: ignore[arg-type]  # 测试仅需最小 event_log 替身
            resolve_project_cwd=lambda name: DataRootLayout(harness.service.data_root).projects_dir / name,
        )
        branched = await branch_svc.branch("sdk-origin", "entry-1")
        branched_meta = await harness.service.get_session(branched.session_id)
        assert branched_meta is not None
        assert (branched_meta.credential_id, branched_meta.model, branched_meta.reasoning_effort) == (
            cred_b,
            "limited-model",
            "high",
        )
        async with harness.factory() as db:
            defaults, _, _ = await resolve_agent_session_defaults(db)
            assert defaults.credential_id == cred_a
            assert defaults.reasoning_effort is None


def test_local_command_stdout_from_set_model_is_filtered_from_event_log() -> None:
    """Claude CLI set_model 产出的 local-command-stdout 控制回显不得进入用户消息时间线。"""
    from server.agent_runtime.event_log import SdkMessageNormalizer

    normalizer = SdkMessageNormalizer()
    assert (
        normalizer.normalize(
            {
                "type": "user",
                "content": "<local-command-stdout>Set model to `claude-opus-4-6`</local-command-stdout>",
                "uuid": "cli-local-stdout-1",
            }
        )
        == []
    )
    normal_user = normalizer.normalize(
        {
            "type": "user",
            "content": "请解释 <local-command-stdout> 标签的作用",
            "uuid": "real-user-1",
        }
    )
    assert len(normal_user) == 1
    assert normal_user[0]["type"] == "user"
