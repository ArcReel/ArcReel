---
id: providers
title: Providers and models
description: Configure built-in and custom providers, enable models, set defaults, and track billing and cost estimates.
sidebar_position: 6
---

# Providers and models {#providers}

Configure providers and models for text, image, video, voiceover (TTS), and decisions under **Settings → Providers & Models**. Media generation and provider-backed ArcReel Agents share the same keys and enabled model lists. To configure subscription accounts, local programs, or Agent Harnesses, see [Harness, MCP, and memory](./agent-engines.md).

## Four-step quickstart {#quickstart}

1. **Add a provider key.** Open **Settings → Providers & Models → Providers**, filter or search for a vendor, select a connection profile, and enter your API key (some profiles let you pick a regional site to prefill the base URL). For third-party gateways or private endpoints, add a custom provider. When you save your first Agent-capable text provider and have no Agents yet, ArcReel creates a default Agent automatically.
2. **Sync or enable models.** Enable official models on the provider detail page. Profiles that support discovery provide **Sync models**, and any profile lets you add entries via **Add model**.
3. **Set default models.** Open **Settings → Providers & Models → Default models** to check the global defaults for image, video, and narration. If you see **Select model...**, choose an available model and save. Check the voice before using narration.
4. **Verify connectivity.** Click **Test** on a model row, or click **Send test message** or **Trial generation** in the model settings drawer. Batch testing runs up to 3 models concurrently; clicking **Stop** prevents queued requests from starting, though already-submitted remote jobs may still finish.

## Built-in providers and capabilities {#builtin-providers}

Each connection profile under a vendor stores its own credentials, billing mode, multiplier, and enabled models. The table below reflects the built-in registry in code.

| Vendor and profile | Media types | Default billing | Agent wire protocols | Model sync |
| --- | --- | --- | --- | --- |
| Google: AI Studio | Text, image, video, audio, decision | Metered | Gemini | Yes |
| Google: Vertex AI | Text, image, video, audio, decision | Metered | Media only | Yes (merges `global` and `us-central1`) |
| Volcengine Ark (Pay-as-you-go) | Text, image, video | Metered | OpenAI Chat | No |
| Volcengine Ark Agent Plan | Text, image, video, audio | Subscription | Anthropic, OpenAI Chat | No |
| Volcengine Ark Coding Plan | Text | Subscription | Anthropic, OpenAI Chat | No |
| BreezeBlue | Audio | Metered | No | No |
| Grok | Text, image, video, audio | Metered | OpenAI Chat | Yes |
| OpenAI | Text, image, decision | Metered | OpenAI Responses, OpenAI Chat | Yes |
| Anthropic | Text | Metered | Anthropic | Yes |
| DeepSeek | Text | Metered | Anthropic, OpenAI Chat | Yes |
| Vidu | Image, video | Metered | None | No |
| Alibaba Model Studio | Text, image, video, audio, decision | Metered | OpenAI Chat | Yes |
| MiniMax (Pay-as-you-go) | Text, image, video, audio | Metered | Anthropic, OpenAI Chat | Yes |
| MiniMax Coding Plan | Text | Subscription | Anthropic, OpenAI Chat | Yes |
| Zhipu GLM (Pay-as-you-go / Coding Plan) | Text | Metered / Subscription | Anthropic, OpenAI Chat | Yes |
| Moonshot / Kimi (Pay-as-you-go) | Text | Metered | Anthropic, OpenAI Chat | Yes |
| Moonshot: Kimi Code | Text | Subscription | Anthropic, OpenAI Responses, OpenAI Chat | Yes |
| Xiaomi MiMo (Pay-as-you-go / Token Plan) | Text | Metered / Subscription | Anthropic, OpenAI Chat | No |
| Kling | Image, video | Metered | None | No |
| Agnes | Text, image, video, decision | Metered | OpenAI Chat | Yes |

- **Sponsor preset.** The **Sponsors** group includes ModelGo. Clicking its card creates a custom provider prefilled with ModelGo's base URL and OpenAI discovery format. Enter your ModelGo API key and sync models to use text, image, video, and TTS with preconfigured endpoints and path mappings.
- **Volcengine Ark plan terms.** Eligibility, usage limits, and over-quota postpaid billing for Volcengine Ark plans are governed by Volcengine's [subscription service terms](https://docs.volcengine.com/docs/ark/subscription-package-service-terms-conditions?lang=zh) and [over-quota postpaid guide](https://docs.volcengine.com/docs/ark/agent-plan-personal-over-quota-postpaid-management?lang=zh).
- **Advanced settings.** Expand **Advanced settings** below a built-in provider's model list to adjust its price multiplier or concurrency limits, then click **Save** or **Discard changes**.

## Configuration layers and model settings {#model-settings}

When you add the first credential for a built-in provider, ArcReel fills empty global defaults with top-ranked available official models. When you add or enable custom models, ArcReel prefers the provider’s default for each media type, then the first available model of that type. Existing choices stay in place. If both image or both video tasks have their own models, you can leave the corresponding global default unset.

Project settings take precedence over global settings. At either level, a selection under **Set models by purpose** overrides the default for that media type. Choose **Follows default** to restore inheritance. For older configurations with an empty global default, ArcReel still tries the custom provider default for the task.

### Default decision model {#decision-model}

Decision models use dedicated decision endpoints and are configured separately from text or chat models. Regular text models not registered with the **Decision** media type do not appear in the **Default decision model** selector. Built-in support covers **Google: AI Studio**, **Google: Vertex AI**, **OpenAI**, **Alibaba Model Studio**, and **Agnes**, along with compatible custom providers.

Choose a decision model based on the input types it supports. Background scoring and automatic candidate selection require **Rating** question support plus at least **Image input** or **Video input**. **Automatic** selection considers only models with both **Image input** and **Rating** support enabled.

| Supported inputs | Image evaluation | Background video evaluation | Soundtrack and dialogue check | Best fit |
| --- | --- | --- | --- | --- |
| **Image input** + **Video input** + **Audio input** | Evaluates a resized copy of the image | Sends the original video when duration is at most `60` seconds and file size is at most `16 MiB`. Falls back to a contact sheet above either limit | Checks original audio and expected dialogue only in native video-and-audio mode when audio generation is enabled and dialogue expectations are known. Skips audio after falling back to a contact sheet | Reviewing videos for motion continuity and spoken dialogue |
| **Image input** + **Video input** (no **Audio input**) | Evaluates a resized copy of the image | Sends a muted copy when duration is at most `60` seconds and file size is at most `16 MiB`. Falls back to a contact sheet above either limit | Skips audio. When dialogue is expected with audio enabled, a missing or silent track is flagged as missing and other clips are marked low confidence | Checking visual motion when you verify audio yourself |
| **Image input** only | Evaluates a resized copy of the image | Samples a timestamped contact sheet instead of sending the video file | Skips audio. When dialogue is expected with audio enabled, a missing or silent track is flagged as missing and other clips are marked low confidence | Character sheets, storyboards, and framing or subject screening |
| **Image input** disabled | Unsupported | Evaluates native videos up to `60` seconds and `16 MiB` only when pinned manually with **Video input** and **Rating** support (skips clips above either limit because contact sheets require image input). Unsupported when **Video input** is also off | With both **Video input** and **Audio input** enabled, checks original audio and expected dialogue only in native video-and-audio mode when audio generation is enabled and dialogue expectations are known. **Audio input** alone works only for audio questions via `evaluate_media`. Unsupported when all three are off | Skipped by **Automatic**. Text-only decision models cannot evaluate media, and video-only models require manual pinning and skip images |

The default input capabilities below apply when a model does not match a catalog entry (matched catalog facts and provider overrides take precedence):

- **Gemini Decisions** (built-in Google: AI Studio and compatible custom providers) and **Vertex AI Decisions** (built-in Google: Vertex AI only). Enable **Image input**, **Video input**, and **Audio input** by default.
- **OpenAI Decisions** (built-in OpenAI and compatible custom providers). Accepts image inputs only. Video, audio, and document inputs cannot be enabled via overrides. Videos are evaluated through contact sheets.
- **SystemOne** (built-in Alibaba Model Studio, Agnes, and compatible custom providers). Enables **Image input** by default. Actual multimodal inputs depend on the model (for example, `agnes-sys1-*` models default to text-only without image input).

Follow these steps to add and enable a default decision model:

1. Under **Settings → Providers & Models → Providers**, filter by **Decision** or open a built-in provider with decision support (Google: AI Studio, Google: Vertex AI, OpenAI, Alibaba Model Studio, or Agnes) or a custom provider by name, then click **Add model**.
2. Filter by **Decision** to add a model by ID, or click **Advanced · Model catalog** to choose an existing entry. If the model is not in the catalog, click **Enter manually**, set the media type to **Decision**, and enable the input types the model actually supports (**Image input**, **Video input**, or **Audio input**). All three start off when entering manually.
3. Open the model row to check its endpoint and input capabilities. Click **Save** in the bottom bar if you made changes:
   - Official built-in models hide the endpoint selector and lock provider parameters as read-only. Editing the shared **Model info** section below stops official updates and affects other providers sharing that entry.
   - User-added models on built-in providers keep that provider's single built-in decision endpoint. To adjust input capabilities, expand **Advanced · Catalog, bindings and endpoints** → **Parameters this provider supports**, edit, and save.
   - Custom provider models let you switch the endpoint (**Gemini Decisions**, **OpenAI Decisions**, or **SystemOne**) under **Advanced · Catalog, bindings and endpoints**. Save the endpoint change first, then edit **Parameters this provider supports** and save again.
4. Click **Test** on the model row to verify connectivity. Connection tests require **Yes or no** question support (models supporting only **Rating** questions are rejected before sending), send one real yes-or-no question, and may incur charges. Passing the test confirms connectivity only and does not verify background media scoring support.
5. Open **Settings → Providers & Models → Default models → Default decision model**. Keep **Automatic** to pick an enabled model with **Image input** and **Rating** support (favoring models that also accept video and audio), pin a specific model, or select **Off** to stop automatic evaluation and hide `evaluate_media`. If you change the current selection, click **Save**. If a pinned model is disabled, retired, or loses valid credentials, check its status and provider credentials. ArcReel does not switch to another model automatically.

Background scoring checks visual quality and how well each output matches the saved generation requirements, producing a score out of 100 for version comparisons and automatic selection within a candidate group. If you requested character dialogue with audio enabled, a video with a missing or silent track is flagged as missing (capped at `35/100`) and excluded from automatic selection. When the active model accepts images, video, or audio, the Agent can also call the read-only `evaluate_media` tool to ask about plot, audio, or product details (these questions may incur separate charges and leave the background score unchanged).

Evaluation sends media and context to the provider and may incur charges. Filter usage records by media type **Decision** under **Settings → Usage & cost → Generation calls**. Reading a saved version evaluation makes no further model call.

### Enable, sync, and retire models {#enable-and-sync}

- **Add and sync.** Click **Add model** to enable disabled official models, add a custom model ID, or pick from the catalog. Profiles that support discovery provide **Sync models**, which adds and enables discovered models without altering existing toggles or custom parameters. Vertex AI queries `global` and `us-central1` together and reports partial failures if one region times out.
- **Disabling a model.** Disabled models disappear from selection menus. Previously selected generation models keep working. Disabling your selected decision model pauses media evaluation until you enable it again or choose another model.
- **Sunsetting and version requirements.** Model rows flag sunsetting, retired, unpriced, and newer-version-required models. Starting on the UTC retirement date, new submissions fail with the recommended replacement (and a quick-switch button where applicable), while video jobs submitted before retirement continue resuming after restarts.

### Model settings and effective capabilities {#model-capabilities}

Click a model row to open its settings drawer and expand advanced options. All changes save together from the bottom bar.

| Goal | Where to edit |
| --- | --- |
| Restrict durations, reference images, or resolutions for a gateway | Edit provider-specific parameter limits without affecting other providers; reset to defaults anytime. |
| Fix catalog parameters or pricing | Edit **Model info** (applies to every provider using that catalog entry). Restore with **Restore official data** or **Switch to official data**. |
| Match a renamed gateway model to a catalog entry | Click **Link another model** under **Model info**, or **Unlink** to restore automatic matching. |
| Change endpoint, request path, or model multiplier | Edit custom or user-added models under advanced options. Path overrides preserve existing placeholders such as `{{ model }}` and `{{ task_id }}`. |
| Send reference images or frames as external URLs | Switch **Image input mode** from **Follow endpoint default** to **Pass via image URL**. |

- **Effective capabilities.** The UI shows the intersection of catalog facts and endpoint support, taking the stricter limit. Official listings lock provider parameters; custom and user-added models allow editing endpoints, parameters, and model IDs (IDs cannot contain whitespace and update global, project, and active script references atomically).
- **Pass via image URL.** On endpoints that accept external image URLs (Volcengine Ark, DashScope, Vidu, Kling, OpenRouter, OpenAI Chat, MiniMax, Grok, and URL-capable declarative endpoints), passing URLs avoids the 8 MiB inline compression limit. Configure object storage or a public instance URL under **Settings → Storage & Trash → Media storage** first. See [Object storage and media storage](../ops/object-storage.md). Seedance 2.0 and 2.5 reference images still prefer available `asset://` library links. See [Provider asset library](./asset-storage.md).
- **Duration syntax.** Enter positive integer seconds or closed ranges separated by commas (for example, `2-45, 60, 90-120`), up to 1,024 expanded values. Adjacent seconds merge into ranges on save.
- **Image resolution and quality.** Configure text-to-image and image-to-image resolutions in project creation and project settings. Models that support a quality parameter display a separate quality selector (or auto-follow resolution). If a saved value is no longer supported, the field shows a warning with a reset button.
- **OpenAI-compatible video sizes.** If your relay accepts only specific sizes for `POST /v1/videos`, open the model settings and set **Parameters this provider supports → Resolutions** to a list of supported pixel dimensions, such as `704x1280, 1280x704`. ArcReel matches the project aspect ratio first, then the requested resolution. With this list, a `16:9` project uses `1280x704` and a `9:16` project uses `704x1280`.

### Voiceover (TTS) model notes {#tts-models}

ArcReel supports Alibaba DashScope (Qwen TTS and qwen-audio TTS), MiniMax, Gemini (AI Studio and Vertex AI), BreezeBlue, Grok, Volcengine Ark Agent Plan (Doubao TTS 2.0), and compatible custom TTS endpoints.

- **Audition a voice.** In global default models or the Voice tab of project settings, select a voice and click **Audition**. This uses your unsaved settings without creating a project task. Your provider may charge for synthesis. Models that support direction show a field for tone or pacing. You can refresh dynamic voice lists.
- **Narration and subtitles.** ArcReel sends event tags such as `[叹气]`, `[笑]`, and `(laugh)` to the speech model unchanged. Their effect depends on the model. Subtitle previews and the editable bundle’s JSON, WebVTT, and SRT files omit these tags and retain ordinary parenthetical notes.
- **Voice lists.** Static lists include voices only when official documentation confirms compatibility with that exact model ID. DashScope, MiniMax, Ark Agent Plan, and custom providers also accept manually entered voice IDs such as cloned voices. Switching the default TTS model clears narration speed and resets the voice to the new model's first suggested voice.
- **Narration speed ranges.** BreezeBlue, DashScope qwen-audio and Ark Agent Plan Doubao 2.0 accept `0.5` to `2.0`. Grok TTS accepts `0.7` to `1.5`. Out-of-range values fail before submission at zero cost.
- **BreezeBlue narration.** Enter your [BreezeBlue](https://docs.breezeblue.ai) API key in provider settings. The default base URL is `https://api.breeze.blue`. For a proxy, change the URL or select the `breezeblue-tts` endpoint for `breeze-tts-2` under a custom provider. Select a built-in voice or a personal voice saved in your account, add optional direction and audition it.
- **BreezeBlue character samples.** Click **Generate with TTS** under character reference audio. If the character has a voice style, **Voice design** opens with that description filled in. You can also choose **Preset voice** to read your text or **Voice cloning** to upload a recording you have permission to use (WAV, MP3, M4A or FLAC, at least 3 seconds, up to 5 MB). The provider chooses the words for a clone preview. Listen, then confirm to use the 2–10 second clip as character reference audio. Design and cloning leave no saved voice in your provider account.
- **DashScope endpoints.** Qwen TTS (`qwen3-tts`) and qwen-audio TTS (`qwen-audio-3.0-tts`, `qwen-audio-3.1-tts`) use separate endpoints with non-interchangeable voices, and each qwen-audio model uses its own voice list. ArcReel prefills the speech synthesis endpoint for Flash and Plus models. It leaves the endpoint blank for Next models such as `qwen-audio-3.1-tts-next` and skips them during automatic sync.
- **Ark Agent Plan TTS.** Reuses the configured Agent Plan API key without extra AK/SK credentials and supports Doubao 2.0 voices only (not 1.0 voices).

## Custom providers and custom endpoints {#custom-providers}

Connect API keys from third-party relays or aggregators through a custom provider (or a **Sponsors** preset card) instead of pasting them into a built-in vendor card, which by default sends requests to the vendor's official address and may return authentication errors on mismatched keys. Likewise, text-only subscription keys (such as Coding Plan) cannot call image or video models.

Add a custom provider under **Settings → Providers & Models → Providers** with a clean `http(s)` base URL (no query string or embedded credentials), API key, billing mode, and discovery protocol (OpenAI, Anthropic, or Gemini compatible). After syncing or adding models, verify each model's media type and endpoint in model settings.

- **OpenRouter images.** Select the **OpenRouter Image** endpoint so one model handles both text-to-image and image-to-image.
- **BytePlus ModelArk.** Built-in Volcengine Ark targets Mainland China. For overseas BytePlus ModelArk, add a custom provider with your regional URL (such as `https://ark.ap-southeast.bytepluses.com/api/v3`) and API key, choose the matching Seedream or Seedance 1.x/2.0/2.5 endpoint, and optionally configure a BytePlus account in [Provider asset library](./asset-storage.md) for `asset://` references.
- **Gemini video.** Gemini Omni uses the **Gemini Video (Omni)** endpoint, separate from Veo, with overridable submit and poll paths. Vertex AI endpoints work only with the built-in Vertex AI provider.
- **Kling v2 API.** Use **Kling Image (New API)** and **Kling Video (New API, audio always on)** with an API key.
- **DashScope PixVerse and Vidu.** Set the Beijing workspace URL (`wan3_base_url`, such as `https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com`) under built-in DashScope **Advanced settings**. Start frames and reference images require object storage or a public instance URL.
- **Relay and aggregator video APIs.** Choose the call endpoint matching the protocol your relay actually implements. If it proxies a native API (such as Kling, Vidu, Volcengine Ark, MiniMax, Alibaba DashScope, or Gemini), prefer that native endpoint and override paths under advanced model settings when only the path differs. The generic `POST /v1/video/generations` protocol uses **NewAPI Video**, which supports text-to-video and first-frame image-to-video but declares no reference-image input (`max_reference_images` is `0`), so it cannot run Reference to Video and displays **Does not accept reference images** in the selector. If the relay implements `POST /v2/video/generations`, switch to **V2 Video Generations** (the endpoint declares first and last frames and up to `4` reference images by default; effective capabilities follow model and provider settings); for `POST /v1/videos`, use **OpenAI Video (Sora)** (up to `1` reference image, mutually exclusive with the first frame). Editing provider-specific parameter limits cannot enable reference-image inputs that the selected endpoint does not implement.
- **ComfyUI and Market.** See [Connect ComfyUI workflows](./comfyui.md) for local workflows and [Market](./market.md) for community endpoints.
- **Declarative endpoints.** Create or import JSON request-and-poll definitions under **Settings → Providers & Models → Custom Endpoints**. Declarative definitions currently do not support request-signing authentication, outbound multipart file uploads, or asset-conditional routing. When expanding an array in a request template, only `$when` can appear alongside `$each`. Put the fields for each element in `$each.item`. For `as`, choose an alias such as `ref`. The names `inputs` and `index` are reserved.

When a gateway changes only request paths on a standard protocol, override the path in model settings using the row's existing placeholders. Changing a video model's path while a job is running can prevent resume after restart.

### Endpoint test modes {#custom-endpoint-tests}

Endpoint detail pages in **Settings → Providers & Models → Custom Endpoints** provide three test modes ordered by risk.

- **Validate response.** Paste sample provider responses offline to verify field extraction, status mapping, and error paths at zero cost.
- **Preview request.** Render the request URL, headers, and body with sample inputs against provider docs without sending traffic.
- **Trial generation.** Submit a real generation and poll to completion, which may incur provider charges or GPU usage. Cancelling stops local tracking while the remote job may continue. Terminal results stay available on the server for 24 hours.

### Adapt a custom endpoint with an Agent {#custom-endpoint-agent}

For image or video providers that submit JSON and poll by task ID, install the public skills and let an external Agent build and verify the definition.

```bash
npx skills add ArcReel/skills
```

Select both `setup-arcreel-skills` and `adapt-custom-endpoint`, complete MCP setup first, then point the Agent at the provider docs. The Agent writes the definition, validates it, checks sample responses, previews requests, and asks for your explicit approval before running a billable trial generation or overwriting an existing endpoint.

## Multiple credentials and rotation {#multiple-api-keys}

Built-in profiles store multiple credentials with one active credential for new tasks and new sessions. Custom providers store a single credential. Saving a new API key or Vertex AI service account JSON automatically runs a non-blocking read-only connectivity check.

- Edit an existing credential in place to rotate its key without disconnecting active Agent sessions.
- To replace a credential, add and verify the new key, activate it for a small test task, and delete the old key only after sessions bound to it finish or switch connections.

## Billing modes and cost tracking {#billing}

Open **Settings → Usage & cost** and filter completed generation, decision, and Agent calls by date range, project, provider, model, or media type.

### Billing modes {#billing-modes}

Every built-in credential and custom provider declares an explicit billing mode that controls how calls appear in usage reports.

| Billing mode | Behavior in cost tracking |
| --- | --- |
| Metered (`metered`) | Estimates cost from catalog unit prices multiplied by the provider multiplier. Custom and user-added models also support a model multiplier; when the product is `0`, cost is recorded as `0`. Missing price or usage data appears as **Unpriced**. |
| Subscription (`subscription`) | Used for subscription plans and subscription accounts. Calls are labeled **Included in subscription**, counting calls and tokens without monetary conversion and never showing **Unpriced**. Any over-quota charges follow your provider's bill. |

### Cost estimates and reconciliation {#cost-estimates}

- **Pricing factors.** ArcReel matches catalog unit prices against captured usage and request parameters such as tokens, cache hits, characters, image count, resolution, quality, video duration, and audio state. Gemini AI Studio videos always estimate at the with-audio tier; other providers follow the expected output audio track.
- **Character-based voiceover pricing.** ArcReel uses the billed character count reported by DashScope qwen-audio to estimate costs. If that count is missing or invalid, ArcReel counts characters in the original text using the model catalog rules.
- **Failed and cancelled calls.** Estimates include only captured, priced usage. For example, a generated video that fails to download or a cancelled trial run may record `0`. Always reconcile actual charges on your provider's bill.
- **Currencies and history.** Each currency is totaled separately, and multiplier edits apply only to future calls without recalculating history. Self-hosted ComfyUI defaults to a `0` multiplier.
- **Agent usage.** Recorded as normalized tokens per turn and model, including managed child sessions. Subscription accounts also display quota windows where supported. If a model shows **Unpriced**, link a catalog entry or add pricing in its **Model settings**.
