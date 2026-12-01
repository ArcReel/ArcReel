"""ArcReel Agent 上下文窗口单一原子口径采集、持久化、SSE 推送与防错配清空集成测试。

复用 FakeSDKClient 与真实 AssistantService / SessionManager / SessionBranchService / DB / SSE，
守住 Spec #4245 / Issue #4250 的核心契约：
1. 空闲时优先整组采用 SDK get_context_usage()，不可用或字段残缺时整组回退，绝不混拼分子与分母。
2. 同轮两个主请求夹杂一个更大子智能体请求不虚高，按 message_id 合并分帧取最近一次主调用输入。
3. 回退口径分母遵循 SDK contextWindow 优先、目录条目 context_length 兜底；未知上限绝不伪造分母。
4. 发生模型切换、凭证切换、会话重置或分支会话创建时清空旧分子，避免旧分子除以新窗口的错配比例。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from arcreel_catalog_core import CatalogEntry, Meter, PriceRow, PriceTable, TextFacts
from lib.db.repositories.agent_credential_repo import AgentCredentialRepository
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.models import ContextUsageSnapshot
from server.agent_runtime.service import AssistantService
from server.agent_runtime.session_manager import SessionManager
from server.agent_runtime.session_store import SessionMetaStore
from tests.catalog_support import catalog_of, install_catalog
from tests.fakes import (
    FakeSDKClient,
    assistant_frame,
    bind_session_factory,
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


_CATALOG_MODEL = CatalogEntry(
    maker="acme",
    name="catalog-ctx-model",
    media_type="text",
    display_name="Catalog Context Model",
    context_length=200_000,
    facts=TextFacts(reasoning_efforts=("low", "high")),
    price=_price(2.0, 10.0),
)

_ALT_CATALOG_MODEL = CatalogEntry(
    maker="acme",
    name="alt-ctx-model",
    media_type="text",
    display_name="Alt Context Model",
    context_length=1_000_000,
    facts=TextFacts(reasoning_efforts=("low", "high")),
    price=_price(3.0, 12.0),
)


@pytest.fixture
def context_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    install_catalog(monkeypatch, catalog_of((_CATALOG_MODEL, _ALT_CATALOG_MODEL), {}))


def _make_assistant_usage_frame(
    session_id: str,
    msg_id: str,
    model: str,
    *,
    input_tokens: int,
    cache_read: int = 0,
    cache_creation: int = 0,
    output_tokens: int = 50,
    parent_tool_use_id: str | None = None,
) -> dict[str, Any]:
    return assistant_frame(
        {"type": "text", "text": "ok"},
        model=model,
        message_id=msg_id,
        session_id=session_id,
        parent_tool_use_id=parent_tool_use_id,
        usage={
            "input_tokens": input_tokens,
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": cache_creation,
            "output_tokens": output_tokens,
        },
    )


def _idle_frame(session_id: str) -> dict[str, Any]:
    return system_frame("session_state_changed", session_id=session_id, state="idle")


def _conversation_reset_frame(session_id: str) -> dict[str, Any]:
    return {
        "type": "conversation_reset",
        "session_id": session_id,
        "new_conversation_id": "conv-reset-1",
        "uuid": "reset-uuid-1",
    }


async def _wait_until(predicate: Callable[[], bool]) -> None:
    for _ in range(300):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out waiting for condition")


async def _setup_service(
    tmp_path,
    db_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AssistantService, list[FakeSDKClient]]:
    data_root = tmp_path / "data"
    ProjectManager(data_root).create_project("demo")
    monkeypatch.setattr(DataRootLayout, "current", classmethod(lambda cls: DataRootLayout(data_root)))

    service = AssistantService(project_root=tmp_path)
    meta_store = SessionMetaStore(session_factory=db_session_factory)
    event_log_store = EventLogStore(session_factory=db_session_factory)
    manager = SessionManager(
        project_root=tmp_path,
        meta_store=meta_store,
        data_root=data_root,
        event_log_store=event_log_store,
    )
    bind_session_factory(monkeypatch, db_session_factory)
    setattr(manager, "_session_factory", db_session_factory)
    service.meta_store = meta_store
    service.event_log_store = event_log_store
    service.session_manager = manager
    service.session_branch._meta_store = meta_store
    return service, []


async def _create_credential(
    db_session_factory: async_sessionmaker[AsyncSession],
    *,
    display_name: str,
    model: str,
    activate: bool = False,
) -> int:
    async with db_session_factory() as db:
        repo = AgentCredentialRepository(db)
        cred = await repo.create(
            preset_id="__custom__",
            display_name=display_name,
            base_url="https://api.example.com",
            api_key="sk-test-secret",
            model=model,
        )
        if activate:
            await repo.set_active(cred.id)
        await db.commit()
        return cred.id


class TestAtomicContextUsageAndFallback:
    async def test_idle_adopts_sdk_context_usage_atomically_and_persists(
        self,
        tmp_path,
        db_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        context_catalog,
    ):
        service, _ = await _setup_service(tmp_path, db_factory, monkeypatch)
        await _create_credential(db_factory, display_name="GW A", model="catalog-ctx-model", activate=True)

        sid = "11111111-1111-4111-8111-111111111111"
        sdk_usage = {
            "totalTokens": 180_000,
            "maxTokens": 475_000,
            "percentage": 37.89,
            "model": "catalog-ctx-model",
        }
        client = FakeSDKClient(
            frames=[
                system_frame("init", session_id=sid),
                _make_assistant_usage_frame(sid, "m1", "catalog-ctx-model", input_tokens=10_000, cache_read=5_000),
                result_frame(
                    session_id=sid,
                    modelUsage={
                        "catalog-ctx-model": {
                            "inputTokens": 10_000,
                            "outputTokens": 50,
                            "cacheReadInputTokens": 5_000,
                            "cacheCreationInputTokens": 0,
                            "contextWindow": 200_000,
                        }
                    },
                ),
                _idle_frame(sid),
            ],
            context_usage=sdk_usage,
        )
        use_sdk_client(monkeypatch, lambda options: client)

        res = await service.send_or_create("demo", "hello")
        assert res["session_id"] == sid

        managed = service.session_manager.sessions[sid]
        await _wait_until(
            lambda: (
                managed.status == "completed"
                and managed.context_usage is not None
                and managed.context_usage.source == "sdk_context_usage"
            )
        )

        assert managed.context_usage == ContextUsageSnapshot(
            source="sdk_context_usage",
            model="catalog-ctx-model",
            used_tokens=180_000,
            max_tokens=475_000,
            percentage=37.89,
            updated_at=managed.context_usage.updated_at,
        )

        persisted = await service.get_session(sid)
        assert persisted is not None
        assert persisted.context_usage is not None
        assert persisted.context_usage.source == "sdk_context_usage"
        assert persisted.context_usage.used_tokens == 180_000
        assert persisted.context_usage.max_tokens == 475_000
        assert persisted.context_usage.percentage == 37.89

        await service.shutdown()

    async def test_incomplete_sdk_response_never_mixes_with_fallback(
        self,
        tmp_path,
        db_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        context_catalog,
    ):
        service, _ = await _setup_service(tmp_path, db_factory, monkeypatch)
        await _create_credential(db_factory, display_name="GW A", model="catalog-ctx-model", activate=True)

        sid = "22222222-2222-4222-8222-222222222222"
        client = FakeSDKClient(
            frames=[
                system_frame("init", session_id=sid),
                _make_assistant_usage_frame(sid, "m1", "catalog-ctx-model", input_tokens=4_000, cache_read=16_000),
                result_frame(
                    session_id=sid,
                    modelUsage={
                        "catalog-ctx-model": {
                            "inputTokens": 4_000,
                            "outputTokens": 50,
                            "cacheReadInputTokens": 16_000,
                            "cacheCreationInputTokens": 0,
                            "contextWindow": 250_000,
                        }
                    },
                ),
                _idle_frame(sid),
            ],
            context_usage={"totalTokens": 99_999, "maxTokens": 0},
        )
        use_sdk_client(monkeypatch, lambda options: client)

        await service.send_or_create("demo", "hello")
        managed = service.session_manager.sessions[sid]
        await _wait_until(lambda: managed.status == "completed" and client.context_usage_calls >= 1)
        await asyncio.sleep(0.05)

        assert managed.context_usage is not None
        assert managed.context_usage.source == "main_turn_fallback"
        assert managed.context_usage.used_tokens == 20_000
        assert managed.context_usage.max_tokens == 250_000
        assert managed.context_usage.percentage == 8.0

        await service.shutdown()

    async def test_two_main_requests_with_larger_subagent_and_merged_frames_does_not_inflate(
        self,
        tmp_path,
        db_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        context_catalog,
    ):
        """同轮两个主请求夹杂一个更大子智能体请求不虚高，且按 message_id 合并分帧。"""
        service, _ = await _setup_service(tmp_path, db_factory, monkeypatch)
        await _create_credential(db_factory, display_name="GW A", model="catalog-ctx-model", activate=True)

        sid = "33333333-3333-4333-8333-333333333333"
        client = FakeSDKClient(
            frames=[
                system_frame("init", session_id=sid),
                _make_assistant_usage_frame(sid, "main-1", "catalog-ctx-model", input_tokens=5_000, cache_read=10_000),
                _make_assistant_usage_frame(
                    sid,
                    "sub-1",
                    "catalog-ctx-model",
                    input_tokens=90_000,
                    cache_read=50_000,
                    parent_tool_use_id="toolu_task_1",
                ),
                _make_assistant_usage_frame(
                    sid,
                    "main-2",
                    "catalog-ctx-model",
                    input_tokens=2_000,
                    cache_read=15_000,
                    cache_creation=1_000,
                ),
                _make_assistant_usage_frame(
                    sid,
                    "main-2",
                    "catalog-ctx-model",
                    input_tokens=2_000,
                    cache_read=15_000,
                    cache_creation=3_000,
                ),
                result_frame(
                    session_id=sid,
                    modelUsage={
                        "catalog-ctx-model": {
                            "inputTokens": 97_000,
                            "outputTokens": 200,
                            "cacheReadInputTokens": 75_000,
                            "cacheCreationInputTokens": 3_000,
                            "contextWindow": 200_000,
                        }
                    },
                ),
                _idle_frame(sid),
            ],
            context_usage=RuntimeError("gateway does not support /context"),
        )
        use_sdk_client(monkeypatch, lambda options: client)

        await service.send_or_create("demo", "run task")
        managed = service.session_manager.sessions[sid]
        await _wait_until(lambda: managed.status == "completed" and client.context_usage_calls >= 1)

        assert managed.context_usage is not None
        assert managed.context_usage.source == "main_turn_fallback"
        assert managed.context_usage.used_tokens == 20_000
        assert managed.context_usage.max_tokens == 200_000
        assert managed.context_usage.percentage == 10.0

        await service.shutdown()

    async def test_unknown_context_window_never_fabricates_denominator_and_catalog_fallback_works(
        self,
        tmp_path,
        db_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        context_catalog,
    ):
        service, _ = await _setup_service(tmp_path, db_factory, monkeypatch)
        await _create_credential(db_factory, display_name="GW Custom", model="unlisted-custom-v1", activate=True)

        sid_unknown = "44444444-4444-4444-8444-444444444444"
        client_unknown = FakeSDKClient(
            frames=[
                system_frame("init", session_id=sid_unknown),
                _make_assistant_usage_frame(
                    sid_unknown,
                    "u-1",
                    "unlisted-custom-v1",
                    input_tokens=2_500,
                    cache_read=10_000,
                ),
                result_frame(session_id=sid_unknown, model_usage={}),
                _idle_frame(sid_unknown),
            ],
            context_usage=None,
        )
        sid_known = "55555555-5555-4555-8555-555555555555"
        client_known = FakeSDKClient(
            frames=[
                system_frame("init", session_id=sid_known),
                _make_assistant_usage_frame(
                    sid_known,
                    "k-1",
                    "catalog-ctx-model",
                    input_tokens=50_000,
                ),
                result_frame(session_id=sid_known, model_usage={}),
                _idle_frame(sid_known),
            ],
            context_usage=None,
        )
        clients = iter([client_unknown, client_known])
        use_sdk_client(monkeypatch, lambda options: next(clients))

        await service.send_or_create("demo", "unknown model")
        managed_unknown = service.session_manager.sessions[sid_unknown]
        await _wait_until(lambda: managed_unknown.status == "completed" and client_unknown.context_usage_calls >= 1)

        assert managed_unknown.context_usage is not None
        assert managed_unknown.context_usage.source == "main_turn_fallback"
        assert managed_unknown.context_usage.used_tokens == 12_500
        assert managed_unknown.context_usage.max_tokens is None
        assert managed_unknown.context_usage.percentage is None
        await service.session_manager.close_session(sid_unknown)

        await service.send_or_create("demo", "known model", model_provided=True, model="catalog-ctx-model")
        managed_known = service.session_manager.sessions[sid_known]
        await _wait_until(lambda: managed_known.status == "completed" and client_known.context_usage_calls >= 1)

        assert managed_known.context_usage is not None
        assert managed_known.context_usage.source == "main_turn_fallback"
        assert managed_known.context_usage.used_tokens == 50_000
        assert managed_known.context_usage.max_tokens == 200_000
        assert managed_known.context_usage.percentage == 25.0

        await service.shutdown()


class TestContextUsageClearOnSwitchResetAndBranch:
    async def test_clears_old_numerator_on_model_switch_credential_switch_reset_and_branch(
        self,
        tmp_path,
        db_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        context_catalog,
    ):
        service, _ = await _setup_service(tmp_path, db_factory, monkeypatch)
        cred_a = await _create_credential(db_factory, display_name="GW A", model="catalog-ctx-model", activate=True)
        cred_b = await _create_credential(db_factory, display_name="GW B", model="alt-ctx-model", activate=False)

        sid = "66666666-6666-4666-8666-666666666666"
        first_client = FakeSDKClient(
            frames=[
                system_frame("init", session_id=sid),
                _make_assistant_usage_frame(sid, "m1", "catalog-ctx-model", input_tokens=40_000),
                result_frame(session_id=sid, model_usage={}),
                _idle_frame(sid),
            ],
            context_usage={
                "totalTokens": 40_000,
                "maxTokens": 200_000,
                "percentage": 20.0,
                "model": "catalog-ctx-model",
            },
        )
        reconnected_client = FakeSDKClient(frames=[])
        clients = iter([first_client, reconnected_client])
        use_sdk_client(monkeypatch, lambda options: next(clients))

        await service.send_or_create("demo", "first turn")
        managed = service.session_manager.sessions[sid]
        await _wait_until(
            lambda: (
                managed.status == "completed"
                and managed.context_usage is not None
                and managed.context_usage.source == "sdk_context_usage"
            )
        )

        hot_res = await service.update_session_config("demo", sid, model_provided=True, model="alt-ctx-model")
        assert hot_res["switch_mode"] == "hot"
        assert hot_res["session"]["context_usage"] is None
        assert managed.context_usage is None
        reloaded = await service.get_session(sid)
        assert reloaded is not None
        assert reloaded.context_usage is None

        first_client.push_frame(_make_assistant_usage_frame(sid, "m2", "alt-ctx-model", input_tokens=60_000))
        await _wait_until(lambda: managed.context_usage is not None and managed.context_usage.used_tokens == 60_000)

        first_client.push_frame(_conversation_reset_frame(sid))
        await _wait_until(lambda: managed.context_usage is None)
        reloaded_after_reset = await service.get_session(sid)
        assert reloaded_after_reset is not None
        assert reloaded_after_reset.context_usage is None

        first_client._context_usage = None
        first_client.push_frame(_make_assistant_usage_frame(sid, "m3", "alt-ctx-model", input_tokens=70_000))
        first_client.push_frame(result_frame(session_id=sid, modelUsage={}))
        first_client.push_frame(_idle_frame(sid))
        await _wait_until(
            lambda: (
                managed.status == "completed"
                and managed.context_usage is not None
                and managed.context_usage.used_tokens == 70_000
            )
        )

        cred_switch_res = await service.update_session_config(
            "demo",
            sid,
            credential_id_provided=True,
            credential_id=cred_b,
        )
        assert cred_switch_res["switch_mode"] == "reconnect"
        assert cred_switch_res["session"]["context_usage"] is None
        assert service.session_manager.sessions[sid].context_usage is None

        await service.meta_store.update_context_usage(
            sid,
            ContextUsageSnapshot(
                source="sdk_context_usage",
                model="alt-ctx-model",
                used_tokens=88_000,
                max_tokens=1_000_000,
                percentage=8.8,
            ),
        )
        branched_id = "77777777-7777-4777-8777-777777777777"
        branched_meta = await service.meta_store.create(
            "demo",
            branched_id,
            fork_parent_session_id=sid,
            fork_anchor_uuid="anchor-1",
            credential_id=cred_a,
            model="alt-ctx-model",
        )
        assert branched_meta.context_usage is None
        fetched_branch = await service.get_session(branched_id)
        assert fetched_branch is not None
        assert fetched_branch.credential_id == cred_a
        assert fetched_branch.model == "alt-ctx-model"
        assert fetched_branch.context_usage is None

        await service.shutdown()
