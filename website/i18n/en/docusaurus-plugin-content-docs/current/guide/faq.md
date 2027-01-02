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

Desktop **Local workspace** mode requires no login. Docker and source deployments default to `AUTH_USERNAME=admin`. Leave `AUTH_PASSWORD` empty on first start and ArcReel generates a strong password and writes it back to `.env` without logging it. On Linux and macOS, ArcReel restricts the file to owner read/write access (`0600`) before writing the password. `AUTH_TOKEN_SECRET` is optional and auto-generated into `projects/runtime/auth-token-secret`.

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

### Which credentials are required to start, and what does "Configuration incomplete" check? {#required-credentials}

Configure API keys under **Global settings → Providers & Models** to share one credential set across media generation and provider-backed ArcReel Agents, or add a subscription account or local program (ACP) under **Global settings → Agent → My Agents**. The **Configuration incomplete** notice checks three core areas:

1. **Image generation.** At least one ready image provider. Keep automatic selection if it already covers your image tasks (text-to-image and image-to-image); otherwise pick a default image model manually under **Default Models** when auto-selection does not cover a task or you want to pin a specific model.
2. **Video generation.** At least one ready video provider. Likewise, keep automatic selection when it already covers Storyboard to Video and Reference to Video, and select a manual default under **Default Models** only when needed.
3. **ArcReel Agent.** When no Agent exists yet, enabling a supported text model on a compatible provider automatically creates a default Agent; you can also add a subscription or local program connection under **My Agents**. If an existing Agent's bound provider becomes unavailable, enabling a text model on another provider will not repair that Agent automatically—open **My Agents** and rebind the provider Agent to a ready compatible provider (subscription and local program Agents cannot be rebound; delete and recreate them, or add a new ready Agent).

Voiceover (TTS) is optional for the basic configuration check, but an audio provider is still required for any project using **TTS narration** or when generating character reference audio with TTS. Text, image, video, and audio can mix different providers. Do not paste third-party relay keys into built-in vendor cards, and do not call image or video models with text-only subscription keys (such as Coding Plan). When the missing-provider banner appears at the top of the **Providers** page, click a capability chip (such as **Image** or **Video**) to filter providers by that missing capability. See [Providers and models](./providers.md).

### Can I run ArcReel Agent with an OpenAI-compatible API only? {#openai-compatible-agent}

Yes. Add a custom provider under **Global settings**, **Providers & Models**, verify the text model's endpoint (Chat Completions runs on the built-in Pi Harness; Responses defaults to Codex), confirm readiness under **Global settings**, **Agent**, and test with a real chat session. See [Provider and model configuration](./providers.md) and [Harnesses, MCP, and memory](./agent-engines.md).

### How do I connect a third-party relay, and why does a relay video model say "Does not accept reference images"? {#custom-provider-setup}

Connect API keys from third-party relays or aggregators as a [custom provider](./providers.md#custom-providers) (or through a **Sponsors** preset card) with the relay's base URL, credential, and models rather than pasting them into a built-in vendor card (built-in cards send requests to the vendor's official address by default and may return 401/403 on mismatched keys). After syncing or adding models, verify each model's media type and endpoint in model settings.

When a relay video model displays **Does not accept reference images** in the selector, it is usually because the selected call endpoint does not declare reference-image inputs or the model info or provider limit sets reference images to `0`. For example, **NewAPI Video** (`POST /v1/video/generations`) supports text-to-video and first-frame image-to-video only and cannot run Reference to Video. Check the model's parameter limits and switch to an endpoint matching a reference-capable protocol your relay implements—such as a native vendor endpoint, **V2 Video Generations** (`POST /v2/video/generations`, which declares first/last frames and up to `4` reference images by default; effective capabilities follow model settings), or **OpenAI Video (Sora)** (`POST /v1/videos`, up to `1` reference image, mutually exclusive with the first frame)—or search [Market](./market.md) or create a declarative definition under **Custom Endpoints**. See [Relay and aggregator video APIs](./providers.md#custom-providers).

If `POST /v1/videos` rejects the `size` parameter, enter the exact pixel dimensions your relay accepts in [model settings](./providers.md#model-capabilities). List both landscape and portrait sizes if you use both orientations.

### Why does the Agent fail to start or show "Server cannot start subprocesses"? {#agent-startup-failure}

Check your enabled text model credentials or OAuth sign-in, Harness detection under **Global settings**, **Agent**, container network and TLS access to upstream APIs, and mounted Harness state volumes. If you see **Server cannot start subprocesses** when running the backend from source on Windows, see [Contributing](../dev/contributing.md) for starting without hot reload.

### Why did Test connection succeed while generation still fails? {#connection-ok-generation-fails}

**Test connection** only runs a lightweight read-only probe without making a paid generation call, so it cannot guarantee actual generation permissions on the target model or catch mismatched keys or plan tiers (such as pasting a relay key into a built-in vendor card or calling image/video models with a text-only subscription key, which may cause HTTP 401 or 403), quota or rate limits (HTTP 429), reference image limits, duration tiers, or async download failures. Expand the failed job in **Tasks** to read the full upstream status code and error message, and see [Provider and model configuration](./providers.md).

### How do I connect Seedream and Seedance with an overseas BytePlus ModelArk account? {#byteplus-modelark}

The built-in Volcano Engine Ark provider targets mainland China endpoints. For overseas BytePlus ModelArk accounts, add a custom provider with your regional ModelArk API URL and key, select the matching Seedream or Seedance endpoint, and verify with a trial generation. To use asset library references with Seedance, add a BytePlus account under **Asset Library Accounts** and bind it to the provider. See [Provider and model configuration](./providers.md) and [Object storage and asset library](./asset-storage.md).

### How do I choose and configure a decision model? {#choose-decision-model}

Decision models call dedicated decision endpoints (**Gemini Decisions**, **Vertex AI Decisions**, **OpenAI Decisions**, or **SystemOne**) rather than regular text or chat models. Background media scoring and automatic candidate selection require **Rating** question support plus **Image input** or **Video input** (**Image input** is required for image evaluation, contact-sheet fallback on long or large videos, and **Automatic** selection). If you also want video motion checks and spoken dialogue verification, pick a model that supports **Image input**, **Video input**, and **Audio input** together (image-only models evaluate videos with timestamped contact sheets and skip audio checks).

If **Settings → Providers & Models → Default models → Default decision model** shows no available model, filter providers by **Decision** or open a supported built-in provider (Google: AI Studio, Google: Vertex AI, OpenAI, Alibaba Model Studio, or Agnes) or a compatible custom provider, click **Add model**, and verify its input capabilities (click **Save** if you make changes). See [Default decision model](./providers.md#decision-model) for capability comparisons and setup steps.

### Do I need to type `/` every time I use a creative skill? {#agent-skills-triggering}

No. The Agent can automatically select skills that match your request. If you have several style skills installed, turn off the ones you don't need for this project under **Project settings → Skills**. See [Automatic skill discovery and multiple styles](./agent-engines.md#skill-triggering-and-styles).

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

Approve reference sheets before batching storyboards and videos, and verify asset mentions on each shot. In the workbench Storyboard to Video workflow, video generation sends only the shot's storyboard image as the first frame and any selected end frame by default without automatically attaching character or scene sheets. Choose **Reference to Video** when creating the project if you need the video model to reference multiple asset sheets directly. Use grid storyboards for continuous scenes, and supply end frames when your video model supports them. See [Consistency practices](./workflows.md#consistency-practices) and [Assets and storyboard production](./assets-and-storyboard.md).

### How do I make a long shot? {#long-shots}

Single-shot duration is bounded by the video model's supported duration tiers. For a slightly longer single clip, override the video model for that shot in the inspector to a model with longer duration tiers. For continuous takes longer than the model's maximum duration, split the action into consecutive shots. In Storyboard to Video projects, align consecutive frames with **Grid** (non-ad projects) or **Composition reference**, set **Pick end frame** to the next shot's storyboard image, and trim cut points with **Hard cut** in **Edit**. Reference to Video has no **Pick end frame** control, so split by beats using the same asset mentions. See [Long shots and continuous transitions](./assets-and-storyboard.md#long-shots).

### What voiceover and character voice options does ArcReel support? {#voice-over-support}

Drama, Narration, and Ad projects can all use TTS narration. Video generation leaves out the narrator’s voice. Choose a TTS model and voice in project settings, save the shot text, then click **Generate narration** in **Storyboard**. In **Edit**, select the clip that carries the narration and click **Generate** under **Narration**. In **All shots**, check the shots you want to narrate. At export, you can fill just the gaps on the current timeline. See [Voiceover and character speech](./editing-and-export.md#voiceover-and-speech).

Character dialogue uses voice descriptions by default. Both storyboard and reference videos can use **Reference audio** when the video model accepts voice samples alongside the shot’s visual inputs. Check support in the voice tab of project settings.

### Where can I check spend, and how do I control costs? {#view-and-control-cost}

Open **Global settings**, **Usage & cost** to filter by project, model, and date, and switch to **Agent sessions** to view filtered session totals or expand a session row for all of its usage records. Metered calls show estimated spend by currency (or **Unpriced** when pricing or usage is missing), while subscription calls show as **Included in subscription** and are excluded from dollar totals. Your provider invoice is the source of truth. Validate on a few shots before batching, and see [Manage session context and token spend](./agent-engines.md#session-cost-and-context) to control Agent long-session, reasoning-effort, and review usage alongside [Billing and cost estimation](./providers.md#billing) and [Cost control principles](./workflows.md#cost-control-practices).

### How do I fix Windows long-path render errors or missing Jianying drafts? {#export-troubleshooting}

For Windows path-length errors during final cut rendering, wait for active tasks to finish, quit the app, copy your data folder to a shorter path such as `C:\ArcData`, reopen the app, and point **Local data folder** under **Global settings**, **Storage & Trash** to the new path (for source deployments, update `ARCREEL_DATA_DIR`, and also update `DATABASE_URL` if it explicitly points to the old SQLite file, then restart). Remove the old folder after verifying your projects, then render again. For missing Jianying drafts or clips, see [Jianying draft export](./jianying-export.md).

## Licensing and support {#license-and-support}

### Can I use ArcReel commercially or modify it? {#commercial-use}

ArcReel is released under [AGPL-3.0](https://github.com/ArcReel/ArcReel/blob/main/LICENSE) with attribution and modification notices in [NOTICE](https://github.com/ArcReel/ArcReel/blob/main/NOTICE). The ArcReel name and logo are outside AGPL-3.0. For commercial licensing, contact [support@arc-reel.com](mailto:support@arc-reel.com). This note is not legal advice.

### How do I collect diagnostics and file a useful GitHub issue? {#diagnostics-and-support}

Expand the failed task error, check `docker compose logs arcreel`, or download a **Diagnostic bundle** under **Global settings**, **About**. Before posting to [GitHub Issues](https://github.com/ArcReel/ArcReel/issues), manually review and remove all API keys, tokens, passwords, `.env` files, private URLs, and sensitive project content. Include your ArcReel version, deployment method, reproduction steps, selected provider and model, and upstream status codes.
