"""Fetch and cache upstream CLI releases independently of local version probes."""

import asyncio
import contextlib
import logging
import os
import platform
import re
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx2
from packaging.version import InvalidVersion, Version

from lib.infra.httpx_shared import default_ssl_context, get_http_client
from server.agent_runtime.cli_proxy import (
    CLI_PROXY_ENV,
    normalize_cli_proxy_url,
    resolve_cli_proxy_env,
    should_bypass_proxy,
)

logger = logging.getLogger(__name__)
_TIMEOUT = 5.0
_VERSION = re.compile(r"v?(\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.-]+)?)")

type CliUpdateStatus = Literal["unknown", "up_to_date", "update_available", "check_failed"]


@dataclass(frozen=True, slots=True)
class CliUpdateInfo:
    latest_version: str | None
    checked_at: str | None
    error: str | None = None


def parse_cli_version(raw: str | None) -> Version | None:
    match = _VERSION.search(raw or "")
    if not match:
        return None
    try:
        return Version(match[1])
    except InvalidVersion:
        return None


def compute_update_status(
    *, installed: bool, current_version: str | None, update_info: CliUpdateInfo | None
) -> CliUpdateStatus:
    if not installed or update_info is None:
        return "unknown"
    if update_info.error:
        return "check_failed"
    latest = parse_cli_version(update_info.latest_version)
    current = parse_cli_version(current_version)
    if latest is None or current is None:
        return "unknown"
    return "update_available" if latest > current else "up_to_date"


@dataclass(frozen=True, slots=True)
class _Source:
    url: str
    field: Literal["tag_name", "version"] | None = None


_SOURCES = {
    "claude_code": (_Source("https://downloads.claude.ai/claude-code-releases/latest"),),
    "codex": (
        _Source("https://releases.openai.com/codex/channels/latest", "tag_name"),
        _Source("https://api.github.com/repos/openai/codex/releases/latest", "tag_name"),
    ),
    "acp": (
        _Source(
            "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/{platform}.json",
            "version",
        ),
    ),
    "pi": (
        _Source("https://api.github.com/repos/earendil-works/pi/releases/latest", "tag_name"),
        _Source("https://registry.npmjs.org/@earendil-works/pi-coding-agent/latest", "version"),
    ),
}


def _antigravity_platform() -> str:
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64", "amd64": "amd64"}.get(platform.machine().lower())
    system = "windows" if sys.platform == "win32" else sys.platform
    if system not in {"darwin", "linux", "windows"} or not arch:
        return "linux_amd64"
    return f"{system}_{arch}"


def _candidate_source_urls(raw_url: str, prefix: str) -> tuple[str, ...]:
    if prefix and raw_url.startswith("https://api.github.com/"):
        return (f"{prefix}/{raw_url}", raw_url)
    return (raw_url,)


async def _fetch_from_client(
    client: httpx2.AsyncClient,
    engine_kind: str,
    prefix: str,
    *,
    no_proxy: str = "",
    direct_client: httpx2.AsyncClient | None = None,
    request_timeout: float | None = None,
) -> str | None:
    limit = _TIMEOUT if request_timeout is None else request_timeout
    for source in _SOURCES.get(engine_kind, ()):
        base_url = source.url.format(platform=_antigravity_platform()) if engine_kind == "acp" else source.url
        for url in _candidate_source_urls(base_url, prefix):
            active_client = client
            if no_proxy and direct_client is not None:
                host = urlsplit(url).hostname or ""
                if host and should_bypass_proxy(host, no_proxy):
                    active_client = direct_client
            try:
                async with asyncio.timeout(limit):
                    response = await active_client.get(
                        url, headers={"User-Agent": "ArcReel"}, timeout=limit, follow_redirects=True
                    )
                if not response.is_success:
                    continue
                raw = response.text
                if source.field:
                    payload = response.json()
                    if not isinstance(payload, dict) or not isinstance(raw := payload.get(source.field), str):
                        continue
                version = raw.strip().removeprefix("rust-v").removeprefix("v")
                if _VERSION.fullmatch(version) and parse_cli_version(version) is not None:
                    return version
            except httpx2.HTTPError, ValueError, TimeoutError:
                logger.debug("CLI update source failed for %s", engine_kind, exc_info=True)
    return None


async def _fetch_latest(engine_kind: str, proxy_prefix: str = "") -> str | None:
    prefix = proxy_prefix.strip().rstrip("/")
    proxy_env, from_system_proxy = await asyncio.to_thread(resolve_cli_proxy_env)
    explicit_cli_proxy = next((v for k, v in os.environ.items() if k.upper() == CLI_PROXY_ENV and v.strip()), "")
    has_explicit_cli_proxy = normalize_cli_proxy_url(explicit_cli_proxy) is not None
    proxy_url = (
        proxy_env.get("https_proxy") or proxy_env.get("all_proxy") or proxy_env.get("http_proxy")
        if (from_system_proxy or has_explicit_cli_proxy)
        else None
    )
    no_proxy = proxy_env.get("no_proxy") or proxy_env.get("NO_PROXY") or ""
    if proxy_url:
        try:
            async with httpx2.AsyncClient(
                timeout=_TIMEOUT,
                verify=default_ssl_context(),
                proxy=proxy_url,
                trust_env=False,
            ) as proxy_client:
                if from_system_proxy:
                    version = None
                    with contextlib.suppress(TimeoutError):
                        async with asyncio.timeout(_TIMEOUT):
                            version = await _fetch_from_client(
                                proxy_client,
                                engine_kind,
                                prefix,
                                no_proxy=no_proxy,
                                direct_client=get_http_client(),
                                request_timeout=_TIMEOUT / 3,
                            )
                else:
                    version = await _fetch_from_client(
                        proxy_client,
                        engine_kind,
                        prefix,
                        no_proxy=no_proxy,
                        direct_client=get_http_client(),
                    )
                if version is not None:
                    return version
        except httpx2.HTTPError, ValueError:
            logger.debug("CLI proxy update check failed for %s", engine_kind, exc_info=True)
        if not from_system_proxy:
            return None
    return await _fetch_from_client(get_http_client(), engine_kind, prefix)


@dataclass(slots=True)
class _UpdateState:
    pending: asyncio.Task[CliUpdateInfo] | None = None
    cached: CliUpdateInfo | None = None
    expires: float = 0


class CliUpdateChecker:
    """Share checks for the same engine and GitHub proxy on the application loop."""

    def __init__(
        self,
        *,
        fetcher: Callable[[str, str], Awaitable[str | None]] = _fetch_latest,
        ttl_seconds: float = 6 * 3600,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._fetcher = fetcher
        self._ttl = ttl_seconds
        self._clock = clock
        self._states: dict[tuple[str, str], _UpdateState] = {}

    def get_cached(self, engine_kind: str, *, proxy_prefix: str = "") -> CliUpdateInfo | None:
        state = self._states.get((engine_kind, proxy_prefix.strip().rstrip("/")))
        return state.cached if state and self._clock() < state.expires else None

    async def _refresh(self, kind: str, state: _UpdateState, proxy_prefix: str) -> CliUpdateInfo:
        try:
            async with asyncio.timeout(2 * _TIMEOUT):
                latest = await self._fetcher(kind, proxy_prefix)
        except Exception:
            logger.debug("Cannot check for %s updates", kind, exc_info=True)
            latest = None
        finally:
            state.pending = None
        now = self._clock()
        info = CliUpdateInfo(latest, datetime.fromtimestamp(now, UTC).isoformat(), None if latest else "check_failed")
        ttl = self._ttl if latest else min(self._ttl, 60)
        state.cached = info
        state.expires = now + ttl
        return info

    async def _check(self, kind: str, force: bool, proxy_prefix: str) -> CliUpdateInfo:
        if not force and (cached := self.get_cached(kind, proxy_prefix=proxy_prefix)):
            return cached
        key = (kind, proxy_prefix.strip().rstrip("/"))
        state = self._states.setdefault(key, _UpdateState())
        if state.pending is None:
            state.pending = asyncio.create_task(self._refresh(kind, state, proxy_prefix))
        return await asyncio.shield(state.pending)

    async def check_engines(
        self, engine_kinds: Sequence[str], *, force: bool = False, proxy_prefix: str = ""
    ) -> dict[str, CliUpdateInfo]:
        # A slow local version probe may reach the checker after a newer proxy setting.
        # Keep independent results until expiry so it cannot replace the new check.
        now = self._clock()
        self._states = {k: v for k, v in self._states.items() if v.pending is not None or v.expires > now}
        kinds = dict.fromkeys(engine_kinds)
        results = await asyncio.gather(*(self._check(kind, force, proxy_prefix) for kind in kinds))
        return dict(zip(kinds, results, strict=True))
