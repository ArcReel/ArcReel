---
id: workflows
title: Workflows and Modes
sidebar_position: 2
---

# Workflows and Modes {#workflows}

ArcReel supports multiple content sources and video generation methods. This page helps you choose the right path before starting a project and define the review criteria for each stage.

ArcReel opens in the project lobby. You can skip the introduction and replay it later in **Settings → About**. Opening an existing project takes you back to the episode you last viewed on this device. Older bookmarks and review links in conversations still work, including timestamps on shots and timelines.

To try one shot, create a blank narration project in storyboard-to-video mode. Save the text under **Script → Episode source** in the first episode. Return to **Script** and add a shot manually or select **Generate script** to ask the project Agent.

Under **Shots**, enter and save the storyboard image prompt. Choose an image model and generate the storyboard image. Under **Edit**, build a timeline from the script. With storyboard images alone you can export an image archive, a storyboard PDF and an animatic MP4 without a video model.

## 1. Two Dimensions to Choose Separately {#two-dimensions}

Choose a **content mode** and a **generation method** when creating the project. The content mode determines the script structure. The method determines whether video starts from storyboard images or other references. Both choices are fixed after creation. Grids are an image-generation option within Storyboard to Video.

Projects based on source text also need a [content source](#content-sources). A Drama project can mark each source as a novel or screenplay.

### Mode Selection Table {#mode-selection-table}

| Goal | Content Mode | Generation Method |
|---|---|---|
| Novel recap or narration-led video | Narration/Commentary | Start with Storyboard to Video to check each frame |
| Continuous plot, character dialogue, or a complete screenplay | Drama | Choose Storyboard to Video to control the starting frame, or Reference to Video to send character and other asset sheets directly |
| Product demo or short video with a target duration | Ad | Choose based on which images the model accepts and test product fidelity with real source images |
| Design several shots in the same sequence together | Narration or Drama | Storyboard to Video, choosing Grid composite for a batch |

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

Ads can use original product photos directly for storyboard image generation.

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
    A["Source text or idea"] --> R["Register assets"]
    R --> B["Narration Segments"]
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
    A["Source text or idea"] --> B["Episode Planning"]
    B --> C["Register characters, looks, scenes and props"]
    C --> D["Write in batches and review the full script"]
    D --> E["Check asset sheets"]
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

### 3.3 Ad {#ad-mode}

#### Characteristics {#ad-traits}

- A clearly defined target duration;
- Shots organized around selling points, use cases, and calls to action;
- Merchandise fidelity and reference consistency take priority;
- Can generate voice-over copy, subtitles, and a Jianying draft, with dubbing completed after export.

#### Brief and Products {#ad-first-input}

An ad has one episode. You can enter a brief during creation and edit it later in **Script → Episode source**. Set the target duration in the wizard. Editing voiceover copy in the formal script leaves the brief intact.

#### Recommended Workflow {#ad-flow}

1. In **Script**, check the audience, selling points and call to action. Enter voiceover copy and products for each shot. For reference video, use `@[Product name]` in the shot script.
2. In **Project assets**, open a product to check its name, description and original photos. You can also select **Add product** and upload originals after creating the entry.
3. In **Storyboard**, check product fidelity. Shots that reference a product use its original photos directly for image generation, even without a product sheet.
4. In **Edit**, review pacing and total duration.

#### Review Focus {#ad-review}

- Whether the merchandise's shape, Logo, colors, and structure are accurate;
- Whether selling points are factually supported;
- Whether shots rely too heavily on the generation model to fill in merchandise details;
- Whether the opening quickly communicates the merchandise's value;
- Whether the ending has a clear call to action;
- Whether voice-over copy and subtitles comply with platform rules.

## 4. Generation methods {#video-production-routes}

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

### 4.2 Multi-grid Storyboard Images in Storyboard to Video {#grid-storyboard-route}

In Storyboard to Video, you can generate a composite for several shots in the same passage. Review the composite, split it into individual storyboard images, then generate each video from its own image.

Image generation takes two steps:

1. **Generate a composite**. In **Storyboard**, click **All shots**, then **Select**. Check the shots, choose **Grid composite**, and start generation. Existing storyboard images remain in use.
2. **Split the composite**. In the inspector for a shot in the group, click **Review and split composite**. Check the image and shot IDs before confirming. If the image has changed, the workbench stops the split. Reopen the composite and review the new image. You can also authorize the Agent to split it in the conversation. Splitting updates every shot in the group that remains in the script. Shots with existing storyboard images get a new version. You can restore earlier images from version history.

Multi-grid storyboards automatically use square 2×2 / 3×3 grids based on the number of shots. Each cell uses the same aspect ratio as the project video; when there are more shots, they are divided across multiple multi-grid storyboards according to the grid capacity. Denser 4×4 / 5×5 grids are available only when the image model's resolution tier is configured as 4K—the more cells a multi-grid storyboard contains, the lower the resolution of each cell, and dense grids at lower resolution tiers will degrade downstream video quality.

Automatic grouping starts a new group when the scene references change between consecutive shots. Shots without scene references can stay together. If adding the next shot would exceed the image model’s limit on unique reference images, ArcReel starts a new composite with that shot. If a shot exceeds the limit on its own, ArcReel flags it and continues generating the other shots. A manual selection can span scenes. ArcReel also groups shots by image model. Shots that inherit the project setting are grouped separately from shots with an explicit model, even if the two models currently match. Reordering shots preserves images already split from composites.

When a few shots in a group are missing storyboard images, you can generate them one by one from the inspector instead of regenerating the whole group.

#### Advantages {#grid-storyboard-pros}

- Characters, scenes, and visual style are easier to keep consistent within the same multi-grid storyboard;
- Lets you review the composition and rhythm of a group of consecutive shots at once;
- Suitable for establishing a unified visual direction before generating videos shot by shot.

#### Limitations {#grid-storyboard-cons}

- Multi-grid storyboard layouts and splitting rules add complexity;
- Each cell may be less sharp;
- Not available for reference to video or Ad projects.

#### Recommended For {#grid-storyboard-fit}

- Consecutive shots that contain the same characters, scenes, or props;
- Projects where cross-shot consistency matters more than the freedom of an individual storyboard;
- Reviewing composition, costumes, and overall visual style in groups;
- Long-form projects that need to reduce visual drift between batches.

### 4.3 Reference to Video {#reference-video-route}

Reference to Video skips storyboard images. Select a shot in **Storyboard** and edit its script directly in the inspector. Existing shot IDs such as `E1U4` stay the same.

1. Type `@` and use the arrow keys and Enter or the mouse to choose a character, look, scene, prop, or product. `@[Lin/Raincoat]` references a specific look. `@[Lin]:{Wait for me}` identifies the speaker only. A product without a sheet can use the original photos you uploaded. Select **View final prompt** to check the text and images that will go to the model.
2. Set the planned duration, keep the project default or select a video model for this shot, then save. You can keep typing during a save. Save again to include those edits. If another writer edited the same shot, review the latest script and decide whether to discard your draft or keep your changes on top of it.
3. Check the price estimate. If the script calls for 5 seconds and the model requires 8, you can accept 8 seconds for generation and billing while keeping 5 seconds in the script. You can also change the script to 8 seconds and save. Select **Generate video** to submit. Check the duration again after changing the model or script.

If the shot uses too many reference images, the message next to **Generate video** shows the model limit, the total image count and the names of the assets over the limit. Remove some `@[Name]` references, split the shot or choose a model with a higher limit.

If someone changes the script during generation, the new video may appear only in the version history. With no current video, click **View versions**. With a current video, click **Open viewer** to compare two versions side by side or open **Versions** to switch clips.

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

Adapt these stages to your project. You can create a blank script and write dialogue, action and prompts without a video model. Check supported durations and reference materials before generating video.

**Split with AI** opens a new conversation. Script requests use the current conversation if it belongs to this episode and is idle. Otherwise, ArcReel opens the most recent idle conversation for the episode or starts a new one.

Choose **Auxiliary text model** under **Providers and models** in **Default models**. Auto shows which model takes priority. To pick a model, filter by provider or Agent, search by name or ID, and save your selection. The model names conversations automatically. Only when all story overview fields are empty does ArcReel generate a synopsis after upload or show the generate button on the source page. You can edit each field at any time. These actions run without opening chat. Model calls may incur charges.

Open **Source & episodes** in the sidebar. Click where the episode ends and select **Create episode N up to here**, or choose **Split with AI** to ask the Agent to divide the remaining text by story arc. Each episode owns its own copy. Later changes to the full source leave those copies intact. After the final split, you can still read and search the full text or select **Import** to add more text.

If you have source text, save it in **Script** and select **Generate script**. Otherwise, describe the scene in chat. For an existing script, open **···** and select **Continue writing** or **Rewrite entire episode**.

### Refine the script in one conversation {#writing-passes}

Say where to stop. Try "Adapt the rainy confrontation into a 30-second scene. Keep the dialogue verbatim and show me the grid groups before generating any images." The project Agent checks shared assets and registers missing characters, looks, scenes and props. Registering descriptions does not submit image tasks. For a series, check the previous episode's last two or three shots. Before drafting independent episodes in parallel, establish shared assets in the main session.

The first pass saves complete beats in batches. A long exchange may include a question, a pause and a reaction. Preserve spoken lines verbatim, including the speaker of an off-screen line. Convey a thought once through action or narration. The second pass reviews the entire episode and revises the opening hook, variation in shot size and moments of strongest conflict. Check the changes in **Episode outline**.

Asset sheets define the stable appearance. Check camera position, eyelines, lighting and temporary changes in each shot, such as sleeves soaked in the previous shot. Time the performance, allowing at least enough time to speak the lines. When a reference-to-video model supports multiple cuts and multiple visual and audio references, you can stage a shot and reverse shot in one unit. Use `@[Character]{line}` for the speaker and a separate reference in the action to show the character on screen.

Ask the Agent to sample asset sheets, storyboard images and the final cut. It can check contact sheets and verify black frames, freezes and cuts against the footage. Local sessions with compatible models can also inspect media files directly. Enable [creative skills](./agent-engines.md#creative-skills) for a genre, adaptation technique or specific model.

### Check source text and revisions {#review-script-revisions}

If another window also changed the text, compare your draft with the latest version in **Episode source**. Copy anything you want to keep into the draft before replacing the latest text. Only the draft will remain. If you changed just the source type, you can keep the latest text.

In **Episode source**, press Cmd+F or Ctrl+F in the reader to search and use the arrows to move between matches. Select a passage to create a shot, replace the selection or send it to the Agent. Choose **Edit source** to change the text or source type. To import a file, drop it into the reader, confirm the import, review the draft and save.

After you create a shot from a selection or generate a script, click a shot ID beside the source to open that shot. Repeated passages keep their own links. Editing earlier text moves the links with their passages. Deleting an entire selection removes its link. If you edit or delete one of several identical paragraphs, check the shot links manually when the location of the change is unclear.

Select a shot ID beside a paragraph to open it in **Compare**. Select the paragraph number on the shot to return to the passage. **Compare** shows **Not linked yet** when a passage is missing. For repeated passages, only older shots without a saved source position show **Not linked yet**. You can send up to 500 characters to the Agent to split into shots. For a whole episode, use **Generate script** or **Continue writing**.

- Saved shots survive interruptions. Check the latest source and script, then select **Continue writing** to ask the Agent to fill gaps.
- Rewriting replaces the episode's shots and counts as an overwrite. Check the impact and session permissions first.
- Check the revision history before undoing changes. Later edits to the same shot may cause a conflict.

Embedded Agents and external MCP clients read the remaining source with `read_source_window` and pass the window revision and absolute file offsets to `cut_episodes`. To write a script, read `get_episode_source` and `get_episode_script`, then pass the script revision as `base_revision` to `patch_episode_script`. Use `append` for batches of new shots. Submit `replace` on its own for an authorized rewrite. On a conflict, reread the latest script and review concurrent edits first.

In Studio’s Script stage, choose **Write the first shot** or select a passage from the episode text. Edit text, visuals, camera directions and dialogue directly in each card. Save or discard changes before editing another shot. Select a rhythm bar in **Episode outline** to focus a shot, or an asset name to open its sheet. Leave the duration blank or start with the speech estimate and adjust it to the action. If a line runs long, extend the shot to the shortest supported duration that fits or split it in two. Without a model, you can use the estimated duration. If a model doesn’t support a saved duration, choose the nearest available duration or split the shot.

Moving a shot preserves its ID. New shots and shots retrieved from trash receive fresh IDs. Adding characters or locations registers new names and preserves existing descriptions.

Open **Revision history** from the toolbar and select a version in the left timeline. The right pane compares it with the previous version by default. Choose **Compare with latest** or pick another baseline. Before restoring an older version, compare it with the latest script and confirm the replacement. Undo affects only the shots changed in the selected revision. Restore replaces the entire episode script. Both create a new revision. If another writer changed the same shot or used the same insertion point, Studio keeps your draft. Check the latest script before deciding whether to keep your edits.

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

When you ask the Agent to write a story overview or plan episodes, specify the language to use in the conversation.

### Stage 2: Content Structure {#stage-content-structure}

Confirm:

- The sequence of plot points or selling points;
- Episode boundaries;
- The purpose of each shot;
- Characters, scenes and props that first appear in each episode,
- Content that must not be rewritten.

Check references and speakers against registered assets. In reference-to-video projects, write asset references as `@[name]` in the shot script.

### Stage 3: Asset sheets {#stage-reference-assets}

In **Project assets**, you can create characters, scenes, props and ad products before adding an episode. The default is **All episodes**. Filter by type, name or sheet status. Select an episode to show its assets first. Other cards show **Not in this episode**. Episode numbers follow broadcast order, so you can distinguish episodes with the same title.

The sidebar and progress ring show how many base assets have usable sheets out of the total. Stale sheets still count as usable. Episode batches include character looks separately. Hover over a pending card and choose **Generate Asset Sheet** to review the estimate and confirm.

On desktop, the inspector shows the first card by default. Select another card to edit its description, generate a sheet or upload one. Select a thumbnail to preview and switch versions. Under **Appearances**, select a shot to open it in Storyboarding. Use the return button to go back to the asset. On narrow screens, selecting a card opens the inspector. You can reopen it from the top bar after closing it.

Select an episode and choose **Fill missing sheets for this episode** to see missing sheets referenced by its script. Each row lists the shot IDs and an estimate when available. To include missing sheets across the project, select **All episodes** and choose **Fill missing project sheets**.

The estimate excludes sheets that already have an image or have a generation or image edit in progress. If an edit starts while you review the estimate, submission skips the affected sheets and proceeds with the rest. Clear any rows you want to leave out. Clearing a missing base sheet also clears the looks that depend on it. Check the selection and price, then submit. The receipt shows which tasks started and which sheets were already available or in progress.

If a generated sheet says **Description changed**, you can still use it for video. To keep it, save the description, select **Keep existing sheet**, and check the image and text together. Confirming costs nothing and leaves the image and version intact. When you switch back to that version, the workbench remembers the description you accepted for it. Other versions keep their own records. Changes to the project style or reference images can still make the sheet stale. Older versions without a record of the original inputs may lack this option.

Open **Project settings → Style → Custom style**, describe the palette, lighting, and textures you want, then click **Save**. You can also upload a reference image or choose one from the library. Replacing or removing the image keeps your text. Saving a preset template clears both the custom description and the image.

If you have an auxiliary model that supports images, save the reference image and click **Extract style from image**. The result fills an empty description. If you already have text, preview the result and choose **Replace**, **Append**, or **Cancel**. You can keep editing before clicking **Save** to apply the description.

When you generate reference audio with TTS in the character details, you can play the voice sample and confirm to save it when it is ready. If the dialog says the sample is no longer available, generate a new one or close the dialog.

#### Character derivative sheets {#derivative-sheets}

A character's other persistent looks, such as a costume change or a transformation, are registered as derivatives and viewed and edited in the "Derivatives" block of the character details. A derivative sheet comes from one of two sources:

- **Generate**: the base sheet is edited according to the derivative's appearance change. A derivative sheet cannot be generated before the character has a base sheet. After the base sheet is regenerated, generated derivative sheets are marked as stale.
- **Upload**: choose "Upload derivative sheet" in the derivative's more actions menu to replace the current derivative sheet with a local image; no base sheet is needed. An uploaded sheet is treated as finished content: regenerating the base sheet or editing the base description or the appearance change never makes it stale.

Both generated and uploaded derivative sheets go into the version history, and you can switch between them at any time. After switching back to a generated version, staleness is judged again from the base sheet and the appearance change. The appearance change still applies after an upload: the character's appearance in storyboard and video prompts is the base description plus the appearance change.

When a generation or image edit task for a base sheet is queued or running, its derivative sheets must wait, and vice versa. Different derivatives can be generated and edited independently. You can generate and save voice samples and edit asset aliases while a sheet task is active. You can still work on sheets while a voice sample task is active. Wait for the sample task to finish before renaming, deleting, or merging the character.

#### Merge assets registered twice {#merge-assets}

When the same person, place, or object is registered as two assets (for example, "Old Wang" and "Wang Jianguo"), open the menu in the details of one of the assets, choose **Merge into…**, and pick the asset of the same type to keep. Only characters, scenes, and props can be merged.

After the merge, references in every episode's final script, and prompt text point to the kept asset, and the merged asset's name and aliases become aliases of the kept asset. Derivatives of a merged character move to the kept character; a derivative with the same name as one the kept character already has (ignoring case) merges into the existing one, and its references point to the existing derivative. The kept asset's description, sheet, and other settings do not change.

For characters, you can also choose **Derivative**: the merged character becomes a derivative of the kept character, keeping its description, and the derivative sheet needs generating. If the kept character already has a derivative with the same name (ignoring case), no new one is created: the merge goes into the existing derivative, whose description and sheet do not change. Visual references point to that derivative, dialogue speakers change to the kept character, and the merged character's name is not recorded as an alias.

The merged asset's description, sheet and version history, voice settings, reference image, and reference audio are not merged into the kept asset. They move to the project trash and are kept for 30 days. Restoring them does not change references that were already rewritten to the kept asset back; see [Restoring after an asset merge](./files-and-trash.md#after-merge). Before you confirm, the dialog lists, per episode, how many references will be rewritten and how many storyboard images and videos will become stale. It also shows the merged asset's description so you can copy what you need into the kept asset.

#### Delete assets {#delete-assets}

Open the menu in the asset details and choose **Delete**. Before you confirm, the dialog checks references in every episode's final script, and prompt text:

- If the asset is referenced, the dialog says which episodes reference it and how many times. Deleting doesn't rewrite those references, so shots that reference the asset will be blocked at generation. To keep the references, choose **Merge instead…** to [merge it into another asset of the same type](#merge-assets). Products can't be merged, so they don't have this button.
- If nothing references the asset, the dialog only says the asset moves to the project trash.

The asset moves to the project trash together with its sheet, version history, and derivatives, and is kept for 30 days. During that time you can restore it from the project trash under **Project Settings → Files & backup**; see [File View and Project Trash](./files-and-trash.md#assets).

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

#### Browse and Batch-Generate in Storyboard {#browse-and-batch-shots}

The filmstrip at the bottom of **Storyboard** lists the episode's shots in script order. Click the shot count to search by ID or text, filter for shots that need attention, or change thumbnail size. Click **+** to insert a shot before or after the selected shot. When no filter is active, drag the handle to reorder shots.

Select a shot and review its prompt and asset references in the **Storyboard** card. Adjust the video prompt, duration, and dialogue in **Video**. Expand **Script & source** to edit the text. Reference-to-video projects show only the video card. Each card shows its active model, project parameters, estimate, and generate action at the bottom of the card. It uses the project model by default, and you can override it for this shot; if no model is configured, click **Set up** at the bottom of that card. When you have unsaved edits, save or discard them from the inspector footer before generating. If you switch shots or leave with unsaved changes, the workbench asks whether to save or discard them.

When a shot has both a storyboard image and a video, click **Side by side** below the stage to check the first frame while playing the video. If you switch to a shot with only one of the two, the stage shows the available image or video.

If **Prompt changed** appears in the storyboard card after you save, click **Review changes** to compare the original and current prompts alongside the image. **Keep current image** is available only when the prompt is the sole verified difference. This costs nothing and the choice stays with that version when you switch away and back. Changes to references or style still need review.

Click **Open viewer** or press Space and use the arrow keys to browse the episode. Scroll to zoom around the pointer, or double-click to zoom in and out. Click the version number to switch versions. With two or more images you can compare them side by side or drag the divider across the image. Compare videos side by side or step through a single clip in 1/24-second increments. If the storyboard image changes while a video is being generated, the resulting clip may be saved without being selected. Switch to **Video** on the stage and click **View versions** to preview it.

Click **All shots** or press `G` or `Alt+G` to open the episode grid. Click **Select** before checking multiple shots. A batch can **Fill missing** or **Regenerate**, and storyboard images can be generated one by one or as a **Grid composite**. The list shows how many shots are new, regenerated, and skipped, with reasons. For grid composites, it also shows the number of calls after excluding skipped shots. Each composite counts as one call in the estimate. Only eligible shots on this list are submitted. If a skipped shot becomes available later, the workbench refreshes the estimate; review the updated list before clicking generate again. If you exit selection before the response arrives, check workspace notifications for the receipt for each shot.

**Hand off to Agent** writes only the executable shots into the Agent draft, lists skipped shots with their reasons, and never sends the draft automatically. Shots with unsaved edits are skipped. When filling missing images one by one, check for a pending composite first. Splitting it can save the cost of generating those shots again. If you delete a shot from the composite, the original image remains in the project history but can no longer be split. Select the remaining shots for a new estimate.

When the current shot is outside the filter results, the inspector is read-only. Choose **Go to first result**, or **Keep editing** to clear the filter.

When an Agent, a background task, an external MCP client, or another window changes a shot or asset on screen, its border pulses twice over about three seconds. With reduced motion enabled, the border stays highlighted briefly. Dots on the filmstrip, episode list, or stage tabs indicate off-screen changes. Saving in the current window refreshes the content without a highlight. You still receive a batch notification when a grid composite requested in this window is ready.

If you leave Project assets and switch episodes during an import from the asset library, the notification still lists the assets you imported. If the asset list fails to refresh, reload the page to see the changes. If you switch projects while importing assets or submitting a batch, choose **View** in the result notification to return to the original project. The workbench asks what to do with any unsaved edits before you leave.

Workspace Notifications shows one result when a generation batch ends. Two submissions each get a result even if they share a task. Choose **View** to open the affected item, then **Back to where I was** to restore your position, filters, and checked items. A completed video may be available only in version history. Grid images still need review and splitting.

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
| Script check | Fix episode boundaries, storyboard content and references | Generate all character images |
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
