---
id: agent-engines
title: Harnesses, MCP, and Memory
sidebar_position: 9
---

# Harnesses, MCP, and Memory {#agent-engines}

ArcReel 1.0.0 decouples the embedded ArcReel Agent runtime from the creative capability layer, allowing you to choose across multiple Harnesses while sharing one loopback MCP toolset, a unified third-party MCP server registry, cross-Harness skills, and dual-scope LLM Wiki memory.

## 1. Harnesses and Four-Protocol Routing {#engines-and-routing}

ArcReel ships four Harness drivers covering five agent ecosystems:

| Harness | Driver | Supported Sources | Native Fork |
| --- | --- | --- | --- |
| Claude Code | `claude_code` | Official subscription OAuth direct connection, unified provider (Anthropic Messages text models) | Supported |
| Codex | `codex` | Official subscription OAuth direct connection, unified provider (OpenAI Responses text models) | Summary branch |
| Pi | `pi` | Unified provider (default for OpenAI Chat Completions / Gemini; also supports Anthropic Messages / OpenAI Responses via Harness override) | Summary branch |
| Antigravity | Shared `acp` | Official subscription OAuth direct connection (via shared ACP driver) | Summary branch |
| Custom Local ACP | Shared `acp` | Local literal command or supported ACP registry entry | Summary branch |

ArcReel Agent supports two source categories:

- **Provider API models**. Configure a key and enable text models under Settings → Providers & Models. In My Agents, choose the provider and a Harness that supports the model’s protocol.
  - **Anthropic Messages** → Claude Code by default (overrideable to Pi)
  - **OpenAI Responses** → Codex by default (overrideable to Pi)
  - **OpenAI Chat Completions / Gemini** → Pi
- **Direct Agent connections**: configure official subscription OAuth sign-in or custom local ACP commands under Settings → Agent; the composer displays the Harness type explicitly for direct connections.

> Unified provider API keys are injected only into the isolated session subprocess environment or session-scoped temporary config. ArcReel never writes them into the global process environment and never modifies your host CLI configuration files.

You can run multiple sessions bound to different provider credentials or direct Agent connections concurrently within the same project. While a session is idle, you can switch provider models or direct connections on the same Harness, reasoning effort, and the four-level permission mode (`approval-required` < `auto-accept-edits` < `auto` < `full-access`, defaulting to `auto`) from the chat composer; to switch to a different underlying Harness, start a new session. Models you favorite in the model picker stay favorited across all sessions. If the current Harness does not support the selected permission mode, the session downgrades to the closest safer mode the Harness supports, and the chat composer shows the mode in effect and why; if no safer supported mode exists, or if the Harness cannot enforce `approval-required`, the session refuses to start rather than upgrading or downgrading. See [Permission Modes and Downgrade Behavior](#permission-modes) for tier rules and `root` environment limits.

When the Agent requests storyboard grids, the approval card lists eligible shots and explains skips. Only eligible groups contribute to the estimate and run through `submit_generation`.

### Permission Modes and Downgrade Behavior {#permission-modes}

Embedded sessions enforce approvals for ArcReel tools according to each tool's declared risk category (read-only, edit, paid generation, destructive delete/overwrite). Mixed batches are approved once at the highest risk in the batch; denying a batch writes nothing and sends no upstream request.

| Permission Mode | UI Label | Auto-Allowed (ArcReel Tools) | Still Prompts for Approval |
| --- | --- | --- | --- |
| `approval-required` | Approval required | Read-only operations only | Edits, paid generation, destructive operations |
| `auto-accept-edits` | Auto-accept edits | Read-only and edits | Paid generation (including batch generation), destructive operations |
| `auto` (default) | Auto | Delegated to Harness-native judgment when supported; otherwise read-only, edits, and paid generation | Calls flagged by Harness-native judgment; otherwise destructive operations only |
| `full-access` | Full access | All operations | None |

Approval cards offer **Allow for session** only for **project edits (`edit`) and Harness file writes (`file_write`)**, authorized separately per category so matching operations stop prompting within the current session; tightening the permission mode requires re-authorization. Paid generation (`generate`, including batch generation), destructive operations, shell commands, and interactive authorization for third-party MCP tools (`mcp_elicitation`) do not offer **Allow for session** and prompt on each call whenever not auto-allowed by the active permission mode.

**Docker and `root` permission limits—and how to handle them**:

The official Docker image aligns mounted volume ownership on startup and switches to the non-root `arcreel` user (UID 1000), allowing Claude Code to use all four permission modes including **Full access**. If you run ArcReel as `root` (`euid == 0`) in a custom setup or older image, Claude Code disables **Full access** while keeping **Approval required**, **Auto-accept edits**, and **Auto**—requesting **Full access** automatically downgrades to **Auto** with the reason shown in the UI. Separately, if the Claude Code CLI or account does not support native **Auto** at session start, ArcReel falls back to **Auto-accept edits**, where paid generation still prompts on each call. See [Container Permissions and Runtime Boundaries](../ops/deployment.md#container-permissions-and-sandbox) for full runtime details. To restore all four modes or reduce repeated prompts, choose one of the following:

- **Use the updated official Docker image or a non-root user**: avoiding `root` enables **Full access** on Claude Code.
- **Switch to a Harness without the `root` restriction**: Codex and Pi support all four permission modes even under `root`. The official Docker image pre-bundles standalone Pi (`/opt/pi`) and Node.js; for Anthropic Messages or OpenAI Responses unified provider models, edit the Agent under **My Agents** to switch its Harness to **Pi**, or select an OpenAI Chat Completions / Gemini model routed to Pi.

### Queue, steer, and rewrite messages {#queued-messages}

When an approval card appears, choose **Allow** or **Deny** for the current request. To request changes, type your feedback in the composer and send it. This declines the request and gives the Agent your feedback. Your original message draft returns after review. Use **Stop reply** to interrupt the entire turn. The permission menu lists only modes supported by the active Harness.

You can send more messages while the agent works. The server keeps pending messages across restarts. You can edit, delete, or reorder them until delivery starts. The server sends the first message once the current turn ends and all questions and approvals have been resolved.

- To add instructions to the current turn, select **Interject** on a pending message. If the Harness does not support steering, choose **Run next** to move it to the front of the queue.
- After an interruption, check the queue. When the session is idle, you can select **Send now**. The server checks events and task receipts. If delivery remains uncertain, the message shows **Unknown** and will not be resent automatically. Check the conversation and tasks before asking for another generation.
- To rewrite a sent message, clear the remaining pending messages first, then select **Stop and continue from here**. ArcReel tries to fork immediately before that message. If the Harness cannot fork at that exact point, a new session receives only a text summary of the earlier conversation and your replacement message. The original session stays available for reading. Existing generation tasks remain accessible and are neither cancelled nor resubmitted.

### CLI Detection and Path Configuration {#cli-lifecycle}

Open **Settings → Agent → Harness** to check installation status, version, and path source for Claude Code, Codex, Pi, and Antigravity / ACP, or specify an explicit executable path for any Harness. Under **Runtime settings**, adjust concurrent sessions and the idle cleanup delay.

1. Open **My Agents** and select **Add Agent**. For **Provider models**, enter a name and choose a provider and Harness. Use all compatible models or select a subset. New sessions use the first available model if you leave the default unset.
2. For **Subscription account (OAuth)**, select **Connect account** on the Claude Code, Codex or Antigravity card and sign in. For **Local ACP program**, choose a preset or select **Custom command** to enter a command and arguments. Both options accept multiple model IDs. You can also select models detected for the subscription. Leave the default unset to use the CLI default.
3. Click **Set as default** on a card. Click **Edit** to adjust that Agent’s reasoning effort. **Default permission for new sessions** at the top applies to all Agents. Existing sessions and production models stay unchanged.

In **My Agents**, click **Send test message** on a ready card to send a real request immediately. This may incur charges or use subscription quota. Each Agent sends the message through its own Harness. If the model used for the test does not support the Agent’s saved reasoning effort, the test uses the Harness default and leaves the saved setting unchanged. Subscription Agents check sign-in first, and local ACP Agents complete a handshake first. The card streams the reply and shows the elapsed time when the test finishes. Click **Stop** to end the test. Requests already sent may still incur charges.

The test session starts in an empty temporary directory, and ArcReel denies all approval requests. These measures do not provide an OS-level filesystem sandbox. A custom local ACP command can still access files elsewhere with the permissions of the account running it. Run only commands you trust.

Agents using a subscription or a local ACP program keep their original Harness so existing sessions can resume. Add a new Agent to use another Harness. You can change the Harness for a provider-backed Agent. Existing sessions keep their original configuration.

Multiple Agents can share a provider. Select **Clone Agent** on a card and edit the copy’s name, models or reasoning effort. The composer groups models and favorites by Agent. Choosing an Agent, model or reasoning effort for a new session updates Settings. Deleting the default Agent promotes the oldest remaining ready Agent. Chat history is retained.

The Docker runtime image pre-bundles the standalone [Pi release](https://github.com/earendil-works/pi/releases) (`/opt/pi`) and Node.js so unified provider API-key users work out of the box. Claude Code, Codex, Antigravity, and other local ACP agents reuse executables on the runtime environment's `PATH` (the host for source deployments, or binaries installed/mounted inside the container for Docker deployments) or an explicit configured path (local ACP presets also discover and cache entries from the official ACP Registry). For a manual npm installation of Pi in source deployments, run `npm install -g @earendil-works/pi-coding-agent`.

ArcReel checks explicit paths first, then the matching environment variable, then the login shell `PATH`. When invoking Pi with a provider API key, ArcReel probes `--version` to select the key reference format and defaults to modern explicit environment variable references if a wrapper script does not print a version number.

## 2. OAuth Sign-In and Team Compliance Guidance {#oauth-and-compliance}

Subscription sign-in strictly delegates to each Harness's official unmodified CLI flow. ArcReel never reverse-engineers or holds upstream private OAuth client secrets.

### 2.1 Local Browser Sign-In {#oauth-local}

On a workstation with a desktop browser, open Settings → Agent, add a subscription connection, and start sign-in to launch the official browser authorization flow. If you have already signed in via the host terminal, ArcReel detects and reuses the existing login state.

### 2.2 Headless Remote and Docker Sign-In {#oauth-remote}

On a headless Linux server or inside a Docker container, ArcReel presents a device-code flow or an "Open authorization page → paste callback URL" flow directly in the web UI, requiring no SSH terminal access.

To preserve sign-in state across container rebuilds, mount the per-Harness state volumes (`claude_data`, `codex_data`, `gemini_data`, `pi_data`); if any connection configures a custom `state_dir` outside those four defaults, mount and persist that directory as well (Antigravity multi-profile isolation separates `--gemini-dir`, `--app-data-dir`, and file-backed token storage; see [Persistent Directories](../ops/deployment.md#sqlite-volumes) and [Backup and Restore](../ops/deployment.md#backup-and-restore)). On cold resume, if the signed-in subscription account differs from the one that created the session, the composer shows a non-blocking notice and continuing uses the currently signed-in account.

### 2.3 Team-Shared Instance Compliance Guidance {#team-compliance}

> **For team-shared self-hosted instances, use commercial / pay-as-you-go (metered) unified provider API keys** permitted for team use instead of sharing a single personal subscription OAuth account or a single-seat personal API subscription plan (for example, Volcengine Ark Agent Plan terms also restrict API keys to single-seat personal use). Always follow the provider's terms of service; metered unified provider keys also let you review estimated costs in Settings → Usage & cost.

## 3. Unified MCP Registry and External Agent Access {#mcp-registry}

Every embedded session automatically mounts the built-in `arcreel` loopback Streamable HTTP MCP server (listening on `127.0.0.1` only, authenticated via revocable `Authorization: Bearer` headers), sharing the exact same single-source Agent toolset and unified async batch-handle contract with external `/mcp`.

Both hosts show the same risk information for shared tools. MCP annotations identify read-only and destructive operations. Tool descriptions distinguish edits from paid generation. A batch takes the highest risk of its operations. The external host decides which calls to allow.

If you have saved permission rules, review them after upgrading. Use `estimate_generation` to check a quote and `submit_generation` to submit a paid batch. Use `create_timeline` to start from a script and `copy_timeline` to copy an existing cut. Use `rename_timeline`, `restore_timeline_revision` and `delete_timeline` to manage timelines. Rules for the old names `generate_videos` and `manage_timeline` do not apply to these tools.

### 3.1 Connecting an External Agent to ArcReel (Remote MCP) {#external-agent-mcp}

To connect an external agent, open **Settings → Agent → External Access**. Access to `/mcp` requires a token starting with `arc-`. Save the full token when you create it. The token list shows only the prefix.

- **Automatic setup** — Have your token ready and send the copied prompt to your agent. It installs `ArcReel/skills`, configures `/mcp`, asks for your token and calls `list_projects` to verify the connection.
- **Manual setup** — Check that you have an active token or create one. The page shows the current instance’s `/mcp` endpoint. Select your client and copy the command or configuration. A token you just created on this page is filled in automatically. Keep the resulting command or file private and out of version control. Selecting **Hide token**, revoking the token, leaving the page or reloading it clears the temporary value. If you see `<YOUR_ARC_TOKEN>`, replace it with the full token.
  - **Claude Code** — Run the copied command in a terminal.
  - **Codex** — Add the configuration to `~/.codex/config.toml`. If the configuration uses `bearer_token_env_var`, run `export ARCREEL_API_KEY=<YOUR_ARC_TOKEN>` in the same terminal before starting Codex.
  - **Cursor** — Add the configuration to `.cursor/mcp.json`.
  - **Generic JSON** — Use this for other MCP clients that support Streamable HTTP.

See [Environment Variables](../ops/deployment.md#environment-variables) for remote access and reverse-proxy requirements (HTTPS, SSE streaming, `CORS_ORIGINS` allowlisting, and mandatory `arc-` token authentication even when `AUTH_ENABLED=false`).

### 3.2 Registering Third-Party MCP Servers for Embedded Agents {#third-party-mcp}

**Settings → Agent → MCP servers** opens with **Entire instance (all projects)** selected. Changes at this scope affect all projects. To change just one project, select it in the scope menu and verify its name before adding a server or overriding an inherited switch. Session overrides apply only to the corresponding session.

- **Three-layer precedence**: instance → project → session overrides, supporting both `stdio` and `http` transports.
- **Encrypted secret storage**: sensitive environment variables, headers, and client secrets are stored in the server-side `SecretStore` or expanded via `${ENV_VAR}`, never saved as plaintext in config files.
- **Read-only local CLI discovery and import**: scans existing Claude Code, Codex, and Antigravity MCP configs on the host for one-click import without ever writing back to external CLI config files. Import automatically strips hardcoded secrets matching built-in sensitive key/header name and value-prefix rules, but custom auth headers outside those patterns may remain in plain fields—review imported environment variables and headers after import and move any sensitive values into encrypted secret fields.
- **Isolation boundaries**: process-environment filtering ensures third-party MCP subprocesses do not receive `ARCREEL_API_TOKEN` or media provider secrets via environment variables. However, credentials of enabled third-party MCP servers are visible to that session's CLI/MCP runtime environment, and `stdio` subprocesses run as the same OS user as ArcReel with the same file-read permissions (including credential files on disk); see [Container Permissions and Runtime Boundaries](../ops/deployment.md#container-permissions-and-sandbox) and the [threat model](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md). Child sessions inherit the parent permission ceiling and cannot delegate again.

## 4. Dual-Scope LLM Wiki Memory {#llm-wiki-memory}

ArcReel provides both project memory (`<project>/.arcreel/memory/`) and user memory (`<data_root>/users/<user_id>/memory/`) using a pure Markdown LLM Wiki model shared across all embedded Harnesses and external `/mcp`, with zero extra LLM/Embedding API key or external vector database requirements:

- **Directory structure**: each scope maintains `index.md` (compatible with legacy `MEMORY.md` L0 summary indexes), an append-only `log.md`, and topic pages with lightweight frontmatter and `[[wiki-links]]`.
- **10 dual-scope MCP tools**: five project-scope and five user-scope tools (`list`, `search`, `read`, `write`, `delete`), maintained autonomously by the authenticated agent following the Ingest / Query / Lint conventions in shared `AGENTS.md`.
- **Portable search across SQLite and PostgreSQL**: search indexing uses the portable `agent_memory_search_docs` table, incrementally refreshes after UI edits, tool writes, manual disk edits, or trash restores, and can be rebuilt from Markdown at any time.
- **Project trash semantics**: deleting a project memory entry moves it to the project trash (restorable for 30 days). Project memory is excluded from project ZIP archive exports.
