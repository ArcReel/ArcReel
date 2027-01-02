"""Unit tests for AuthProbeCache, single-flight dedup, invalidation, and lightweight driver probes."""

import asyncio
import json
import sys

import pytest

from server.agent_runtime.auth_probe_cache import (
    AuthProbeCache,
    AuthProbeKey,
    get_driver_account_limits,
    invalidate_driver_auth_probe,
    probe_driver_auth,
    record_driver_account_ref,
)
from server.agent_runtime.driver import AccountLimitWindow, DriverRegistry, EngineAuthProbe, EngineConnectionError
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.agent_runtime.drivers.codex import CodexDriver
from server.agent_runtime.fake_driver import FakeEngineDriver
from tests.unit.server.agent_runtime.cli_process_support import oauth_cli_process, stub_cli_spawn


class _ManualClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def test_auth_probe_cache_ttl_and_copy_isolation() -> None:
    clock = _ManualClock()
    cache = AuthProbeCache(ttl_seconds=45.0, clock=clock)
    driver = FakeEngineDriver(engine_kind="codex")
    key = AuthProbeKey.build(engine_kind="codex", driver=driver, cli_path="/bin/codex", state_dir=None)
    calls = 0

    async def fetch() -> EngineAuthProbe:
        nonlocal calls
        calls += 1
        return EngineAuthProbe(
            engine_kind="codex",
            cli_installed=True,
            cli_path="/bin/codex",
            cli_version="1.0.0",
            logged_in=True,
            account_ref=f"acct-{calls}",
            account_label="creator@example.com",
            limits=[AccountLimitWindow(window_id="5h", label="5h", utilization_percent=12.0, status="ok")],
        )

    first = await cache.get_or_probe(key, fetch)
    assert first.account_ref == "acct-1"
    assert calls == 1

    # Mutating caller copy must not pollute cached entry.
    first.limits.clear()
    clock.advance(44.9)
    second = await cache.get_or_probe(key, fetch)
    assert second.account_ref == "acct-1"
    assert len(second.limits) == 1
    assert calls == 1

    # Advancing past TTL forces a fresh probe.
    clock.advance(0.2)
    third = await cache.get_or_probe(key, fetch)
    assert third.account_ref == "acct-2"
    assert calls == 2


async def test_auth_probe_cache_single_flight_and_cancellation() -> None:
    cache = AuthProbeCache(ttl_seconds=45.0)
    driver = FakeEngineDriver(engine_kind="claude_code")
    key = AuthProbeKey.build(engine_kind="claude_code", driver=driver)
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def slow_fetch() -> EngineAuthProbe:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return EngineAuthProbe(
            engine_kind="claude_code",
            cli_installed=True,
            logged_in=True,
            account_ref="acct-shared",
        )

    # Five concurrent callers share one underlying probe.
    tasks = [asyncio.create_task(cache.get_or_probe(key, slow_fetch)) for _ in range(5)]
    await started.wait()
    # Cancelling one waiter does not cancel the shared probe for the remaining waiters.
    tasks[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await tasks[0]
    release.set()
    results = await asyncio.gather(*tasks[1:])
    assert calls == 1
    assert [r.account_ref for r in results] == ["acct-shared"] * 4

    # Cancelling the ONLY waiter cancels the underlying probe immediately.
    cache.invalidate("claude_code")
    only_started = asyncio.Event()
    only_cancelled = asyncio.Event()

    async def cancellable_fetch() -> EngineAuthProbe:
        only_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            only_cancelled.set()
            raise
        raise AssertionError("unreachable")

    lone = asyncio.create_task(cache.get_or_probe(key, cancellable_fetch))
    await only_started.wait()
    lone.cancel()
    with pytest.raises(asyncio.CancelledError):
        await lone
    assert only_cancelled.is_set()


async def test_auth_probe_cache_never_caches_unauthenticated_or_errors() -> None:
    cache = AuthProbeCache(ttl_seconds=45.0)
    driver = FakeEngineDriver(engine_kind="codex")
    key = AuthProbeKey.build(engine_kind="codex", driver=driver)
    mode = "error"
    calls = 0

    async def fetch() -> EngineAuthProbe:
        nonlocal calls
        calls += 1
        if mode == "error":
            raise EngineConnectionError("temporary outage")
        if mode == "logged_out":
            return EngineAuthProbe(engine_kind="codex", cli_installed=True, logged_in=False)
        return EngineAuthProbe(engine_kind="codex", cli_installed=True, logged_in=True, account_ref="acct-ok")

    with pytest.raises(EngineConnectionError):
        await cache.get_or_probe(key, fetch)
    assert calls == 1

    mode = "logged_out"
    res = await cache.get_or_probe(key, fetch)
    assert not res.logged_in
    assert calls == 2

    # Unauthenticated result was not cached; recovery works immediately.
    mode = "ok"
    res = await cache.get_or_probe(key, fetch)
    assert res.logged_in
    assert res.account_ref == "acct-ok"
    assert calls == 3

    # Fresh probe returning logged_out evicts the previously cached entry.
    mode = "logged_out"
    res = await cache.get_or_probe(key, fetch, fresh=True)
    assert not res.logged_in
    assert calls == 4

    mode = "ok"
    res = await cache.get_or_probe(key, fetch)
    assert res.logged_in
    assert res.account_ref == "acct-ok"
    assert calls == 5


async def test_auth_probe_cache_invalidation_prevents_inflight_poisoning() -> None:
    cache = AuthProbeCache(ttl_seconds=45.0)
    driver = FakeEngineDriver(engine_kind="codex")
    key = AuthProbeKey.build(engine_kind="codex", driver=driver)
    started = asyncio.Event()
    release = asyncio.Event()
    account = "stale-account"
    calls = 0

    async def fetch() -> EngineAuthProbe:
        nonlocal calls
        calls += 1
        captured = account
        if calls == 1:
            started.set()
            await release.wait()
        return EngineAuthProbe(engine_kind="codex", cli_installed=True, logged_in=True, account_ref=captured)

    first_task = asyncio.create_task(cache.get_or_probe(key, fetch))
    await started.wait()

    # Invalidate while the stale probe is still in flight (e.g. OAuth login completed).
    account = "fresh-account"
    cache.invalidate("codex")
    release.set()
    assert (await first_task).account_ref == "stale-account"

    # Cache must NOT have been poisoned by the pre-invalidation probe.
    second = await cache.get_or_probe(key, fetch)
    assert second.account_ref == "fresh-account"
    assert calls == 2


async def test_auth_probe_cache_detail_levels_and_record_live_account_ref() -> None:
    clock = _ManualClock()
    cache = AuthProbeCache(ttl_seconds=45.0, clock=clock)
    driver = FakeEngineDriver(engine_kind="codex")
    key = AuthProbeKey.build(engine_kind="codex", driver=driver)
    calls = 0

    # Seeding from handle.start() satisfies lightweight account_ref checks only.
    cache.record_live_account_ref(key, account_ref="acct-live")

    async def full_fetch() -> EngineAuthProbe:
        nonlocal calls
        calls += 1
        return EngineAuthProbe(
            engine_kind="codex",
            cli_installed=True,
            cli_version="0.99.0",
            logged_in=True,
            account_ref="acct-live",
            account_label="live@example.com",
            limits=[AccountLimitWindow(window_id="5h", label="5h", utilization_percent=5.0, status="ok")],
        )

    light = await cache.get_or_probe(
        key,
        full_fetch,
        require_metadata=False,
        require_rate_limits=False,
        require_version=False,
    )
    assert light.account_ref == "acct-live"
    assert calls == 0

    # Metadata / rate-limit callers upgrade cleanly rather than reading synthetic empty metadata.
    full = await cache.get_or_probe(
        key,
        full_fetch,
        require_metadata=True,
        require_rate_limits=True,
        require_version=True,
    )
    assert full.account_label == "live@example.com"
    assert len(full.limits) == 1
    assert calls == 1

    # Recording the same live account_ref refreshes TTL without discarding cached metadata/limits.
    clock.advance(40.0)
    cache.record_live_account_ref(key, account_ref="acct-live")
    clock.advance(40.0)
    still_full = await cache.get_or_probe(
        key,
        full_fetch,
        require_metadata=True,
        require_rate_limits=True,
        require_version=True,
    )
    assert still_full.account_label == "live@example.com"
    assert calls == 1

    # Recording a DIFFERENT live account_ref replaces the entry immediately.
    cache.record_live_account_ref(key, account_ref="acct-switched")
    switched = await cache.get_or_probe(
        key,
        full_fetch,
        require_metadata=False,
        require_rate_limits=False,
        require_version=False,
    )
    assert switched.account_ref == "acct-switched"
    assert calls == 1


async def test_registry_isolation_and_register_invalidation() -> None:
    d1 = FakeEngineDriver(engine_kind="claude_code", current_account_ref="acct-1")
    d2 = FakeEngineDriver(engine_kind="claude_code", current_account_ref="acct-2")
    reg1 = DriverRegistry({"claude_code": d1})
    reg2 = DriverRegistry({"claude_code": d2})

    p1 = await probe_driver_auth(reg1, d1)
    p2 = await probe_driver_auth(reg2, d2)
    assert p1.account_ref == "acct-1"
    assert p2.account_ref == "acct-2"

    # Replacing driver on reg1 invalidates reg1's cache without touching reg2.
    d1_new = FakeEngineDriver(engine_kind="claude_code", current_account_ref="acct-1-new")
    reg1.register(d1_new)
    assert (await probe_driver_auth(reg1, d1_new)).account_ref == "acct-1-new"
    assert (await probe_driver_auth(reg2, d2)).account_ref == "acct-2"

    record_driver_account_ref(reg1, d1_new, account_ref="acct-1-live")
    assert (await probe_driver_auth(reg1, d1_new)).account_ref == "acct-1-live"
    invalidate_driver_auth_probe(reg1, "claude_code")
    assert (await probe_driver_auth(reg1, d1_new)).account_ref == "acct-1-new"


async def test_claude_code_lightweight_probe_skips_version_subprocess(monkeypatch) -> None:
    invocations: list[tuple[str, ...]] = []

    async def fake_spawn(cli: str, *args: str, **kwargs):
        invocations.append(args)
        return oauth_cli_process(args, email="creator@example.test")

    stub_cli_spawn(monkeypatch, fake_spawn)
    driver = ClaudeCodeDriver(default_cli_path=sys.executable)
    registry = DriverRegistry({"claude_code": driver})

    # Lightweight account_ref probe skips --version, running only `auth status --json`.
    probe = await probe_driver_auth(
        registry,
        driver,
        cli_path=sys.executable,
        require_metadata=False,
        require_rate_limits=False,
        require_version=False,
    )
    assert probe.logged_in is True
    assert probe.account_ref
    assert invocations == [("auth", "status", "--json")]

    # Second lightweight probe hits cache with zero subprocesses.
    probe2 = await probe_driver_auth(
        registry,
        driver,
        cli_path=sys.executable,
        require_metadata=False,
        require_rate_limits=False,
        require_version=False,
    )
    assert probe2.account_ref == probe.account_ref
    assert len(invocations) == 1

    # Fresh full probe runs both --version and auth status.
    full = await probe_driver_auth(
        registry,
        driver,
        cli_path=sys.executable,
        fresh=True,
        require_metadata=True,
        require_rate_limits=True,
        require_version=True,
    )
    assert full.cli_version
    assert invocations[1:] == [("--version",), ("auth", "status", "--json")]


async def test_codex_lightweight_probe_skips_version_and_rate_limits_and_upgrades_for_limits(monkeypatch) -> None:
    from server.agent_runtime.drivers import codex as codex_mod

    version_calls = 0
    rpc_calls: list[bool] = []

    async def fake_version(*args, **kwargs) -> str:
        nonlocal version_calls
        version_calls += 1
        return "codex-cli 0.99.0"

    async def fake_rpc(
        cli_path: str, *, env: dict[str, str], deadline_seconds: float = 15.0, include_rate_limits: bool = True
    ):
        del cli_path, env, deadline_seconds
        rpc_calls.append(include_rate_limits)
        acct_res = {"account": {"type": "chatgpt", "email": "creator@example.com", "planType": "plus"}}
        limits_res = (
            {"rateLimits": {"primary": {"usedPercent": 20, "windowDurationMins": 300}}} if include_rate_limits else {}
        )
        return acct_res, limits_res, "/tmp/codex-home", (True if include_rate_limits else None)

    monkeypatch.setattr(codex_mod, "probe_cli_version", fake_version)
    monkeypatch.setattr(codex_mod, "_run_codex_rpc_probe", fake_rpc)

    driver = CodexDriver(default_cli_path=sys.executable)
    registry = DriverRegistry({"codex": driver})

    # Lightweight probe skips both --version and account/rateLimits/read.
    light = await probe_driver_auth(
        registry,
        driver,
        cli_path=sys.executable,
        require_metadata=False,
        require_rate_limits=False,
        require_version=False,
    )
    assert light.logged_in is True
    assert light.account_ref is not None
    assert light.account_ref.startswith("chatgpt:")
    assert version_calls == 0
    assert rpc_calls == [False]

    # Calling get_driver_account_limits upgrades to include_rate_limits=True (still skipping --version).
    windows = await get_driver_account_limits(registry, driver, cli_path=sys.executable)
    assert len(windows) == 1
    assert windows[0].account_ref == light.account_ref
    assert version_calls == 0
    assert rpc_calls == [False, True]

    # Repeated get_driver_account_limits hits driver._limits_cache with zero extra probes.
    windows2 = await get_driver_account_limits(registry, driver, account_ref=light.account_ref, cli_path=sys.executable)
    assert len(windows2) == 1
    assert rpc_calls == [False, True]

    # Explicit full probe runs both --version and rateLimits/read.
    full = await probe_driver_auth(
        registry,
        driver,
        cli_path=sys.executable,
        fresh=True,
        require_metadata=True,
        require_rate_limits=True,
        require_version=True,
    )
    assert full.cli_version == "codex-cli 0.99.0"
    assert full.supports_image_generation is True
    assert version_calls == 1
    assert rpc_calls == [False, True, True]
    assert json.loads(full.model_dump_json())["logged_in"] is True


async def test_concurrent_limits_and_session_probe_share_single_flight(monkeypatch) -> None:
    from server.agent_runtime.drivers import codex as codex_mod

    started = asyncio.Event()
    release = asyncio.Event()
    rpc_calls = 0

    async def slow_rpc(
        cli_path: str, *, env: dict[str, str], deadline_seconds: float = 15.0, include_rate_limits: bool = True
    ):
        nonlocal rpc_calls
        del cli_path, env, deadline_seconds
        rpc_calls += 1
        started.set()
        await release.wait()
        acct_res = {"account": {"type": "chatgpt", "email": "shared@example.com", "planType": "plus"}}
        limits_res = (
            {"rateLimits": {"primary": {"usedPercent": 42, "windowDurationMins": 300}}} if include_rate_limits else {}
        )
        return acct_res, limits_res, "/tmp/codex-home", True

    monkeypatch.setattr(codex_mod, "_run_codex_rpc_probe", slow_rpc)

    driver = CodexDriver(default_cli_path=sys.executable)
    registry = DriverRegistry({"codex": driver})

    # Start /limits (requires rate limits), then a concurrent session open probe joins the same flight.
    limits_task = asyncio.create_task(get_driver_account_limits(registry, driver, cli_path=sys.executable))
    await started.wait()
    session_probe_task = asyncio.create_task(
        probe_driver_auth(
            registry,
            driver,
            cli_path=sys.executable,
            require_metadata=False,
            require_rate_limits=False,
            require_version=False,
        )
    )
    await asyncio.sleep(0)
    release.set()

    windows, session_probe = await asyncio.gather(limits_task, session_probe_task)
    assert rpc_calls == 1
    assert len(windows) == 1
    assert windows[0].utilization_percent == 42.0
    assert session_probe.account_ref is not None
    assert session_probe.account_ref.startswith("chatgpt:")
    assert windows[0].account_ref == session_probe.account_ref
