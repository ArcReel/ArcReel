"""Controlled ACP registry entries and install/update policy enforcement.

Registry entries distinguish between:
- Checksum-verified official managed distributions (e.g., Antigravity ``agy``), which support
  ArcReel's SHA-256 verified managed installation, receipts, and active session leases.
- Unverified third-party binaries or dynamic packages without locked transitive dependencies,
  which strictly forbid silent auto-updates and require explicit user confirmation before
  installation and manual updates thereafter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from lib.agent.cli_lifecycle import CliManualUpdateRequiredError

AcpDistributionPolicy = Literal["managed_verified", "manual_confirm"]

ANTIGRAVITY_PRESET_ID = "antigravity"
ACP_CUSTOM_PRESET_ID = "acp-custom"


@dataclass(frozen=True, slots=True)
class AcpRegistryEntry:
    """Metadata and security policy for a curated ACP agent entry."""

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
        distribution_policy="managed_verified",
        has_verified_checksum=True,
        locks_transitive_deps=True,
        allow_silent_auto_update=True,
        install_hint="Install Antigravity CLI (`agy`) via managed release or official Google installer.",
        homepage_url="https://antigravity.google",
    ),
    AcpRegistryEntry(
        entry_id="gemini-cli-acp",
        display_name="Gemini CLI (ACP)",
        description="Google Gemini CLI running in ACP stdio mode (dynamic npm package; manual updates only).",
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
    ),
    AcpRegistryEntry(
        entry_id="opencode-acp",
        display_name="OpenCode (ACP)",
        description="OpenCode local coding agent running in ACP stdio mode (unverified binary; manual updates only).",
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
    ),
)

_REGISTRY_BY_ID: dict[str, AcpRegistryEntry] = {entry.entry_id: entry for entry in ACP_REGISTRY_ENTRIES}


def list_acp_registry_entries() -> list[AcpRegistryEntry]:
    return list(ACP_REGISTRY_ENTRIES)


def get_acp_registry_entry(entry_id: str | None) -> AcpRegistryEntry | None:
    if not entry_id:
        return None
    return _REGISTRY_BY_ID.get(entry_id.strip())


def assert_acp_registry_install_allowed(entry: AcpRegistryEntry, *, confirmed: bool, auto_update: bool = False) -> None:
    """Enforce controlled registry install/update policy.

    Entries without verified checksums or locked transitive dependencies never permit silent
    auto-updates and require explicit confirmation for installation.
    """
    if auto_update and not entry.allow_silent_auto_update:
        raise CliManualUpdateRequiredError(
            f"ACP registry entry {entry.entry_id!r} forbids silent auto-update; update manually ({entry.install_hint})"
        )
    if entry.requires_explicit_confirmation and not confirmed:
        raise CliManualUpdateRequiredError(
            f"ACP registry entry {entry.entry_id!r} requires explicit confirmation before installation"
        )


__all__ = [
    "ACP_CUSTOM_PRESET_ID",
    "ACP_REGISTRY_ENTRIES",
    "ANTIGRAVITY_PRESET_ID",
    "AcpDistributionPolicy",
    "AcpRegistryEntry",
    "assert_acp_registry_install_allowed",
    "get_acp_registry_entry",
    "list_acp_registry_entries",
]
