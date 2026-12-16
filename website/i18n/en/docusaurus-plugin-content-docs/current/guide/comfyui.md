---
id: comfyui
title: Connect a ComfyUI Workflow
sidebar_position: 4
---

# Connect a ComfyUI Workflow {#comfyui}

ArcReel can use a ComfyUI API-format workflow as an image or video call endpoint. The workflow defines its models, nodes, and fixed parameters. Node bindings tell ArcReel where to write request data such as prompts, dimensions, and assets, and which node contains the final artifact.

If you only need to configure a cloud model, start with [Provider and Model Configuration](./providers.md). This page is for setups where you operate the ComfyUI service and workflow.

## 1. Prerequisites and the Connectivity Check {#prerequisites}

Before you begin, prepare:

- A ComfyUI instance reachable over HTTP from the ArcReel server;
- A workflow that runs successfully in ComfyUI, with all required models and custom nodes installed;
- An **API-format** JSON export from ComfyUI;
- The matching Base URL and API Key if ComfyUI sits behind a reverse proxy.

ArcReel talks to ComfyUI over HTTP and nothing else. Assets are uploaded through `POST /upload/image`, and artifacts are retrieved through `/history` and the download endpoint, so the two machines **do not need a shared filesystem** and you do not need to mount ArcReel's media directory into ComfyUI. Running ComfyUI locally or on another machine takes the same code path and the same configuration — a local install just means a local address in the Base URL.

### 1.1 Create a comfyui Provider {#create-provider}

Under Settings → Providers, add a custom provider, choose the `comfyui` protocol, and enter a base URL reachable from the ArcReel server. Leave the API key blank if ComfyUI requires no authentication. If a reverse proxy handles authentication, follow its configuration.

Test Connection (free read-only probe) requests `/system_stats`, with `Authorization: Bearer` when an API key is set. A proxy requiring a custom header or query parameter can block that check. Use the endpoint's [Request Preview and Trial Run](#test) to verify the authentication in the endpoint definition.

ComfyUI providers have no model discovery. After importing a workflow, add a model under the provider and choose that endpoint.

## 2. Export and Import the Workflow {#import}

ComfyUI's export menu has two entries, and only one of them works here:

- **Export** produces a canvas archive with a `nodes` array and `links`, recording node positions and wiring. It has no `class_type`, and ComfyUI's own `/prompt` endpoint does not accept that shape, **so ArcReel refuses it** and points you at the other menu entry.
- **Export (API)** produces a node table keyed by node id — exactly the shape submitted to `/prompt`. Import this one.

Import steps:

1. In Settings → Call Endpoints (the **Advanced / Developer** group at the bottom of the settings sidebar), import the API workflow JSON.
2. Give the endpoint a descriptive name and confirm whether its media type is image or video.
3. Review the detected node bindings (see section 3).
4. Confirm the positive prompt and output node. Both require a target, and two semantic bindings cannot occupy the same field.
5. Save the endpoint, then go to Providers and select it for your ComfyUI provider model.

Each provider model selects one workflow. The workflow holds fixed values such as checkpoints, LoRAs, and samplers. To change them, edit the workflow in ComfyUI, export it again, and update the endpoint with Re-import. Re-import attempts to rematch existing bindings by node identity; manually review every item marked for confirmation.

## 3. Node Bindings {#bindings}

ComfyUI has no shared convention for parameters: each node in an export carries only `inputs`, a `class_type`, and a title, so which node takes the prompt and which one emits the final media can only be inferred. ArcReel confines that inference to the import step and produces **candidates** only: a single highest-scoring candidate is marked as detected, tied candidates are left for you to choose between, and when there is no candidate at all you can pick any node input by hand. Mark capabilities this workflow genuinely lacks as unsupported — ArcReel then stops inferring them and never writes them into the graph.

### 3.1 Common Bindings {#binding-table}

| Binding | ArcReel behavior |
|---|---|
| Positive prompt | Writes the prompt body without `Avoid:` lines; required |
| Negative prompt | Appends exclusions from the prompt's `Avoid:` lines to the node's existing literal value |
| Start frame, end frame, reference images | Uploads assets supplied for this request and writes the references returned by ComfyUI into image-loader nodes |
| Reference audio | Uploads the request audio in binding order and writes the returned filenames into audio loaders |
| Aspect ratio | Writes the explicitly configured node value for the project ratio |
| Width, height | Converts the aspect ratio and resolution tier, then rounds each value down to its alignment step |
| Frame count | Converts seconds using the frame rate and aligns the result to `step × n + 1` |
| Frame rate | Read-only binding; ArcReel reads the workflow literal for its conversions and never overwrites it |
| Seed | Rewrites the seed according to that entry's policy |
| Output node | Retrieves the final image or video from this node; required |

### 3.2 Pinning a Node {#pinning-nodes}

When inference picks the wrong node, or too many candidates tie, there are two ways to avoid choosing by hand every time:

- **The title convention.** Rename a node in ComfyUI to `ARCREEL:<semantic key>` (for example `ARCREEL:prompt`, `ARCREEL:seed`, `ARCREEL:output`). ArcReel treats this as the strongest signal short of a manual binding, outranking any guess derived from input names or node types. The prefix is case-insensitive, the first word after the colon is the key, and anything after that is yours to use as a note. The marker lives in the workflow, so it survives re-export and re-import.
- **External node families.** If the workflow already declares its external parameters through one of these node families, ArcReel honors that declaration and you need not touch any titles:

  | Node family | Class-type prefix | Parameter name read from |
  |---|---|---|
  | ComfyUI-Deploy | `ComfyUIDeployExternal` | the `input_id` input |
  | comfy-pack | `CPackInput` | the node title |
  | ComfyUI-Serving-Toolkit | `ServingInput` | the `argument` input |

  The declared name is normalized (lowercased, runs of non-alphanumerics collapsed to underscores) and must then equal the semantic key — so `Reference Images` and `reference_images` are the same thing.

Both mechanisms only raise a candidate's score. What finally counts is the binding you confirm and save on the import screen.

### 3.3 Reference audio and aspect-ratio values {#audio-and-aspect-bindings}

For video endpoints, `reference_audio` is an ordered list of node bindings. Bind filename inputs such as `LoadAudio.audio` and use Move up to match prompt audio numbering. ArcReel uploads the existing ordered `reference_audio_files` request without selecting speakers again. Bindings determine support and count; no total-duration limit is inferred. Audio input and the output audio track remain separate capabilities.

MiniMax H3 `ref_audios.ref_audio_*` inputs are rewired in binding order, independently of loader node IDs. All reference-audio inputs on that node must be bound, without reference videos that would consume audio numbers first. With zero or fewer audio files, only known optional inputs and their loaders are removed. Unsafe shapes fail before upload or submission, without reusing draft audio or repeating the final file. Nodes such as `MiniMaxH3AddGuide` require all bound inputs when safe omission cannot be established. This does not change storyboard character-voice consistency rules.

Bind `aspect_ratio` to an enum input such as `ResolutionSelector.aspect_ratio`. These inputs are only listed as candidates and are never selected automatically; an unbound workflow keeps its original value. After selecting one, enter the node's accepted values for project ratios `16:9` and `9:16`, for example `16:9 (Widescreen)` and `9:16 (Portrait)`. The explicit `values` map is saved, exported and retained on reimport. API workflows do not include complete enum choices: ArcReel validates target identity and mapping structure, but cannot prove that a custom node accepts a value offline. An unmapped requested ratio fails before upload and submission.

Aspect-ratio bindings do not enable pixel-resolution control. Width and height must both be bound for that; when enum and pixel bindings coexist, they use the same project ratio. Different semantics cannot write the same input.

### 3.4 Control Images for Dedicated Image Workflows {#director-controls}

Use control images only with a compatible ComfyUI image endpoint. First verify in ComfyUI that the model and nodes accept your depth range, pose skeleton, and instance colors. Then explicitly declare the inputs you need in the endpoint definition's `bindings`. For example:

```json
{
  "control_depth": [{ "node": "20", "class_type": "LoadImage", "input": "image" }],
  "control_pose": [{ "node": "21", "class_type": "LoadImage", "input": "image" }],
  "control_masks": [{ "node": "22", "class_type": "LoadImage", "input": "image" }]
}
```

Replace the example IDs with your node IDs and keep the existing `prompt` and `output` bindings. Use a separate `LoadImage.image` filename input for each control. Its `IMAGE` output (slot 0) must feed the final artifact chain. ArcReel does not infer control bindings from titles or raw API workflows. Check bindings again if a node ID changes or a connection breaks on reimport.

Backend callers must supply one static PNG per bound control, all with the same dimensions. `control_depth` is a depth map, `control_pose` is a pose image, and `control_masks` is **one RGB instance map**, not a list of per-person masks or an alpha channel. Controls upload separately and do not count toward the `reference_images` limit or numbering. Missing controls, extra unbound controls, invalid formats, or broken bindings stop the request before upload. ArcReel does not reuse draft files or switch models automatically. Ordinary reference images cannot substitute for these fields.

## 4. Size, Duration, and Seed {#parameters}

### 4.1 Fixed Size {#fixed-size}

ArcReel rewrites pixel dimensions only when **both** width and height are bound. An independent aspect-ratio enum binding can still change the ratio, but does not enable pixel-resolution control. Binding one side is not enough: the derived values can only be written into the side that is bound, so the output ratio is neither the workflow's own nor the one you picked — worse than binding neither. A missing side therefore makes the whole dimension fixed, the resolution selector is disabled, and the size follows the workflow.

When both sides are bound and every bound input reads back the same positive integer literal, the resolution selector's empty-value placeholder shows the native tier inferred from it (for example "workflow native (480p)"), so you can see what you get by not choosing a tier. It is omitted when the literals cannot be read or disagree. The fixed-size branch has no such value at all — there, the UI states outright that the workflow controls the size.

Image tiers are `512px`, `1K`, `2K`, and `4K`; video tiers are `480p`, `720p`, `1080p`, and `4K`. They are conversion targets, not a guarantee that every workflow or GPU configuration can run them.

### 4.2 Fixed Duration and Empty Tiers {#fixed-duration}

An empty video duration tier list has three distinct causes, and the UI names them separately:

- **`frames` is not bound.** ArcReel has no pointer to the input holding the frame count, so the workflow fixes the duration and no frame count is written.
- **`frames` is bound, but there is no frame-rate source** — neither a read-only `fps` binding nor a frame rate typed into the frames entry — so seconds cannot be converted. This does not mean the workflow has a fixed duration; it is a **fixable definition**. Add an `fps` binding, or type a frame rate on the frames entry: ArcReel needs one of them before it can work out any duration tiers (and even then the definition may land in the next case).
- **`frames` is bound and a frame rate is readable, but no whole-second tier writes back to this workflow unchanged.** For example, 81 frames at 24fps rounds to 3 seconds, but converting 3 seconds back yields 73 frames; a frame-count input fed by a link, or holding a placeholder such as `1`, has no readable clip length and yields no tier either. Submission preserves all frame-count inputs in these cases, including links and placeholders.

Outside those three, when frame count and frame rate are both usable and write back unchanged, ArcReel derives the workflow's native duration as `seconds = round((literal frames − 1) ÷ fps)` and offers it as the default tier; "writes back unchanged" means the inverse conversion `frames = round(seconds × fps) + 1`, aligned to the step, still equals the literal frame count. You can add or remove tiers in model settings; the edited tiers are saved only when they differ from the native duration, and clearing them returns to the native duration.

When no duration tier is available, script planning still uses reference tiers to estimate content length. Model settings disable duration overrides. The UI and Agent report an empty tier list and mark the duration as endpoint-fixed. Generation preserves the workflow’s frame count.

### 4.3 Three Seed Policies {#seed-policies}

The policy is recorded per seed entry, and one workflow may mix them:

- **No seed binding:** ArcReel leaves the workflow's seed fields untouched.
- **`random`:** uses a requested seed when present, otherwise generates a new seed for each submission. All `random` entries in one workflow receive the same value — letting two samplers roll independently would make a single generation irreproducible.
- **`keep`:** not a single byte changes; even a requested seed cannot override it.

Video results record the seed that was **actually in effect** (the workflow literal when every entry is `keep`) along with the fingerprint of the submitted workflow, so you can check which graph and which seed produced a given version.

### 4.4 Rewriting the Graph for Missing Assets {#dropping-nodes}

Start frames, end frames, and reference images all trigger a graph rewrite when they are bound but not supplied for this request: an image-loader node left in place would read the filename hard-coded in the workflow, and the model would generate from a picture you never chose.

- **Start and end frames:** the loader node is removed when no value is supplied, together with downstream branches that are no longer reachable.
- **Reference images:** images fill the slots in order and surplus slots are removed — but only when ArcReel recognizes the input a slot feeds as optional or as one side of a two-way merge node. When it cannot tell, nothing is removed and the last image is repeated into the surplus slots instead: a slightly off composition beats guessing a required input away and having ComfyUI reject the submission. If no image is supplied at all, the loader nodes keep their literal values.

If a branch to be removed reaches the output chain, the request fails with `comfyui_image_drop_unsupported`; supply the missing images or use a workflow that accepts that input combination.

## 5. Prompts {#prompt}

ArcReel sends the prompt body as written. Use a language and prompt style supported by the model. ArcReel handles `Avoid:` lines separately. With a negative-prompt binding, the exclusions are appended to the node's existing text. Without the binding, ArcReel sends only the prompt body.

## 6. Preview and Trial Run {#test}

The endpoint detail page offers two test cards that share the same parameters, credentials, and assets — change any of them in between and the two cards no longer describe the same thing:

- **Request Preview** renders the workflow, authentication, and conversions that would be sent to `/prompt`, without contacting ComfyUI. Credentials are masked, and asset fields show a placeholder description rather than the reference name a real upload would return.
- **Trial Run** is offered for both video and image endpoints. It really uploads assets, submits the workflow, polls execution, and downloads the artifact, so it **occupies the ComfyUI queue and GPU**. Use the preview first to check nodes, dimensions, frame count, seed, and which nodes this request removes.

Test runs appear in the ComfyUI queue as `endpoint-test-…`, with a random suffix so repeated tests of the same endpoint do not overwrite each other's uploads. When a run is canceled or times out, ArcReel makes a best-effort attempt to stop it remotely: newer ComfyUI versions support cancellation by job ID; on older ones ArcReel inspects the queue, drops the item if it is still pending, and interrupts execution only after confirming this job is the one currently running — `/interrupt` ignores ids, and guessing wrong would stop someone else's work. A network failure can prevent the remote stop, so check the ComfyUI queue after cancelling.

## 7. Operations and Storage {#operations}

- Uploaded assets are stored under ComfyUI's `input/arcreel/`, separate from images you upload yourself. ArcReel **does not clean them up automatically** and they accumulate with use; monitor disk space according to your own retention policy and delete the directory's contents when needed.
- Default concurrency is 1. On a single-GPU ComfyUI instance, raising it usually only creates a longer remote queue; increase it only when the machine has capacity.
- **The video poll timeout is configurable** under Settings → Video poll timeout (seconds), minimum 60, applying to tasks that start processing after the change. ComfyUI runs on your own GPU and queues work, so the default may be too short for large graphs — set it from your real generation times. Image tasks have no such setting and use a fixed, generous limit.
- After submitting a video task, ArcReel stores its ComfyUI `prompt_id`. Following an ArcReel restart, it resumes polling that task without uploading assets or submitting the workflow again.
- Image tasks cannot resume after a restart: there is nowhere to persist the `prompt_id`, so a restart mid-generation marks the task lost rather than making your GPU render the same image twice.
- When a run emits several files, both channels take the first artifact whose extension matches the endpoint's media type; video tasks additionally attach a warning to the result, while image tasks only log it.
- **Artifact container whitelist**: video endpoints accept `.mp4` / `.mov` / `.m4v`, image endpoints accept `.png` / `.jpg` / `.jpeg` / `.webp`. Finished videos are stored byte-for-byte at a fixed `.mp4` resource path, so only the ISO BMFF family fits; a `.webm` from a node such as `SaveWEBM` is refused as an artifact type mismatch — switch the save node to mp4 (`SaveVideo` → `h264-mp4`). After the download, ArcReel also verifies the real container from the file header: a file named `.mp4` whose contents are another container is refused too, rather than leaving behind a video that will not open.

## 8. Common Failures {#troubleshooting}

| Failure code | Meaning and next step |
|---|---|
| `comfyui_upload_failed` | The asset upload failed. Check the address, credentials, network, and ComfyUI disk, then retry |
| `comfyui_node_errors` | ComfyUI rejected the workflow, usually because a model is missing, a node does not exist, or a parameter is out of range. Fix it in ComfyUI and re-import |
| `comfyui_job_lost` | The `prompt_id` is absent from both queue and history, usually after a ComfyUI restart. Generate again |
| `comfyui_execution_error` | A node failed during execution. Use the reported node to inspect models, nodes, and inputs in ComfyUI |
| `comfyui_interrupted` | A person or another client interrupted the run. Confirm the queue state and retry |
| `comfyui_output_missing` | The bound output node emitted no file. Check that node and its upstream output chain |
| `comfyui_output_type_mismatch` | The artifact extension is not in this endpoint's container whitelist. Rebind the node that exports the final media, or switch the save node to a supported format |
| `comfyui_output_container_mismatch` | The extension matches, but the file contents are not a container this endpoint should output. Switch the save node to a supported format |
| `comfyui_reference_audio_invalid` | Audio cannot be connected safely; check unbound inputs, reference videos and required audio |
| `comfyui_aspect_ratio_unmapped` | The requested ratio has no mapped value; add it to the aspect-ratio binding |
| `comfyui_image_drop_unsupported` | Removing a branch for a missing asset would affect the output. Supply the asset or use another workflow |

`comfyui_upload_failed`, `comfyui_job_lost`, and `comfyui_interrupted` are transient environment problems, and both the failure card and the project page point at retrying. The other ComfyUI failure codes point at the endpoint configuration: change a binding in the endpoint detail, or fix the workflow in ComfyUI and re-import it.

If a task reports multiple outputs but keeps only one, that is the current channel selection rule; it does not mean ComfyUI generated fewer files. Confirm the output node in the preview, then inspect the complete output in ComfyUI history.

## 9. Cost and Execution Time {#cost}

The ComfyUI provider multiplier defaults to 0, so metered generation and trial runs record a reference cost of 0. Usage Records still show the number of calls and execution time.

To track an estimated cost for metered calls, set a nonzero provider multiplier (ensuring the product of the provider and model multipliers is nonzero) and review the catalog entry and price in [Model Settings](./providers.md#model-settings). When the product of the provider and model multipliers is 0, a metered call records 0 even without a matching unit price; when the product is nonzero and no unit price matches, it shows as Unpriced. Subscription calls always calculate API-equivalent estimates from catalog list prices at fixed multiplier 1 regardless of provider or model multipliers (including 0), showing "Included in plan" and never marked Unpriced. Account for electricity, GPU time, and queueing separately when running ComfyUI yourself.
