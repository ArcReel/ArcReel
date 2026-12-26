---
id: faq
title: Frequently Asked Questions
sidebar_position: 11
---

# Frequently Asked Questions {#faq}

This page covers the most common installation, configuration, production, and troubleshooting questions for the current version of ArcReel. If this is your first time using ArcReel, start with the [complete getting-started tutorial](./getting-started.md). The Settings page is the source of truth for current provider and model capabilities.

## What capability boundaries should I understand before using ArcReel? {#capability-boundaries}

- Media generation depends on third-party model services. Generation speed, availability, content policies, and costs are controlled by providers.
- Long-form content still requires human review of episode boundaries, character assets, and key plot decisions. ArcReel is designed to empower creators, not eliminate review entirely.
- Video models differ in their support for reference-image counts, video duration, start and end frames, audio, and regional availability.
- For use on one computer, install the desktop app for macOS (Apple Silicon) or Windows (x64). For server deployments, prefer Docker on Linux or WSL2.
- Production environments should use PostgreSQL, HTTPS, strong passwords, and regular backups. Do not expose an unprotected port `1241` directly to the public Internet.

## Installation, deployment, and updates {#install-deploy-update}

### What is the recommended installation method? Can ArcReel run directly on Windows? {#how-to-install}

Yes. Choose a method for your use case:

- **On your own computer**: [install the desktop app](./getting-started.md#install-desktop). It supports Windows (x64) and macOS (Apple Silicon only). The Windows installer is currently unsigned, so SmartScreen may show a warning on first run.
- **On a long-running server, an Intel Mac, or Linux**: follow the [Docker steps in Getting Started](./getting-started.md#clone-repository). On Windows, you can use WSL2 or Docker Desktop.
- **From source**: suited to development and debugging. You can run the Python backend directly on Windows, but you must prepare the dependencies yourself and avoid the [`--reload` limitation](#windows-reload-agent). For regular use, choose the desktop app or Docker.

For Docker permissions and runtime boundaries, see [Container Permissions and Runtime Boundaries](../ops/deployment.md#container-permissions-and-sandbox).

### What should I do if the Docker image pull fails? {#docker-pull-fails}

Change the image in your Compose file to `ghcr.io/arcreel/arcreel:latest`, configure a proxy for Docker, or build from source. See [Alternatives When Image Pulls Fail](../ops/deployment.md#image-pull-alternatives).

### What should I do if ArcReel does not open after Docker starts, or the container keeps restarting? {#docker-wont-start}

From the active Compose directory, check `docker compose ps` and `docker compose logs arcreel`, then follow [Service Fails to Start](../ops/deployment.md#service-wont-start). See [Container Permissions and Runtime Boundaries](../ops/deployment.md#container-permissions-and-sandbox) for permission modes and per-Harness state volumes.

### What are the default login credentials? What should I do if I forget the password? {#default-login}

The local workspace in the desktop app does not require sign-in. For Docker and source deployments, the default username is `admin`; you can change it in `.env` with `AUTH_USERNAME`. If `AUTH_PASSWORD` is empty, ArcReel generates a password on first startup and writes it back to `.env` in the current deployment directory. The plaintext password is not printed to the logs.

If you forget the password, update `.env` by setting `AUTH_PASSWORD`. Docker deployments must recreate the container to reload environment variables:

```bash
docker compose up -d --force-recreate
```

For a source deployment, restart the ArcReel service. Do not disable authentication on a public deployment.

### Why didn't my `.env` changes take effect? {#env-changes-not-applied}

After changing `.env` in the Compose directory, run `docker compose up -d` to recreate the affected containers. A restart reuses the environment from container creation. See [Environment Variables](../ops/deployment.md#environment-variables).

### How do I update Docker? Will an update delete my projects? {#docker-update}

Back up first, then follow [Upgrades](../ops/deployment.md#upgrade) to pull the image and start the service. ArcReel migrates the database and project data at startup. To return to the earlier version, restore the pre-upgrade backup. About in Settings can check for updates and open the release page.

### Where are projects and configuration stored? How do I back them up or migrate them? {#where-is-data}

The desktop app stores its data in `~/Library/Application Support/ArcReel/data` on macOS or `%LOCALAPPDATA%\ArcReel\data` on Windows by default. Check the folder under **Settings → Storage & Trash → Local data folder**. To back it up, quit the desktop app and copy the entire folder. To move from Docker or source, see [Move to the Desktop App](./upgrade-1.0.md#migrate-to-desktop).

The default Docker data root is `projects/` under the Compose directory. The same directory contains `.env` and per-Harness state directories (`claude_data/`, `codex_data/`, `gemini_data/`, `pi_data/`). If you use PostgreSQL, also back up the database. If you store images in object storage, keep the objects in the bucket. See [Persistent Directories](../ops/deployment.md#sqlite-volumes) and [Backup and Restore](../ops/deployment.md#backup-and-restore).

## Initial configuration and the Agent {#setup-and-assistant}

### Which credentials do I need before starting production? What does "Configuration incomplete" check? {#required-credentials}

Configure API keys under Settings → Providers & Models ([Unified Providers](./providers.md#media-and-text-providers)) to cover text, image, video, narration, and ArcReel Agent from one place. If you prefer to drive the Agent with an official OAuth subscription or a local ACP command, configure a [direct Agent connection](./providers.md#assistant-providers) under Settings → Agent.

The **Configuration incomplete** notice checks three core areas:

1. **Image generation**: at least one ready image provider. You can leave automatic selection in place when it already covers your image tasks (text-to-image and image-to-image); only pick a default image model manually under Settings → Providers & Models → Default models (used for asset sheets and storyboards) when auto-selection does not cover a needed task or you want to pin a specific model.
2. **Video generation**: at least one ready video provider. You can also keep automatic selection when it already covers your video tasks (Storyboard to Video and Reference to Video), and only select a default video model manually under Default models when auto-selection does not cover a needed task or you want to pin a specific model.
3. **ArcReel Agent**: when no Agent exists yet, enabling at least one supported text model on a compatible provider automatically creates a default Agent; you can also configure an official OAuth subscription or local ACP connection under Settings → Agent → My Agents. If an existing Agent's bound provider becomes unavailable, enabling a text model on another provider will not repair it automatically—go to Settings → Agent → My Agents to rebind the provider Agent to a ready compatible provider (direct Agents cannot be rebound; delete and recreate them, or add a new ready Agent).

Voice-over (TTS) is optional for the basic configuration check, but an audio provider is still required for narration projects that use TTS voice-over or when generating character reference audio (voice reference samples) with TTS. Text, image, video, and voice-over can each use different providers—they do not need to come from the same platform. Click a capability chip (such as Image or Video) inside the **Configuration incomplete** notice to filter providers by that missing capability. If generation fails, first check which model Project Settings actually selects.

### Can I use ArcReel Agent with only an OpenAI-compatible endpoint? {#openai-compatible-agent}

Yes. Check whether your provider supports Chat Completions or Responses. A service that only offers `/chat/completions` works without an Anthropic endpoint.

1. Under Settings → Providers & Models, [connect your custom API gateway](./providers.md#agent-gateway) and enable a text model. Check its primary call endpoint in Model Settings. Model discovery alone does not confirm protocol compatibility.
2. Check the [Harness CLI](./agent-engines.md#cli-lifecycle) under Settings → Agent. Chat Completions uses Pi. Responses defaults to Codex.
3. Start a new conversation, select the model, and send a message. “Send Test Message” on the provider page only checks text generation. A real conversation verifies that the Agent can start and reply.

### How do I make the Agent start or resume production? {#start-or-resume-assistant}

Open the Agent on the right side of the project and simply ask it to “start production” or “continue production.” The Agent checks the project's current state, resumes from the first incomplete stage, and waits for confirmation when the screenplay, assets, or storyboards need review.

If the Agent reports that you are not logged in, cannot start, or have no available model, check:

- For unified provider models: confirm that a valid credential and at least one supported text model are enabled under Settings → Providers & Models, and that the corresponding Harness CLI is installed under Settings → Agent.
- For OAuth subscription direct connections: confirm under Settings → Agent that the connection is saved, OAuth is signed in, and the corresponding CLI is installed.
- For local ACP direct connections: confirm under Settings → Agent that the connection is saved and the local ACP command is configured and executable.

A model-discovery warning does not necessarily block message calls, but you should verify the actual model ID.

### What should I do about an agent startup failure, startup timeout, or `Control request timeout`? {#assistant-startup-failure}

These messages mean that the underlying agent CLI process did not start normally or could not initialize in time. They do not indicate an error in the screenplay content. Check the following in order:

1. Confirm that the provider credential and text model are enabled, the subscription is signed in, or the local ACP command works. Check that the model ID matches one available on the server. Open **Settings → Agent → Harness** to inspect detected local CLIs or [configure an executable path](./agent-engines.md#cli-lifecycle) (the desktop app and the Docker image pre-bundle the Pi CLI).
2. Confirm that the Docker container or server can reach the target upstream API or OAuth endpoint and that proxy, DNS, and TLS settings work.
3. For OAuth connections in Docker, confirm that the Harness state volumes (`claude_data/`, `codex_data/`, `gemini_data/`, `pi_data/`) are mounted across container rebuilds.
4. Download the diagnostic bundle from Settings → About → Diagnostics and inspect the specific upstream status code near the time of the error.

A successful connectivity check proves only that a minimal request succeeded. Long sessions may still be affected by quotas, context limits, rate limits, or proxy timeouts.

### After starting from source on Windows, the Agent reports that the event loop cannot create subprocesses. What should I do? {#windows-reload-agent}

When the backend is started with `--reload` on native Windows, uvicorn switches to an event loop that cannot create subprocesses, so the Agent cannot launch Claude Code. The UI says that the backend's event loop can't create subprocesses; earlier versions show only `Failed to start Claude Code:` with nothing after the colon.

Restart the backend without `--reload`:

```bash
uv run uvicorn server.app:app --port 1241
```

You can also run `uv run python -m server.app`. It does not enable reload on Windows and reads the listen address from `LISTEN_HOST` and `LISTEN_PORT`. Without reload, restart the backend manually after changing code.

### Does a subagent need a separate Git worktree? {#subagent-isolation-worktree}

The embedded Agent delegates one level of child sessions through `delegate_task`. Each subagent works in the same project and inherits the main session's model, connection and permission ceiling. The main session establishes shared assets before assigning independent episodes. Child sessions cannot delegate further.

If you see `Refusing to use … as an isolation worktree`, check whether you are using an older version or the host's own delegation mechanism. Current project sessions can delegate without moving the data directory or creating a Git worktree.

## Providers, models, and APIs {#providers-models-api}

### Which providers and models does ArcReel support? {#supported-providers}

The built-in providers, model list, and capability markers currently shown in Settings define the supported scope. Support for a provider does not mean that all of its models, account regions, and input forms are available. Image, video, text, speech, reference-image, end-frame, duration, and resolution capabilities are evaluated for each specific model.

Do not infer capabilities from the model name alone. After adding or changing a model, reconfirm its media type, call endpoint, and account permissions.

### Can I use BytePlus (ModelArk) for Seedream and Seedance instead of Volcengine Ark? {#byteplus-modelark}

Yes. The built-in Volcengine Ark provider targets the mainland China endpoint and mainland China model IDs. Connect an international BytePlus ModelArk account as a custom provider:

1. Under Settings → Providers & Models, add a [custom provider](./providers.md#custom-providers) using your regional ModelArk API base URL from the BytePlus console (for example, `https://ark.ap-southeast.bytepluses.com/api/v3`) and BytePlus API Key, then add your BytePlus model IDs or inference endpoint IDs.
2. In Model Settings, verify the call endpoint (`Seedream (1K)` or `Seedream (2K)` for Seedream; `Volcengine Ark (Seedance 1.x)`, `Volcengine Ark (Seedance 2.0)`, or `Volcengine Ark (Seedance 2.5)` for Seedance), link a catalog entry under Model info if needed, and run Trial Run to verify generation.
3. To use `asset://` asset library references with Seedance 2.0 or 2.5, add a BytePlus (international) account under Settings → Providers & Models → Asset Library Accounts and bind it to that custom provider; see [Asset Libraries and Object Storage](./asset-storage.md#configure-asset-storage).

### How should I enter the Base URL? {#base-url-format}

Prefer a built-in provider so ArcReel can use its built-in address. For a custom provider, enter the protocol root URL specified in the provider's API documentation. Do not enter a console webpage address or blindly append the same `/v1` or `/v1/messages` suffix to every URL.

If the response is `404 page not found`, usually you should verify:

1. Which discovery protocol and call protocol are currently selected.
2. Whether the Base URL points to the correct region and API root path.
3. Whether the service actually implements the corresponding model-list and generation endpoints.

### How do I connect a custom provider? Why does a relay video model say "Does not accept reference images"? {#custom-provider-setup}

Connect API keys from third-party relays or aggregators as a [custom provider](./providers.md#custom-providers) (or through a Sponsors preset card) with the platform's base URL, credential, and models. Do not paste a relay or third-party key into a built-in vendor card—built-in providers send requests to the vendor's official address, so mismatched keys return 401/403 errors. After fetching the model list, check the media type and call endpoint in Model Settings for each model you plan to use.

When a relay video model appears as **Does not accept reference images** in the selector, the chosen call endpoint does not declare reference-image inputs. For example, **NewAPI Video** (`POST /v1/video/generations`) supports text-to-video and first-frame image-to-video only and cannot be used for Reference to Video. For Reference to Video, switch to an endpoint matching a protocol your relay supports with reference images (such as a native vendor endpoint or **V2 Video Generations** at `POST /v2/video/generations`), search the [Market](./market.md), or create a declarative definition under Call Endpoints. See [Relay and aggregator video APIs](./providers.md#custom-providers).

### What should I do if model discovery fails or I see `model_not_found`? {#model-list-failure}

Check the following in order:

1. Use the exact model ID published by the service, not its display name.
2. Confirm that the Base URL, account region, and API Key match.
3. Confirm that the account has access to the model and permission to call the required modality.
4. Confirm that the model is enabled and that its media type and call endpoint are configured correctly.
5. Check whether project-level settings still override the selection with an old model.

Some compatible services do not implement a model-list endpoint. In that case, you can register the model manually. If the actual call still returns 404, ask the service provider to verify routing and permissions.

### Why can generation fail even when the connectivity check succeeds? {#connection-ok-generation-fails}

The connectivity check mainly verifies credentials, networking, and model discovery. It does not complete an actual paid image or video generation, so it cannot cover:

- Model generation permissions, balance, and concurrency quotas
- Reference-image, end-frame, resolution, aspect-ratio, and duration limits
- Media types and call endpoints for custom models
- Asynchronous task polling and result downloads

First confirm the provider and model the project actually uses, then inspect the full upstream status code and error message on the failed task.

### What should I do about 401/403, 429, or a network timeout? {#auth-rate-limit-timeout}

- **401/403**: Check whether the API Key is valid, matches the Base URL, region, and platform (do not paste a relay or third-party key into a built-in vendor card), and has access to the target model.
- **429**: Check the balance, plan quota, RPM, and concurrency limits. Reduce concurrency for the corresponding image, video, or audio channel, then retry after the quota window resets.
- **Network errors or timeouts**: Check DNS, TLS, proxy configuration, and API-domain connectivity from the server running ArcReel. Browser access does not prove that the server container can connect.

If a media generation request times out while reading the response, or the gateway returns HTTP 502 or 504, the provider may already have created and billed the task. Check the task and billing history in the provider console before retrying manually.

## Project workflows and tasks {#project-workflow-and-tasks}

### How should I choose the project mode, and between storyboard and reference-to-video? Can I change them after creation? {#choose-mode-and-route}

Choose the content mode and generation method when creating the project. Both are fixed after creation. Use Storyboard to Video to review each starting image, or Reference to Video to send asset sheets and other references directly to the video model. Check whether the selected model accepts your inputs. Enable grids in a supported Storyboard to Video project if needed. See the [mode selection table](./workflows.md#mode-selection-table).

If the provider did not receive the expected images, check the storyboard's starting image or the asset sheets referenced by the video unit, then check the [model's effective capabilities](./providers.md#model-settings).

### Which source-file formats are supported? {#supported-source-formats}

ArcReel currently supports `.txt`, `.md`, `.docx`, `.epub`, and `.pdf`. Uploaded files are extracted into UTF-8 text.

A scanned PDF with no extractable text cannot be used directly and must go through OCR first. Convert legacy `.doc` files to `.docx` before uploading. If a TXT or Markdown file displays garbled characters, convert it to a common text encoding and upload it again.

### Why can't I move to the next stage, or why did the Agent stop? {#stage-blocked}

Check the requested scope and look for a pending [approval](./agent-engines.md#session-permissions) or question in the conversation. If you asked for a preview only, the Agent stops there. Name the episode and next step to continue. Then check Production Status and any failed tasks.

1. Check whether the episode has a script. Start with a blank script or edit the existing one.
2. Check the assets referenced in the script and their required asset sheets. Storyboard to Video also needs a usable storyboard image.
3. Wait for queued or running tasks. If a task failed, open its details and fix the input or configuration it identifies.

See [Production Stages](./workflows.md#production-stages) for what to review at each step.

### What should I do when a task is queued, running, failed, canceled, or interrupted by a service restart? {#task-states}

Image, video, and audio jobs use independent task channels. Only queued tasks can be canceled. Once a task starts running, it can no longer be canceled: the provider call already sent runs to completion and its result is saved as an artifact, so the cost already incurred is not wasted. If you are not satisfied with the result, switch back to an earlier version in the version history or regenerate. If you cancel a task with dependencies, the UI lists the queued downstream tasks that will be canceled with it.

You can split the source into episodes manually or select **Split with AI** to ask the Agent to do it in the current project conversation. If the Agent stops midway, review the conversation and check the existing episodes, including where the last one ends in the source. Then ask the Agent to continue from that point with the remaining text.

The task panel does not have one retry button that works for every task type. After a failure, expand the error details, correct the configuration or input, then regenerate from the corresponding asset, storyboard, or video action. Do not click Generate repeatedly before understanding the cause.

There is one exception: when a video was generated successfully on the provider side but could not be downloaded, the task panel offers **Retry download**. This action resumes the original provider task and only re-fetches the output. It **does not resubmit the request and is not billed again**, so use it to recover this kind of failure instead of regenerating from the generation entry point. Regenerating creates a new paid task.

Once the retry starts, Usage & cost removes the previous failure entry in each open tab as the task status syncs.

If the workspace reports that the service is temporarily unavailable, wait for it to come back online and select **Retry download** again.

If part of a batch fails, you do not need to redo all successful content. Asset, storyboard, and full-episode video generation fill in missing items; successful results are not deleted because one item failed. After a service restart, safely recoverable video tasks with recorded upstream task IDs resume polling. Unrecoverable tasks are marked failed and wait for the user to decide whether to resubmit them.

To avoid duplicate charges, ArcReel does not unconditionally requeue every running task. Check existing results and tasks in the provider console before regenerating.

## Visuals, video, and audio {#visuals-video-audio}

### How can I improve character consistency? {#character-consistency}

1. Generate and review character asset images before generating storyboards and videos in batches.
2. Confirm that the target shot in the screenplay actually references the character.
3. After changing a character asset image, regenerate the affected storyboards and videos. Existing results are not updated automatically.
4. Validate the selected model's reference-image capabilities with a few shots before scaling up the batch.

When generating a storyboard, ArcReel uses the character, scene, and prop asset images referenced by that shot as reference images. Videos in Storyboard mode then use the storyboard image as their first frame, while Reference-to-video mode directly uses asset images. Generation models still cannot guarantee absolute frame-by-frame consistency.

### How can I make adjacent shots more continuous? {#shot-continuity}

Shots in a batch can generate in parallel. ArcReel no longer adds the previous storyboard image to the next shot or counts it against the reference limit. To carry over a composition or color palette, add a reference image to the shot.

Lock down assets and storyboards before generating video, and keep location, time, clothing, and character descriptions consistent across adjacent shots. For important transitions, use a model that supports end frames or handle them in a post-production tool such as Jianying.

### How do start and end frames work? {#first-and-last-frame}

In Storyboard mode, the storyboard image is the video's first frame. You can also select or upload an end frame for each shot, but generation is available only when the current video model explicitly supports end frames. For unsupported models, ArcReel rejects the request instead of silently ignoring the end frame. Changing a storyboard or end frame does not automatically update an existing video; regenerate the corresponding video to apply the change.

Reference-to-video mode has no separate end-frame setting.

### Why do people appear in a scene asset image? {#people-in-scene-images}

The prompt for a scene asset image asks the image model not to include people, but the model may not follow the constraint perfectly. Regenerate the scene image or use instruction-based image editing to remove the people.

A scene asset image is different from a story storyboard image: the scene asset image should focus on the environment, while the storyboard image includes people according to the story.

### Does ArcReel support voice-over? {#voice-over-support}

The Web UI currently offers standalone voice-over TTS only for Narration/Commentary. You can preview or generate voice-over segment by segment or for a full episode, then include it in a Jianying draft export. Narration voice-over method is a project setting. With "TTS narration" the project follows the global model, voice and speed. To keep a specific voice, select “Project override” in the project’s Voice settings. Switching models clears the speed and selects the first suggested voice. Enter a voice ID if the model has no suggestions. Select “Follow global settings” to restore inheritance. With "post-production voiceover" ArcReel does not generate narration audio and you add the voiceover during editing. Switching the voice-over method preserves the project override. Changes to the model, voice or speed apply only to narration tasks submitted afterward. Existing narration audio keeps its current or stale status. If you switch to post-production voiceover and that mode is still active when a task finishes, ArcReel saves the resulting audio only in version history. Some models do not support speed control; the speed input is then unavailable.

Built-in speech from the video model, character reference audio, and voice-over TTS are three separate capabilities. By default, character voices use "Text-described voice": each character's voice description is written into the prompt and the video model voices it accordingly, so the voice may vary slightly between clips. To have the video model reuse a character's actual voice, set "Character voice binding" to "Reference audio" in project settings and make sure the project uses Reference-to-video mode, the selected video model supports reference audio, and every speaking character has reference audio configured. Storyboard (image-to-video) mode does not support reference audio.

## Costs, data, and export {#cost-data-export}

### Where can I view costs and Tokens? How can I control spending? {#view-and-control-cost}

Project usage totals include finished generation and Agent calls. If text generation fails, any usage already metered and priced still counts. In Settings → Usage & cost, review totals and individual calls by project, model, and time range: **Pay-as-you-go** (`metered`) calls are estimated at API prices with each currency totaled separately, and calls without a price show as Unpriced instead of counting as 0. **Plan / Subscription** (`subscription`, including OAuth subscriptions and plan API keys) calls show as "Included in subscription" and count only calls and usage, never a converted amount. If you enable over-quota postpaid billing in a provider console (such as Ark Agent Plan), calls beyond the plan quota are still billed separately by the provider; see [Provider and Model Configuration · Subscription Plan Billing](./providers.md#capability-matrix).

Estimates use the model's rates for the eligible targets in the current operation. You can still submit when the price is unknown. When a metered call maps to no known model in the model catalog, returns no usage, or has no applicable unit price, it is recorded as "Unpriced" and left out of the totals; subscription calls are never marked "Unpriced". Review different currencies separately instead of adding them together. The provider bill is the source of truth for the final amount.

Validate the model, prompts, and reference-image results with a few shots before batch generation. Review each stage before proceeding to prevent an asset error from causing widespread rework. After a generation timeout, check the provider console for an existing task and avoid repeated retries.

There is no fixed “price per minute” that applies to every project. Evaluate costs using estimates for individual operations, actual call details, and provider bill.

### Can I recover content I deleted by mistake? {#recover-deleted-content}

Yes. Every deletion inside a project, whether you or the Agent starts it, becomes a deletion record in the project trash and is kept for 30 days. Open the **Project trash** section under **Project Settings → Files & backup**, select a record, and click **Restore**. A restore only adds and does not overwrite existing content. If the original name or number is already taken, the restored object gets a new name or number, and the notification states it.

Deleting a whole project moves it to **Deleted projects** in Settings → Storage & Trash → Trash. For how each type of object is deleted and restored, restoring after an asset merge, and what the Agent can delete and restore, see [File View and Project Trash](./files-and-trash.md).

### What is the difference between a project ZIP and a full-instance backup? {#project-zip-vs-full-backup}

A project ZIP imports or migrates a single project. Create one with **Export backup** under **Project Settings → Files & backup**. To import it, choose **Import from backup** when creating a project in the lobby. If the project ID already exists, choose **Auto Rename and Import** to keep both copies. Choose one of two export scopes.

- **Current Version Only** keeps the media files in use and all edit revisions in a smaller backup. For a generated storyboard image, the current file is included, but its version history is empty after import. If the selected storyboard image was uploaded manually, the backup also includes the version record for that upload.
- Choose **All Data** to keep version records for generated media. This includes all media versions and edit revisions.

Neither scope includes delivered files such as final cuts or Jianying drafts. After import you can export them again in the Edit stage from the media and edits; to keep the original files, download them separately in the Edit stage.

A project ZIP does not include global provider settings, login configuration, task and cost records, Agent sessions, or Agent memory. Available provider asset links of the images go along with the project ZIP; see [Project ZIPs and Provider Asset Links](./asset-storage.md#asset-library-in-project-zip) for how they are used after import.

A current-version-only ZIP keeps the selected upload record and snapshot for a manually uploaded storyboard image. After import, changes to the storyboard prompt or project style leave the uploaded image current. For an AI-generated storyboard image, the ZIP includes only the current image file.

The project trash is not included in a project ZIP, while a full data-root backup keeps its deletion records. For how to use the project trash, see [File View and Project Trash](./files-and-trash.md).

A deleted project goes to **Deleted projects** in Settings → Storage & Trash → Trash, together with its project trash, and is kept for 30 days. You can restore it as a whole or delete it permanently; see [Deleted projects](./files-and-trash.md#deleted-projects).

When an imported project has the same name as an existing one, choosing **Overwrite Existing Project** is the same as deleting the existing project and then importing: the existing project's queued tasks are cancelled; its tasks, usage records, and Agent sessions stay with the deleted project instead of carrying over to the imported one; and the existing project, including its Agent memory, goes to **Deleted projects**. To keep both projects, choose **Auto Rename and Import**.

For disaster recovery, use the full-instance backup approach described above and save the project directory, database, and required credentials together.

### What if the final cut render path is too long on Windows? {#final-cut-path-too-long}

In the desktop app, wait for running tasks to finish and cancel any queued tasks, then quit and copy the entire data folder to a shorter path such as `C:\ArcData`. Reopen the app, go to **Settings → Storage & Trash → Local data folder**, click **Change folder**, and select the new location. Then render the final cut again.

If you run ArcReel from source, stop the backend, move the entire data directory to a shorter path such as `C:\ArcData`, and set `ARCREEL_DATA_DIR` to its new absolute path. If `DATABASE_URL` is explicitly set to a SQLite file inside the old data directory, update `DATABASE_URL` to point to the moved database file; databases located outside the data directory remain unchanged. Restart the backend and render the final cut again.

### Why is my Jianying draft missing or missing clips? {#jianying-draft-issues}

Check the selected edit timeline and Jianying version. After extraction, the timeline's folder should sit directly in your Jianying draft directory. If the draft is still missing or exporting is blocked, see [Jianying export troubleshooting](./jianying-export.md#troubleshooting).

### Is there a mobile app? Which platforms are supported? {#mobile-app-support}

ArcReel is available as a desktop app and a self-hosted web application. It does not currently have a native iOS or Android app. You can try accessing it from a mobile browser, but a complete mobile editing experience is not guaranteed.

| Platform | How to run ArcReel |
|---|---|
| macOS (Apple Silicon) | Desktop app or Docker |
| macOS (Intel) | Docker |
| Windows (x64) | Desktop app, or deploy with WSL2 / Docker Desktop |
| Linux | Docker |

The desktop app includes its own runtime, so you do not need to install Python on Windows. Running the Python source directly on Windows is suited to development and debugging. Use Docker for production server deployments.

### Can I use ArcReel commercially or build derivative software? {#commercial-use}

ArcReel is released under [AGPL-3.0](https://github.com/ArcReel/ArcReel/blob/main/LICENSE) with the attribution and modification-notice requirements in [NOTICE](https://github.com/ArcReel/ArcReel/blob/main/NOTICE). The ArcReel name and Logo are not licensed under AGPL-3.0.

To use ArcReel commercially without taking on AGPL open-source obligations, contact [support@arc-reel.com](mailto:support@arc-reel.com) about a commercial license. Users must evaluate compliance for their specific distribution and deployment model. This information is not legal advice.

## Troubleshooting and support {#diagnostics-and-support}

### The UI only shows “Internal Server Error.” How do I find the real cause? {#internal-server-error}

A generic frontend error cannot identify the root cause. First expand the task error, then inspect the server logs and the status code returned by the provider. For a Docker deployment, run this command in the Compose directory:

```bash
docker compose logs arcreel
```

You can also download the diagnostic bundle from Settings → About → Diagnostics. The diagnostic bundle attempts to mask known credentials in the system summary, but it does not rescan and redact the full contents of existing logs at download time. Before sharing it, manually inspect the entire bundle and remove API keys, Tokens, passwords, the complete `.env`, private endpoint addresses, and project content.

### How do I submit an actionable issue? {#how-to-report-issue}

When filing a [GitHub Issue](https://github.com/ArcReel/ArcReel/issues) or asking the community for help, include:

- The ArcReel version
- The operating system and whether you use the desktop app, Docker, WSL, or a source deployment
- The exact failing steps and reproducible actions
- The selected provider, model, and task type
- The error time, a short error keyword, upstream status code, and task ID
- Relevant logs that you have manually redacted

Do not disclose API keys, Tokens, passwords, the complete `.env`, or an unreviewed diagnostic bundle. A screenshot and “How do I fix this?” are usually not enough to diagnose the issue.

## Best practices for quality and cost {#quality-and-cost-best-practices}

Validate assets, model behavior, and costs on a few shots before you scale up. See [Consistency Practices](./workflows.md#consistency-practices) and [Cost Control](./workflows.md#cost-control-practices).
