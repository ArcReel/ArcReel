"""Short-TTL, single-flight cache for OAuth/CLI authentication probes."""

import asyncio
import contextlib
import inspect
import os
import time
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from server.agent_runtime.driver import (
    AccountLimitWindow,
    AgentEngineDriver,
    DriverRegistry,
    EngineAuthProbe,
)

DEFAULT_AUTH_PROBE_TTL_SECONDS = 45.0
_MAX_CACHE_ENTRIES = 64


def normalize_probe_path(path: str | None) -> str:
    """Normalize a CLI path or state directory string without filesystem I/O."""
    cleaned = (path or "").strip()
    if not cleaned:
        return ""
    return os.path.normpath(os.path.expanduser(cleaned))


@dataclass(frozen=True, slots=True)
class AuthProbeKey:
    engine_kind: str
    driver_id: int
    cli_path: str
    state_dir: str
    cli_args: tuple[str, ...] = ()

    @classmethod
    def build(
        cls,
        *,
        engine_kind: str,
        driver: object,
        cli_path: str | None = None,
        state_dir: str | None = None,
        cli_args: Sequence[str] | None = None,
    ) -> AuthProbeKey:
        return cls(
            engine_kind=engine_kind,
            driver_id=id(driver),
            cli_path=normalize_probe_path(cli_path),
            state_dir=normalize_probe_path(state_dir),
            cli_args=tuple(cli_args) if cli_args is not None else (),
        )


@dataclass(frozen=True, slots=True)
class _CachedAuthProbe:
    probe: EngineAuthProbe
    expires_at: float
    includes_metadata: bool
    includes_rate_limits: bool
    includes_version: bool


@dataclass(slots=True)
class _InFlightProbe:
    task: asyncio.Task[EngineAuthProbe]
    includes_metadata: bool
    includes_rate_limits: bool
    includes_version: bool
    generation: int
    waiters: int = 0


def _copy_probe(probe: EngineAuthProbe) -> EngineAuthProbe:
    return probe.model_copy(
        update={
            "limits": list(probe.limits),
            "available_models": list(probe.available_models),
        }
    )


def _consume_unretrieved_exception(task: asyncio.Task[EngineAuthProbe]) -> None:
    if not task.cancelled():
        task.exception()


class AuthProbeCache:
    """Instance-scoped short-TTL auth probe cache with single-flight deduplication."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_AUTH_PROBE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = max(0.0, ttl_seconds)
        self._clock = clock
        self._entries: OrderedDict[AuthProbeKey, _CachedAuthProbe] = OrderedDict()
        self._in_flight: dict[AuthProbeKey, list[_InFlightProbe]] = {}
        self._generation: Counter[str] = Counter()

    def _evict_overflow(self) -> None:
        while len(self._entries) > _MAX_CACHE_ENTRIES:
            self._entries.popitem(last=False)

    def _detach_flight(self, key: AuthProbeKey, flight: _InFlightProbe) -> None:
        flights = self._in_flight.get(key)
        if flights is None:
            return
        with contextlib.suppress(ValueError):
            flights.remove(flight)
        if not flights:
            self._in_flight.pop(key, None)

    def _store_if_eligible(
        self,
        key: AuthProbeKey,
        probe: EngineAuthProbe,
        *,
        generation: int,
        includes_metadata: bool,
        includes_rate_limits: bool,
        includes_version: bool,
    ) -> None:
        if generation != self._generation[key.engine_kind]:
            return
        if not probe.logged_in:
            # Never cache unauthenticated or failed probes; drop any stale cached entry.
            self._entries.pop(key, None)
            return
        if self._ttl_seconds <= 0:
            return
        self._entries[key] = _CachedAuthProbe(
            probe=_copy_probe(probe),
            expires_at=self._clock() + self._ttl_seconds,
            includes_metadata=includes_metadata,
            includes_rate_limits=includes_rate_limits,
            includes_version=includes_version,
        )
        self._entries.move_to_end(key)
        self._evict_overflow()

    async def get_or_probe(
        self,
        key: AuthProbeKey,
        fetcher: Callable[[], Awaitable[EngineAuthProbe]],
        *,
        fresh: bool = False,
        require_metadata: bool = False,
        require_rate_limits: bool = False,
        require_version: bool = False,
        includes_metadata: bool = True,
        includes_rate_limits: bool = True,
        includes_version: bool = True,
    ) -> EngineAuthProbe:
        if fresh:
            generation = self._generation[key.engine_kind]
            try:
                probe = await fetcher()
            except BaseException:
                if generation == self._generation[key.engine_kind]:
                    self._entries.pop(key, None)
                raise
            self._store_if_eligible(
                key,
                probe,
                generation=generation,
                includes_metadata=includes_metadata,
                includes_rate_limits=includes_rate_limits,
                includes_version=includes_version,
            )
            return _copy_probe(probe)

        entry = self._entries.get(key)
        if entry is not None:
            if self._clock() >= entry.expires_at:
                self._entries.pop(key, None)
            elif (
                (not require_metadata or entry.includes_metadata)
                and (not require_rate_limits or entry.includes_rate_limits)
                and (not require_version or entry.includes_version)
            ):
                self._entries.move_to_end(key)
                return _copy_probe(entry.probe)

        current_gen = self._generation[key.engine_kind]
        flight: _InFlightProbe | None = None
        for existing in self._in_flight.get(key, ()):
            if (
                not existing.task.done()
                and existing.generation == current_gen
                and (not require_metadata or existing.includes_metadata)
                and (not require_rate_limits or existing.includes_rate_limits)
                and (not require_version or existing.includes_version)
            ):
                flight = existing
                break

        if flight is None:
            # Bind the slot before starting the task so the finally block can always detach it.
            flight_holder: list[_InFlightProbe] = []

            async def _run() -> EngineAuthProbe:
                try:
                    probe = await fetcher()
                finally:
                    if flight_holder:
                        self._detach_flight(key, flight_holder[0])
                self._store_if_eligible(
                    key,
                    probe,
                    generation=current_gen,
                    includes_metadata=includes_metadata,
                    includes_rate_limits=includes_rate_limits,
                    includes_version=includes_version,
                )
                return probe

            task = asyncio.create_task(_run(), name=f"auth-probe-{key.engine_kind}")
            task.add_done_callback(_consume_unretrieved_exception)
            flight = _InFlightProbe(
                task=task,
                includes_metadata=includes_metadata,
                includes_rate_limits=includes_rate_limits,
                includes_version=includes_version,
                generation=current_gen,
            )
            flight_holder.append(flight)
            self._in_flight.setdefault(key, []).append(flight)

        flight.waiters += 1
        try:
            probe = await asyncio.shield(flight.task)
            return _copy_probe(probe)
        finally:
            flight.waiters -= 1
            if flight.waiters == 0 and not flight.task.done():
                self._detach_flight(key, flight)
                flight.task.cancel()
                with contextlib.suppress(BaseException):
                    await asyncio.gather(flight.task, return_exceptions=True)

    def record_live_account_ref(
        self,
        key: AuthProbeKey,
        *,
        account_ref: str,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> None:
        """Seed or refresh the cache with a verified account_ref observed from a live session handle."""
        if not account_ref or self._ttl_seconds <= 0:
            return
        now = self._clock()
        entry = self._entries.get(key)
        if entry is not None and now < entry.expires_at and entry.probe.account_ref == account_ref:
            self._entries[key] = _CachedAuthProbe(
                probe=entry.probe,
                expires_at=now + self._ttl_seconds,
                includes_metadata=entry.includes_metadata,
                includes_rate_limits=entry.includes_rate_limits,
                includes_version=entry.includes_version,
            )
            self._entries.move_to_end(key)
            return

        self._entries[key] = _CachedAuthProbe(
            probe=EngineAuthProbe(
                engine_kind=key.engine_kind,
                cli_installed=True,
                cli_path=cli_path,
                logged_in=True,
                account_ref=account_ref,
                state_dir=state_dir,
            ),
            expires_at=now + self._ttl_seconds,
            includes_metadata=False,
            includes_rate_limits=False,
            includes_version=False,
        )
        self._entries.move_to_end(key)
        self._evict_overflow()

    def invalidate(self, engine_kind: str | None = None) -> None:
        """Invalidate cached probes and detach in-flight probes for an engine or all engines."""
        if engine_kind is None:
            engines = {k.engine_kind for k in self._entries} | {k.engine_kind for k in self._in_flight}
            engines |= set(self._generation)
            for ek in engines:
                self._generation[ek] += 1
            self._entries.clear()
            self._in_flight.clear()
            return

        self._generation[engine_kind] += 1
        for key in [k for k in self._entries if k.engine_kind == engine_kind]:
            self._entries.pop(key, None)
        for key in [k for k in self._in_flight if k.engine_kind == engine_kind]:
            self._in_flight.pop(key, None)


def _supports_named_probe_kwarg(driver: AgentEngineDriver, kwarg: str) -> bool:
    if "probe_auth" in getattr(driver, "__dict__", {}):
        return False
    return kwarg in inspect.signature(type(driver).probe_auth).parameters


async def probe_driver_auth(
    registry: DriverRegistry,
    driver: AgentEngineDriver,
    *,
    cli_path: str | None = None,
    state_dir: str | None = None,
    cli_args: Sequence[str] | None = None,
    fresh: bool = False,
    require_metadata: bool = False,
    require_rate_limits: bool = False,
    require_version: bool = False,
) -> EngineAuthProbe:
    """Run ``driver.probe_auth`` through ``registry.auth_probe_cache`` with TTL and single-flight dedup."""
    key = AuthProbeKey.build(
        engine_kind=driver.engine_kind,
        driver=driver,
        cli_path=cli_path,
        state_dir=state_dir,
        cli_args=cli_args,
    )
    supports_rate_limits = _supports_named_probe_kwarg(driver, "include_rate_limits")
    supports_version = _supports_named_probe_kwarg(driver, "include_version")
    supports_cli_args = cli_args is not None and _supports_named_probe_kwarg(driver, "cli_args")

    fetch_rate_limits = fresh or require_rate_limits or not supports_rate_limits
    fetch_version = fresh or require_version or not supports_version

    async def _fetch() -> EngineAuthProbe:
        kwargs: dict[str, Any] = {
            "cli_path": cli_path,
            "state_dir": state_dir,
        }
        if supports_cli_args:
            kwargs["cli_args"] = cli_args
        if supports_rate_limits:
            kwargs["include_rate_limits"] = fetch_rate_limits
        if supports_version:
            kwargs["include_version"] = fetch_version
        return await driver.probe_auth(**kwargs)

    return await registry.auth_probe_cache.get_or_probe(
        key,
        _fetch,
        fresh=fresh,
        require_metadata=require_metadata,
        require_rate_limits=require_rate_limits,
        require_version=require_version,
        includes_metadata=True,
        includes_rate_limits=fetch_rate_limits,
        includes_version=fetch_version,
    )


def record_driver_account_ref(
    registry: DriverRegistry,
    driver: AgentEngineDriver,
    *,
    account_ref: str | None,
    cli_path: str | None = None,
    state_dir: str | None = None,
) -> None:
    """Refresh the registry's auth probe cache after a live session handle confirms ``account_ref``."""
    if not account_ref:
        return
    key = AuthProbeKey.build(
        engine_kind=driver.engine_kind,
        driver=driver,
        cli_path=cli_path,
        state_dir=state_dir,
    )
    registry.auth_probe_cache.record_live_account_ref(
        key,
        account_ref=account_ref,
        cli_path=cli_path,
        state_dir=state_dir,
    )


def invalidate_driver_auth_probe(registry: DriverRegistry, engine_kind: str | None = None) -> None:
    """Invalidate cached auth probes on ``registry`` for ``engine_kind`` (or all engines)."""
    registry.invalidate_auth_probe(engine_kind)


async def get_driver_account_limits(
    registry: DriverRegistry,
    driver: AgentEngineDriver,
    *,
    account_ref: str | None = None,
    cli_path: str | None = None,
    state_dir: str | None = None,
) -> list[AccountLimitWindow]:
    """Fetch account limits while sharing the registry's single-flight/TTL probe cache."""
    if "get_account_limits" not in getattr(driver, "__dict__", {}):
        from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
        from server.agent_runtime.drivers.codex import CodexDriver

        if isinstance(driver, CodexDriver) and type(driver).get_account_limits is CodexDriver.get_account_limits:
            if account_ref is None or account_ref not in driver._limits_cache:
                probe = await probe_driver_auth(
                    registry,
                    driver,
                    cli_path=cli_path,
                    state_dir=state_dir,
                    require_metadata=False,
                    require_rate_limits=True,
                    require_version=False,
                )
                if account_ref is None:
                    account_ref = probe.account_ref
            if not account_ref:
                return []
            return [
                window.model_copy(update={"account_ref": account_ref})
                for window in driver._limits_cache.get(account_ref, [])
            ]

        if (
            isinstance(driver, ClaudeCodeDriver)
            and type(driver).get_account_limits is ClaudeCodeDriver.get_account_limits
        ):
            if account_ref is None:
                probe = await probe_driver_auth(
                    registry,
                    driver,
                    cli_path=cli_path,
                    state_dir=state_dir,
                    require_metadata=False,
                    require_rate_limits=False,
                    require_version=False,
                )
                account_ref = probe.account_ref
            if not account_ref:
                return []
            return [
                window.model_copy(update={"account_ref": account_ref})
                for window in driver._limits_cache.get(account_ref, [])
            ]

    return await driver.get_account_limits(
        account_ref=account_ref,
        cli_path=cli_path,
        state_dir=state_dir,
    )


__all__ = [
    "DEFAULT_AUTH_PROBE_TTL_SECONDS",
    "AuthProbeCache",
    "AuthProbeKey",
    "get_driver_account_limits",
    "invalidate_driver_auth_probe",
    "normalize_probe_path",
    "probe_driver_auth",
    "record_driver_account_ref",
]
