---
id: providers
title: Provider and Model Configuration
sidebar_position: 3
---

# Provider and Model Configuration {#providers}

ArcReel treats the Agent, text generation, image generation, video generation, and TTS as separate capabilities. You can choose different providers for different projects and media types instead of tying the entire production pipeline to one platform.

## 1. Unified Providers and Direct Agent Connections {#two-provider-categories}

ArcReel 1.0.0 unifies all HTTP API channels under a single **Provider** system (built-in providers + custom providers): configure an API key once and use it across text, image, video, text-to-speech (TTS), and ArcReel Agent. Official subscription OAuth sign-in and custom local ACP commands remain in the separate **Agent Connections** section.

### 1.1 Unified Providers (Media, Text, and Agent API Models) {#media-and-text-providers}

Under Settings → Providers & Models, configure keys and enabled models for built-in providers (organized by vendor with independent connection profiles) or custom providers, then choose global defaults under Settings → Providers & Models → Default models. If you have no Agents, saving or activating your first eligible text provider creates a default Agent.

Every built-in credential and custom provider declares an explicit **Billing method (`billing_mode`)**: **Pay-as-you-go** (`metered`) calls roll into estimated costs, while **Plan / Subscription** (`subscription`, such as Agent Plan, Coding Plan, or Token Plan) calls show as "Included in subscription". ArcReel records their usage and excludes them from estimated costs. Using a subscription plan's text model in non-Agent pipelines is not hard-blocked; Settings displays a subtle notice to review provider terms.

### 1.2 Direct Agent Connections and Four-Protocol Auto-Routing {#assistant-providers}

Create and manage Agents under Settings → Agent → My Agents. Provider Agents reuse configured keys. Removing a provider or key keeps the Agent and shows its status on the card. Two direct options are also available.

- **Official subscription OAuth sign-in**: reuse your Claude Code, Codex, or Antigravity subscription account with isolated state directories and account quota windows.
- **Custom local ACP**: connect a local command-line ACP agent.

When creating an Agent at `/api/v1/agent/agents`, set `source_kind` to `provider`, `oauth` or `local_acp`. Use `model` for the default and `models` for a list of model IDs. Provider Agents require `provider_id` and use all compatible enabled text models when `models` is null. Sessions select an Agent by `agent_id`.

See [Harnesses, MCP, and Memory](./agent-engines.md) for Harness selection, OAuth sign-in, MCP registry, and memory setup.

Session source, main chat model, reasoning effort, and permission mode are persisted per session: while idle, you can switch among provider models or direct connections on the same Harness, main models, reasoning effort, or permission mode; to use a different underlying Harness, start a new session. Switching a provider's active credential affects only new sessions without altering existing sessions bound to the previous credential. Updating a credential's key, base URL, or billing mode in place seamlessly reconnects resumable idle sessions on the next send. Messages sent during a turn normally join the queue. During approval, sending text [declines the current request and gives the Agent feedback](./agent-engines.md#queued-messages). If a session's bound credential or direct connection is deleted, sending, non-source edits, and auto-wakeup are blocked until you select another source.

#### Wire Protocols and Automatic Harness Routing {#agent-protocol}

A model, a provider, and an API protocol are three different things: a model is a generation capability released by a model maker, a provider serves calls to that model, and an API protocol is the request-and-response convention between the two sides.

Use this table to select a compatible Harness in My Agents.

| Upstream Wire Protocol | Default Harness | Optional Override | Typical Services |
| --- | --- | --- | --- |
| Anthropic Messages | Claude Code | Pi | Anthropic official, Zhipu GLM, DeepSeek, Kimi Code, MiniMax, Xiaomi MiMo, Volcengine Ark Coding Plan / Agent Plan, Anthropic-compatible custom providers, etc. |
| OpenAI Responses | Codex | Pi | OpenAI official and Responses-compatible channels or gateways |
| OpenAI Chat Completions / Gemini | Pi | — | OpenAI Chat Completions channels, Google AI Studio (Gemini), and multi-protocol aggregators |

> `gemini-vertex` (Vertex AI service account) does not currently include a service-account Agent driver and is excluded from the Agent picker; it continues to serve media and text pipelines.

#### Connecting Custom API Gateways {#agent-gateway}

For third-party gateways or aggregators outside the built-in catalog, add a [Custom Provider](#custom-providers) under Settings → Providers & Models to serve both media pipelines and ArcReel Agent:

- **API Base URL**: an absolute `http(s)` protocol root URL without query parameters, fragments, or user info.
- **Key**: the secret required by the upstream service (kept separate from ArcReel's own Access Tokens / API Keys issued for external agents).
- **Billing Mode**: explicitly choose **Pay-as-you-go** (`metered`) or **Plan / Subscription** (`subscription`) so plan keys are excluded from estimated costs across text, media, and Agent calls.
- **Model Discovery Protocol**: supports OpenAI-compatible, Anthropic-compatible, and Gemini-compatible discovery. After fetching or adding text models, verify the primary call endpoint (such as `anthropic-messages`, OpenAI Chat / Responses, or Gemini) in Model Settings, and use "Send Test Message" to verify text-generation connectivity (this tests the text pipeline only and does not start an Agent driver; it sends a minimal, potentially billable request, and cancelling only stops local tracking while the remote request may still finish). To verify ArcReel Agent routing, confirm the model appears in the Agent chat picker and test it in a real Agent conversation.

#### Connecting an External Protocol Gateway {#agent-external-gateway}

Because ArcReel now natively supports Anthropic Messages, OpenAI Responses, OpenAI Chat Completions, and Gemini wire protocols through its multi-Harness drivers, an external protocol-conversion gateway is usually unnecessary. If you still route a custom protocol through a proxy such as LiteLLM, add it as a Custom Provider using an address reachable from the ArcReel container or host, and verify it with "Send Test Message" and a real conversation before production use.

## 2. Find Available Providers and Models {#capability-matrix}

Under Settings → Providers & Models → Providers, filter by capability or search for a vendor. Open a card and use the dropdown to switch vendors or the tabs to switch plans. Each plan has its own credentials, billing method, multiplier and model list, even when two plans offer models with the same name. Some plans let you select a regional site to fill in the base URL when adding a key. For private gateways or local servers, [add a custom provider](#custom-providers).

To change a built-in provider’s multiplier or concurrency settings, expand **Advanced Configuration** below the model list. It starts collapsed when all settings use their defaults. After making a change, choose **Save** or **Discard changes** at the bottom.

To use ModelGo, select it from the built-in providers and add one API key. ArcReel uses that key for text, image, video and speech generation and chooses the endpoint for each model automatically.

Subscription plans such as Ark Agent Plan default to **Plan / Subscription** (`subscription`) billing mode: their calls show as "Included in subscription", are excluded from estimated costs, and are never converted into an amount. If you enable over-quota postpaid billing for a supported model in the Ark console, Ark bills calls beyond that allowance separately. Check your Ark bill and the [over-quota postpaid billing documentation](https://docs.volcengine.com/docs/ark/agent-plan-personal-over-quota-postpaid-management?lang=zh). Usage restrictions follow the Volcengine Ark [service terms](https://docs.volcengine.com/docs/ark/subscription-package-service-terms-conditions?lang=zh): the plan is limited to interactive end-user calls (not non-interactive uses such as application backends, batch processing, automation, or scheduled jobs unless explicitly supported or authorized), text models are limited to approved AI tools, API keys are restricted to single-seat personal use, personal plans include data authorization, and video generation requires a Large or higher plan.

## 3. Configuration Layers {#configuration-layers}

ArcReel selects generation models by use. The project setting takes precedence, followed by the choice under Settings → Providers & Models → Default models. When no default is configured, a compatible custom provider model marked as default can be used as a fallback. If no model is available, configure a provider and fill in the missing settings.

ArcReel ranks each built-in provider’s official models by media type. Models with a shutdown date or successor appear later. Recent releases generally come first, with general-purpose variants first within a version. Enabling or disabling a model leaves the order unchanged. When you add the first credential, ArcReel fills unset global defaults with the top-ranked callable official model in each group. Existing global defaults change when you update them. Default Models can prompt you to switch or keep your choice when a recommendation changes.

ArcReel preserves the models in use before an upgrade when it can reconstruct the choices. If an old choice cannot be recovered, select a model again. See [Project Schema Migrations](../ops/deployment.md#project-schema-migrations).

### 3.1 Enabling and Disabling Models {#enable-models}

The detail page of a built-in provider lists all of its models grouped into text, image, video, and audio. Each row shows the model name, model ID, and a price summary; models that are retiring, discontinued, or whose calls will be recorded as "Unpriced", are flagged, and the retiring flag shows the shutdown date. Use "All / Enabled" to switch what is shown. If the list contains multiple media types, you can also filter by type. Lists with six or more models support search by display name or model ID. Batch tests include all selected models, even those hidden by a filter.

From its shutdown date (a UTC date) on, a model counts as discontinued: it stays in the list, but it no longer appears among any model candidates, even if you enabled it by hand, and it no longer serves as the provider's recommended model; calls from places that still select it fail with an error that gives the shutdown date and the recommended replacement. Video tasks already submitted to the provider before the shutdown date are not affected: when the service restarts and resumes them, their results are retrieved as usual. Tasks submitted after the shutdown date still fail, including tasks queued before it that only reach submission afterwards.

Models that need a newer version of ArcReel are listed here too, at the end of their group, labelled "Requires ArcReel ≥ version". The current version cannot call them: the toggle is unavailable and the model settings cannot be opened, and they do not appear among any model candidates or serve as the provider's recommended model. After you upgrade to the required version, they can be enabled like any other model.

In global and project settings, when a default model, a per-purpose model, or the narration model is set to a retiring or discontinued model, a notice below the dropdown gives the shutdown date and the recommended replacement. When the replacement is on the same provider and can be used in that place, the notice has a "Switch to …" button: it changes only that one selection, which takes effect once you save. When the replacement is on another provider, disabled, or not usable in that place, only its name is shown. ArcReel never switches models for you. A notice also appears when the selected model is no longer in the provider's model list: if ArcReel has received its discontinuation details, the notice says it is discontinued and names the recommended replacement (if any); otherwise it says the model is no longer available and needs to be reselected.

When setting models by purpose, the dropdown only allows models that can be used for that purpose. Candidate default models that cannot be used there are listed at the bottom of the dropdown with the reason, such as "Does not accept a first frame" or "Does not accept reference images", and cannot be selected. Disabled and discontinued models are excluded.

- Turning off a model's switch disables it immediately: disabled models no longer appear among the global and project default model candidates, and when a provider's recommended model is disabled, it is not written into the default models and no prompt suggests switching to it;
- A model already selected in settings or a project keeps working after it is disabled; to replace it, pick another one in the default model settings;
- The old Agnes models that were hidden in earlier versions appear as disabled after upgrading, and can be re-enabled if needed.

Metered plans show the range of API unit prices for each billing item. Resolution, duration and other parameters can affect the applicable tier. Estimates also apply the provider and model multipliers. You can still use a model with no listed price.

**Model probes and trial runs**: Click **Test** on a model row to test one model, or select several and click **Test selected (N)**. All models start unchecked, and the selection is independent of **Fetch models**. In the model settings drawer, use **Send test message** for text or **Trial run** for image, video, and audio. If you have unsaved edits, the button specifies that the test uses the saved configuration. Before every test, ArcReel shows the total number of models and the count for each media type. The dialog explains that requests may incur charges or use compute, and that stopping local tracking may leave remote requests running. Click **Start test** to send the requests using the saved configuration and record them in Usage Records. Text probes use a minimal protocol-adapted output budget (reasoning models that hit the token limit with no visible text still report reachable with an explanation), audio tests send a minimal phrase, and image/video tests run with bounded concurrency (up to 3) as trial runs using minimal default test parameters (reporting busy if the same target is already running or the concurrency limit is reached). Discontinued models or models without a testable backend report **Unsupported**. During a batch run, click **Stop** at any time to prevent unsent queued items from starting and cancel active cancellable local tracking (remote jobs already submitted may continue running).

### 3.2 Model Settings {#model-settings}

Select a model to enable, disable or test it. Expand **Advanced · Catalog, bindings and endpoints** to change the endpoint, parameters or model info. All changes share the save bar at the bottom.

| What you need to change | Where to change it |
|---|---|
| A gateway only allows certain durations, reference images, or resolutions | Change Parameters this provider supports. Each change replaces the full item. You can restore the original value. |
| The catalog lists an incorrect capability or price | Edit Model info. The change applies to every provider using the entry. |
| A gateway renamed a model and ArcReel found no matching entry | Choose Link to another model under Model info. You can enter model information if there is no matching entry. |
| Change the protocol, request path, or price multiplier | Edit the call endpoint, request URL, or multiplier under Advanced. Editable fields depend on the provider and endpoint. |
| Send reference images or start/end frames as image URLs | Under Advanced, switch **Image input mode** to **Pass via image URL**. |

**Image input mode**

Image and video models offer an **Image input mode** option under Advanced. It defaults to **Follow endpoint default** and never silently changes existing Base64 or endpoint-default image input behavior.

- For call endpoints that accept external image URLs (including Volcengine Ark, DashScope, Vidu, Kling, OpenRouter, OpenAI Chat, MiniMax, Grok, and URL-capable declarative channels), choosing **Pass via image URL** lets ArcReel issue short-lived read-only image URLs via [Media storage](./asset-storage.md#configure-asset-storage) right before submission: images already stored in object storage are presigned directly without extra download or re-upload; local images are frozen as relay copies in object storage or served through the instance public URL. Image slots sent by URL skip the 8 MiB inline compression step.
- Both officially listed models and custom models store this setting as an instance-local preference without modifying the official model catalog or market entries. Channels without an external URL protocol (such as ComfyUI and pure-bytes endpoints) are marked unswitchable in the UI.
- For Volcengine Ark and BytePlus Seedance 2.0 / 2.5 reference images, available `asset://` library references still take priority; remaining reference images and start/end frames follow the model preference.
- External image supply readiness is checked only when a request actually contains an image slot that requires an external URL; text-only generation, omitted optional images, and requests fully satisfied by available `asset://` references proceed without it.

**Check the effective capabilities**

The interface shows the parameters in effect. This usually means the range supported by both the catalog and the call endpoint, with the smaller limit for any count. "Not recorded" means ArcReel has no data for that limit.

The endpoint protocol determines whether it accepts an audio switch. For editable video models, choose whether the output has audio. Reference video inherits the main route unless you set it separately. Kling v3 Omni always produces silent video from multiple subject references. Duration options are read-only when a ComfyUI endpoint fixes the duration.

Pre-submission estimates and usage records use the same audio pricing tier. Gemini AI Studio always bills at the audio rate, even when project audio is off or the model is marked silent. Other providers use the expected audio track for the request.

If there is no matching catalog entry and you use the default provider parameters, the call endpoint determines whether a video model accepts text or a first frame and how many reference images it accepts. Last frames and reference audio are disabled by default. For an image model, the endpoint determines whether text-to-image and image-to-image are available. Quality options require a matching catalog entry. An image model with a reference image limit of zero cannot be used for image-to-image. For ComfyUI, [workflow node bindings](./comfyui.md#bindings) determine the capabilities.

You can enable or disable officially listed provider models. Official data maintains their provider parameters. For a custom provider model or a model you added to a built-in provider, you can change the endpoint and supported parameters. Switching video endpoints clears incompatible capability overrides and resets request paths. Save and then check the new endpoint.

For both kinds of models, the new ID must contain no whitespace. ArcReel updates global settings, project settings and shots that use the model in current scripts. Historical revisions retain the original ID. If a project cannot be read or updated, ArcReel rolls back the rename. Check the project named in the message and its file permissions, then retry using the original ID.

Disabling the last video model on a custom provider stops new video submissions to that provider. After a restart, ArcReel can still poll and download videos that already have a provider job ID, provided the credentials are valid and the endpoint remains compatible.

**Maintain shared model information**

You can edit the display name, capabilities, durations, resolutions, maximum output length, and prices. Set prices by billing item, currency, and condition. A missing price or condition can show as Unpriced in usage records.

Enter durations in whole positive seconds. Separate individual values or inclusive ranges with commas, for example `2-45, 60, 90-120`. Each list accepts up to 1024 values after expansion, including duplicates. The same rule applies separately to each resolution, reference-image, or end-frame duration list. After saving, consecutive values appear as a range.

When a text model has a registered maximum output length, ArcReel uses the lower of that value and 64,000 tokens for the request limit and episode planning budget. Without a registered limit, requests use the upstream default, except that Anthropic Messages requests specify 16,384 tokens. Episode planning uses an 8,192-token estimate in this case. If a multi-episode batch is truncated and the window has attempts left, ArcReel halves the target episode count and retries once. If truncation persists, check the registered output length or choose a model with a higher output limit.

When you save changes to official data, the catalog entry uses your values and official sync does not overwrite them. Use official values one at a time or choose Restore official data for the whole entry. If official data later includes a model you added by hand, choose Use official data to switch. Both actions immediately replace your changes. Check the affected providers before confirming.

A manual link takes precedence over a match by model name. Choose Unlink to return to automatic matching. Links and manually entered information apply when you save.

### 3.3 Adding and Fetching Models {#add-models}

Choose **Add model** above the model list. Plans that support discovery also offer **Fetch models**. [ComfyUI](./comfyui.md) uses imported workflows.

"Add model" lets you search model names or type a model ID directly, and filter by media type:

- "Disabled models": shown only for built-in providers. It lists the officially listed models that are disabled; selecting one enables it;
- "Add by model ID": adds the model ID you typed. Its media type comes from the model catalog when the name maps to a known model; otherwise it is inferred from the model name, or taken from the media type filter when one is selected;
- "Model catalog": adds a model picked from the model catalog; its price and model info follow the selected entry. Entries already in the list are marked "Added"; when a built-in provider already lists the model (its API model name may differ from the catalog name), selecting it enables that listed model.

Expand **Advanced · Model catalog** to select a catalog entry or enter model information manually. The new model’s settings open after you add it.

Do not change the call endpoint of a built-in provider's video model while video tasks submitted before an upgrade are still running. Older tasks did not record an endpoint identifier, so changing the endpoint can cause resumption to fail, and ArcReel will not resubmit the generation.

"Fetch models" calls the provider's model-listing interface and lists only the models not yet added; already-added models are shown as a count. Results are organized into three groups:

- "Official provider models": built-in provider models whose ID exactly matches an officially listed API model name, checked by default;
- "Matched by catalog name": models matched by name to an official catalog entry for capability and pricing info (checked by default for custom providers, unchecked by default for built-in providers);
- "Unlisted": unchecked by default. Models with no matching catalog entry or no price are flagged on their row as recorded as "Unpriced". In **Advanced**, click "Match model" on a row to pick a catalog entry so the model is priced accordingly.

The dialog supports searching by API model ID or display name and filtering by effective modality (text, image, video, or audio; binding a catalog entry updates its modality immediately). Changing the search query or modality filter keeps your checked items, catalog bindings, and endpoint selections intact; if any checked models are hidden by the active filters, the dialog displays the hidden count and still includes all checked items when adding.

For custom providers, expand **Advanced** to see the endpoint dropdown for each row. Its default is inferred from the model name, or from the media type of the matching model once you pick one. When fetching fails, the reason is shown, and you can check the base URL and key and try again.

Among built-in providers, AI Studio, Vertex AI, OpenAI, Grok, DashScope, MiniMax, Agnes, and ModelGo support fetching models, which requires adding a key first. Vertex AI queries both `global` and `us-central1` under a single total timeout; if one region fails or times out while the other succeeds, the dialog shows the models from the successful region together with a partial-failure notice. A model appearing in a region's listing does not guarantee your account or runtime default region can call it directly; likewise, officially listed models that are not returned stay in the list as usual.

## 4. Choose a Model and Validate a Sample {#six-selection-dimensions}

1. Check the inputs your workflow needs under Parameters this provider supports. Storyboard to Video needs a start frame, and Reference to Video needs reference images.
2. Try the same short shot with your candidate models. Review character or product appearance, motion, audio, and delivery resolution before replacing the project's default model.
3. Compare usage and reference costs for generation and rework in [Usage & cost](#cost-tracking). Reference costs might not reflect external subscriptions or overage charges; check account availability, compliance terms, and invoices with the provider.

## 5. Image Provider Configuration {#image-providers}

Image capabilities are mainly used for:

- Character design;
- Scene and prop design;
- Standardized merchandise reference images;
- Single-shot storyboards;
- Multi-grid storyboards;
- Style analysis and image editing.

When choosing a provider, pay particular attention to:

- Support for multiple reference images;
- Character and merchandise identity preservation;
- Rendering of text and logos;
- Target aspect ratios and resolutions;
- Image editing capabilities;
- Error details returned on failure.

Recommendations:

- For character design images, use compositions with simple backgrounds and the full subject visible whenever possible;
- For merchandise reference images, prefer real source material and multiple viewing angles;
- Ordinary storyboards do not all need to use the most expensive model;
- Lock in the characters and visual style before generating in batches.

In the project settings Models tab and the project creation wizard, you can select the resolution below the image model. When text-to-image and image-to-image use different models, you can select a resolution from the tiers each model supports. When they use the same model, they share a resolution setting. Text-to-image models that support a quality parameter also offer a separate Quality control. When Quality is set to "Auto (from resolution tier)", the resolution tier determines the quality. Models that do not support a quality parameter omit this control.

If a saved resolution or quality is no longer offered by the current model—for example, when a model removes a resolution tier—the settings page displays a notice under that field. Generation still requests the saved value, which the provider may reject; click the button next to the notice to reset to the default resolution or automatic quality.

## 6. Video Provider Configuration {#video-providers}

Video capabilities may include:

- Text-to-video;
- Image-to-video;
- Reference-to-video;
- Start and end frames;
- Video extension;
- Native audio;
- Fixed seeds;
- Different durations and resolutions.

Before choosing a provider, confirm:

- The input types supported by the current model;
- The reference-image count limit;
- The duration per generation;
- Landscape and portrait support;
- Whether audio is generated;
- Task query and cancellation capabilities;
- Whether failed tasks are billed;
- Content moderation rules.

Do not assume that every video model supports the same parameters. ArcReel provides a unified higher-level workflow, but provider-specific capabilities still differ.

## 7. Text Provider Configuration {#text-providers}

In global default model settings, choose a reasoning effort separately for simple and complex tasks. A project can inherit each global level or leave the choice to the provider (default). Available levels depend on model capabilities, including provider model overrides, and the levels the endpoint can express. When model capabilities are unknown, you can try any level the endpoint can express. Select **Send Test Message** and confirm in the dialog to send a short, potentially billable request with the selected model and effort (you can click **Cancel** in the dialog before sending; once sent, the request cannot be stopped mid-flight). The test leaves saved settings intact, and an unsupported level fails without an automatic downgrade.

Text capabilities are used for:

- Structured screenplays;
- Prompt generation;
- Multimodal understanding;
- Text calls in cost estimates;
- Custom auxiliary tasks.

Consider:

- The reliability of JSON or structured output;
- Long context;
- Chinese-language performance;
- Visual understanding;
- Speed;
- Token pricing;
- Rate limits.

High-reasoning models are not necessarily suitable for every task. Complex content analysis and routine structured transformations can use different models.

When generating text through an Anthropic Messages endpoint, ArcReel stops waiting after 180 seconds without new text or thinking content, or after 900 seconds for the whole generation. The provider may still complete the request and charge for it. If structured output fallback or truncation causes the task to fail, Usage Records retains the reported usage and its reference cost.

## 8. TTS Configuration {#tts-providers}

ArcReel's voice-over capability can use DashScope Qwen TTS and qwen-audio TTS, MiniMax Speech, Gemini TTS (AI Studio, Vertex), Grok TTS, Volcengine Ark Agent Plan's Doubao Speech Synthesis Model 2.0, or a compatible TTS interface.

Switching the global narration model clears the speed and selects the new model’s first suggested voice. If there are no suggestions, enter a voice ID before saving. If ArcReel discovers a custom provider’s default audio model, entering a voice and saving sets both as global defaults.

After you choose a TTS model in global settings or project settings, the narration voice field lists the common voices available for that model. Voices are listed only when official docs confirm they apply to that model: custom model names, relay aliases, models the official voice list does not cover, and models on an OpenAI-compatible interface that does not connect directly to the official OpenAI address get no list, and they never borrow the voices of another model on the same call endpoint. Having no list does not mean the model cannot take a voice. DashScope, MiniMax, Ark Agent Plan and custom providers accept voice IDs outside the suggestions, including cloned voices. For models with a closed voice list, select a listed voice. A saved voice is never cleared or rewritten because no list is shown.

DashScope speech has two call endpoints: "Alibaba Model Studio (TTS)" calls Qwen TTS (`qwen3-tts` and similar), and "Alibaba Model Studio (qwen-audio TTS)" calls qwen-audio TTS (the `qwen-audio-3.0-tts` and `qwen-audio-3.1-tts` series). The two endpoints do not share voices, and each qwen-audio model only accepts its own voices; see the DashScope [voice list](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list) for the full set. The qwen-audio endpoint supports narration speed from 0.5 to 2.0; global settings and synthesis requests reject values outside this range. When you add a model, names containing `qwen-audio` are prefilled with the qwen-audio endpoint and other DashScope speech models with the Qwen TTS endpoint; you can change this in [Model settings](#model-settings).

ArcReel fixes streaming size placeholders in WAV headers before saving DashScope narration audio. When inferring the audio length, ArcReel preserves recognized trailing RIFF chunks outside the audio data, including zero-length `JUNK` and `PAD ` filler chunks. If the WAV cannot be repaired safely, the narration task fails without submitting another synthesis request.

Grok TTS supports narration speed from 0.7 to 1.5. Values outside this range fail before submission without incurring a charge and are not clamped to the nearest bound; adjust or clear the narration speed in settings.

Volcengine Ark Agent Plan TTS reuses the configured dedicated API Key; no additional AK/SK is required. Requests use the plan's dedicated speech endpoint. If speech is unavailable under the plan, concurrency is exhausted, the voice is not authorized, or the plan quota is used up without overage postpaid billing, the task fails with an upstream error code. ArcReel does not switch to a pay-as-you-go endpoint. If [overage postpaid billing](https://docs.volcengine.com/docs/ark/agent-plan-personal-over-quota-postpaid-management?lang=zh) is enabled in the Ark console, calls made after the monthly quota is used up still succeed and Ark bills the overage as postpaid; check your Ark bill for the actual charges. The voice list contains common Chinese voices from Doubao Speech Synthesis Model 2.0; enter other 2.0 voice IDs from the official [voice list](https://docs.volcengine.com/docs/6561/1257544). Voices from the 1.0 model are not supported. Narration speed ranges from 0.5 to 2.0; out-of-range values fail before submission without incurring a charge. Usage records use the billed character count returned by the service, falling back to the submitted text length when it is absent.

After configuration, first validate:

- Chinese and English pronunciation;
- Personal names, place names, and proper nouns;
- Numbers and units;
- Speaking speed;
- Emotion;
- Maximum length per segment;
- Output audio format.

Before generating in batches, audition a segment of text that contains representative proper nouns.

## 9. Custom Providers {#custom-providers}

Under Settings → Providers & Models, add a custom provider and enter its base URL, credential, and model discovery protocol. Fetch models or add them by hand, then check the media type, model ID, and call endpoint in [Model Settings](#model-settings). The discovery protocol lists models and checks connectivity. Each model's call endpoint handles generation.

Choose a call endpoint that the provider supports. If a private gateway implements only part of the protocol, use [Request Preview and Trial Run](#custom-endpoint-tests) to check the inputs you need, such as reference images, start or end frames, and reference audio. Trial Run generates real output and may incur a charge or consume compute.

**Choose or adapt an endpoint**

- **OpenRouter Images**. Select OpenRouter Images for OpenRouter image models. This endpoint supports both text-to-image and image-to-image.
- **Volcengine Ark and BytePlus (ModelArk)**. The built-in Volcengine Ark provider defaults to the mainland China endpoint (`https://ark.cn-beijing.volces.com/api/v3`) and mainland China model IDs. To connect an international BytePlus ModelArk account for Seedream or Seedance, add a custom provider with your regional ModelArk API base URL from the BytePlus console (for example, `https://ark.ap-southeast.bytepluses.com/api/v3`) and API Key, then add your BytePlus model IDs or inference endpoint IDs. Choose Seedream (1K) or Seedream (2K) by generation; for Seedance, choose Volcengine Ark (Seedance 1.x), Volcengine Ark (Seedance 2.0), or Volcengine Ark (Seedance 2.5). Confirm the endpoint manually if the model ID omits the generation (such as an inference endpoint ID), and link a catalog entry under Model info if needed. To use BytePlus provider asset library `asset://` references with Seedance 2.0 or 2.5 (other models send image content directly), add a BytePlus (international) account under Settings → Providers & Models → Asset Library Accounts and bind it to that custom provider; see [Asset Libraries and Object Storage](./asset-storage.md#configure-asset-storage).
- **Gemini Video**. Gemini Omni uses the Interactions API and has a separate endpoint from Veo. For compatible Interactions API services, select Gemini Video (Omni) and override the submission and polling paths as needed. Vertex AI endpoints are reserved for built-in providers.
- **Kling Image and Video**. Choose the endpoint for the model's API version. The new API uses Kling Image (new API) and Kling Video (new API, always with audio); both require an API key.
- **Alibaba Model Studio PixVerse and Vidu**. Choose Alibaba Model Studio (PixVerse Video) for PixVerse V6 Max text-to-video and first-frame image-to-video, and Alibaba Model Studio (Vidu Async Image) for asynchronous Vidu image generation. Configuring only a regular DashScope API key routes requests to the general domain; for built-in Alibaba Model Studio, set **Workspace base URL (Wan 3.0 / PixVerse / Vidu)** (`wan3_base_url`) under Settings → Providers & Models → Alibaba Model Studio → Advanced configuration to your Beijing workspace URL (for example, `https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com`). First-frame and reference-image inputs on these endpoints require HTTP/HTTPS URLs, so configure object storage or an instance public URL under Settings → Storage & Trash → Media storage before sending image inputs (text-only generation does not require it).
- **ComfyUI**. Import an API-format workflow and select its endpoint for the provider model. See [Connect a ComfyUI Workflow](./comfyui.md). Node bindings determine which inputs are supported.
- **Other APIs**. Look in the [Market](./market.md) for an endpoint first. If the provider uses JSON requests and responses, you can start from an example template to create a declarative image or video definition under Call Endpoints.

To import a declarative endpoint, go to **Endpoints → My endpoints → New endpoint** and choose **Import definition**. If you leave or select another endpoint after submitting, open the imported endpoint from **Workspace Notifications**. The endpoint ID in the notification distinguishes copies with the same name.

If the endpoint was saved but the list is out of date, **Retry** only reloads the list. If the import could not be confirmed, check the endpoint list before importing again.

**Capabilities and request URLs**

Check the effective capabilities under Parameters this provider supports. To describe a limit for just one provider, edit its supported parameters. If ArcReel cannot find a matching catalog entry, [link the model or enter model information](#model-settings).

If a gateway uses the official protocol with different paths, edit those requests under Model settings → Request URL. The edited path is appended directly to the base URL. Use only placeholders already available in that request, such as `{{ model }}` or `{{ task_id }}`. A query string replaces the original query parameters, so include any required parameters you need to keep.

Trial Run and generation use the edited paths. Fetch Models and Test Connection (free read-only probe) keep using the provider's base URL. Switching endpoints resets path changes. If a video request's path changes after submission, resuming after a restart can fail. ArcReel does not submit it a second time.

### 9.1 Three Endpoint Test Modes {#custom-endpoint-tests}

The call endpoint detail page in Settings offers three test modes, ordered from lowest to highest risk:

- **Check a response**: paste a provider response from the submit, progress, or fetch stage to inspect every extraction path, status mapping, and error field. This does not contact the provider or incur a charge. When the base64 path of an image definition matches, only the number of image bytes is shown, not the full string.
- **Preview the request**: render the URL, method, headers, and body from sample parameters so you can compare them with the provider documentation. This also does not contact the provider or incur a charge.
- **Trial Run**: submit one real generation and track it to a terminal state. The UI indicates that this mode may incur a charge or consume compute. Endpoints with required assets need the corresponding first frame, last frame, reference images, or reference audio before the test can start.

You can cancel a trial run while it is running. Cancellation stops ArcReel from tracking that test and removes its local result, but the provider's remote job may continue; cancelled calls are recorded with 0 cost in usage records, and the provider bill is the source of truth for actual charges. A successful video artifact plays directly in the result card, and a successful image artifact is displayed there. The call number links to usage records. The server retains terminal results and artifacts for 24 hours; they are unavailable after that period.

### 9.2 Adapt a Custom Call Endpoint with an Agent {#custom-endpoint-agent}

When a video or image provider submits jobs as JSON and then polls JSON results by task ID, you can delegate the adaptation to an external Agent such as Claude Code. Signature-based authentication, multipart requests sent to the provider, and routing by asset shape are outside the first version of declarative definitions.

Install the public skill:

```bash
npx skills add ArcReel/skills
```

Select both `setup-arcreel-skills` and `adapt-custom-endpoint` from the installation list. You can also [view or download the same skill source](https://github.com/ArcReel/ArcReel/tree/main/agent_runtime_profile/.agents/skills/adapt-custom-endpoint).

First use the `setup-arcreel-skills` skill to connect ArcReel MCP. It persists the same connection in the current workspace so the local `adapt-custom-endpoint` script can reuse it across sessions.

Then ask the Agent to read the provider documentation and use this skill. It follows the sequence “write a definition → run the shared validator → check responses offline → preview requests → run a trial run → save.” The definition reference and thin HTTP script are downloaded with the skill; the adaptation flow adds no MCP or SDK tool. Response checks and request previews do not contact the provider. A trial run performs a real generation and may incur charges or consume compute, so the Agent must obtain your explicit approval first. When a definition with the same author and name exists, the Agent may save a copy directly; overwriting the existing endpoint always requires your explicit approval.

Pass required assets with `--start-image`, `--end-image`, repeatable `--reference-images`, and repeatable `--reference-audio-files`. These CLI options use the same multipart fields as the Settings page.

## 10. Multiple API Keys {#multiple-api-keys}

A built-in plan can store multiple credentials. All its models share one active credential. Switching credentials affects new tasks and sessions. Existing sessions retain their binding. Edit the credential to rotate its key. Deleting it and creating another with the same name creates a new identity. A custom provider stores a single key.

Adding an API Key or uploading a Vertex AI service-account JSON saves immediately and triggers a non-blocking read-only connectivity check on that newly saved credential (showing the read-only operation, latency, and structured error details); a check failure does not block saving and provides an inline Retry action. Newly created custom providers also run an automatic check on the saved configuration after creation while keeping manual draft testing before save.

When using multiple Keys, comply with the provider's terms. This is suitable for:

- Isolating different projects or clients;
- Separating testing and production;
- Quota management;
- Credential rotation.

It should not be used to circumvent provider rate limits, risk controls, or terms of service.

To keep existing sessions on the same credential, edit its key in place. To replace the credential, follow these steps.

1. Add the new credential and check the connection test result.
2. Activate the new credential, run a small task, and monitor the error rate.
3. Check which sessions still use the old credential. Finish those conversations or, while a session is idle, use the composer to switch to another available connection on the same Harness. To change Harnesses, start a new session. Deleting the old credential prevents sessions still bound to it from sending messages.
4. Once nothing uses the old credential, delete it and update your key management records.

## 11. Object Storage and Provider Asset Libraries {#object-storage-and-asset-library}

Under Settings → Storage & Trash → Media storage and Settings → Providers & Models → Asset Library Accounts, you can configure your own S3-compatible object storage bucket or link images reviewed by the provider. See [Asset Libraries and Object Storage](./asset-storage.md).

- <span id="upload-to-asset-library"></span>[Upload Images to an Asset Library](./asset-storage.md#upload-to-asset-library)
- <span id="select-from-asset-library"></span>[Select an Existing Image from an Asset Library](./asset-storage.md#select-from-asset-library)
- <span id="asset-library-across-projects"></span>[Save to the Global Asset Library and Apply to Other Projects](./asset-storage.md#asset-library-across-projects)
- <span id="asset-library-in-project-zip"></span>[Project ZIPs and Provider Asset Links](./asset-storage.md#asset-library-in-project-zip)
- <span id="generate-with-asset-library"></span>[Use the Asset Library During Generation](./asset-storage.md#generate-with-asset-library)
- <span id="asset-library-in-agent"></span>[Use the Asset Library in a Conversation](./asset-storage.md#asset-library-in-agent)
- <span id="remote-image-storage"></span>[Save New Images to Object Storage](./asset-storage.md#remote-image-storage)

## 12. Cost Tracking {#cost-tracking}

Open Settings → Usage & cost, choose a time range, and filter by project, provider, model, or media type. Totals include completed generation and Agent calls. For failed calls, estimates include only usage that ArcReel recorded and priced. For example, if the provider generated a video but the download failed, ArcReel may show zero cost. Check your provider’s bill for the actual charge. Each currency has its own total. The cost chart shows only the currency indicated below it.

The details of a reference-to-video call list reference audio in submission order and show each file's source path within the project.

ArcReel obtains unit prices from the Model Catalog and applies available usage and request details, such as tokens, cache usage, character or image counts, attached reference images, resolution, quality, audio, and video duration. A metered call shows Unpriced if usage or a matching unit price is missing; subscription calls show "Included in subscription" and are never marked Unpriced. For images generated through declarative or ComfyUI endpoints, the catalog's default tier can differ from the output resolution.

- **Metered and subscription calls**: media and text pipelines freeze the credential or custom provider's `billing_mode`, multipliers, and entry binding when each call starts, whereas Agent sessions over unified providers freeze that billing snapshot when starting/resuming, switching configuration, or rebuilding after an idle credential update (see "Agent usage and costs" below). **Pay-as-you-go** (`metered`) calls multiply the catalog price by the provider multiplier (and, for custom provider models or models you added to a built-in provider, by the model multiplier; a product of `0` records `0`) and roll into estimated costs; if a model has no catalog match, [bind a model or enter model information](#model-settings). **Plan / Subscription** (`subscription`) calls are excluded from estimated costs and are never marked "Unpriced": settled rows display "Included in subscription", and the subscription usage card counts calls and tokens without converting them into an amount (always check the provider bill for actual charges).
- **Multiplier changes** apply only to metered calls, and historical costs are never recalculated. Media and text pipelines freeze multipliers when each call starts; Agent sessions freeze multipliers when starting/resuming, switching configuration, or rebuilding on idle credential changes—editing only a multiplier does not rebuild an already-resident Agent session (subsequent turns keep its frozen snapshot until the session reconnects, rebuilds, or switches configuration). The default multiplier is `1` (self-hosted ComfyUI keeps default `0` so costs are not estimated by default; subscription plans such as Ark Agent Plan use `billing_mode = subscription` and keep default multiplier `1`). Ark may separately bill over-quota calls; see [Ark Agent Plan](#capability-matrix).
- **Agent usage and costs** record normalized token usage per model per turn, including delegated child sessions. A session freezes `billing_mode`, metered multipliers, and model entry bindings from its bound provider credential or direct connection when starting/resuming or switching configuration; if you edit the bound credential's key, base URL, or `billing_mode` while a resumable session is idle, the next send detects the credential change, rebuilds the session handle, and re-freezes the updated billing snapshot (so subsequent turns follow the new billing mode even without switching configuration in the composer). Official OAuth subscriptions and local ACP connections also display account-level quota windows where supported. For an unpriced model, select a catalog entry in that provider's Model Settings.

## 13. Troubleshooting {#troubleshooting}

### Connection Test Fails {#connection-test-failed}

Check:

- API Key;
- Base URL;
- Model name;
- Network proxy;
- TLS certificate;
- Account region;
- Account balance or quota.

### Text Works, but Images or Videos Do Not {#text-works-media-fails}

Different media capabilities from the same provider may:

- Use different endpoints;
- Require separate activation;
- Use different model names;
- Have different regional restrictions;
- Require asynchronous task queries.

### Frequent Rate Limits {#frequent-rate-limits}

Reduce:

- RPM;
- The number of concurrent tasks;
- The number of shots in each batch.

Also confirm whether multiple ArcReel instances share the same Key.

### Costs Are Significantly Higher Than Estimated {#cost-higher-than-expected}

Check:

- Whether tasks were submitted more than once;
- Whether multiple retries occurred;
- Whether a more expensive model was selected;
- Whether the actual video duration increased;
- Whether native audio was generated;
- Whether the pricing table needs to be updated;
- Whether the provider changed its billing model.
