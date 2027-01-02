---
id: agent-engines
title: Harness, MCP, and memory
description: Configure the embedded Agent Harness, permission tiers, session controls, creative skills, MCP connections, and project memory.
sidebar_position: 7
---

# Harness, MCP, and memory {#agent-engines}

The embedded ArcReel Agent runs conversations and tool calls through a Harness while sharing one project toolset, third-party MCP registry, creative skills, and memory across all Harnesses. This guide covers configuring Agents, setting permissions, operating sessions, and connecting external MCP clients.

## Harness and connection options {#harness-and-connections}

ArcReel supports three connection methods, namely **Provider model** (reuses keys and text models from **Settings → Providers & Models**), **Subscription** (delegates sign-in to each Harness's official CLI), and **Local program** (built-in or custom ACP commands).

| Harness | Supported connection methods | Provider wire protocols | Native branching |
| --- | --- | --- | --- |
| Claude Code | Subscription, Provider model | Anthropic Messages (overridable to Pi) | Yes |
| Codex | Subscription, Provider model | OpenAI Responses (overridable to Pi) | Summary branch |
| Pi | Provider model | OpenAI Chat Completions, Gemini (also supports Anthropic and Responses) | Yes |
| Antigravity | Subscription | Not applicable | Summary branch |
| Local program (ACP) | Local program | Not applicable | Summary branch |

Provider API keys are injected only into the managed session subprocess environment. They are never written to global environment variables or host CLI configuration files.

### Add and test an Agent {#add-and-test-agent}

Open **Settings → Agent → My Agents** to create and manage Agents.

1. Click **Add Agent** and choose **Provider model**, **Subscription**, or **Local program**.
   - For **Provider model**, pick a provider and compatible Harness. You can restrict available models afterward. One provider can back multiple Agents with separate model lists and favorites.
   - For **Subscription**, click **Connect account** to complete official sign-in. Append extra model IDs under **Custom models** if needed.
   - For **Local program**, pick a preset or click **Custom command** to enter a command and arguments. Append extra model IDs under **Custom models** if needed.
2. Under **New sessions**, set the default Agent, model, reasoning effort, and permission tier. Changing an option in a new session updates that default; switching configuration in an idle existing session normally writes the switched Agent, model, reasoning effort, and permission tier back as the defaults for future new sessions (or only the permission tier if the target Agent is unavailable or no longer matches the target provider or Harness). Deleting the default Agent switches to the next available Agent without deleting chat history.
3. Click **Send test message** on a ready card to run a live check (which may incur charges or subscription quota). Tests run from an empty temporary directory with all approvals denied, but this is not an OS-level sandbox; run only trusted local commands.

Subscription and local program Agents stay pinned to their original Harness so existing sessions can resume. To use a different Harness, create another Agent. Provider-backed Agents can switch Harnesses while existing sessions keep their original setup.

### Generate images with a Codex or Antigravity subscription {#codex-images}

Connect Codex or Antigravity through **Subscription account**. In **Settings → Providers and models → Default models** or the project image model picker, find **Agent · your connection name** and select the corresponding model.

| Subscription | Image model | Model ID |
| --- | --- | --- |
| Codex with a paid ChatGPT account that supports image generation | **GPT Image (Codex)** | `gpt-image` |
| Antigravity with a Google account signed in through the official CLI | **Nano Banana (Antigravity)** | `nano-banana` |

Automatic model selection skips subscription models. Agents connected through an API key or **Local program** do not offer these options.

Each subscription account runs one image task at a time. Generation uses your subscription quota. Usage records show **Included in subscription** and exclude these tasks from API costs. Both models support text-to-image and image-to-image generation. The prompt specifies the aspect ratio, so the result may vary. You can use up to 5 reference images. ArcReel stops generation if it cannot confirm that the image tool received every reference.

### CLI discovery and updates {#cli-setup}

Open **Settings → Agent → Harness** to inspect installed versions, path sources, or set an explicit executable path. ArcReel searches custom path, environment variable, managed directory, bundled desktop Pi, and system `PATH` in that order.

- **Linux and macOS.** Check for updates and install or upgrade Claude Code, Codex, Antigravity, and Pi directly from the **Harness** page. Installations can be cancelled and switch over only after version verification.
- **Windows.** Install and update managed Pi automatically from the **Harness** page (checksum verified, without interrupting sessions on the previous version). For Claude Code, Codex, or Antigravity, run the official PowerShell command shown on the card and refresh.
- **Docker and Desktop.** Both Desktop builds and the official Docker image pre-bundle standalone Pi (the official Docker image also bundles Node.js). For host setup, environment variables, and persistent volumes, see [Deployment and operations](../ops/deployment.md).

Agent scripts can run `ffmpeg` directly in the project directory. ArcReel uses the system executable when available and supplies the bundled version otherwise.

#### Restricted networks and proxy setup {#cli-install-network}

If your environment cannot reach `claude.ai`, `chatgpt.com`, `antigravity.google`, or GitHub Releases directly, choose the option that fits your setup:

- **Use unified provider models without installing Claude Code or Codex.** Both Desktop builds and the official Docker image pre-bundle Pi. When adding or editing a provider-backed Agent under **Settings → Agent → My Agents**, select **Pi** as the Harness to run OpenAI Chat Completions, Gemini, or Anthropic Messages and OpenAI Responses text models (via Harness override) without installing the Claude Code CLI.
- **Proxy and mirror rules for one-click installs and update checks.** CLI installs and update checks resolve proxy addresses in the following order:
  1. Explicit `ARCREEL_CLI_PROXY` (`http://`, `https://`, `socks5://`, or `socks5h://`). Desktop builds filter out `HTTP_PROXY`, `HTTPS_PROXY`, and `ALL_PROXY`; to pin a proxy in Desktop, set `ARCREEL_CLI_PROXY` or add `ARCREEL_CLI_PROXY=...` to `desktop.env` inside the Desktop data folder and restart the app.
  2. Service-process `HTTPS_PROXY`, `ALL_PROXY`, or `HTTP_PROXY` (for Docker and source deployments; in Docker, set them under the service's `environment` in Compose and recreate the container; for HTTPS downloads, set `HTTPS_PROXY` or `ALL_PROXY`—setting `HTTP_PROXY` alone does not proxy HTTPS requests).
  3. OS system proxy. When none of the proxy address variables above are set, macOS and Windows detect the system proxy automatically and fall back to a direct connection if downloading or installing through the system proxy fails.
  - `NO_PROXY` works alongside these proxies as a bypass rule (loopback hosts `127.0.0.1`, `localhost`, and `::1` are always bypassed by default); setting `NO_PROXY` alone does not disable OS system proxy detection.
  - The [GitHub access proxy in Market](./market.md#github-proxy-prefix) applies to GitHub API update checks (Pi primary source and Codex GitHub fallback) and managed **Pi** release archive downloads (falling back to direct GitHub on failure, while `SHA256SUMS` always fetches from `github.com` through any active proxy above). It does not proxy official install scripts from `claude.ai`, `chatgpt.com`, or `antigravity.google`.
- **Install manually and set the path.** Install the CLI manually where network access is available, then refresh under **Settings → Agent → Harness** or enter the explicit executable path. Docker and source deployments also accept `ARCREEL_CLAUDE_CLI_PATH`, `ARCREEL_CODEX_CLI_PATH`, `ARCREEL_ACP_CLI_PATH`, and `ARCREEL_PI_CLI_PATH`; Desktop builds forward only `ARCREEL_PI_CLI_PATH`, so configure explicit paths for Claude Code, Codex, and Antigravity directly on the **Harness** page.

### OAuth login and team compliance {#oauth-and-compliance}

Subscription sign-in delegates to each Harness's unmodified official CLI. ArcReel never stores or proxies upstream OAuth client secrets.

- **Local browser login.** If the CLI is already signed in locally, ArcReel detects it automatically. Otherwise click **Get authorization link** to sign in via browser callback.
- **Remote and headless Docker login.** Codex uses one-time device codes first and falls back to pasting the full callback URL if disabled upstream. Claude Code and Antigravity prompt you to paste the authorization code or callback URL. Mount Harness state volumes as shown in [Deployment and operations](../ops/deployment.md) to persist sign-in across container rebuilds. If the signed-in account changes before cold resume, the composer warns you and switches the session on your next message.
- **Team compliance.** Shared self-hosted instances should use commercial metered provider API keys that allow team use, rather than sharing personal single-seat OAuth accounts or personal subscription plans.

## Permission tiers {#permissions}

Your prompt defines how far the Agent should go, and the permission tier controls when tool calls pause for approval. Set the default tier under **Settings → Agent → My Agents**, or adjust it per session in the composer.

| Permission tier | Approval behavior for project tools |
| --- | --- |
| **Ask every time** | Read-only runs automatically. Edit, generate, delete, and overwrite ask for approval. |
| **Auto-accept edits** | Read-only and edits run automatically. Generate, delete, and overwrite ask for approval. |
| **Auto** (default) | Defers to the Harness's native check; otherwise only delete and overwrite ask for approval. |
| **Full access** | Every action runs automatically, including paid generation, deletion, and overwrite. |

- **Effective tier and child sessions.** If a Harness does not support the selected tier, ArcReel falls back to the closest stricter tier and explains why; if no stricter supported tier exists, the session refuses to start with an error rather than weakening permissions. Child sessions inherit the parent session's upper bound and cannot delegate again.
- **Allow for this session.** Approval cards offer **Allow for session** for project edits, file writes, and commands. The grant covers all later requests in that category, including different commands. Tightening the tier clears those grants. Paid generation, deletion, overwrites, and third-party MCP elicitations have no session grant.
- **Scripts and network access.** Codex allows workspace scripts to access the network in **Auto-accept edits** and **Auto**. Local ACP programs can request text file access in the workspace and run commands in the project directory. Commands run as the host user. Approve only trusted operations.
- **Container boundaries.** The official Docker image runs as a non-root user by default so Claude Code supports all four tiers. If a custom runtime restricts **Full access** for Claude Code, switch to a non-root user per [Deployment and operations](../ops/deployment.md) or switch the Agent Harness to Codex or Pi.

## Session operations {#session-operations}

Multiple sessions can run concurrently in the same project, controlled from the chat composer.

- **Switch model and reasoning effort.** While idle, click the model name in the composer to switch models under the same Harness, adjust reasoning effort, or change permission tier. Switching Harnesses requires a new session. The effort menu hides for models that do not support reasoning effort.
- **Reference project items.** Type `@` or click the add-reference action to attach episodes, shots, assets, or products as context. Navigating the canvas does not overwrite selected references.
- **Attach audio and video.** Click **+** in the composer, drop files, or paste them. Each message accepts up to five files. Audio and video files can be up to 50 MB each. Click a file name after upload to preview it. ACP agents that accept audio can receive small clips directly. Otherwise, the Agent uses the project file path and available tools. The next upload clears unsent files older than 24 hours.
- **Add instructions before sending.** Click **Split with AI**, **Generate script**, **Continue writing**, or **Rewrite entire episode** to fill the Agent composer with the default prompt and episode reference chip. Press Enter to send as written, or edit it, remove the chip, or use Shift+Enter to add instructions on a new line. Clear the composer to discard the request.
- **Rename sessions inline.** When you send a prefilled request in a new session, the session takes the action name as its title. Click the session title at the top of the Agent panel to edit inline, press Enter or click away to save, or press Esc to cancel.
- **Approval feedback, queues, and steering.** Click **Allow** or **Deny** on an approval card, or type feedback and send to deny with revision instructions. Messages sent while the Agent runs enter a persistent queue; click **Steer** to merge into the active turn or **Run next** to move to the front. After an interruption, messages whose delivery cannot be verified appear as **Delivery unknown** so you can check history before clicking **Send now**.
- **Branch and rewrite.** Once queued messages are cleared, select **Stop and continue from here** on an earlier message to branch (Claude Code and Pi use a native branch when an anchor is available, otherwise ArcReel sends a summary). The original session remains read-only and submitted generation jobs continue untouched.
- **Compact context.** Type `/` at the start of a message in an existing session (with no attached files or `@` references) and pick **Compact context** to send `/compact`. Claude Code and Pi accept extra instructions on what to preserve; Codex accepts bare `/compact`; ACP shows it when supported. Sending `/compact` while the Agent is running waits for the current turn to finish before running, and completed compaction displays a **Context compacted** marker.

### Manage session context and token spend {#session-cost-and-context}

Messages, tool outputs, and images or sampled video contact sheets loaded by `inspect_media` accumulate inside a session and can increase input tokens, turn time, and quota usage over long threads. Scripts, assets, shots, and timelines live in project storage, and saved, enabled preferences live in project memory, so starting a new session keeps project progress intact.

- **Split sessions by stage or isolated task.** Click **+** (**New session**) next to **Agent sessions** in the project sidebar when moving between scripting, asset sheets, storyboards, editing, or single-shot revisions, and point the new session at the exact target with `@` references or stable shot IDs such as `E1S01` or `E1U1`. To restart from a clean earlier turn instead of carrying dead ends forward, select **Stop and continue from here** on that message, edit it, and click **Resend** to branch (existing project file changes remain intact).
- **Watch context usage and compact early.** When both a model's context window and token usage data are available and usage reaches `70%`, the Agent panel header shows a **Context XX%** badge (switching to alert red at `90%`). Hover or focus the badge to check used and total tokens alongside available session cost totals. Harnesses that do not report usage data (such as some local ACP programs) do not show this badge even above `70%`. Run `/compact` before continuing a long thread, or open a new session.
- **Match model and reasoning effort to the task.** High, extra-high, or max reasoning effort can significantly increase thinking tokens and turn time during long storyboard or script runs (actual effective levels depend on the Harness and model). Switch to a faster model or lower reasoning effort when supported for routine edits and follow-ups. Switching configuration in an idle session normally writes the switched setup (including its permission tier) back to future new-session defaults, so verify the active model, reasoning effort, and permission tier in the composer before starting a long run.
- **Offload media screening to a decision model.** After you enable a [Default decision model](./providers.md#decision-model) under **Settings → Providers & Models → Default models** that supports scoring questions plus image or video input, background scoring and auto-selection run outside the main chat. The Agent can read saved scores for free or call `evaluate_media` (which may incur separate charges) for targeted checks without loading images or contact sheets into the main session context. Reserve `inspect_media` (images or sampled video contact sheets) for low-scoring shots, key hero shots, main assets, or pre-edit checks.
- **Audit per-session tokens and cost.** Open **Settings → Usage & cost** and switch to **Agent sessions**. The list aggregates tokens and estimated cost matching the active filters (defaulting to the last `30` days; switch the time range to **All** for older sessions). Expand any session row to inspect all usage records for that session, including uncached input, cache hit, cache write, output tokens, and estimated cost (multiple models in one turn or auto-titling appear as separate rows). See [Billing modes and cost tracking](./providers.md#billing).

## Creative skills {#skills}

ArcReel ships with 6 built-in creative skills covering the workflow from scripting through custom endpoint adaptation.

| Skill name | Purpose |
| --- | --- |
| `generate-script` | Start from an idea, split source text into episodes, or write and revise formal scripts |
| `generate-assets` | Define characters, character looks, scenes, scene variants, props, and products and review asset sheets |
| `generate-storyboard` | Plan grids, generate storyboard images or video, and resume interrupted jobs |
| `edit-video` | Review footage, arrange edit timelines, and export final cuts or Jianying drafts |
| `skill-creator` | Package a repeatable workflow into a reusable skill or refine an existing skill |
| `adapt-custom-endpoint` | Write, validate, and test a custom image or video endpoint definition |

The public mirror [`ArcReel/skills`](https://github.com/ArcReel/skills) distributes all 6 built-in skills plus `setup-arcreel-skills` for external hosts, for 7 skills in total.

### Automatic skill discovery and multiple styles {#skill-triggering-and-styles}

Describe what you need in chat. The Agent can use the names and descriptions of enabled skills to find matches and load their instructions as needed. To choose a skill manually, type `/` at the start of a message or within a sentence, select the skill, and add your instructions. You can use multiple lines, attach files, or queue the message. Deleting or changing the skill name cancels the selection. The engine still handles native commands you type yourself.

The menu lists commands and skills separately, even when they share a name. Choosing a skill named `compact` never compacts the session. Codex lets you choose a source and use several differently named skills in one message. For other engines, select one skill per message. Gemini CLI may ask for approval. If the client cannot activate a skill or distinguish it from a command, the Studio explains why.

You can enable several style skills at once. Give each skill a distinct `name` and specify when to use it in the `description`. For example, one skill might use ink wash for flashbacks and another might use a realistic style for everyday scenes. With both enabled, you can say “Storyboard this flashback in ink wash.”

### Scope, creation, and sync {#skill-management}

- **Project skills.** Install skills for a single project under **Project settings → Skills**. You can also turn off global skills here without affecting other projects.
- **Global skills.** Install skills shared across projects under **Settings → Agent → Skills**. Turning off a version globally disables it for all projects. Individual projects cannot turn that version back on.
- **Precedence.** When skills share a name, only one enabled version applies. ArcReel uses the project version first, then the global version, then the built-in version.
- **Create a skill.** Click **New skill**, fill in `name`, `description`, and optionally `icon` in the `SKILL.md` frontmatter, and write the instructions below.
- **Import, duplicate, and export.** **Import skill** searches skills.sh, fetches a GitHub repository (such as `owner/repo@v1`), or loads `.zip` and `.skill` archives. Packages with `scripts/` can run code, so install only trusted sources. You can duplicate a skill, copy a project skill to global scope, export a ZIP (with plaintext secret checks), or install and share via [Market](./market.md#browse-entries).
- **CLI sync and backups.** Running `npx skills` in a project directory syncs `skills-lock.json` and `.agents/skills/` when you open the skills list or export a backup. Project backups include project skills and toggles, excluding global skills and unmanaged directories placed manually in `.agents/skills/`.

## MCP connections {#mcp}

Embedded sessions mount a local loopback MCP server automatically, sharing the same project toolset and risk annotations as external `/mcp`.

### Connect an external Agent to `/mcp` {#external-mcp}

Open **Settings → Agent → External access** and create an access token starting with `arc-` (shown in full only once on creation).

- **Auto setup.** Copy the setup prompt to an external Agent to install `ArcReel/skills`, configure `/mcp`, and verify the connection with `list_projects`.
- **Manual setup.** Copy ready-made commands or snippets for Claude Code, Codex (`~/.codex/config.toml`), Cursor (`.cursor/mcp.json`), or any Streamable HTTP MCP client. Replace `<YOUR_ARC_TOKEN>` with your full token and keep tokens out of version control.

If you build your own client, send requests to `POST /mcp` and read progress notifications and results from the same response stream. The endpoint is stateless. Authenticated `GET /mcp` requests return `405 Method Not Allowed`.

For HTTPS, SSE, CORS, and token requirements behind a reverse proxy, see [Environment variables](../ops/deployment.md#env-vars).

### Register third-party MCP servers {#third-party-mcp}

Open **Settings → Agent → MCP servers** to add `stdio` or `http` MCP servers for the embedded Agent.

- **Three-tier overrides.** Changes default to **Entire instance (all projects)**, can be overridden per project, and can be toggled per session.
- **Secret storage and local import.** Sensitive environment variables, headers, and client secrets are stored encrypted on the server or expanded from `${ENV_VAR}`, never saved in plaintext config files. Read-only discovery imports MCP configs from local Claude Code, Codex, or Antigravity installations without modifying external files; review custom auth headers afterward to ensure secrets sit in encrypted fields.
- **Isolation boundary.** Third-party MCP subprocesses do not receive `ARCREEL_API_TOKEN` or media provider keys, but `stdio` subprocesses run as the same OS user as ArcReel. Add only trusted servers.

## Memory and runtime limits {#memory-and-limits}

Ask the Agent in chat to remember a preference or rule. By default it saves to project memory; ask explicitly to save across projects for global memory. View, search, edit, undo, archive, and restore entries under **Project Settings → Project memory** and **Settings → Agent → Memory**. Disabling a toggle preserves stored entries while stopping startup digest injection and hiding memory tools. External `/mcp` calls must specify a project, and child sessions have read-only memory search.

| Runtime item | Limit or default |
| --- | --- |
| Idle process retention (cold-resumable Harness) | Reclaimed after `2` minutes with no viewer |
| Idle process retention (other Harnesses) | Reclaimed after `30` minutes with no viewer |
| Idle process retention (actively viewed) | Kept up to `12` hours |
| Startup memory digest budget | Up to `1,800` characters (whole entries only; remaining entries stay searchable) |
