---
id: workflows
title: Workflows and Modes
sidebar_position: 2
---

# Workflows and Modes {#workflows}

ArcReel supports multiple content sources and video generation methods. This page helps you choose the right path before starting a project and define the review criteria for each stage.

## 1. Two Dimensions to Choose Separately {#two-dimensions}

Choose a **content mode** and a **generation route** when creating the project. The content mode determines the script structure. The route determines whether video starts from storyboard images or other references. Both choices are fixed after creation. Grids are an image-generation option within Storyboard to Video.

Projects based on source text also need a [content source](#content-sources). A Drama project can mark each source as a novel or screenplay.

### Mode Selection Table {#mode-selection-table}

| Goal | Content Mode | Generation Route |
|---|---|---|
| Novel recap or narration-led video | Narration/Commentary | Start with Storyboard to Video to check each frame |
| Continuous plot, character dialogue, or a complete screenplay | Drama | Choose Storyboard to Video to control the starting frame, or Reference to Video to send character and other asset sheets directly |
| Product demo or short video with a target duration | Ad / Short Video | Choose based on which images the model accepts and test product fidelity with real source images |
| Design several shots in the same sequence together | Narration/Commentary or Drama | Storyboard to Video with grids enabled |

Before creating the project, check the model's supported inputs in [Model Settings](./providers.md#model-settings).

## 2. Content Sources {#content-sources}

### 2.1 Novel {#source-novel}

Best for:

- Novel adaptations;
- Novel-recap videos;
- Projects that need AI assistance with episode planning and structured scripts.

ArcReel will process:

- Characters and aliases;
- Key scenes;
- Key props;
- Plot stages;
- Episode boundaries;
- Shot-oriented descriptions.

Recommendations:

- Do not upload an entire long novel for your first attempt;
- Start with a self-contained chapter to validate the style and providers;
- Confirm character assets before expanding the production scope.

### 2.2 Finished Screenplay {#source-screenplay}

Best for projects that:

- Already have dialogue, voice-over, and scene directions;
- Need to preserve the author's original text as closely as possible;
- Only need asset design, storyboarding, and media generation.

Core principles:

- Dialogue and voice-over should be preserved verbatim whenever possible;
- Characters should be based on the author's character list and screenplay content;
- Extras and establishing shots should not automatically expand into long-lived character assets;
- The focus is normalization and shot production, not rewriting.

### 2.3 Merchandise Materials {#source-product-material}

Best for:

- Shoppable short videos;
- Merchandise demos;
- Ad scripts;
- Branded short videos.

Prepare:

- Front, side, detail, and in-use merchandise images;
- Core selling points;
- Target audience;
- Prohibited claims;
- Brand visual requirements;
- Target duration and publishing platform.

Ad / Short Video projects should establish stable merchandise asset images before generating shots in context.

## 3. Content Modes {#content-modes}

### 3.1 Narration/Commentary {#narration-mode}

#### Characteristics {#narration-traits}

- Narration is the primary vehicle for information;
- Visuals support the narrative and atmosphere;
- Content is split by reading rhythm and semantic pauses;
- Better suited to fast-paced vertical short videos.

#### Recommended Workflow {#narration-flow}

```mermaid
flowchart LR
    A["Source Text"] --> B["Narration Segments"]
    B --> C["Visual Descriptions"]
    C --> D["Storyboard Images"]
    D --> E["Video Clips"]
    B --> F["TTS Narration"]
    E --> G["Composition / Jianying Draft"]
    F --> G
```

#### Review Focus {#narration-review}

- Whether each narration segment is too long;
- Whether each visual conveys one clear point;
- Whether the visuals merely restate the narration mechanically;
- TTS pronunciation of proper nouns and character names;
- Whether the narration and visuals have matching durations.

#### Best For {#narration-fit}

- Novel-recap videos;
- History, storytelling, and educational content;
- Narration-led merchandise introductions;
- Projects with limited lip-sync requirements.

### 3.2 Drama {#drama-mode}

#### Characteristics {#drama-traits}

- Scenes, characters, dialogue, and action form the primary structure;
- Greater emphasis on character consistency and shot continuity;
- Suitable for AI motion comics, narrative shorts, and animated adaptations of finished screenplays.

#### Recommended Workflow {#drama-flow}

```mermaid
flowchart LR
    A["Novel / Screenplay"] --> B["Episode Planning"]
    B --> C["Structured Script & New Assets"]
    C --> D["Content Review & Asset Registration"]
    D --> E["Character / Scene Assets"]
    E --> F["Storyboards"]
    F --> G["Video"]
    G --> H["Final Cut / Jianying Draft"]
```

#### Review Focus {#drama-review}

- Whether each episode has a complete objective and emotional arc;
- Whether character appearances and costumes remain continuous;
- Whether spatial relationships between shots remain stable;
- Whether dialogue, actions, and shot duration align;
- Whether eyelines and movement direction remain continuous across adjacent shots.

#### Best For {#drama-fit}

- Novel adaptations;
- Serialized AI motion comics;
- Character-driven narrative shorts;
- Animating existing dialogue-based screenplays.

### 3.3 Ad / Short Video {#ad-mode}

#### Characteristics {#ad-traits}

- A clearly defined target duration;
- Shots organized around selling points, use cases, and calls to action;
- Merchandise fidelity and reference consistency take priority;
- Can generate voice-over copy, subtitles, and a Jianying draft, with dubbing completed after export.

#### First Input and Story Setting {#ad-first-input}

Ad/short video projects have no separate setup page. After you create the project, fill in the project overview:

- **Creative brief**: the video you want, the target audience, tone and key selling points, plus the target duration.
- **Merchandise**: click **Add product**, enter the name and description in the side panel, then upload product photos after the product is created. Without a product, you can still generate the script from the creative brief alone.

Ad/short video projects have no source text. Edit the synopsis, genre, theme and world setting in the **Story setting** tab on the video page; AI script generation draws on them. After you save changes, a script that was already generated is marked outdated.

#### Recommended Workflow {#ad-flow}

```mermaid
flowchart LR
    A["Merchandise Images + Selling Points"] --> B["Standard Merchandise References"]
    B --> C["Short-Video Shot Script"]
    C --> D["Merchandise-Anchored Storyboards"]
    D --> E["Video Clips"]
    C --> F["Voice-over Copy / Subtitles"]
    E --> G["Jianying Draft / Export Without Dubbing"]
    F --> G
    G --> H["Final Cut After Dubbing"]
```

#### Review Focus {#ad-review}

- Whether the merchandise's shape, Logo, colors, and structure are accurate;
- Whether selling points are factually supported;
- Whether shots rely too heavily on the generation model to fill in merchandise details;
- Whether the opening quickly communicates the merchandise's value;
- Whether the ending has a clear call to action;
- Whether voice-over copy and subtitles comply with platform rules.

## 4. Generation Modes {#video-production-routes}

### 4.1 Storyboard to Video {#storyboard-image-route}

Uses a single storyboard image as the video input.

#### Advantages {#storyboard-image-pros}

- The most straightforward workflow;
- Usually has the broadest provider support;
- Makes it easy to redo individual shots;
- Clearly separates storyboard review from video generation.

#### Limitations {#storyboard-image-cons}

- Primarily constrains the opening frame;
- The model may change characters and details during motion;
- The final frame may not transition well into the next shot.

#### Recommended For {#storyboard-image-fit}

- Most first-time projects;
- Projects with high-quality storyboards;
- Projects where each shot is relatively independent;
- Projects that need to switch providers quickly.

#### Compose a Shot with 3D Director (Experimental) {#director}

In a Narration/Commentary or Drama project, use Storyboard to Video with multi-grid storyboards off. Open the shot details and select **3D Director**. Editing requires WebGL 2. Without it, you can still view or remove an applied composition in the shot details.

1. **Block the scene.** Bind each mannequin to a character or variant in this shot. Adjust its position, facing, and joints. If you copy the previous set, rebind or remove unmatched mannequins. Presets under **Blocking proposals** are free. Confirming a text model proposal may incur charges. Continuity checks flag framing, occlusion, and axis crossings without changing the shot.
2. **Frame the shot.** Dragging the view changes only your viewing angle. Use the camera preview at the top right to check the field of view, position, and target, or create a camera from your current view. **Save draft** stores only the editable set. The embedded assistant and MCP can propose layouts and save drafts, but cannot apply a composition for you.
3. **Capture and apply.** Select **Capture composition**, check the candidate and character assignments, then select **Apply to shot**. Applying does not generate an image, incur charges, or replace the storyboard image. After editing the set, capture again or restore the captured set. Leaving discards unapplied candidates.
4. **Generate.** Return to the shot and confirm generation. The composition uses one reference slot after the asset images and any previous storyboard image. Choose a model with sufficient reference capacity. Ordinary reference images cannot guarantee exact blocking. **Export control maps (ZIP)** is for separate use with a [dedicated ComfyUI workflow](./comfyui.md#director-controls). Applying a composition does not send those channels automatically.

Import a self-contained GLB or a 2:1 equirectangular panorama up to 32 MiB per file. The panorama is a distant background without parallax.

Use **Motion preview** to set keyframes, paths, and following for actors and cameras. If the preview and shot durations differ, scale the tracks to match the shot or keep the original preview duration. Neither option changes the script. Return to **Static layout** to capture a composition. Export a preview of up to 30 seconds at 24 FPS as MP4, GLB, and camera JSON. If the browser cannot encode the video, it sends the frames to FFmpeg on this instance. Previews do not replace final videos, enter Jianying drafts, or drive motion in a video model.

**Recovery and disabling.** Changing a composition or character mapping can make existing results outdated. **Restore as draft** retrieves the applied set. **Remove composition** stops using it for generation. If the aspect ratio changes, a character binding breaks, or a file is missing, recapture and apply or remove the composition. On a concurrent edit conflict, export your local draft before reopening. Set `ARCREEL_DIRECTOR_ENABLED=0` on the server to disable editing and `VITE_DIRECTOR_ENABLED=0` at frontend build time to hide the entry point. Applied compositions remain active. Before downgrading, back up the full project, remove compositions on a copy, and verify recovery. Older versions may discard Director data.

### 4.2 Multi-grid Storyboard Images in Storyboard to Video {#grid-storyboard-route}

Multi-grid storyboards are not a separate generation mode but an image-generation method within storyboard to video. It generates multiple shots from the same passage together on one or more multi-grid storyboards; after review, each grid is split into an individual storyboard image for each shot, and each video is then generated separately. The video model still receives the individual storyboard image after splitting.

Image generation takes two steps:

1. **Generate**: produces only the grid image itself and leaves each shot's existing storyboard image unchanged. Review it in the episode page's **Storyboard grids** view; if you are not satisfied, regenerate it or upload your own grid image to replace it.
2. **Split into storyboard images**: once you are satisfied, click **Split into storyboard images** in the **Storyboard grids** view, or agree in the conversation to let the Agent split it. Splitting overwrites every storyboard image the multi-grid storyboard covers for shots still in the script (shots since removed from the script are skipped); the previous storyboard images stay in the version history and can be rolled back.

Multi-grid storyboards automatically use square 2×2 / 3×3 grids based on the number of shots. Each cell uses the same aspect ratio as the project video; when there are more shots, they are divided across multiple multi-grid storyboards according to the grid capacity. Denser 4×4 / 5×5 grids are available only when the image model's resolution tier is configured as 4K—the more cells a multi-grid storyboard contains, the lower the resolution of each cell, and dense grids at lower resolution tiers will degrade downstream video quality.

Groups are set by chapter breaks: turn on **Set as chapter break** in the shot details, and a new group starts at that shot. Adding, removing, and reordering shots on the timeline, as well as chapter breaks, work the same way in grid projects.

After the grouping or the order within a group changes, the old multi-grid storyboard no longer matches the new group, so the group shows as not generated and needs to be regenerated. Storyboard images already split from a multi-grid storyboard are not affected and remain usable.

When a few shots in a group are missing storyboard images, you can generate them one by one from the shot details instead of regenerating the whole group.

#### Advantages {#grid-storyboard-pros}

- Characters, scenes, and visual style are easier to keep consistent within the same multi-grid storyboard;
- Lets you review the composition and rhythm of a group of consecutive shots at once;
- Suitable for establishing a unified visual direction before generating videos shot by shot.

#### Limitations {#grid-storyboard-cons}

- Multi-grid storyboard layouts and splitting rules add complexity;
- Each cell may be less sharp;
- Not available for reference to video or Ad / Short Video projects.

#### Recommended For {#grid-storyboard-fit}

- Consecutive shots that contain the same characters, scenes, or props;
- Projects where cross-shot consistency matters more than the freedom of an individual storyboard;
- Reviewing composition, costumes, and overall visual style in groups;
- Long-form projects that need to reduce visual drift between batches.

### 4.3 Reference to Video {#reference-video-route}

Instead of using an ordinary storyboard as the sole input, the workflow directly provides reference images such as asset images of characters, scenes, props, or merchandise.

#### Advantages {#reference-video-pros}

- Makes more direct use of long-lived assets;
- Suits video models that support multiple reference images;
- Can eliminate the ordinary storyboard generation step;
- Helps anchor character or merchandise identity.

#### Limitations {#reference-video-cons}

- Not supported by every provider;
- Reference image count, type, and weighting limits vary;
- Requires better prompts and asset selection;
- Composition may be less controllable without an explicit storyboard.

#### Recommended For {#reference-video-fit}

- Models with mature reference-to-video capabilities;
- High-quality character and merchandise assets;
- Projects where identity consistency is the priority;
- Projects that want fewer intermediate storyboard steps.



## 5. Standard Production Stages {#production-stages}

Use these stages to plan review and production. In Narration or Drama, confirm the script plan before generating visuals. An Ad / Short Video project generates the formal script directly. Review that script and its product references before generation.

When generating a script plan for Narration or Drama, the model uses the duration tiers supported by the current video model, and ArcReel assigns the storyboard IDs. For reference-to-video plans, ArcReel converts full-width braces in the model output to ASCII braces so it can recognize dialogue and voice-over markers.

ArcReel saves a structurally valid first script plan and lists any blocking issues that must be fixed before confirmation in the generation result. You can save edits in Content Review and click **Confirm Script** (or **Replace Existing Script** when a formal script already exists) once every blocking issue is resolved. If a plan already exists, a regenerated plan must pass validation before it can replace it. After a failed regeneration, you can still edit an unconfirmed plan in Content Review. A confirmed plan stays read-only. Edit the formal script to make further changes.

While running, long-text tasks (episode planning, script planning, and prompt authoring) display their real-time phase (waiting for the model, receiving generated characters or thinking, or retrying) and elapsed time. If waiting exceeds 15 seconds, the workspace reminds you that long-text generation typically takes tens of seconds to a few minutes and you can switch to other pages while it runs. On the single-episode script planning start panel, when the episode source (including unsaved edits) exceeds 15,000 characters, ArcReel shows a non-blocking suggestion to split it with episode planning first while still letting you submit directly.

You can ask an agent to make targeted edits to an unconfirmed script plan. Both the built-in agent and external agents connected over MCP can read the current revision with `get_script_plan_content` and submit edits with `patch_script_plan`. The result includes the current issues that block confirmation. After content review, agents use `patch_episode_script` to edit the formal script.

### Stage 1: Project Goals {#stage-project-goal}

Define:

- Publishing platform;
- Aspect ratio;
- Target duration;
- Audience;
- Visual style;
- Budget limit;
- Whether narration is needed;
- Whether further editing in Jianying is needed.

The project overview and episode plans use the language set for the project. If you leave it unset, both use the language of the source text. The first overview also detects and saves that language. Any language you choose while the overview is being generated takes precedence.

### Stage 2: Content Structure {#stage-content-structure}

Confirm:

- The sequence of plot points or selling points;
- Episode boundaries;
- The purpose of each shot;
- Characters, scenes, and props that first appear in each episode, and how the AI proposes to handle them;
- Content that must not be rewritten.

When the AI plans the script for each episode, it compares the characters, scenes, and props in the episode with the names, aliases, and descriptions of registered assets. Unregistered assets are listed in the **New assets in this episode** section of the content review page, each with the AI's proposed handling and reason: register as new asset, merge into existing asset, register as derivative, or do not register. You can change any item before confirming. When you confirm, these assets are registered together with the final script. Aliases on asset cards help the AI recognize other names for the same asset.

Before confirming, you can edit every field of each shot on the content review page, including duration, character / scene / prop references, the chapter break point, source text, lines, and speakers. Reference-to-video shots have no reference lists or chapter break points; asset references are written as `@[name]` in the shot text.

- Pick the duration from the tiers of the current video model. A duration outside the tiers is marked in red with the reason, and you must pick another one before confirming.
- References can use registered assets, and new assets in this episode whose handling is not **do not register**.
- Pick a speaker from registered characters and new characters in this episode, or type another name, such as an extra who has no bound voice.

If the references still contain a name that is neither registered nor a new asset registered in this episode, the confirmation is rejected and the affected shots and names are listed. Add, remove, and reorder shots on the timeline after confirming.

### Stage 3: Asset Images {#stage-reference-assets}

Confirm:

- Main characters;
- Recurring costumes;
- Scenes;
- Key props;
- Merchandise;
- Style references.

You can upload a replacement style reference while analysis is in progress. Only the latest upload can update the reference image and style description. Both are saved when its analysis succeeds.

When a batch of asset sheets finishes, the project sends one summary notification. The summary counts any unavailable results separately. You can switch projects and return to receive the summary for a batch that was still running. After a browser refresh, the project shows tasks in progress again. Summaries for batches submitted before the refresh are no longer sent.

When you generate reference audio with TTS in the character details, you can play the voice sample and confirm to save it when it is ready. If the dialog says the sample is no longer available, generate a new one or close the dialog.

#### Character derivative sheets {#derivative-sheets}

A character's other persistent looks, such as a costume change or a transformation, are registered as derivatives and viewed and edited in the "Derivatives" block of the character details. A derivative sheet comes from one of two sources:

- **Generate**: the base sheet is edited according to the derivative's appearance change. A derivative sheet cannot be generated before the character has a base sheet. After the base sheet is regenerated, generated derivative sheets are marked as stale.
- **Upload**: choose "Upload derivative sheet" in the derivative's more actions menu to replace the current derivative sheet with a local image; no base sheet is needed. An uploaded sheet is treated as finished content: regenerating the base sheet or editing the base description or the appearance change never makes it stale.

Both generated and uploaded derivative sheets go into the version history, and you can switch between them at any time. After switching back to a generated version, staleness is judged again from the base sheet and the appearance change. The appearance change still applies after an upload: the character's appearance in storyboard and video prompts is the base description plus the appearance change.

When a generation or image edit task for a base sheet is queued or running, its derivative sheets must wait, and vice versa. Different derivatives can be generated and edited independently. You can generate and save voice samples and edit asset aliases while a sheet task is active. You can still work on sheets while a voice sample task is active. Wait for the sample task to finish before renaming, deleting, or merging the character.

#### Merge assets registered twice {#merge-assets}

When the same person, place, or object is registered as two assets (for example, "Old Wang" and "Wang Jianguo"), open the menu on one of the asset cards, choose **Merge into…**, and pick the asset of the same type to keep. Only characters, scenes, and props can be merged.

After the merge, references in every episode's script plan, final script, and prompt text point to the kept asset, and the merged asset's name and aliases become aliases of the kept asset. Derivatives of a merged character move to the kept character; a derivative with the same name as one the kept character already has (ignoring case) merges into the existing one, and its references point to the existing derivative. The kept asset's description, sheet, and other settings do not change.

For characters, you can also choose **Derivative**: the merged character becomes a derivative of the kept character, keeping its description, and the derivative sheet needs generating. If the kept character already has a derivative with the same name (ignoring case), no new one is created: the merge goes into the existing derivative, whose description and sheet do not change. Visual references point to that derivative, dialogue speakers change to the kept character, and the merged character's name is not recorded as an alias.

The merged asset's description, sheet and version history, voice settings, reference image, and reference audio are not merged into the kept asset. They move to the project trash and are kept for 30 days. Restoring them does not change references that were already rewritten to the kept asset back; see [Restoring after an asset merge](./files-and-trash.md#after-merge). Before you confirm, the dialog lists, per episode, how many references will be rewritten and how many storyboard images and videos will become stale. It also shows the merged asset's description so you can copy what you need into the kept asset.

#### Delete assets {#delete-assets}

Open the menu on an asset card and choose **Delete**. Before you confirm, the dialog checks references in every episode's script plan, final script, and prompt text:

- If the asset is referenced, the dialog says which episodes reference it and how many times. Deleting doesn't rewrite those references, so shots that reference the asset will be blocked at generation. To keep the references, choose **Merge instead…** to [merge it into another asset of the same type](#merge-assets). Products can't be merged, so they don't have this button.
- If nothing references the asset, the dialog only says the asset moves to the project trash.

The asset moves to the project trash together with its sheet, version history, and derivatives, and is kept for 30 days. During that time you can restore it from the project trash under **Project Settings → Project files**; see [File View and Project Trash](./files-and-trash.md#assets).

### Stage 4: Small Sample {#stage-sample-clips}

Start by producing:

- 1–2 characters;
- 2–4 storyboards;
- 1–2 video clips;
- A short narration segment.

Scale up batch production only after approving the sample.

### Stage 5: Batch Production {#stage-batch-production}

Before starting, confirm:

- Concurrency and RPM;
- Cost estimate;
- Provider quota;
- Failure retry strategy;
- Disk space.

#### Current, Stale, and Missing Artifacts {#artifact-currency}

ArcReel determines an artifact's state from the direct inputs used to generate it:

- **Current**: The formal artifact matches the current project, script, and selected version;
- **Stale**: The formal artifact still exists and can be previewed or exported, but a related input changed after it was generated;
- **Missing**: No usable formal artifact exists, so one must be generated;
- **Blocked**: A project reference or artifact record is damaged and must be repaired first. ArcReel will not treat it as missing and automatically pay to regenerate it.

By default, batch generation fills only missing items; both current and stale artifacts are preserved. After changing a prompt, character, narration, or another input, explicitly regenerate the affected shots if you want to refresh existing results. A same-named file in the project directory is not, by itself, a formal artifact. The project must retain either the artifact reference in its script or a verifiable version record.

In both Storyboard and Reference-to-Video modes, open **Versions** to switch between uploaded and generated videos. An uploaded version stays current when you change the prompt, as long as the video file is unchanged. After you switch back to a generated version, ArcReel checks its freshness against the inputs used to generate it.

### Stage 6: Quality Control and Export {#stage-qa-and-export}

Check:

- Character consistency;
- Scene continuity;
- Actions and eyelines;
- Narration synchronization;
- Subtitles;
- Clip order;
- Total duration;
- Final resolution;
- Whether the Jianying export can be opened.

## 6. Review Gates {#review-gates}

Reviewing the work earlier keeps the cost of revisions lower.

| Review Point | What to Do When It Fails | What Not to Do |
|---|---|---|
| Content review | Correct the episode plan, shot content, and handling of new assets | Continue generating all character images |
| Character assets | Redo the character design or description | Batch-generate storyboards with an incorrect character |
| Small storyboard sample | Correct composition and style | Generate the entire episode's videos immediately |
| Small video sample | Adjust the model, parameters, and action descriptions | Repeatedly test expensive models without a plan |
| Narration audition | Correct the voice, pace, and text | Generate every audio track at once |
| Final video preview | Adjust the order, duration, and transitions | Publish an unchecked version immediately |

## 7. Consistency Practices {#consistency-practices}

### Characters {#consistency-characters}

- Keep age, hairstyle, body type, and core costume descriptions fixed;
- Minimize unnecessary backgrounds in character assets;
- Give distinct identifying features to different main characters;
- Treat costume changes as explicit story states, not random prompt variations.

### Scenes {#consistency-scenes}

- Establish asset images for important scenes;
- Fix the spatial orientation and main decor;
- Avoid unnecessary changes in lighting and time of day within the same passage;
- Track where characters are positioned in the space.

### Props and Merchandise {#consistency-props}

- Create prop assets for story-critical items;
- Prefer real merchandise photos from multiple angles;
- Do not let the model invent important text, Logo details, or structures;
- When details drift, redo the affected shot first instead of concealing the problem with later shots.

## 8. Cost-Control Practices {#cost-control-practices}

- Start with low-cost samples, then move to high-quality batch production;
- Use high-quality models for character design and key cover images;
- Use more balanced models for ordinary storyboards;
- Confirm images before generating videos;
- Redo individual failed shots separately;
- Review the cost estimate before each batch;
- Do not submit an entire episode while the model configuration is uncertain;
- Save reusable character and scene assets.

## 9. Definition of Done {#definition-of-done}

An episode or short video is complete only when it meets at least the following conditions:

- The content structure has been confirmed;
- The main assets have been confirmed;
- Every shot has a clear purpose;
- Characters and merchandise have no obvious identity drift;
- Video clips transition cleanly;
- Narration and subtitles have been proofread;
- Actual costs have been reviewed;
- The final video or Jianying draft opens correctly;
- The project has been archived or backed up.
