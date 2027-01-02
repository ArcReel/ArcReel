"""Bounded, best-effort product usage and diagnostics reporting."""

import asyncio
import locale
import math
import os
import platform
import re
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from lib.app_version import app_version
from lib.catalog import query
from lib.infra.httpx_shared import get_http_client
from lib.telemetry.config import (
    INSTANCE_HEADER,
    detect_runtime_mode,
    is_telemetry_enabled,
    official_service_url,
)

type ProjectSource = Literal["webui", "agent", "mcp", "session_mcp", "unknown"]
type EventName = Literal[
    "instance_started",
    "onboarding_closed",
    "onboarding_exposed",
    "onboarding_step_started",
    "onboarding_step_completed",
    "onboarding_sample_opened",
    "provider_configured",
    "external_link_opened",
    "provider_tested",
    "project_created",
    "batch_submitted",
    "task_finished",
    "usage_rollup",
    "agent_turn_finished",
    "mcp_tool_rollup",
    "rework_performed",
    "timeline_created",
    "delivery_blocked",
    "delivery_completed",
    "media_evaluation",
]
type Snapshot = Callable[[], Awaitable[dict[str, object]]]
_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")
_RESOLUTION = re.compile(r"[A-Za-z0-9._*-]{1,24}")
_TOTALS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "duration_seconds",
    "cost_amount",
    "api_equivalent_cost",
)


def _properties(values: Mapping[str, object]) -> dict[str, object]:
    result = {}
    for key, value in values.items():
        if not _KEY.fullmatch(key):
            continue
        if isinstance(value, str):
            result[key] = value[:128]
        elif isinstance(value, list):
            result[key] = [item[:128] for item in value[:20] if isinstance(item, str)]
        elif value is None or isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)):
            result[key] = value
    return result


_LOCALE_TAG = re.compile(r"[A-Za-z]{2,3}(?:[_-][A-Za-z0-9]{2,8}){0,2}")
_GENERIC_LOCALES = frozenset({"c", "posix", "utf-8", "utf8"})

type FaultOrigin = Literal[
    "upstream_provider",
    "user_environment",
    "agent_contract",
    "arcreel_bug",
    "unknown",
]


def _clean_locale_tag(raw: str | None) -> str | None:
    if not raw:
        return None
    token = raw.strip().split(".", 1)[0].split("@", 1)[0].strip()
    if not token or token.lower() in _GENERIC_LOCALES:
        return None
    return token if _LOCALE_TAG.fullmatch(token) else None


def _detect_locale(env: Mapping[str, str] | None = None) -> str:
    with suppress(Exception):
        if current := _clean_locale_tag(locale.getlocale()[0]):
            return current
    source = os.environ if env is None else env
    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if candidate := _clean_locale_tag(source.get(key)):
            return candidate
    return "unknown"


def _base_properties() -> dict[str, object]:
    query.catalog_data()
    return {
        "app_version": app_version(),
        "runtime_mode": detect_runtime_mode(),
        "os": sys.platform,
        "arch": platform.machine().lower(),
        "locale": _detect_locale(),
    }


@dataclass(frozen=True, slots=True)
class FailureFacts:
    failure_code: str = "unknown"
    failure_stage: str = "unknown"
    failure_category: str = "unknown"
    http_status: int | None = None
    node_type: str | None = None
    exception_type: str | None = None
    failure_origin: FaultOrigin = "unknown"

    def properties(self) -> dict[str, object]:
        return asdict(self)


class _WindowedAggregator[K]:
    def __init__(self) -> None:
        self._groups: dict[K, dict[str, Any]] = {}
        self.deadline = time.monotonic() + 300

    def drain(self, *, force: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not force and now < self.deadline:
            return []
        self.deadline = now + 300
        groups, self._groups = self._groups, {}
        return list(groups.values())


class UsageAggregator(_WindowedAggregator[tuple]):
    def add(self, **usage: Any) -> None:
        dimensions = {k: v for k, v in usage.items() if k not in _TOTALS}
        key = tuple(sorted(dimensions.items()))
        if key not in self._groups and len(self._groups) == 500:
            return
        group = self._groups.setdefault(key, dict(dimensions, call_count=0))
        group["call_count"] += 1
        for field in _TOTALS:
            if (amount := usage.get(field)) is not None:
                group[field] = (group.get(field) or 0) + amount
            else:
                group.setdefault(field, None)


class McpToolAggregator(_WindowedAggregator[tuple[str, str, str, bool, str | None, str | None]]):
    def add(
        self,
        *,
        source: str,
        client_name: str,
        tool_name: str,
        ok: bool,
        error_code: str | None,
        error_detail: str | None = None,
        duration_ms: int,
    ) -> None:
        key = (source, client_name, tool_name, ok, error_code, error_detail)
        if key not in self._groups and len(self._groups) == 200:
            return
        group = self._groups.setdefault(
            key,
            {
                "source": source,
                "client_name": client_name,
                "tool_name": tool_name,
                "ok": ok,
                "error_code": error_code,
                **({"error_detail": error_detail} if error_detail is not None else {}),
                "call_count": 0,
                "duration_ms_sum": 0,
            },
        )
        group["call_count"] += 1
        group["duration_ms_sum"] += max(0, duration_ms)


class TelemetryClient:
    def __init__(self) -> None:
        self._enabled = is_telemetry_enabled()
        self._instance_id = str(uuid4())
        self._base: dict[str, object] = {}
        self._queue: deque[dict[str, Any]] = deque(maxlen=500)
        self._usage = UsageAggregator()
        self._mcp = McpToolAggregator()
        self._refresh = False
        self._stopping = False
        self._backoff_until = 0.0
        self._flush_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._worker: asyncio.Task[None] | None = None
        self.hosts: dict[str, str] = {}
        self.endpoints: dict[tuple[str, str], tuple[str, str | None, bool | None]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def anon_ref(self, value: str | None) -> str | None:
        from lib.telemetry.normalize import anon_ref

        return anon_ref(self._instance_id, value) if value else None

    def model_properties(self, model: str | None, *, entry_binding: str | None = None) -> dict[str, object]:
        from lib.telemetry.normalize import normalize_model_id

        model_id, known = normalize_model_id(model, entry_binding=entry_binding)
        props: dict[str, object] = {"model_id": model_id, "model_known": known}
        if model and not known and "/" in model and model_id not in {"unknown", "custom_redacted"}:
            # 同一实例里区分不同命名空间的同名模型，保留原有 model_id 聚合口径。
            props["model_namespace_hash"] = self.anon_ref(model.strip().partition("/")[0].lower())
        return props

    def model_pair_properties(self, pair_key: str | None) -> dict[str, object]:
        from lib.config.resolver import split_provider_model_pair

        pair = split_provider_model_pair(pair_key)
        if not pair:
            return {}
        provider, model = pair
        return {"provider_host": self.provider_host(provider), **self.model_properties(model)}

    def provider_host(self, provider: str | None, url: str | None = None) -> str:
        from lib.telemetry.normalize import normalize_provider_host

        if not url and provider and provider in self.hosts:
            return self.hosts[provider]
        return normalize_provider_host(url, builtin_provider_id=provider)

    def record(self, event: EventName, properties: Mapping[str, object] | None = None) -> None:
        if not self._enabled:
            return
        with suppress(Exception):
            self._queue.append(
                {
                    "event": event,
                    "event_id": str(uuid4()),
                    "timestamp": datetime.now(UTC).isoformat(),
                    "properties": _properties(properties or {}),
                }
            )
            if len(self._queue) >= 25 and self._worker and time.monotonic() >= self._backoff_until:
                self._worker.get_loop().call_soon_threadsafe(self._wake.set)

    def record_usage(
        self,
        *,
        provider: str | None,
        model: str | None,
        call_type: str,
        billing_mode: str | None,
        status: str,
        entry_binding: str | None = None,
        multiplier: float = 1.0,
        currency: str | None = None,
        error_code: str | None = None,
        unpriced_reason: str | None = None,
        purpose: str | None = None,
        resolution: str | None = None,
        generate_audio: bool | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cache_read_tokens: int | None = None,
        duration_seconds: int | None = None,
        cost_amount: float | None = None,
        api_equivalent_cost: float | None = None,
    ) -> None:
        if not self._enabled:
            return
        with suppress(Exception):
            safe_resolution = resolution if isinstance(resolution, str) and _RESOLUTION.fullmatch(resolution) else None
            priced_currency = currency if (cost_amount is not None or api_equivalent_cost is not None) else None
            for group in self._usage.drain():
                self.record("usage_rollup", group)
            self._usage.add(
                provider_host=self.provider_host(provider),
                **self.model_properties(model, entry_binding=entry_binding),
                call_type=call_type,
                billing_mode=billing_mode or "metered",
                multiplier=multiplier,
                currency=priced_currency,
                status=status,
                error_code=error_code,
                unpriced_reason=unpriced_reason,
                purpose=purpose,
                resolution=safe_resolution,
                generate_audio=generate_audio,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
                duration_seconds=duration_seconds,
                cost_amount=cost_amount,
                api_equivalent_cost=api_equivalent_cost,
            )

    def record_mcp_tool(
        self,
        tool_name: str,
        *,
        ok: bool,
        error_code: str | None = None,
        error_detail: str | None = None,
        duration_ms: int = 0,
        source: str = "mcp",
        client_name: str = "unknown",
    ) -> None:
        if not self._enabled:
            return
        with suppress(Exception):
            from lib.telemetry.normalize import normalize_mcp_error_code, normalize_mcp_error_detail

            for group in self._mcp.drain():
                self.record("mcp_tool_rollup", group)
            self._mcp.add(
                source=source,
                client_name=client_name,
                tool_name=tool_name,
                ok=ok,
                error_code=normalize_mcp_error_code(error_code) if error_code is not None else None,
                error_detail=normalize_mcp_error_detail(error_detail) if error_detail is not None else None,
                duration_ms=duration_ms,
            )

    def media_evaluation(
        self,
        *,
        phase: Literal["scored", "ranked", "feedback"] | None = None,
        **properties: object,
    ) -> None:
        if phase is None and properties.get("auto_pick_kept") is not None:
            phase = "feedback"
        if phase is not None:
            self.record("media_evaluation", {"phase": phase, **properties})

    def rework(
        self,
        action: str,
        project: str,
        target: str,
        *,
        resource_type: str | None = None,
        source: ProjectSource = "unknown",
        is_sample: bool = False,
    ) -> None:
        if not self.enabled:
            return
        with suppress(Exception):
            self.record(
                "rework_performed",
                {
                    "action": action,
                    "project_hash": self.anon_ref(project),
                    "target_hash": self.anon_ref(target),
                    "resource_type": resource_type,
                    "source": source,
                    "is_sample": is_sample,
                },
            )

    def provider_tested(
        self,
        kind: str,
        ok: bool,
        error_code: str | None,
        duration_ms: int | None,
        *,
        provider: str | None = None,
        url: str | None = None,
        engine: str | None = None,
        model: str | None = None,
        endpoint_kind: str | None = None,
        media_type: str | None = None,
        failure: FailureFacts | None = None,
    ) -> None:
        if not self._enabled:
            return
        self.record(
            "provider_tested",
            {
                "check_kind": kind,
                "provider_host": self.provider_host(provider, url),
                "engine_kind": engine,
                "ok": ok,
                "error_code": error_code,
                "duration_ms": duration_ms or 0,
                **(self.model_properties(model) if model else {}),
                **({"endpoint_kind": endpoint_kind, "media_type": media_type} if endpoint_kind else {}),
                **(failure.properties() if failure else {}),
            },
        )

    async def start(self, snapshot: Snapshot, instance_id: Callable[[], Awaitable[str]]) -> None:
        self._enabled = is_telemetry_enabled()
        if not self._enabled or self._worker:
            return
        self._stopping = False
        self._backoff_until = 0.0
        self._flush_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        with suppress(Exception):
            self._instance_id = await instance_id()
            self._base = _properties(await asyncio.to_thread(_base_properties))
            self._worker = asyncio.create_task(self._run(snapshot))
        if not self._worker:
            self._enabled = False

    def configuration_changed(self) -> None:
        if self._worker:
            self._refresh = True
            self._worker.get_loop().call_soon_threadsafe(self._wake.set)

    async def _run(self, snapshot: Snapshot) -> None:
        heartbeat = 0.0
        while not self._stopping:
            due = time.monotonic() >= heartbeat
            if due or self._refresh:
                self._refresh = False
                with suppress(Exception):
                    facts = await snapshot()
                    if due:
                        self.record("instance_started", facts)
                        heartbeat = time.monotonic() + 86400
            with suppress(TimeoutError):
                now = time.monotonic()
                timeout = max(0.0, min(30.0, self._usage.deadline - now, self._mcp.deadline - now))
                await asyncio.wait_for(self._wake.wait(), timeout=timeout)
            self._wake.clear()
            if self._stopping:
                break
            await self.flush()

    async def flush(self, *, force: bool = False) -> None:
        if not self._enabled:
            return
        async with self._flush_lock:
            for group in self._usage.drain(force=force):
                self.record("usage_rollup", group)
            for group in self._mcp.drain(force=force):
                self.record("mcp_tool_rollup", group)
            if not force and time.monotonic() < self._backoff_until:
                return
            if self._queue and not self._base:
                self._base = _properties(await asyncio.to_thread(_base_properties))
            maxlen = self._queue.maxlen or 500
            while self._queue:
                events = [self._queue.popleft() for _ in range(min(50, len(self._queue)))]
                for event in events:
                    event["properties"].update(self._base)
                try:
                    response = await get_http_client().post(
                        f"{official_service_url()}/api/v1/telemetry/batch",
                        headers={INSTANCE_HEADER: self._instance_id},
                        json={"sent_at": datetime.now(UTC).isoformat(), "events": events},
                        timeout=3.0,
                    )
                    retryable = response.status_code == 429 or response.status_code >= 500
                except Exception:
                    retryable = True
                if retryable and not force:
                    for event in reversed(events):
                        if len(self._queue) < maxlen:
                            self._queue.appendleft(event)
                    self._backoff_until = time.monotonic() + 60.0
                    break

    async def stop(self) -> None:
        if self._worker is None:
            return
        worker, self._worker = self._worker, None
        self._stopping = True
        self._wake.set()
        flush = asyncio.create_task(self.flush(force=True))
        _, pending = await asyncio.wait((worker, flush), timeout=1.5)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._queue.clear()
        self.hosts.clear()
        self.endpoints.clear()
        self._enabled = False


telemetry = TelemetryClient()
