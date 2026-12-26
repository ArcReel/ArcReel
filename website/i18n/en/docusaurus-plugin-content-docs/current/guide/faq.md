---
id: faq
title: FAQ
description: Find quick answers on installation, sign-in, providers, Agent troubleshooting, task recovery, backups, and licensing.
sidebar_position: 12
---

# FAQ {#faq}

This page answers common questions about installing, configuring, running, and troubleshooting ArcReel, with links to each topic's main guide. If you are new to ArcReel, start with [Getting started](./getting-started.md).

## Install, sign-in, and data {#install-login-data}

### Which platforms are supported, and is there a mobile app? {#supported-platforms}

ArcReel ships as a desktop app (macOS Apple Silicon and Windows x64) and a self-hosted Docker web app (Linux, macOS, and Windows via WSL2 or Docker Desktop). There is no native iOS or Android app. See [Install the desktop app](./getting-started.md#install-desktop) and [Deployment and operations](../ops/deployment.md).

### What is the default login, and how do I reset a forgotten password? {#default-login}

Desktop **Local workspace** mode requires no login. Docker and source deployments default to `AUTH_USERNAME=admin`. Leave `AUTH_PASSWORD` empty on first start and ArcReel generates a strong password and writes it back to `.env` without logging it. `AUTH_TOKEN_SECRET` is optional and auto-generated into `projects/runtime/auth-token-secret`.

To reset a password, edit `AUTH_PASSWORD` in `.env` and recreate the container so Docker reloads the new environment (a plain `restart` keeps old values):

```bash
docker compose up -d --force-recreate
```

Keep authentication enabled for any remote setup and connect through an HTTPS reverse proxy, VPN, or secure tunnel. See [Remote access](../ops/remote-access.md).

### What if Docker image pulls or container startup fail? {#docker-issues}

If Docker Hub pulls fail, switch the image to `ghcr.io/arcreel/arcreel:latest`, configure a proxy, or build from source as shown in [Alternatives when image pulls fail](../ops/deployment.md#image-pull-alternatives). If the container fails to start or restarts in a loop, inspect `docker compose ps` and `docker compose logs arcreel`, and see [Deployment and operations](../ops/deployment.md).

### Where is my data stored, and how do I back up or upgrade? {#where-is-data}

The desktop app stores data by default in `~/Library/Application Support/ArcReel/data` on macOS and `%LOCALAPPDATA%\ArcReel\data` on Windows (visible under **Global settings**, **Storage & Trash**, **Local data folder**). Default Docker deployments store data under `projects/`, `.env`, and Harness state folders in your Compose directory. Always back up before upgrading. See [Backup and upgrade](../ops/backup-and-upgrade.md) and [Move to the desktop app](../ops/deployment.md#migrate-to-desktop).

### How does a project ZIP differ from a full-instance backup? {#project-zip-vs-full-backup}

A project ZIP moves a single project via **Project settings**, **Files & backup**, **Export backup…**, in either **Current version only** or **All data** scope. It excludes global provider settings, task and cost records, Agent sessions and memory, project trash, and rendered deliverables such as MP4s or Jianying drafts. If the project ID already exists on import, choose **Auto Rename and Import** to keep both. For disaster recovery, follow the full-instance backup steps in [Backup and upgrade](../ops/backup-and-upgrade.md).

## Providers, models, and Agent {#providers-and-agent}

### Can I run ArcReel Agent with an OpenAI-compatible API only? {#openai-compatible-agent}

Yes. Add a custom provider under **Global settings**, **Providers & Models**, verify the text model's endpoint (Chat Completions runs on the built-in Pi Harness; Responses defaults to Codex), confirm readiness under **Global settings**, **Agent**, and test with a real chat session. See [Provider and model configuration](./providers.md) and [Harnesses, MCP, and memory](./agent-engines.md).

### Why does the Agent fail to start or show "Server cannot start subprocesses"? {#agent-startup-failure}

Check your enabled text model credentials or OAuth sign-in, Harness detection under **Global settings**, **Agent**, container network and TLS access to upstream APIs, and mounted Harness state volumes. If you see **Server cannot start subprocesses** when running the backend from source on Windows, see [Contributing](../dev/contributing.md) for starting without hot reload.

### Why did Test connection succeed while generation still fails? {#connection-ok-generation-fails}

**Test connection** checks credentials, network reachability, and model listing without making a paid generation call. It cannot catch missing model permissions, quota or rate limits (HTTP 401, 403, or 429), reference image limits, duration tiers, or async download failures. Expand the failed job in **Tasks** to read the full upstream status code and error message, and see [Provider and model configuration](./providers.md).

### How do I connect Seedream and Seedance with an overseas BytePlus ModelArk account? {#byteplus-modelark}

The built-in Volcano Engine Ark provider targets mainland China endpoints. For overseas BytePlus ModelArk accounts, add a custom provider with your regional ModelArk API URL and key, select the matching Seedream or Seedance endpoint, and verify with a trial generation. To use asset library references with Seedance, add a BytePlus account under **Asset Library Accounts** and bind it to the provider. See [Provider and model configuration](./providers.md) and [Object storage and asset library](./asset-storage.md).

## Workflow, tasks, and recovery {#workflow-tasks-recovery}

### Can I change content mode or generation mode after creating a project? {#change-mode-or-route}

No. Both are locked when the project is created. Check the [mode selection table](./workflows.md#mode-selection-table) before starting.

### Which source file formats are supported? {#supported-source-formats}

ArcReel accepts `.txt`, `.md`, `.docx`, `.epub`, and `.pdf` files and extracts UTF-8 text. Run OCR on scanned PDFs first, and convert legacy `.doc` files to `.docx`.

### Why is a stage blocked, or why did the Agent stop? {#stage-blocked}

Check whether the Agent is waiting for your reply or approval (see [session permissions](./agent-engines.md#permissions)), and confirm whether your prompt asked it to stop at a preview or single scene. Then click **Next step** in the top bar to open **Pending items** and jump directly to missing scripts, sheets, storyboards, or videos.

### How do task cancellation, failures, and server restarts behave? {#task-states}

Only queued tasks can be cancelled with **Cancel task** or **Cancel all**. Running tasks complete so upstream spend is not wasted. If a video finished upstream but failed to download, click **Retry download** to fetch the file without creating a new paid job. For other failures, inspect the error, fix inputs or settings, and rerun; default batch runs fill missing items only. After a restart, recoverable video jobs with recorded upstream IDs resume polling automatically. After a read timeout or HTTP 502 or 504, check your provider console before retrying to avoid duplicate billing.

### Can I recover content I deleted by mistake? {#recover-deleted-content}

Yes. Deleted shots, assets, episodes, and timelines stay in **Project trash** under **Project settings**, **Files & backup** for 30 days. Deleted projects stay in **Deleted projects** under **Global settings**, **Storage & Trash** for 30 days. See [Files view and project trash](./files-and-trash.md).

## Visuals, audio, and export {#visuals-audio-export}

### How do I improve character consistency and shot continuity? {#character-consistency}

Approve reference sheets before batching storyboards and videos, verify asset mentions on each shot, use grid storyboards for continuous scenes, and supply end frames when your video model supports them. See [Consistency practices](./workflows.md#consistency-practices) and [Assets and storyboard production](./assets-and-storyboard.md).

### What voiceover and character voice options does ArcReel support? {#voice-over-support}

Standalone TTS narration is available for **Narration/Commentary** projects via **TTS narration** or **Post-production voiceover** in project settings. For in-video character speech, text descriptions work across modes, while **Reference audio** requires a reference-to-video project, a video model that supports reference audio, and reference audio configured on every speaking character. See [Editing, voiceover, and export](./editing-and-export.md).

### Where can I check spend, and how do I control costs? {#view-and-control-cost}

Open **Global settings**, **Usage & cost** to filter by project, model, and date. Metered calls show estimated spend by currency (or **Unpriced** when pricing or usage is missing), while subscription calls show as **Included in subscription** and are excluded from dollar totals. Your provider invoice is the source of truth. Validate on a few shots before batching. See [Billing and cost estimation](./providers.md#billing) and [Cost control principles](./workflows.md#cost-control-practices).

### How do I fix Windows long-path render errors or missing Jianying drafts? {#export-troubleshooting}

For Windows path-length errors during final cut rendering, wait for active tasks to finish, quit the app, copy your data folder to a shorter path such as `C:\ArcData`, reopen the app, and point **Local data folder** under **Global settings**, **Storage & Trash** to the new path (for source deployments, update `ARCREEL_DATA_DIR`, and also update `DATABASE_URL` if it explicitly points to the old SQLite file, then restart). Remove the old folder after verifying your projects, then render again. For missing Jianying drafts or clips, see [Jianying draft export](./jianying-export.md).

## Licensing and support {#license-and-support}

### Can I use ArcReel commercially or modify it? {#commercial-use}

ArcReel is released under [AGPL-3.0](https://github.com/ArcReel/ArcReel/blob/main/LICENSE) with attribution and modification notices in [NOTICE](https://github.com/ArcReel/ArcReel/blob/main/NOTICE). The ArcReel name and logo are outside AGPL-3.0. For commercial licensing, contact [support@arc-reel.com](mailto:support@arc-reel.com). This note is not legal advice.

### How do I collect diagnostics and file a useful GitHub issue? {#diagnostics-and-support}

Expand the failed task error, check `docker compose logs arcreel`, or download a **Diagnostic bundle** under **Global settings**, **About**. Before posting to [GitHub Issues](https://github.com/ArcReel/ArcReel/issues), manually review and remove all API keys, tokens, passwords, `.env` files, private URLs, and sensitive project content. Include your ArcReel version, deployment method, reproduction steps, selected provider and model, and upstream status codes.
