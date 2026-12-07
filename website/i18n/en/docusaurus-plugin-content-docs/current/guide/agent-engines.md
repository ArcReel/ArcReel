---
id: agent-engines
title: Agent Engines, MCP, and Memory
sidebar_position: 9
---

# Agent Engines, MCP, and Memory {#agent-engines}

ArcReel 1.0.0-rc decouples the embedded ArcReel Agent runtime from the creative capability layer, allowing you to choose across multiple agent engines while sharing one loopback MCP toolset, a unified third-party MCP server registry, cross-engine skills, and dual-scope LLM Wiki memory.

## 1. Multi-Agent Engines and Four-Protocol Routing {#engines-and-routing}

ArcReel ships four engine drivers covering five agent ecosystems:

| Agent Engine | Driver | Supported Connection Modes | Native Fork |
| --- | --- | --- | --- |
| Claude Code | `claude_code` | Official subscription OAuth, Anthropic Messages upstream API key | Supported |
| Codex | `codex` | Official subscription OAuth, OpenAI Responses upstream API key | Summary branch |
| Pi | `pi` | OpenAI Chat Completions / Gemini / multi-protocol gateway upstream API key | Summary branch |
| Antigravity | Shared `acp` | Official subscription OAuth (via shared ACP driver) | Summary branch |
| Custom Local ACP | Shared `acp` | Local literal command or supported ACP registry entry | Summary branch |

When adding an **Upstream API Key** connection, the UI organizes connections by wire protocol and automatically routes them to the matching engine (with an optional override in the Advanced section):

- **Anthropic Messages** → Claude Code
- **OpenAI Responses** → Codex
- **OpenAI Chat Completions gateways / Gemini / multi-protocol aggregators** → Pi

> Upstream API keys are injected only into the isolated session subprocess environment or session-scoped temporary config. ArcReel never writes them into the global process environment and never modifies your host CLI configuration files.

You can run multiple sessions bound to different connections concurrently within the same project. While a session is idle, you can switch connections of the same engine, the main model, reasoning effort, and the four-level permission mode (`approval-required` < `auto-accept-edits` < `auto` < `full-access`, defaulting to `full-access`) from the chat composer; to switch to a different underlying engine, start a new session.

### CLI Detection and Managed Installation {#cli-lifecycle}

ArcReel resolves agent CLIs in the order: **explicit configured path > ArcReel managed directory (`runtime/managed-cli`) > login shell PATH**. Under Settings → ArcReel Agent → Agent Connections you can inspect installation status: Claude Code, Codex, and Antigravity support one-click install or update of checksum-verified managed releases (upgrades use active-session leases so in-flight conversations are never interrupted); **Pi does not ship a managed distribution** and must be installed manually (for example `npm install -g @mariozechner/pi-coding-agent`) or configured via an explicit executable path. Explicit CLI paths are validated with `realpath` and rejected if they point inside any project directory or inside the data root outside `runtime/managed-cli`.

## 2. OAuth Sign-In and Team Compliance Guidance {#oauth-and-compliance}

Subscription sign-in strictly delegates to each engine's official unmodified CLI flow. ArcReel never reverse-engineers or holds upstream private OAuth client secrets.

### 2.1 Local Browser Sign-In {#oauth-local}

On a workstation with a desktop browser, open Settings → ArcReel Agent → Agent Connections, add a subscription connection, and start sign-in to launch the official browser authorization flow. If you have already signed in via the host terminal, ArcReel detects and reuses the existing login state.

### 2.2 Headless Remote and Docker Sign-In {#oauth-remote}

On a headless Linux server or inside a Docker container, ArcReel presents a device-code flow or an "Open authorization page → paste callback URL" flow directly in the web UI, requiring no SSH terminal access.

To preserve sign-in state across container rebuilds, mount the per-engine state volumes (`claude_data`, `codex_data`, `gemini_data`, `pi_data`); if any connection configures a custom `state_dir` outside those four defaults, mount and persist that directory as well (see [Persistent Directories](../ops/deployment.md#sqlite-volumes) and [Backup and Restore](../ops/deployment.md#backup-and-restore)). On cold resume, when the underlying engine reports an explicit account identity (such as an email or account ID), ArcReel verifies host and account identity and blocks sending on mismatch to prevent silent cross-account mixing; note that when Antigravity does not return an email, identity falls back to `state_dir`, so switching accounts within the same state directory cannot be detected automatically.

### 2.3 Team-Shared Instance Compliance Guidance {#team-compliance}

> **For team-shared self-hosted instances, use commercial / pay-as-you-go (metered) Upstream API Key connections** permitted for team use instead of sharing a single personal subscription OAuth account or a single-seat personal API subscription plan (for example, Volcengine Ark Agent Plan terms also restrict API keys to single-seat personal use). Always follow the provider's terms of service; metered upstream API key connections also keep cash reference spend clearly tracked in Usage Records.

## 3. Unified MCP Server Registry {#mcp-registry}

Every embedded session automatically mounts the built-in `arcreel` loopback Streamable HTTP MCP server (listening on `127.0.0.1` only, authenticated via revocable `Authorization: Bearer` headers), sharing the exact same single-source Agent toolset and unified async batch-handle contract with external `/mcp`.

Under Settings → MCP Services, you can register and toggle third-party MCP servers once and share them across all embedded engines:

- **Three-layer precedence**: instance → project → session overrides, supporting both `stdio` and `http` transports.
- **Encrypted secret storage**: sensitive environment variables, headers, and client secrets are stored in the server-side `SecretStore` or expanded via `${ENV_VAR}`, never saved as plaintext in config files.
- **Read-only local CLI discovery and import**: scans existing Claude Code, Codex, and Antigravity MCP configs on the host for one-click import without ever writing back to external CLI config files. Import automatically strips hardcoded secrets matching built-in sensitive key/header name and value-prefix rules, but custom auth headers outside those patterns may remain in plain fields—review imported environment variables and headers after import and move any sensitive values into encrypted secret fields.
- **Isolation boundaries**: process-environment filtering ensures third-party MCP subprocesses do not receive `ARCREEL_API_TOKEN` or media provider secrets via environment variables. However, credentials of enabled third-party MCP servers are visible to that session's CLI/MCP runtime environment, and `stdio` subprocesses run as the same OS user as ArcReel with the same file-read permissions (including credential files on disk); see [Container Permissions and Runtime Boundaries](../ops/deployment.md#container-permissions-and-sandbox) and the [threat model](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md). Visual review child sessions (`delegate_task(role="review")`) mount no third-party MCP servers and receive a server-enforced read-only `arcreel` MCP token subset; this token restricts the `arcreel` MCP tool surface only and does not restrict host shell or filesystem capabilities of custom local ACP executables, so do not treat it as a general-purpose read-only sandbox.

## 4. Dual-Scope LLM Wiki Memory {#llm-wiki-memory}

ArcReel provides both project memory (`<project>/.arcreel/memory/`) and user memory (`<data_root>/users/<user_id>/memory/`) using a pure Markdown LLM Wiki model shared across all embedded engines and external `/mcp`, with zero extra LLM/Embedding API key or external vector database requirements:

- **Directory structure**: each scope maintains `index.md` (compatible with legacy `MEMORY.md` L0 summary indexes), an append-only `log.md`, and topic pages with lightweight frontmatter and `[[wiki-links]]`.
- **10 dual-scope MCP tools**: five project-scope and five user-scope tools (`list`, `search`, `read`, `write`, `delete`), maintained autonomously by the authenticated agent following the Ingest / Query / Lint conventions in shared `AGENTS.md`.
- **Portable search across SQLite and PostgreSQL**: search indexing uses the portable `agent_memory_search_docs` table, incrementally refreshes after UI edits, tool writes, manual disk edits, or trash restores, and can be rebuilt from Markdown at any time.
- **Project trash semantics**: deleting a project memory entry moves it to the project trash (restorable for 30 days). Project memory is excluded from project ZIP archive exports.
