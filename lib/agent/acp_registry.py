"""Dynamic official ACP Registry discovery with local cache and built-in offline fallback."""

import asyncio
import json
import logging
import os
import platform
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import httpx2

from lib.agent.cli_lifecycle import CliLifecycleError
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.httpx_shared import default_ssl_context

logger = logging.getLogger(__name__)

AcpDistributionPolicy = Literal["managed_verified", "manual_confirm"]
AcpDistributionKind = Literal["binary", "npx", "uvx", "builtin"]
AcpRegistrySource = Literal["official", "cache", "builtin"]

ANTIGRAVITY_PRESET_ID = "antigravity"
ACP_CUSTOM_PRESET_ID = "acp-custom"

OFFICIAL_ACP_REGISTRY_URL = "https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json"
ACP_REGISTRY_URL_ENV = "ARCREEL_ACP_REGISTRY_URL"
ACP_REGISTRY_OFFLINE_ENV = "ARCREEL_ACP_REGISTRY_OFFLINE"
DEFAULT_ACP_REGISTRY_CACHE_TTL_S = 24 * 3600.0
_CACHE_FILENAME = "acp-registry-cache.json"


@dataclass(frozen=True, slots=True)
class AcpRegistryEntry:
    """Metadata for a built-in or official ACP registry agent entry."""

    entry_id: str
    display_name: str
    description: str
    icon_key: str | None
    command: str
    args: tuple[str, ...]
    supports_google_oauth: bool
    distribution_policy: AcpDistributionPolicy
    has_verified_checksum: bool
    locks_transitive_deps: bool
    allow_silent_auto_update: bool
    install_hint: str
    homepage_url: str | None = None
    version: str | None = None
    distribution_kind: AcpDistributionKind = "builtin"

    @property
    def requires_explicit_confirmation(self) -> bool:
        return not (self.has_verified_checksum and self.locks_transitive_deps)


ACP_REGISTRY_ENTRIES: tuple[AcpRegistryEntry, ...] = (
    AcpRegistryEntry(
        entry_id=ANTIGRAVITY_PRESET_ID,
        display_name="Antigravity",
        description="Google Antigravity CLI via shared ACP (supports per-session HTTP MCP and Google OAuth).",
        icon_key="Google",
        command="agy",
        args=("acp", "--stdio", "--process-per-session"),
        supports_google_oauth=True,
        distribution_policy="manual_confirm",
        has_verified_checksum=True,
        locks_transitive_deps=True,
        allow_silent_auto_update=False,
        install_hint="Install Antigravity CLI (`agy`) via official Google installer and ensure `agy` is on PATH.",
        homepage_url="https://antigravity.google",
        distribution_kind="builtin",
    ),
    AcpRegistryEntry(
        entry_id="gemini-cli-acp",
        display_name="Gemini CLI (ACP)",
        description="Google Gemini CLI running in ACP stdio mode.",
        icon_key="Gemini",
        command="gemini",
        args=("--experimental-acp",),
        supports_google_oauth=False,
        distribution_policy="manual_confirm",
        has_verified_checksum=False,
        locks_transitive_deps=False,
        allow_silent_auto_update=False,
        install_hint="npm install -g @google/gemini-cli",
        homepage_url="https://github.com/google-gemini/gemini-cli",
        distribution_kind="builtin",
    ),
    AcpRegistryEntry(
        entry_id="opencode-acp",
        display_name="OpenCode (ACP)",
        description="OpenCode local coding agent running in ACP stdio mode.",
        icon_key=None,
        command="opencode",
        args=("acp",),
        supports_google_oauth=False,
        distribution_policy="manual_confirm",
        has_verified_checksum=False,
        locks_transitive_deps=False,
        allow_silent_auto_update=False,
        install_hint="Install OpenCode CLI manually and ensure `opencode` is on PATH.",
        homepage_url="https://opencode.ai",
        distribution_kind="builtin",
    ),
)

_BUILTIN_BY_ID: dict[str, AcpRegistryEntry] = {entry.entry_id: entry for entry in ACP_REGISTRY_ENTRIES}
_OFFICIAL_ID_ALIASES: dict[str, str] = {
    "antigravity-acp": ANTIGRAVITY_PRESET_ID,
    "gemini": "gemini-cli-acp",
    "opencode": "opencode-acp",
    "opencode-v2": "opencode-acp",
}
_MEM_CACHE_BY_PATH: dict[Path, tuple[float, list[AcpRegistryEntry]]] = {}


def canonical_acp_preset_id(preset_id: str | None) -> str | None:
    if not preset_id:
        return None
    cleaned = preset_id.strip()
    if not cleaned:
        return None
    return _OFFICIAL_ID_ALIASES.get(cleaned.lower(), cleaned)


def is_antigravity_preset_id(preset_id: str | None) -> bool:
    return canonical_acp_preset_id(preset_id) == ANTIGRAVITY_PRESET_ID


def current_acp_platform_key() -> str:
    sys_name = platform.system().lower()
    mach = platform.machine().lower()
    arch = "aarch64" if mach in {"arm64", "aarch64"} else "x86_64"
    if sys_name == "darwin":
        return f"darwin-{arch}"
    if sys_name == "windows":
        return f"windows-{arch}"
    return f"linux-{arch}"


def _clean_str_tuple(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(item for item in raw if isinstance(item, str))


def parse_official_acp_registry_payload(
    payload: Mapping[str, Any],
    *,
    platform_key: str | None = None,
) -> list[AcpRegistryEntry]:
    """Parse the official ACP Registry ``registry.json`` payload into ``AcpRegistryEntry`` items."""
    raw_agents = payload.get("agents")
    if not isinstance(raw_agents, list):
        return []

    plat = platform_key or current_acp_platform_key()
    entries: list[AcpRegistryEntry] = []

    for item in raw_agents:
        if not isinstance(item, Mapping):
            continue
        entry_id = str(item.get("id") or "").strip()
        display_name = str(item.get("name") or "").strip()
        if not entry_id or not display_name or entry_id == ACP_CUSTOM_PRESET_ID:
            continue
        description = str(item.get("description") or "").strip() or display_name
        version = str(item.get("version") or "").strip() or None
        homepage = str(item.get("repository") or item.get("homepage") or "").strip() or None
        dist = item.get("distribution")
        if not isinstance(dist, Mapping):
            continue

        command: str | None = None
        args: tuple[str, ...] = ()
        install_hint = ""
        dist_kind: AcpDistributionKind = "builtin"

        npx_spec = dist.get("npx")
        uvx_spec = dist.get("uvx")
        binary_spec = dist.get("binary")

        if isinstance(npx_spec, Mapping) and isinstance(npx_spec.get("package"), str) and npx_spec["package"].strip():
            pkg = npx_spec["package"].strip()
            extra = _clean_str_tuple(npx_spec.get("args"))
            command = "npx"
            args = ("-y", pkg, *extra)
            install_hint = f"npx -y {pkg}" + (f" {' '.join(extra)}" if extra else "")
            dist_kind = "npx"
        elif isinstance(uvx_spec, Mapping) and isinstance(uvx_spec.get("package"), str) and uvx_spec["package"].strip():
            pkg = uvx_spec["package"].strip()
            extra = _clean_str_tuple(uvx_spec.get("args"))
            command = "uvx"
            args = (pkg, *extra)
            install_hint = f"uvx {pkg}" + (f" {' '.join(extra)}" if extra else "")
            dist_kind = "uvx"
        elif isinstance(binary_spec, Mapping):
            target = binary_spec.get(plat)
            if isinstance(target, Mapping) and isinstance(target.get("cmd"), str) and target["cmd"].strip():
                raw_cmd = target["cmd"].strip()
                cmd_name = Path(raw_cmd).name
                if cmd_name:
                    command = cmd_name
                    args = _clean_str_tuple(target.get("args"))
                    archive = str(target.get("archive") or "").strip()
                    install_hint = archive or homepage or f"Install {display_name} and ensure `{cmd_name}` is on PATH."
                    dist_kind = "binary"

        if not command:
            continue

        entries.append(
            AcpRegistryEntry(
                entry_id=entry_id,
                display_name=display_name,
                description=description,
                icon_key=None,
                command=command,
                args=args,
                supports_google_oauth=entry_id == ANTIGRAVITY_PRESET_ID,
                distribution_policy="manual_confirm",
                has_verified_checksum=False,
                locks_transitive_deps=False,
                allow_silent_auto_update=False,
                install_hint=install_hint,
                homepage_url=homepage,
                version=version,
                distribution_kind=dist_kind,
            )
        )

    return entries


def merge_acp_registry_entries(dynamic_entries: Sequence[AcpRegistryEntry]) -> list[AcpRegistryEntry]:
    """Merge built-in offline entries with dynamic official registry entries without duplicates."""
    by_id: dict[str, AcpRegistryEntry] = {entry.entry_id: entry for entry in ACP_REGISTRY_ENTRIES}
    order: list[str] = [entry.entry_id for entry in ACP_REGISTRY_ENTRIES]
    seen_lower = {entry_id.lower() for entry_id in order}
    for entry in dynamic_entries:
        canonical_id = canonical_acp_preset_id(entry.entry_id)
        if canonical_id in _BUILTIN_BY_ID:
            if canonical_id != ANTIGRAVITY_PRESET_ID and entry.version and not by_id[canonical_id].version:
                by_id[canonical_id] = replace(by_id[canonical_id], version=entry.version)
            continue
        key = entry.entry_id.lower()
        if key in seen_lower:
            continue
        seen_lower.add(key)
        by_id[entry.entry_id] = entry
        order.append(entry.entry_id)
    return [by_id[entry_id] for entry_id in order]


def _cache_path(data_root: Path | None = None) -> Path:
    layout = DataRootLayout(data_root) if data_root is not None else DataRootLayout.current()
    return layout.runtime_dir / _CACHE_FILENAME


def load_cached_acp_registry(data_root: Path | None = None) -> tuple[dict[str, Any], float] | None:
    path = _cache_path(data_root)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            return None
        payload = raw.get("payload")
        fetched_at = float(raw.get("fetched_at") or 0.0)
        if isinstance(payload, dict):
            return payload, fetched_at
    except (OSError, ValueError, TypeError) as exc:
        logger.debug("Ignoring invalid ACP registry cache %s: %s", path, exc)
    return None


def save_cached_acp_registry(
    payload: Mapping[str, Any],
    *,
    data_root: Path | None = None,
    source_url: str = OFFICIAL_ACP_REGISTRY_URL,
) -> None:
    path = _cache_path(data_root)
    now = time.time()
    merged = merge_acp_registry_entries(parse_official_acp_registry_payload(payload))
    _MEM_CACHE_BY_PATH[path] = (now, merged)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
        tmp.write_text(
            json.dumps(
                {"fetched_at": now, "source_url": source_url, "payload": dict(payload)},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except OSError as exc:
        logger.debug("Failed saving ACP registry cache %s: %s", path, exc)


async def fetch_acp_registry_entries(
    *,
    data_root: Path | None = None,
    force_refresh: bool = False,
    url: str | None = None,
    ttl_seconds: float = DEFAULT_ACP_REGISTRY_CACHE_TTL_S,
    http_client: Any = None,
) -> tuple[list[AcpRegistryEntry], AcpRegistrySource]:
    """Return merged ACP registry entries using local cache, official CDN fetch, and offline fallback."""
    cache_file = await asyncio.to_thread(_cache_path, data_root)
    cached = await asyncio.to_thread(load_cached_acp_registry, data_root)
    now = time.time()
    if cached is not None and not force_refresh:
        payload, fetched_at = cached
        if now - fetched_at < ttl_seconds:
            merged = merge_acp_registry_entries(parse_official_acp_registry_payload(payload))
            _MEM_CACHE_BY_PATH[cache_file] = (fetched_at, merged)
            return merged, "cache"

    offline = os.environ.get(ACP_REGISTRY_OFFLINE_ENV, "").strip().lower() in {"1", "true", "yes"}
    in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    target_url = (url or os.environ.get(ACP_REGISTRY_URL_ENV) or OFFICIAL_ACP_REGISTRY_URL).strip()

    if offline or (in_pytest and url is None and http_client is None):
        if cached is not None:
            merged = merge_acp_registry_entries(parse_official_acp_registry_payload(cached[0]))
            _MEM_CACHE_BY_PATH[cache_file] = (cached[1], merged)
            return merged, "cache"
        return list(ACP_REGISTRY_ENTRIES), "builtin"

    try:
        if http_client is not None:
            resp = await http_client.get(target_url)
            resp.raise_for_status()
            payload = resp.json()
        else:
            async with httpx2.AsyncClient(timeout=5.0, follow_redirects=True, verify=default_ssl_context()) as client:
                resp = await client.get(target_url, headers={"Accept": "application/json"})
                resp.raise_for_status()
                payload = resp.json()
        if isinstance(payload, Mapping) and isinstance(payload.get("agents"), list):
            await asyncio.to_thread(save_cached_acp_registry, payload, data_root=data_root, source_url=target_url)
            return merge_acp_registry_entries(parse_official_acp_registry_payload(payload)), "official"
    except Exception as exc:
        logger.debug("Official ACP registry fetch failed (%s): %s", target_url, exc)

    if cached is not None:
        merged = merge_acp_registry_entries(parse_official_acp_registry_payload(cached[0]))
        _MEM_CACHE_BY_PATH[cache_file] = (cached[1], merged)
        return merged, "cache"
    return list(ACP_REGISTRY_ENTRIES), "builtin"


def list_acp_registry_entries(*, data_root: Path | None = None, load_from_disk: bool = False) -> list[AcpRegistryEntry]:
    cache_file = _cache_path(data_root) if data_root is not None else None
    if cache_file is not None:
        hit = _MEM_CACHE_BY_PATH.get(cache_file)
        if hit is not None:
            return list(hit[1])
    elif not load_from_disk and _MEM_CACHE_BY_PATH:
        latest = max(_MEM_CACHE_BY_PATH.values(), key=lambda pair: pair[0])
        return list(latest[1])
    if load_from_disk:
        target_cache = cache_file or _cache_path(None)
        hit = _MEM_CACHE_BY_PATH.get(target_cache)
        if hit is not None:
            return list(hit[1])
        cached = load_cached_acp_registry(data_root)
        if cached is not None:
            merged = merge_acp_registry_entries(parse_official_acp_registry_payload(cached[0]))
            _MEM_CACHE_BY_PATH[target_cache] = (cached[1], merged)
            return merged
    return list(ACP_REGISTRY_ENTRIES)


def get_acp_registry_entry(
    entry_id: str | None,
    *,
    data_root: Path | None = None,
    load_from_disk: bool = False,
) -> AcpRegistryEntry | None:
    if not entry_id:
        return None
    cleaned = entry_id.strip()
    canonical = canonical_acp_preset_id(cleaned)
    if canonical and canonical in _BUILTIN_BY_ID:
        return _BUILTIN_BY_ID[canonical]
    for entry in list_acp_registry_entries(data_root=data_root, load_from_disk=load_from_disk):
        if entry.entry_id == cleaned or (canonical and entry.entry_id == canonical):
            return entry
    return None


def assert_acp_registry_install_allowed(entry: AcpRegistryEntry, *, confirmed: bool, auto_update: bool = False) -> None:
    """Require explicit confirmation for unverified third-party entries."""
    if auto_update and not entry.allow_silent_auto_update:
        raise CliLifecycleError(
            f"ACP registry entry {entry.entry_id!r} forbids silent auto-update; update manually ({entry.install_hint})"
        )
    if entry.requires_explicit_confirmation and not confirmed:
        raise CliLifecycleError(
            f"ACP registry entry {entry.entry_id!r} requires explicit confirmation before installation"
        )


__all__ = [
    "ACP_CUSTOM_PRESET_ID",
    "ACP_REGISTRY_ENTRIES",
    "ACP_REGISTRY_OFFLINE_ENV",
    "ACP_REGISTRY_URL_ENV",
    "ANTIGRAVITY_PRESET_ID",
    "DEFAULT_ACP_REGISTRY_CACHE_TTL_S",
    "OFFICIAL_ACP_REGISTRY_URL",
    "AcpDistributionKind",
    "AcpDistributionPolicy",
    "AcpRegistryEntry",
    "AcpRegistrySource",
    "assert_acp_registry_install_allowed",
    "canonical_acp_preset_id",
    "current_acp_platform_key",
    "fetch_acp_registry_entries",
    "get_acp_registry_entry",
    "is_antigravity_preset_id",
    "list_acp_registry_entries",
    "load_cached_acp_registry",
    "merge_acp_registry_entries",
    "parse_official_acp_registry_payload",
    "save_cached_acp_registry",
]
