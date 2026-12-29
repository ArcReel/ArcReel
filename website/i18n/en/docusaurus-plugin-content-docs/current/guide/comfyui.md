---
id: comfyui
title: Connect ComfyUI workflows
description: Import a ComfyUI API workflow, bind nodes, run trial generations, and troubleshoot execution errors.
sidebar_position: 8
---

# Connect ComfyUI workflows {#comfyui}

ArcReel turns a ComfyUI API-format workflow into an image or video endpoint. The workflow defines the model, nodes, and fixed parameters, while node bindings map prompts, dimensions, media inputs, and the output node.

If you only use cloud providers, read [Providers and models](./providers.md) first. This guide covers self-hosted ComfyUI instances and workflows that you maintain.

## Prerequisites and provider setup {#prerequisites}

Prepare these items before starting.

- A ComfyUI instance reachable over HTTP from the ArcReel server.
- A workflow that already runs in ComfyUI with all required models and custom nodes installed.
- The **Export (API)** JSON file exported from ComfyUI.
- The base URL and credentials if ComfyUI sits behind a reverse proxy.

ArcReel communicates with ComfyUI exclusively over HTTP, uploading inputs via `/upload/image` and fetching outputs via `/history`. You do not need a shared filesystem or volume mount. Local and remote ComfyUI instances use the same setup.

### Create a ComfyUI provider {#create-provider}

1. Open **Settings → Providers & Models → Providers** and click the ComfyUI card. To add another server, click **New connection profile** at the top.
2. Enter a name and the base URL reachable from the ArcReel server. Leave the API key blank if unauthenticated, or enter the proxy credential.
3. **Test connection** sends a read-only request to `/system_stats` (sending `Authorization: Bearer` when a key is set). If your proxy requires custom headers or query parameters, verify auth with [Preview request and trial generation](#test).
4. ComfyUI has no model discovery. Import a workflow or select an existing one for a model before saving a new profile.

## Export and import a workflow {#import}

ComfyUI's export menu offers two formats, and only the API format works with ArcReel.

- **Export** saves canvas layout without `class_type` and is rejected by ArcReel.
- **Export (API)** exports a node table keyed by node ID. Import this file.

Follow these steps to import.

1. In the ComfyUI profile's models section, click **Import workflow**, then upload or paste the API JSON and click **Detect**.
2. Choose image or video, click **Bind nodes**, and enter an endpoint name.
3. Review inferred bindings. Both the positive prompt and the output node are required, and two semantics cannot target the same input field.
4. Save the workflow, verify the model ID, and save the provider.

To change fixed settings such as checkpoints, LoRAs, or samplers, edit the workflow in ComfyUI, re-export the API JSON, and click **Re-import** in **Settings → Providers & Models → Custom Endpoints** or in model settings. Review any **Rematched** nodes, fix broken bindings, and click **Save** (or **Discard changes** to revert).

## Node bindings {#bindings}

ArcReel ranks candidate nodes during import. A unique top match is marked **Auto-detected**, ties require your selection, and unsupported capabilities can be marked **Unsupported** so ArcReel skips them.

| Binding | Read or write behavior |
| --- | --- |
| Positive prompt | Writes prompt text excluding `Avoid:` lines (required) |
| Negative prompt | Appends `Avoid:` exclusions after the node's existing literal value |
| Start frame, end frame, reference images | Uploads the input image and writes the returned ComfyUI reference name into the loader node |
| Reference audio | Uploads request audio clips in binding order into the audio loader nodes |
| Aspect ratio | Maps the project ratio to the node's enum value and saves the mapping with the binding |
| Width, height | Computes pixels from aspect ratio and resolution tier, aligned down to each step |
| Duration (`duration`) | Writes whole seconds directly to one or more video inputs such as `duration` or `duration_seconds`. No frame rate is required |
| Frames (`frames`) | Computes frames from duration and fps, aligned to `step × n + 1` |
| FPS (`fps`) | Read-only input for frame conversion. Can remain bound alongside duration |
| Seed | Controlled per binding by its seed policy |
| Output node | Reads the final image or video from this node's output (required) |

### Pinning nodes {#pinning-nodes}

To keep automatic inference accurate across re-imports, mark nodes directly in your workflow. Saved UI bindings always take precedence.

- **Title prefix.** Rename a node title to `ARCREEL:<semantic_key>` (such as `ARCREEL:prompt`, `ARCREEL:seed`, or `ARCREEL:output`). The prefix is case-insensitive and uses the first word after the colon.
- **External node families.** Input nodes from ComfyUI-Deploy (`ComfyUIDeployExternal` via `input_id`), comfy-pack (`CPackInput` via node title), and ComfyUI-Serving-Toolkit (`ServingInput` via `argument`) match automatically once normalized to the semantic key.

### Reference audio and aspect ratio enums {#audio-and-aspect-bindings}

- **Reference audio.** Bind inputs such as `LoadAudio.audio` in prompt audio order. Supported clip count is defined solely by the bindings. Multi-input nodes such as MiniMax H3 `ref_audios.ref_audio_*` require all reference audio inputs to be bound without mixing reference video. When fewer clips are supplied, ArcReel drops known optional inputs and rejects submission if removal is unsafe.
- **Aspect ratio enum.** For nodes that take a ratio string (such as `ResolutionSelector.aspect_ratio`), select the binding manually and enter the exact node enum value for each ratio such as `16:9` and `9:16`. Unmapped ratios fail before submission.

## Runtime rules and behavior {#rules}

- **Size and resolution.** Bind both width and height to enable resolution tiers (`512px`, `1K`, `2K`, `4K` for images; `480p`, `720p`, `1080p`, `4K` for video). Leaving the tier empty uses the workflow's native size. If either side is unbound, ArcReel treats size as fixed and uses the workflow's own dimensions.
- **Duration and frames.** Bind either `duration` or `frames` in a video workflow. For `duration`, all bound inputs must specify the same positive whole number of seconds (for example, `5` and `5.0`). For `frames`, bind `fps` or enter a frame rate manually. Converting whole seconds back to frames with that rate and step must reproduce the original frame count. When the chosen binding meets these conditions, ArcReel provides a default duration tier and you can edit the tiers in model settings. Otherwise the duration stays fixed, generation preserves the workflow values, and script planning uses reference durations only for pacing.
- **Seed policies.** Set each seed binding independently. Unbound or `keep` leaves the workflow value untouched. `random` uses the request seed if given, or writes one shared random seed across all `random` bindings in the workflow per run. Video results record the effective seed used.
- **Missing image inputs.** When a bound start or end frame is omitted, ArcReel removes its loader node and dead downstream branch. When fewer reference images are supplied than bound slots, ArcReel drops confirmed optional slots and repeats the last supplied image for required slots; when none are supplied, loader literals stay unchanged. If dropping a branch reaches the output path, submission fails with `comfyui_image_drop_unsupported`. Supply the image or use a matching workflow.
- **Prompts.** ArcReel sends prompt text verbatim in the language your model expects. `Avoid:` lines append to the bound negative prompt node and are stripped otherwise.
- **Multiple outputs and formats.** When a run produces multiple files, ArcReel keeps the first file matching the media whitelist and verifies the real container header. Video endpoints accept `.mp4`, `.mov`, and `.m4v` (configure save nodes for mp4, such as `SaveVideo` with `h264-mp4`, rather than `.webm`). Image endpoints accept `.png`, `.jpg`, `.jpeg`, and `.webp`.
- **Resume and cancellation.** Video jobs persist `prompt_id` and resume polling after an ArcReel restart. Image jobs do not resume across restarts and are marked lost. On cancel or timeout, ArcReel tries to stop the remote job; check ComfyUI's queue if network errors occurred.

## Preview and trial generation {#test}

The endpoint detail page provides two test cards that share parameters, credentials, and media inputs.

- **Preview request.** Renders the `/prompt` workflow payload, redacted auth headers, and parameter conversions without contacting ComfyUI or using the GPU.
- **Trial generation.** Uploads media, submits the workflow, polls completion, and downloads the output. It uses your ComfyUI queue and GPU, appearing with an `endpoint-test-` prefix.

## Common failure codes {#troubleshooting}

| Failure code | Meaning and action |
| --- | --- |
| `comfyui_upload_failed` | Media upload failed. Check URL, credentials, network, and ComfyUI disk space, then retry. |
| `comfyui_node_errors` | ComfyUI rejected the workflow due to missing models, missing nodes, or invalid values. Fix in ComfyUI and re-import. |
| `comfyui_job_lost` | `prompt_id` is missing from both queue and history, usually after a ComfyUI restart. Regenerate. |
| `comfyui_execution_error` | A node failed during execution. Inspect the reported node, model, and inputs in ComfyUI. |
| `comfyui_interrupted` | Execution was interrupted manually or by another client. Check the queue and retry. |
| `comfyui_output_missing` | The bound output node produced no file. Check the output node and its upstream graph. |
| `comfyui_output_type_mismatch` | Output extension is not in the media whitelist. Rebind the final media node or select a supported format. |
| `comfyui_output_container_mismatch` | File extension matches, but file contents are not a valid container. Select a supported format on the save node. |
| `comfyui_reference_audio_invalid` | Reference audio wiring cannot be handled safely. Check unbound inputs, reference video mixing, and required audio. |
| `comfyui_aspect_ratio_unmapped` | Requested aspect ratio has no mapped enum value. Add the mapping in the aspect ratio binding. |
| `comfyui_image_drop_unsupported` | Removing missing-image branches affects the output path. Supply the missing media or switch workflows. |

`comfyui_upload_failed`, `comfyui_job_lost`, and `comfyui_interrupted` are transient environment issues and show **Try again**. All other codes indicate endpoint or workflow configuration issues that require updating bindings or re-importing the workflow.

## Limits at a glance and billing {#limits-and-billing}

| Item | Default or limit |
| --- | --- |
| Uploaded inputs folder | ComfyUI `input/arcreel/` (not cleaned automatically by ArcReel) |
| Trial run queue prefix | `endpoint-test-` |
| Default concurrency | `1` (raise only when GPU capacity allows) |
| Video poll timeout | Configurable in **Settings → Providers & Models → Default Models**, minimum `60` seconds |
| Default price multiplier | `0` (logs call count and duration with zero estimated cost) |
| Supported output formats | Video: `.mp4`, `.mov`, `.m4v`; image: `.png`, `.jpg`, `.jpeg`, `.webp` |

For billing modes, multipliers, and usage tracking, see [Billing modes and cost tracking](./providers.md#billing). To track estimated costs for self-hosted ComfyUI, set the provider multiplier to a non-zero value and link a catalog entry in model settings. Electricity and GPU queue costs are not calculated by ArcReel.
