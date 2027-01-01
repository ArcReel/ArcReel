"""Unit tests for dynamic official ACP Registry parsing, caching, and offline fallback."""

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from lib.agent.acp_registry import (
    ANTIGRAVITY_PRESET_ID,
    fetch_acp_registry_entries,
    get_acp_registry_entry,
    is_antigravity_preset_id,
    merge_acp_registry_entries,
    parse_official_acp_registry_payload,
)


def test_parse_official_acp_registry_payload_handles_npx_uvx_and_binary() -> None:
    payload = {
        "agents": [
            {
                "id": "claude-agent-acp",
                "name": "Claude Agent (ACP)",
                "version": "0.14.0",
                "description": "Claude ACP adapter via npx.",
                "repository": "https://github.com/zed-industries/claude-agent-acp",
                "distribution": {
                    "npx": {"package": "@zed-industries/claude-agent-acp", "args": ["--stdio"]},
                },
            },
            {
                "id": "python-agent-acp",
                "name": "Python Agent",
                "version": "1.2.3",
                "description": "Python ACP via uvx.",
                "distribution": {
                    "uvx": {"package": "python-acp-agent", "args": ["serve"]},
                },
            },
            {
                "id": "native-bin-acp",
                "name": "Native Binary ACP",
                "version": "2.0.0",
                "description": "Compiled binary agent.",
                "distribution": {
                    "binary": {
                        "darwin-aarch64": {
                            "archive": "https://example.invalid/native.tar.gz",
                            "cmd": "./native-acp",
                            "args": ["acp"],
                        }
                    }
                },
            },
        ]
    }
    entries = {e.entry_id: e for e in parse_official_acp_registry_payload(payload, platform_key="darwin-aarch64")}
    assert set(entries.keys()) == {"claude-agent-acp", "python-agent-acp", "native-bin-acp"}

    assert entries["claude-agent-acp"].command == "npx"
    assert entries["claude-agent-acp"].args == ("-y", "@zed-industries/claude-agent-acp", "--stdio")
    assert entries["claude-agent-acp"].distribution_kind == "npx"
    assert entries["claude-agent-acp"].version == "0.14.0"

    assert entries["python-agent-acp"].command == "uvx"
    assert entries["python-agent-acp"].args == ("python-acp-agent", "serve")
    assert entries["python-agent-acp"].distribution_kind == "uvx"

    assert entries["native-bin-acp"].command == "native-acp"
    assert entries["native-bin-acp"].args == ("acp",)
    assert entries["native-bin-acp"].distribution_kind == "binary"


async def test_fetch_acp_registry_caches_and_falls_back_on_error(tmp_path: Path) -> None:
    calls = 0

    class _FakeResp:
        def __init__(self, data: dict[str, Any]) -> None:
            self._data = data

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._data

    class _FakeClient:
        async def get(self, _url: str) -> _FakeResp:
            nonlocal calls
            calls += 1
            return _FakeResp(
                {
                    "agents": [
                        {
                            "id": "goose-acp",
                            "name": "Goose (ACP)",
                            "version": "1.0.5",
                            "description": "Goose coding agent",
                            "distribution": {"npx": {"package": "@block/goose-acp"}},
                        }
                    ]
                }
            )

    offline = AsyncMock()
    offline.get.side_effect = OSError("offline")

    entries, source = await fetch_acp_registry_entries(
        data_root=tmp_path,
        http_client=_FakeClient(),
    )
    assert source == "official"
    assert calls == 1
    ids = [e.entry_id for e in entries]
    assert ANTIGRAVITY_PRESET_ID in ids
    assert "goose-acp" in ids
    assert get_acp_registry_entry("goose-acp", data_root=tmp_path) is not None

    # Second call uses fresh disk cache without hitting HTTP client.
    cached_entries, cached_source = await fetch_acp_registry_entries(
        data_root=tmp_path,
        http_client=offline,
    )
    offline.get.assert_not_called()
    assert cached_source == "cache"
    assert any(e.entry_id == "goose-acp" for e in cached_entries)

    # Forced refresh on offline failure falls back gracefully to stale cache.
    stale_entries, stale_source = await fetch_acp_registry_entries(
        data_root=tmp_path,
        force_refresh=True,
        http_client=offline,
    )
    offline.get.assert_awaited_once()
    assert stale_source == "cache"
    assert any(e.entry_id == "goose-acp" for e in stale_entries)

    # Clean empty data_root on failure falls back to built-in offline entries.
    builtin_entries, builtin_source = await fetch_acp_registry_entries(
        data_root=tmp_path / "empty",
        force_refresh=True,
        http_client=offline,
    )
    assert builtin_source == "builtin"
    assert any(e.entry_id == ANTIGRAVITY_PRESET_ID for e in builtin_entries)

    # Corrupt non-object JSON cache falls back cleanly to built-in entries.
    corrupt_root = tmp_path / "corrupt"
    cache_file = corrupt_root / "runtime" / "acp-registry-cache.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text("[]", encoding="utf-8")
    corrupt_entries, corrupt_source = await fetch_acp_registry_entries(
        data_root=corrupt_root,
        http_client=offline,
    )
    assert corrupt_source == "builtin"
    assert any(e.entry_id == ANTIGRAVITY_PRESET_ID for e in corrupt_entries)


def test_official_registry_reconciles_builtin_aliases_without_duplicates() -> None:
    payload = {
        "agents": [
            {
                "id": "antigravity-acp",
                "name": "Google Antigravity",
                "version": "1.6.0",
                "distribution": {
                    "binary": {"darwin-aarch64": {"cmd": "./antigravity", "args": ["acp", "--process-per-session"]}}
                },
            },
            {
                "id": "gemini",
                "name": "Gemini CLI",
                "version": "0.74.1",
                "distribution": {"npx": {"package": "@google/gemini-cli@0.74.1", "args": ["--acp"]}},
            },
            {
                "id": "opencode",
                "name": "OpenCode",
                "version": "1.2.0",
                "distribution": {"binary": {"darwin-aarch64": {"cmd": "./opencode", "args": ["acp"]}}},
            },
            {
                "id": "opencode-v2",
                "name": "OpenCode (legacy)",
                "version": "1.1.0",
                "distribution": {"binary": {"darwin-aarch64": {"cmd": "./opencode", "args": ["acp"]}}},
            },
        ]
    }
    merged = merge_acp_registry_entries(parse_official_acp_registry_payload(payload, platform_key="darwin-aarch64"))
    ids = [e.entry_id for e in merged]
    assert "antigravity-acp" not in ids
    assert "gemini" not in ids
    assert "opencode" not in ids
    assert "opencode-v2" not in ids
    assert ids.count("gemini-cli-acp") == 1
    assert ids.count("opencode-acp") == 1
    by_id = {e.entry_id: e for e in merged}
    assert by_id["gemini-cli-acp"].version == "0.74.1"
    assert by_id["opencode-acp"].version == "1.2.0"
    assert is_antigravity_preset_id("antigravity-acp") is True
    resolved_ag = get_acp_registry_entry("antigravity-acp")
    assert resolved_ag is not None
    assert resolved_ag.entry_id == ANTIGRAVITY_PRESET_ID


async def test_registry_source_change_ignores_fresh_and_offline_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lib.agent.acp_registry import ACP_REGISTRY_URL_ENV, save_cached_acp_registry

    save_cached_acp_registry(
        {"agents": [{"id": "old", "name": "Old", "distribution": {"npx": {"package": "old"}}}]},
        data_root=tmp_path,
        source_url="https://old.invalid",
    )
    monkeypatch.setenv(ACP_REGISTRY_URL_ENV, "https://new.invalid")
    offline = AsyncMock()
    offline.get.side_effect = OSError("offline")
    entries, source = await fetch_acp_registry_entries(data_root=tmp_path, http_client=offline)
    offline.get.assert_awaited_once_with("https://new.invalid")
    assert source == "builtin"
    assert all(entry.entry_id != "old" for entry in entries)
    assert get_acp_registry_entry("old", data_root=tmp_path, load_from_disk=True) is None
