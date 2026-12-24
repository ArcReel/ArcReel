"""Fetch and cache upstream CLI releases independently of local version probes."""

import asyncio
import logging
import platform
import re
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import httpx2
from packaging.version import InvalidVersion, Version

from lib.infra.httpx_shared import get_http_client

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


async def _fetch_latest(engine_kind: str, proxy_prefix: str = "") -> str | None:
    client = get_http_client()
    prefix = proxy_prefix.strip().rstrip("/")
    for source in _SOURCES.get(engine_kind, ()):
        url = source.url.format(platform=_antigravity_platform()) if engine_kind == "acp" else source.url
        if prefix and url.startswith("https://api.github.com/"):
            url = f"{prefix}/{url}"
        try:
            async with asyncio.timeout(_TIMEOUT):
                response = await client.get(
                    url, headers={"User-Agent": "ArcReel"}, timeout=_TIMEOUT, follow_redirects=True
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


class CliUpdateChecker:
    """Share a single in-flight request per engine across callers on the application loop."""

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
        self._cache: dict[str, tuple[float, CliUpdateInfo]] = {}
        self._pending: dict[str, asyncio.Task[CliUpdateInfo]] = {}

    def get_cached(self, engine_kind: str) -> CliUpdateInfo | None:
        entry = self._cache.get(engine_kind)
        return entry[1] if entry and self._clock() < entry[0] else None

    async def _refresh(self, kind: str, proxy_prefix: str) -> CliUpdateInfo:
        try:
            async with asyncio.timeout(2 * _TIMEOUT):
                latest = await self._fetcher(kind, proxy_prefix)
        except Exception:
            logger.debug("Cannot check for %s updates", kind, exc_info=True)
            latest = None
        finally:
            self._pending.pop(kind, None)
        now = self._clock()
        info = CliUpdateInfo(latest, datetime.fromtimestamp(now, UTC).isoformat(), None if latest else "check_failed")
        ttl = self._ttl if latest else min(self._ttl, 60)
        self._cache[kind] = (now + ttl, info)
        return info

    async def _check(self, kind: str, force: bool, proxy_prefix: str) -> CliUpdateInfo:
        if not force and (cached := self.get_cached(kind)):
            return cached
        if kind not in self._pending:
            self._pending[kind] = asyncio.create_task(self._refresh(kind, proxy_prefix))
        return await asyncio.shield(self._pending[kind])

    async def check_engines(
        self, engine_kinds: Sequence[str], *, force: bool = False, proxy_prefix: str = ""
    ) -> dict[str, CliUpdateInfo]:
        kinds = dict.fromkeys(engine_kinds)
        results = await asyncio.gather(*(self._check(kind, force, proxy_prefix) for kind in kinds))
        return dict(zip(kinds, results, strict=True))
