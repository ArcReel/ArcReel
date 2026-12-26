---
id: agent-engines
title: Harnesses, MCP, and Memory
sidebar_position: 9
---

# Harnesses, MCP, and Memory {#agent-engines}

ArcReel 1.0.0 decouples the embedded ArcReel Agent runtime from the creative capability layer, allowing you to choose across multiple Harnesses while sharing one loopback MCP toolset, a unified third-party MCP server registry, cross-Harness skills, and global and project memory.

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

You can run several sessions in the same project. When a session is idle, use the composer to change its provider model or direct connection, reasoning effort and permission mode. Start a new session to switch Harnesses. Favorite models appear across sessions.

### Session permissions {#session-permissions}

Your instructions set the scope of work. The permission mode determines when the Agent needs approval. For example, "Estimate the cost without generating images" ends at the estimate even with Full access. If you request a complete episode, the Agent can continue through authorized steps.

| Mode | Approval for project tools |
| --- | --- |
| Approval required `approval-required` | Reads run directly. Edits, generation, deletes and overwrites require approval. |
| Auto-accept edits `auto-accept-edits` | Reads and edits run directly. Generation, deletes and overwrites require approval. |
| Auto `auto` (default) | The Harness decides when to ask. Without native review, only deletes and overwrites require approval. |
| Full access `full-access` | All operations run directly, including paid generation, deletes and overwrites. |

The composer shows the effective mode. If your selection is unavailable, the session uses a stricter supported mode and explains why. A Harness that cannot enforce Approval required cannot start a session. Child sessions cannot exceed the parent's permissions. External `/mcp` hosts manage their own approvals.

Approval cards offer **Allow for session** only for **project edits (`edit`) and Harness file writes (`file_write`)**, authorized separately per category so matching operations stop prompting within the current session; tightening the permission mode requires re-authorization. Paid generation (`generate`, including batch generation), destructive operations, shell commands, and interactive authorization for third-party MCP tools (`mcp_elicitation`) do not offer **Allow for session** and prompt on each call whenever not auto-allowed by the active permission mode.

**Docker and `root` permission limits—and how to handle them**:

The official Docker image aligns mounted volume ownership on startup and switches to the non-root `arcreel` user (default UID 1000, adjusted automatically to `PUID`/`PGID` or the non-root host owner of `/app/projects`), allowing Claude Code to use all four permission modes including **Full access**. If you run ArcReel as `root` (`euid == 0`) in a custom setup or older image, Claude Code disables **Full access** while keeping **Approval required**, **Auto-accept edits**, and **Auto**—requesting **Full access** automatically downgrades to **Auto** with the reason shown in the UI. Separately, if the Claude Code CLI or account does not support native **Auto** at session start, ArcReel falls back to **Auto-accept edits**, where paid generation still prompts on each call. See [Container Permissions and Runtime Boundaries](../ops/deployment.md#container-permissions-and-sandbox) for full runtime details. To restore all four modes or reduce repeated prompts, choose one of the following:

- **Use the updated official Docker image or a non-root user**: avoiding `root` enables **Full access** on Claude Code.
- **Switch to a Harness without the `root` restriction**: Codex and Pi support all four permission modes even under `root`. The official Docker image pre-bundles standalone Pi (`/opt/pi`) and Node.js; for Anthropic Messages or OpenAI Responses unified provider models, edit the Agent under **My Agents** to switch its Harness to **Pi**, or select an OpenAI Chat Completions / Gemini model routed to Pi.

Click the model name in the composer to open the picker at the active Agent. Click a model on the right to switch. Models with the same name show their IDs. The menu between the model and permissions controls reasoning effort. The default is Medium when available, otherwise the first supported level. Models that explicitly lack reasoning support have no effort menu. Local ACP sessions use the levels reported by the program when available.

Type `@` or choose **+ → Mention a project item** to search episodes, loaded shots, characters, scenes, props, and products. The current view appears first. Use the arrow keys to select an item, Enter to add it, or Esc to close the list. Add multiple items and remove each with its × button. Changing views leaves your references unchanged. The Agent uses only the message text when generating a session title.

New sessions started by splitting the source with AI, generating or rewriting a script, or breaking an episode into shots use the action name as the title. Existing sessions keep their titles. To rename a session, click its title at the top of the Agent panel. Press Enter or click elsewhere to save, or press Esc to cancel.

When the Agent requests storyboard grids, the approval card lists eligible shots and explains skips. Only eligible groups contribute to the estimate and run through `submit_generation`.

### Queue, steer, and rewrite messages {#queued-messages}

When an approval card appears, choose **Allow** or **Deny** for the current request. To request changes, type your feedback in the composer and send it. This declines the request and gives the Agent your feedback. Your original message draft returns after review. Use **Stop reply** to interrupt the entire turn. The permission menu lists only modes supported by the active Harness.

You can send more messages while the agent works. The server keeps pending messages across restarts. You can edit, delete, or reorder them until delivery starts. The server sends the first message once the current turn ends and all questions and approvals have been resolved.

- To add instructions to the current turn, select **Interject** on a pending message. If the Harness does not support steering, choose **Run next** to move it to the front of the queue.
- After an interruption, check the queue. When the session is idle, you can select **Send now**. The server checks events and task receipts. If delivery remains uncertain, the message shows **Unknown** and will not be resent automatically. Check the conversation and tasks before asking for another generation.
- To rewrite a sent message, clear the remaining pending messages first, then select **Stop and continue from here**. ArcReel tries to fork immediately before that message. If the Harness cannot fork at that exact point, a new session receives only a text summary of the earlier conversation and your replacement message. The original session stays available for reading. Existing generation tasks remain accessible and are neither cancelled nor resubmitted.

### CLI Detection and Path Configuration {#cli-lifecycle}

Open **Settings → Agent → Harness** to check installation status, version, and path source for Claude Code, Codex, Pi, and Antigravity / ACP, or specify an explicit executable path for any Harness. Once a session is idle and nobody is viewing it, ArcReel keeps the process for 2 minutes if the engine supports resume and 30 minutes otherwise. With a viewer connected, the idle limit is 12 hours. Running sessions and sessions waiting for input are exempt.

1. Open **My Agents**, click **Add Agent**, then choose **Provider models** and a provider. Each Harness lists the number of compatible models and the APIs it supports. If the first model’s default Harness cannot use every model, ArcReel selects the Harness that supports the most models, preferring Pi in a tie. You can then enter a display name. After creation, use **Limit available models** in the edit dialog to narrow the selection. New sessions use the first available model unless you set a default.
2. For **Subscription account**, select **Connect account** on the Claude Code, Codex or Antigravity card and sign in; built-in models appear automatically, and you can append extra model IDs under **Custom models** when editing. For **Local program**, choose a preset or select **Custom command** to enter a command and arguments, and add custom model IDs in the edit dialog if needed. Leave the default unset to use the CLI default.
3. Under **New sessions**, open **Default Model** to choose an Agent, search for models, or star favorites. Hover over a model or focus it with the keyboard, then choose a reasoning effort on the right to save both settings together. This column is hidden for models that don’t support reasoning effort. You can also choose **Set as default** from an Agent’s card menu to clear the previous model and reasoning effort preferences. **Permissions** applies to new sessions for all Agents. Existing sessions and production models stay unchanged.

In **My Agents**, click **Send test message** on a ready card to send a real request immediately. This may incur charges or use subscription quota. Each Agent sends the message through its own Harness. Provider Agents use the first available model. Direct connections use the CLI default. Tests choose a reasoning effort based on model capabilities and leave new session defaults unchanged. Subscription Agents check sign-in first, and local ACP Agents complete a handshake first. The card streams the reply and shows the elapsed time when the test finishes. Click **Stop** to end the test. Requests already sent may still incur charges.

The test session starts in an empty temporary directory, and ArcReel denies all approval requests. These measures do not provide an OS-level filesystem sandbox. A custom local ACP command can still access files elsewhere with the permissions of the account running it. Run only commands you trust.

Agents using a subscription or a local ACP program keep their original Harness so existing sessions can resume. Add a new Agent to use another Harness. You can change the Harness for a provider-backed Agent. Existing sessions keep their original configuration.

Multiple Agents can share a provider. Select **Add Agent**, choose the same provider, and set the name and available models for each Agent. The composer groups models and favorites by Agent. Choosing an Agent, model or reasoning effort for a new session updates Settings. Deleting the default Agent promotes the oldest remaining ready Agent. Chat history is retained.

The Docker image includes the standalone [Pi release](https://github.com/earendil-works/pi/releases) (`/opt/pi`) and Node.js. For a source deployment, install Pi with `npm install -g @earendil-works/pi-coding-agent`. You can discover other local ACP programs through the official ACP Registry.

On Linux or macOS, open **Settings → Agent → Harness** to check for updates and install Claude Code, Codex, Antigravity or Pi with one click. The **Update** action appears once a newer version is detected. ArcReel runs the official installer or verifies the official release archive on the server and checks the version before switching, and you can cancel during installation. When an in-use Harness has an update, Settings navigation, My Agents, and session failure cards show a quiet prompt. Keep the Docker data volume when rebuilding the container. It stores command links in `runtime/cli-bin` and installation files in `runtime/managed-cli`.

ArcReel checks your custom path, the matching environment variable, the ArcReel managed directory, Pi bundled with Desktop, and the system and login shell `PATH`, in that order. Updating a system or bundled installation creates a separate managed copy that takes priority. The original files stay intact. If you set a custom path or an environment variable such as `ARCREEL_PI_CLI_PATH`, update that copy manually or clear the override to use the managed version.

On Windows x64 or ARM64, open **Settings → Agent → Harness** to install or update Pi. ArcReel uses the system `curl.exe` to download the official ZIP archive, checks its SHA-256 checksum, and runs `pi.exe --version`. If the installation fails or you cancel it, the previous version stays available. Running sessions can keep using their previous version of Pi. On a clean shutdown, ArcReel keeps the current and previous versions and any versions referenced by custom paths, then removes unused older versions.

To install Claude Code, Codex, or Antigravity, run the official command shown on the Harness card in PowerShell. Refresh the status. ArcReel checks each tool’s default installation directory. It does not add the private installation folders for Codex, Antigravity, or managed Pi to the search path for custom ACP commands. If you installed Codex with npm, use npm to update it. Antigravity updates automatically in the background.

Windows supports native `.exe` files and npm-generated Node.js launchers (`.cmd` or `.bat`). For npm launchers, make sure `node.exe` is in the same directory or on the service process’s `PATH`. If installation fails, the Harness card shows a redacted error summary.

#### When One-Click Installation Fails or Official Hosts Are Unreachable {#cli-install-network}

If your environment cannot reach `claude.ai`, `chatgpt.com`, `antigravity.google`, or GitHub Releases directly, choose the option that fits your setup:

- **Use unified provider models without installing Claude Code or Codex**: Desktop builds and the official Docker image pre-bundle Pi. When adding or editing a provider-backed Agent under **Settings → Agent → My Agents**, select **Pi** as the Harness to use OpenAI Chat Completions, Gemini, or Anthropic Messages and OpenAI Responses text models (via Harness override) without installing the Claude Code CLI.
- **Run one-click installation through a proxy**: One-click installation and updates inherit the ArcReel service process's `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, and `NO_PROXY` environment variables (for Docker, set them under the service's `environment` in Compose and recreate the container). The **GitHub proxy** in **Skills Market** only applies to update checks made through the GitHub API (such as Pi and the Codex GitHub fallback source); it does not proxy downloads of official install scripts or release archives.
- **Install manually and configure the path**: Install the CLI manually in an environment with network or proxy access (using the official installer or npm), then refresh status under **Settings → Agent → Harness** or enter the explicit executable path. You can also set `ARCREEL_CLAUDE_CLI_PATH`, `ARCREEL_CODEX_CLI_PATH`, `ARCREEL_ACP_CLI_PATH`, or `ARCREEL_PI_CLI_PATH`.

When invoking Pi with a provider API key, ArcReel probes `--version` to select the key reference format and defaults to modern explicit environment variable references if a wrapper script does not print a version number.

## 2. OAuth Sign-In and Team Compliance Guidance {#oauth-and-compliance}

Subscription sign-in strictly delegates to each Harness's official unmodified CLI flow. ArcReel never reverse-engineers or holds upstream private OAuth client secrets.

### 2.1 Local Browser Sign-In {#oauth-local}

Add a subscription account in **Settings → Agent → My Agents**. ArcReel detects an existing CLI sign-in on the server. Otherwise select **Get authorization link**, then **Open authorization page**, or copy the link into your browser. Sign-in finishes automatically when the browser can reach the local CLI callback.

### 2.2 Headless Remote and Docker Sign-In {#oauth-remote}

In remote or Docker environments, Codex prefers a one-time device code: open the authorization page and enter the code shown in the dialog to finish automatically. If the upstream account or organization disables device-code sign-in, ArcReel automatically falls back to pasting the full callback URL. Claude Code and Antigravity prompt for either an authorization code or the full callback URL depending on the authorization flow. If Antigravity's initial status check takes too long on a cold start, the dialog avoids blocking and lets you start sign-in directly.

To preserve sign-in state across container rebuilds, mount the per-Harness state volumes (`claude_data`, `codex_data`, `gemini_data`, `pi_data`); if any connection configures a custom `state_dir` outside those four defaults, mount and persist that directory as well (Antigravity multi-profile isolation separates `--gemini-dir`, `--app-data-dir`, and file-backed token storage; see [Persistent Directories](../ops/deployment.md#sqlite-volumes) and [Backup and Restore](../ops/deployment.md#backup-and-restore)). On cold resume, if the signed-in subscription account differs from the one that created the session, the composer shows a non-blocking notice and continuing uses the currently signed-in account.

### 2.3 Team-Shared Instance Compliance Guidance {#team-compliance}

> **For team-shared self-hosted instances, use commercial / pay-as-you-go (metered) unified provider API keys** permitted for team use instead of sharing a single personal subscription OAuth account or a single-seat personal API subscription plan (for example, Volcengine Ark Agent Plan terms also restrict API keys to single-seat personal use). Always follow the provider's terms of service; metered unified provider keys also let you review estimated costs in Settings → Usage & cost.

## 3. Unified MCP Registry and External Agent Access {#mcp-registry}

Every embedded session automatically mounts the built-in `arcreel` loopback Streamable HTTP MCP server (listening on `127.0.0.1` only, authenticated via revocable `Authorization: Bearer` headers), sharing the exact same single-source Agent toolset and unified async batch-handle contract with external `/mcp`.

Both hosts show the same risk information for shared tools. MCP annotations identify read-only and destructive operations. Tool descriptions distinguish edits from paid generation. A batch takes the highest risk of its operations. The external host decides which calls to allow.

If you have saved permission rules, review them after upgrading. Use `estimate_generation` to check a quote and `submit_generation` to submit a paid batch. Use `create_timeline` to start from a script or copy an existing cut. Use `export_timeline` for a final cut or Jianying draft. Use `manage_episode` to create or reorder episodes and `delete_episode` to delete one. Use `rename_timeline`, `restore_timeline_revision` and `delete_timeline` to manage timelines. Rules for the old names `generate_videos` and `manage_timeline` do not apply to these tools.

### 3.1 Connecting an External Agent to ArcReel (Remote MCP) {#external-agent-mcp}

Day-to-day production works directly with the built-in ArcReel Agent in the workbench with no external client required. If you prefer driving projects from Claude Code, Codex, Cursor, or another MCP client that supports Streamable HTTP, connect it to this instance's `/mcp` endpoint via External Access.

Open **Settings → Agent → External Access**. Access to `/mcp` requires a token starting with `arc-`. Save the full token when you create it. The token list shows only the prefix.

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

## 4. Global and project memory {#llm-wiki-memory}

Try saying “Remember to use hard cuts between scenes in this film.” The Agent maintains lasting preferences and stable creative rules for the current project by default. Tell it explicitly when a preference applies across projects. Review production rules in **Project settings → Project memory** and shared preferences in **Settings → Agent → Memory**.

Both switches default to on. Turning off either switch keeps saved notes but removes the startup digest and memory tools for that project. The global switch applies to all projects. Previously sent context stays in existing conversations. Start a new conversation for a clean context.

In either list, search the text or reason, filter by kind and check the source and update time. You can add or edit entries manually. **Undo edit** restores the previous version. Undo an archive immediately or restore entries later from **Archived**. Legacy Markdown files are read-only. After the initial import, maintain entries in the memory list.

With memory on, the Agent checks existing notes with `memory_search`, adds or revises entries by ID with `memory_save` and archives duplicate or outdated entries by ID with `memory_forget`. Delegated sessions can only search. The startup digest fits whole entries into a 1,800-character body. All remaining entries are searchable. External `/mcp` calls require a project even for global notes. Discovery checks the global switch and calls also check the target project.

## 5. Creative skills {#creative-skills}

The project Agent checks progress and edits project settings directly. The workbench includes `generate-script` for writing, `generate-assets` for asset sheets, `generate-storyboard` for storyboards and video, `edit-video` for editing and export, and `adapt-custom-endpoint` for custom endpoints. External hosts also get `setup-arcreel-skills` to configure the connection.

### Choose a scope {#skill-scope}

Manage global skills under **Settings → Agent → Skills**. Under **Project settings → Skills**, create a project skill or disable a version for that project. When names match, an enabled project skill takes priority, followed by the global and built-in versions. A project cannot enable a globally disabled version.

Select **New skill**, fill in `name` and `description` at the top of `SKILL.md`, then write the instructions below. Describe when the agent should use this skill. Choose an icon above the editor or add `icon: camera` to the frontmatter. Clear the icon to let the workspace pick one based on the skill name. After saving, type `/` in chat to see the skills you can invoke manually.

In an existing conversation, type `/` at the start of a message without images or `@` references. The **Session commands** group lists commands available for the current engine. Choose **Compact context** and press Enter to send `/compact`. The engine summarizes the conversation to free up context space. In Claude Code and Pi, you can add instructions about what to keep. In Codex, send `/compact` on its own. ACP shows the command only if the engine advertises it. If a turn is running, the command waits in the queue until the turn ends.

When compaction finishes, the chat shows **Context compacted**. If the engine returns a summary, click the label to read it.

If a skill is also named `compact`, selecting it inserts `/skill:compact`. The conversation shows the original command. When you send a compaction command without images, the composer keeps staged `@` references for your next message. Codex treats `/compact keep the storyboard` as a regular message. It includes staged references and can steer a running turn.

In Pi, you can continue the conversation after you stop compaction. If Pi ignores the stop request, ArcReel ends the process and resumes the session when you send your next message.

### Install and update skills {#skill-installation}

In **Import skills**, search skills.sh or enter a GitHub repository such as `owner/repo@v1` or a subdirectory URL. You can also choose or drop a `.zip` or `.skill` file. Select a file to read instructions, references, or scripts. Binary and large files show only their size and SHA-256. Skills with a `scripts/` directory can run code. Install only trusted skills. You can check GitHub skills for updates.

Open any skill and select **Copy as new skill**. Enter a new ID and an optional display name. The copy keeps the supporting files and credits the original. It appears in the current project or global skills list. To reuse a project skill across projects, select **Copy to global skills**. Confirm before backing up and replacing a skill with the same name.

Select **Export ZIP** on any skill except a built-in one. If the check finds possible credentials, remove them from the indicated file and try again. Review every file before sharing because automatic checks can miss secrets. You can also [install from the market](./market.md#browse-entries) or [share your own skill](./market.md#share-to-official-market).

To use an adaptation technique for just one series, install it as a project skill with its own name. Type `/` in chat to check the name and scope, then give a specific instruction such as "Use the suspense adaptation skill to rewrite the opening. Edit the script only." A project skill with the same name replaces the other version while enabled. Check which version is active after disabling it.

You can also run `npx skills` from the project root to install, update or remove project skills. When you open the skill list or export a backup, ArcReel syncs changes from `skills-lock.json` and `.agents/skills/`. The root lockfile lists only enabled project skills. ArcReel rebuilds it when you import a backup.

Project backups include project skills, their source lock and project switches. They exclude global skills, runtime copies and unmanaged skills placed directly in `.agents/skills/`. Sync preserves locally edited runtime copies. Confirming a reset moves the old files to the project trash.
