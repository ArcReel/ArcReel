---
id: getting-started
title: Getting started
description: Install or deploy ArcReel, configure your first provider and Agent, create a project, and export your first video.
sidebar_position: 1
---

# Getting started {#getting-started}

This tutorial walks you through installing ArcReel, setting up a provider and an Agent, creating a short project, generating your first shot, and exporting a video from the timeline.

Opening the app, exploring the sample project, and writing scripts cost nothing. Calling external models to generate text, images, videos, or voiceover incurs provider API charges. Start with one or two shots before running a full batch.

## 1. Install or deploy ArcReel {#install-arcreel}

Choose the setup that matches your machine. Both options need network access to your model providers and disk space for media and backups. Cloud model APIs do not require a local GPU.

| Setup | Supported platforms | Requirements |
|---|---|---|
| Desktop app | macOS (Apple Silicon `arm64` only) or Windows (x64) | Bundled runtime, no Docker required |
| Docker self-hosted | Linux, macOS, or Windows (WSL2 or Docker Desktop) | Docker and Docker Compose, at least 2 GB free RAM recommended |

### Install the desktop app {#install-desktop}

The desktop app is in beta and fits single-machine use. Download the installer from [GitHub Releases](https://github.com/ArcReel/ArcReel/releases/latest) or [arc-reel.com](https://arc-reel.com).

- **macOS (Apple Silicon).** Download `ArcReel-<version>-arm64.dmg` (Intel Macs are not supported), drag ArcReel into Applications, and launch it. The app is signed and notarized by Apple.
- **Windows (x64).** Download `ArcReel-<version>-x64-setup.exe`. Because the installer is currently unsigned, Windows SmartScreen may warn on first launch. Verify the download source, select **More info**, then **Run anyway**, and finish the setup wizard.

To verify an installer, compare its SHA-256 hash against `SHA256SUMS.txt` from the same release using `shasum -a 256 <file>` on macOS or `Get-FileHash <file>` in Windows PowerShell.

The desktop app runs in **Local workspace** mode without login and opens straight into the project lobby. Projects and the database are stored in `~/Library/Application Support/ArcReel/data` on macOS and `%LOCALAPPDATA%\ArcReel\data` on Windows. To change the data folder or connect to a remote instance, see [Desktop app](../ops/deployment.md#desktop-app). If you already run Docker or a source checkout, read [Move to the desktop app](../ops/deployment.md#migrate-to-desktop) first. To package a Windows `.exe` or macOS `.dmg` installer from source, see [Desktop app packaging in the Contributing guide](../dev/contributing.md#desktop-packaging).

### Docker quick start {#docker-quick-start}

Use Docker when running ArcReel on a server, Linux, or an Intel Mac.

```bash
git clone https://github.com/ArcReel/ArcReel.git
cd ArcReel/deploy
cp .env.example .env
```

Review the authentication settings in `.env`:

- `AUTH_USERNAME` defaults to `admin`.
- `AUTH_PASSWORD` can stay empty on first start. ArcReel generates a strong password and writes it back to `.env` without printing it to logs. You can also set your own password before starting.
- `AUTH_TOKEN_SECRET` is optional. Leave it empty and ArcReel generates and stores a persistent secret at `projects/runtime/auth-token-secret` so sign-in sessions survive restarts.

Start the container and verify the health check:

```bash
docker compose up -d
curl http://localhost:1241/health
```

If pulling from Docker Hub fails, change `image` in `docker-compose.yml` to `ghcr.io/arcreel/arcreel:latest`, or see [Alternatives when image pulls fail](../ops/deployment.md#image-pull-alternatives). Once the health check succeeds, open `http://localhost:1241` in your browser and sign in with the credentials in `.env`.

ArcReel is built for a single trusted operator locally or over a private network. Do not expose port `1241` directly to the public Internet or share one instance across untrusted users. For remote access, keep authentication enabled behind an HTTPS reverse proxy, VPN, or secure tunnel as described in [Remote access](../ops/remote-access.md) and [Reverse proxy and HTTPS](../ops/deployment.md#reverse-proxy-and-https). For PostgreSQL deployments, see [Deployment and operations](../ops/deployment.md).

## 2. Complete initial setup {#first-time-setup}

On your first visit to the project lobby, the **Quick start** checklist in the bottom right lists three milestones:

1. **Connect an image or video provider**
2. **Configure the creative Agent**
3. **Create a project and start creating**

Each item checks off automatically when complete. Click **Hide guide** to dismiss the checklist. You can reopen it from **Quick start** in the workbench left sidebar, or replay it anytime under **Global settings**, **About**, **Reopen guide**.

To explore the workspace before adding API keys, click **Open sample project** in an empty lobby. The sample is an editable drama project with 1 character sheet, 1 scene sheet, 3 shots with storyboard images and no videos, and a preview timeline. Browsing and editing dialogue or timeline clips are free. Triggering model generation incurs provider API charges.

Before creating your own project, finish two setup steps:

1. **Configure providers and default models.** Open **Global settings**, then **Providers & Models**. Add an API key for a built-in or custom provider, enable the image, video, text, or audio models you need, and pick your defaults under **Default models**. See [Provider and model configuration](./providers.md).
2. **Configure the creative Agent.** Open **Global settings**, **Agent**, **My Agents**, and add an Agent. The desktop app and default Docker image bundle the Pi Harness, so any enabled text model API key works out of the box. You can also connect a Claude Code, Codex, or Antigravity subscription or a local ACP command. See [Harnesses, MCP, and memory](./agent-engines.md).

## 3. Create your first project {#create-first-project}

Click **New project** in the lobby and pick a starting point on the left:

- **Novel** or **Existing screenplay.** Upload or paste `.txt`, `.md`, `.docx`, `.epub`, or `.pdf` text. Creation opens **Source & episodes** so you can split episodes.
- **One-line idea.** Requires a configured Agent. Creation opens Episode 1 with your idea prefilled in a new Agent session so the Agent can ask clarifying questions and draft the story.
- **Blank project.** Opens the Episode 1 **Script** draft directly so you can write shots manually or add source text later.
- **Import from backup.** Imports a project ZIP exported earlier. If the project ID already exists, choose **Auto Rename and Import** to keep both projects.

Every starting point opens with **Drama**, `9:16`, and **Storyboard to Video** selected by default. Switching starting points does not change your selected content mode. Pick your content mode, aspect ratio, and generation mode before clicking create. **Ad** projects have a single episode and work only with **One-line idea** or **Blank project**.

Content mode and generation mode cannot be changed after creation. Check the [mode selection table](./workflows.md#mode-selection-table) before creating if you are unsure.

## 4. Generate your first shot {#generate-first-shot}

Inside Episode 1, work moves through **Script**, **Storyboard**, and **Edit**, while **Project assets** in the left sidebar are shared across episodes.

1. **Draft the script.** In **Script**, click **Write the first shot** to add one or two shots manually, or open an **Agent sessions** panel in the sidebar and ask the Agent to write one short scene without generating media yet. Review [session permissions](./agent-engines.md#permissions) before asking the Agent to run paid tasks.
2. **Prepare asset sheets.** Open **Project assets** in the sidebar, review character and scene descriptions, and generate reference sheets or click **Upload Asset Sheet** to supply your own images.
3. **Generate one storyboard frame and video.** Switch to **Storyboard**, select the first shot, review its prompt, referenced assets, and cost estimate, and click **Generate storyboard image**. Once the frame looks right, click **Generate video** to test one clip. Reference-to-video projects skip storyboard frames and let you mention assets with `@` directly in the shot text before generating video.

Check image quality, motion, and timing on that first shot before batching the rest of the episode. For character looks, scene variants, grid storyboards, and batch queues, see [Assets and storyboard production](./assets-and-storyboard.md).

## 5. Preview, export, and check costs {#tasks-and-cost}

Click **Next step** in the top bar to open **Pending items** grouped by stage. Select any item to jump straight to that gap.

1. **Edit and export.** Switch to **Edit**, build a timeline from the script, preview playback, and click **Export** to render **Final cut MP4**, **Preview MP4**, or a **Jianying draft**. See [Editing, voiceover, and export](./editing-and-export.md) for timeline controls, voiceover, subtitles, and music, and [Jianying draft export](./jianying-export.md) for Jianying import steps.
2. **Track tasks.** Open **Tasks** in the project sidebar to monitor queued, running, and failed jobs. Queued tasks can be stopped with **Cancel task** or **Cancel all**. Running tasks finish so spend is not wasted. If a video succeeded upstream but failed to download, click **Retry download** to retrieve it with no extra charge.
3. **Review usage and cost.** Open **Global settings**, then **Usage & cost** to inspect estimated spend and subscription calls by project, model, and date. See [Billing and cost estimation](./providers.md#billing).

## 6. Next steps {#next-steps}

- Read [Workflows and modes](./workflows.md) to compare content modes, generation methods, and review gates.
- Read [Assets and storyboard production](./assets-and-storyboard.md) for character looks, scene variants, asset merging, grid storyboards, and batch generation.
- Read [Editing, voiceover, and export](./editing-and-export.md) for timeline editing, narration, subtitles, and deliverables.
- Read [Deployment and operations](../ops/deployment.md) and the [FAQ](./faq.md) for backups, upgrades, and troubleshooting.
