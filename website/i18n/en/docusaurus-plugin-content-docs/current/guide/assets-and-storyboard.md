---
id: assets-and-storyboard
title: Assets and storyboard production
description: Manage character looks and scene variants, merge or delete assets, generate single or grid storyboards, bridge continuous long shots, or render reference videos, and track artifact currency.
sidebar_position: 3
---

# Assets and storyboard production {#assets-and-storyboard}

This guide covers hands-on production in **Project assets** and **Storyboard**, including reference sheets, character looks, scene variants, asset merging and deletion, grid storyboards, reference-to-video, batch queues, and artifact currency rules. If you are still choosing a workflow, read [Workflows and modes](./workflows.md) first.

## Manage project assets and sheets {#manage-project-assets}

Open **Project assets** in the left sidebar to create and manage characters, scenes, props, and ad products. You can add assets before creating episodes.

- **Filter and fill missing sheets.** Filter cards by type, name, or status. When you select an episode, referenced assets appear first and unused cards show **Not in this episode**. Click **Fill missing sheets for this episode** or switch to **All episodes** and click **Fill missing project sheets** to review counts and estimates before batch submitting. Items that already have a sheet, are generating, or are locked by image editing are skipped automatically.
- **Upload and switch versions.** Click **Upload Asset Sheet** in the inspector to replace a sheet with finished artwork. Click version thumbnails to preview and restore past versions. Click any shot ID under **Appearances** to jump to that shot, then click **Back to where I was** to return.
- **Remove a reference image.** Click × in the top right of a character or product reference thumbnail. Other product photos, generated sheets, and files in **Materials** stay intact.
- **Review description edits.** When **Description changed** appears below a sheet, look, or variant, click **Review changes** to compare the original description with the saved one. The comparison excludes unsaved edits. If the image still fits, save your edits and click **Keep existing image** at no cost. You can also keep the image after style or reference changes.
- **Custom visual style.** Under **Project settings**, **Style**, choose **Preset templates** or write a **Custom style** description with an optional reference image. With a vision-capable **Auxiliary text model** configured, click **Extract style from image** to draft the description from the reference image.
- **Save one image or clip.** Choose **Save to global materials** to reuse it across projects. Saving leaves the current version and **My materials** unchanged. The global copy remains available after you delete the source project.
  - **Asset sheets.** Select an asset, character look, or scene variant and open **Save** below the preview in the right inspector. To keep the copy in this project only, choose **Save to project materials**.
  - **Shots.** Select a shot and open **Shot actions** (···) in the inspector header. Choose the entry for the storyboard, end frame, grid awaiting a split, or shot video.
  - **Past versions.** Expand the version history for the sheet or shot and choose **Save to global materials** on the version you want. For a past sheet, click its thumbnail first to preview it.
  - **From project.** Open **Materials → From project** and use the menu on the image or video card.
- **Cross-project reuse and sandbox generation.** Choose **Add to Library** to copy an asset's sheet, description, and looks or variants into the **Global asset library**, then use **Import from library** in another project. To experiment with prompts outside a shot, open **Materials** to generate candidate images or clips, then click **Use as reference** or **Apply to** a shot.

### Character looks {#character-looks}

The primary character sheet is a 3:4 full-length front view and is enough to start storyboarding. When shots need a close-up, side, or back angle, select the base look or another look, open the optional **Reference views** section, click **Generate views**, choose the angles you want, and confirm the estimate. A 4K model generates one grid when creating multiple views and splits out the requested angles while keeping the original sheet; selecting a single angle or using other models generates per view. When a decision model is configured, ArcReel scores each generated view against the front primary sheet so you can spot and regenerate weak angles individually, or upload, edit, and switch versions from each view card's version popover. Check for stale views after replacing the primary sheet. Adding a character to the library includes these views.

In **Shots**, open the menu next to a character name to choose reference views for that shot. The default is the front view alone. Click a thumbnail to switch to one view. Click **+** on another thumbnail to add a second view, such as the back view for a turn. Save your changes. Both storyboard and reference-to-video shots use the selected views. Each image counts toward the model’s reference limit. A missing view falls back to the front, and duplicate images count only once. Click **Open asset** to add missing views.

Manage alternate outfits or forms under **Character looks** inside a character's details. Reference a look in scripts and reference-to-video text as `@[character/look]`.

- **Generate a look sheet.** Generated from the base look's sheet using the **Look description** text. The base look must have a sheet first, and regenerating the base sheet marks generated look sheets stale.
- **Upload a look sheet.** Choose **Upload look sheet** from the look menu. Uploaded sheets do not require a base sheet and do not go stale when you edit descriptions or regenerate the base sheet. The look description still combines with the base description in shot prompts.

Tasks for a character's base sheet and look sheets serialize on that character. Wait for an active generation or image edit to finish before starting another conflicting sheet task.

### Scene variants {#scene-variants}

When one scene needs another camera angle, a corner of the room, or different light for time of day or weather, open the scene's details, click **Add variant** under **Scene variants**, and fill in **Variant name** and **Variant description**. In **Variant description**, describe the camera angle, framing, lighting, or time of day for the same physical scene, such as "Reverse angle looking from behind the counter toward the door, slight high angle"; unmentioned architecture and art style follow the base scene. Reference a variant in scripts and reference-to-video text as `@[scene/variant]`, such as `@[Living Room/Reverse Angle]` or `@[Living Room/Night]`. To rename a variant, select it and click the **Rename variant** button next to the variant menu.

- **Generate a variant sheet.** Click **Generate variant sheet** to edit the base scene sheet using the **Variant description** text. The project style is not added to this prompt because the base sheet already carries it, and the sheet shows no people. The base scene must have a sheet first, and regenerating the base sheet marks generated variant sheets stale.
- **Upload a variant sheet.** Choose **Upload variant sheet** from the variant menu. Uploaded sheets do not require a base scene sheet and do not go stale when you edit descriptions or regenerate the base scene sheet.

Tasks for a scene's base sheet and variant sheets are mutually exclusive, while different variants of the same scene do not block each other. In batch fills, a variant waits until its scene's sheet is ready before it is submitted.

### Merge duplicate assets {#merge-assets}

When the same person, location, or prop is registered twice, open the duplicate's menu, choose **Merge into…**, and select the asset to keep. Products cannot be merged.

Characters support two **Merge as** modes:

- **Merge into base look.** The merged asset's name and aliases become aliases of the kept asset. Script and prompt references rewrite to the kept asset, and looks move under the kept character (same-named looks fold together case-insensitively). The kept asset's description and sheet stay unchanged.
- **Merge as look.** The merged character becomes a look of the kept character using its description, with its sheet awaiting generation (or folds into an existing same-named look). Visual references point to the look, dialogue speakers move to the kept character, and the merged name is not added as an alias.

Scenes also support two **Merge as** modes:

- **Merge into base scene.** The merged scene's name and aliases become aliases of the kept scene. Script and prompt references rewrite to the kept scene, and variants move under the kept scene (same-named variants fold together case-insensitively). The kept scene's description and sheet stay unchanged.
- **Merge as variant.** The merged scene becomes a variant of the kept scene using its description, with its sheet awaiting generation (or folds into an existing same-named variant). References to the merged base scene point to this variant, the merged name is not added as an alias, and any existing variants under the merged scene also move under the kept scene (same-named variants fold case-insensitively).

Before confirming, the dialog lists rewritten references per episode and counts of storyboard images and videos that will become stale. Discarded descriptions, sheets, version history, voice settings, and reference audio move to project trash for 30 days. See [Files view and project trash](./files-and-trash.md).

### Delete assets {#delete-assets}

Choose **Delete** in the asset menu. ArcReel checks script and prompt references before confirming:

- If references exist, the dialog lists affected episodes and counts. Deleting does not rewrite references and blocks generation on those shots. Click **Merge instead…** to keep references intact (unavailable for products).
- Deleted assets move to **Project trash** with their sheets, version history, and all looks or variants for 30 days.

## Storyboard and video generation {#storyboard-and-video}

In an episode's **Storyboard** stage, the bottom **Filmstrip** lists shots in script order and supports drag reordering when no filter is active. Each shot keeps a stable ID, using `E1S01` in storyboard-to-video projects and `E1U1` in reference-to-video projects. Reordering never changes shot IDs, deleted IDs are never reused, and you can cite IDs directly in Agent chat.

### Single-shot storyboards and video {#single-shot-generation}

In the script or the **Image prompt** field, type `@` and select an asset (or type/paste `@[name]`) to add it to **References** above. Removing the last `@` mention in the prompt or clicking **×** on a reference card removes the other side too, matching Reference-to-Video. Assets added manually without a prompt mention, continuity shots, and temporary materials stay in **References** independently while you edit the text. If an older script contains an unattached `@[name]`, the pill turns amber with one-click **Add to references** or **Convert to plain text**. Red means the project has no matching asset. Check the spelling.

In the Inspector, click **View final prompt** to compare the text and numbered thumbnails the model will receive. If you have unsaved edits, click **Save and view final prompt**. Product sheets and originals come first, followed by characters, scenes, props, saved supplementary images, the continuity image, and temporary materials. Images pointing to the same file count once. Missing images and text-only products take no numbered slots.

1. Select a shot and check prompts, references, duration, and model in the **Inspector**. Under **References**, click **Add → Assets** to search for and select one or more assets. Shots follow project defaults unless you override the model per shot. Save changes before generating.
2. Click **Generate storyboard image**, click **Pick storyboard** to reuse an existing image, or drag an image into the frame. For temporary framing guides, go to **References → Add → Materials** and select one or more images. The list clears when you switch shots.
3. Once approved, click **Generate video**. When the selected video model supports end frames, use **Pick end frame** to set the ending image. Requests with an end frame are rejected if the model does not support them. When the model supports draft videos, the inspector shows a **Draft / Final** output switch (defaulting to **Final** and remembering your last choice) so you can preview motion at lower cost before rendering HD.
4. When a shot's active video is a draft, the stage, version history, and inspector show the draft resolution and remaining validity window; the inspector keeps prompts, duration, and end frame visible while offering **Upgrade to final / Generate draft / Generate final** (models with multiple HD tiers let you choose `1080p` or `4K`). Upgrading creates a new final version while keeping the draft in version history. If a draft expires or its model or account changes, the UI explains why and guides you to regenerate.
5. Click **Open viewer** or press Space to browse the episode with arrow keys and compare versions in **Side by side** or **Slider** mode. When a shot has both a storyboard and a video, click **Side by side** below the stage to compare the opening frame against playback.
6. When **Prompt changed** appears above the storyboard prompt, click **Review changes** to compare the original prompt with the saved one. If the image still fits, save your edits and click **Keep existing image** at no cost.

### Grid storyboards and splitting {#grid-storyboards}

In non-ad storyboard-to-video projects, you can draw consecutive shots on one composite grid image to keep style and framing aligned, then split the grid into individual frames:

1. Click **All shots** (`G` or `Alt+G`), click **Select**, and check the target shots.
2. Set **Image method** to **Grid**, review the estimated call count (each composite counts as 1 call), and submit. Existing storyboard images remain active until you split.
3. When the stage shows the composite, a white outline marks the current shot. Click **Enlarge for review** to see the full image. If the stage shows an existing storyboard image, a video, or the episode grid, click **Review and split composite** in the inspector to open the latest unsplit composite. You can switch versions at the top of the dialog. If you removed shots from the script, their IDs appear below the image.
4. Click **Split and apply to N shots** to update all shots still in the script. If ArcReel detects every interior divider, it crops out the divider bands and any outer border it detects. Otherwise, it splits the composite into equal cells and trims a narrow margin from each edge of every cell. ArcReel keeps previous storyboard versions. To reject the entire composite, click **Discard** to move it and its versions to Project Trash.
5. To fix an individual shot, split the composite first. Click **Edit image** next to the storyboard heading, describe the change, and submit. Changing only a video prompt leaves the composite and its storyboard images current.

Grids automatically size to `2×2` or `3×3` matching the project aspect ratio, splitting larger selections across multiple composites. Denser `4×4` and `5×5` grids unlock only when the image model's resolution tier is set to `4K` so per-cell detail stays high enough for video generation.

Auto-grouping starts a new composite whenever the referenced scene changes, the image model differs (including project-default versus per-shot overrides), or deduplicated reference images would exceed the model limit. Manual selection allows grouping across scenes.

### Reference to video {#reference-to-video}

Reference-to-video projects skip storyboard images and edit shot text directly in the **Storyboard** inspector:

1. Type `@` to insert characters, looks (such as `@[Lin/Raincoat]`), scenes, variants (such as `@[Living Room/Night]`), props, or products as visual reference pills; highlight spoken lines or use the dialogue button to mark inline character speech with a speaker badge, and enter post-production narrator voice-over in the separate **Voice-over** field. Ad products without sheets automatically use their uploaded original photos. Click **Save and view final prompt** to verify the exact text and images sent to the model.
2. Set the shot duration and save. If the model does not offer your planned duration (for example, a 5 s script on an 8 s tier), confirm generating and billing at the model tier while keeping the script duration, or adjust the script duration.
3. If referenced images exceed the model cap, the inspector displays the limit and overflowing asset names. Reduce `@` mentions, split the shot, or switch to a model with a higher limit before clicking **Generate video**.
4. If the shot text changes while video generation is running, the new clip saves to version history instead of replacing the selected clip. Click **View versions** to preview or switch.

### Long shots and continuous transitions {#long-shots}

Each shot's video duration is limited to the duration tiers supported by its video model. If you only need one longer clip, override the video model for that shot in the right-hand **Inspector** and choose a configured model with longer duration tiers. When a continuous take exceeds the model's maximum supported duration or needs controlled multi-beat camera movement, split it into consecutive shots and connect them.

In the script, keep consecutive shots in the same scene or [scene variant](#scene-variants) and the same [character look](#character-looks). Match the ending action, framing, and lighting of each shot to the opening state of the next shot.

**Storyboard to Video.** Connect consecutive shots with first and last frames:

1. **Keep shots consistent.** Under **References**, click **Previous** to use the preceding shot in this episode’s script, or choose **Add → Shots** to pick a shot from any episode in the project. Check the shot ID on the **Continuity** chip, then save. Reordering shots keeps the same reference. Click the chip to replace the shot or × beside its ID to clear it, then save your changes. The Agent can also set or clear `shot_reference` with `patch_episode_script`. The image counts toward the model’s reference limit. The prompt asks the model to preserve lighting, tone, wardrobe, makeup, props, and spatial relationships while following the current shot’s framing and camera angle.
   For batches, select **One by one** and include any referenced shots in this episode that still need images. ArcReel generates those first and passes their new images to dependent shots. If a shot fails, dependent shots are skipped with an explanation. Generate images in other episodes separately before referencing them. ArcReel never starts another episode automatically. You cannot save a circular reference. If the referenced shot is deleted, replace or clear the reference.
2. **Use the next shot's storyboard as an end frame.** Switch back to the previous shot and save any edits first. In the video card, click **Pick end frame**, switch to **From project**, and select the next shot's storyboard image. You can also pick from materials or upload an image. The video model and tier must support end frames. After adding an end frame, check the duration selector again because some models narrow supported durations with an end frame or cannot combine an end frame with character reference audio.
3. **Re-pick the end frame if the next storyboard changes.** **Pick end frame** saves an independent image snapshot on the current shot and does not sync when the source storyboard is regenerated. If you regenerate the next shot's storyboard image later, return to the previous shot and pick the updated image again. The picker accepts image files only and does not extract frames directly from generated videos.
4. **Trim cut points in Edit.** After generating the clips, open [Edit](./editing-and-export.md#trim-ending), inspect each boundary, drag the clip edges to remove static frames at the handoff, and keep the transition set to **Hard cut**.

In the workbench Storyboard to Video workflow, video generation sends only the shot's storyboard image as the first frame and any selected end frame by default, without automatically attaching character or scene reference sheets. If you need the video model itself to receive multiple asset sheets during motion, choose **Reference to Video** when creating the project.

**Reference to Video.** Reference-to-video projects have no storyboard images and no **Pick end frame** control. Single-shot length depends on the video model's supported duration tiers, and you can override the video model per shot. For longer continuous sequences, split the action into consecutive shots that reference the same `@[character/look]` and `@[scene/variant]` assets, then tighten the cuts in **Edit**.

## Batch queues, checks, and recovery {#batch-and-recovery}

- **Batch runs.** In **All shots**, click **Select**, pick shots, and choose **Fill missing** or **Regenerate**. Use the **Draft videos** filter to focus on shots that still hold drafts. When the model supports drafts, the batch bar lets you generate drafts in bulk and provides an **Upgrade drafts** action that groups skipped shots by reason, shows the estimated cost on the submit button, and offers a one-click shortcut to regenerate expired drafts as finals. If selected shots already have an unsplit composite, ArcReel reminds you to split it first to avoid paying for single-shot images. **Hand off to Agent** drafts the executable shots and lists reasons for skipped shots without sending the draft. Shots with unsaved edits are skipped.
- **Gap checks.** Click **Next step** in the top bar to open **Pending items** grouped by stage. Click any item to jump straight to it, then click **Back to where I was** to restore your previous view, filters, and selection.
- **Queue control and recovery.** Open **Tasks** in the sidebar to inspect queued, running, and failed jobs. Only queued tasks can be cancelled with **Cancel task** or **Cancel all**; running tasks complete so spend is not wasted. When a video finishes upstream but fails to download, click **Retry download** to fetch the result with no new submission or charge.

### Review media evaluations {#media-evaluation}

With a [decision model](./providers.md#decision-model) enabled, ArcReel releases the generation slot when it saves the output and evaluates supported images and videos in the background. Each version gets a score out of 100, such as **92/100**. Use it as a guide to visual quality and how well the result matches the saved generation requirements, reference images, and expected dialogue. You can still use the saved version if evaluation fails.

In **Project assets**, check scores for asset images, character looks, and scene variants. On the Storyboard stage, switch between **Storyboard** and **Video** to see their scores or choose **Side by side** to see both. To compare versions, open **Version history** and click **Compare in viewer**. The material library preview also shows available scores for individual items and side-by-side comparisons.

When a group has several candidates with comparable scores, ArcReel marks a suitable choice **Auto-picked**. It prioritizes confidence, then score. If all eligible candidates have low confidence and similar scores, the original selection stays active. Switching versions or clicking **Keep existing image** during generation or evaluation takes priority.

Review low scores and key shots first. Ask the Agent to compare candidates on a specific detail, such as whether the character hands the key to her sister before opening the door. Listen to the original audio to verify dialogue. Contact sheets show only the visuals.

## Artifact currency rules {#artifact-currency}

ArcReel checks the inputs used when you generated or last accepted the output. If an asset sheet or storyboard still fits, save your edits and click **Keep existing image** in the banner to accept all current inputs. This costs nothing and creates no new version. The choice stays with that version when you switch away and back. ArcReel checks other versions independently.

| Status | Meaning | Touched by default Fill missing |
|---|---|---|
| Current | Matches the current script, prompt, style, and upstream media | Kept unchanged |
| Stale | Usable for preview and export, but inputs changed since generation or acceptance | Kept unchanged (use **Regenerate** to refresh) |
| Missing | No usable official artifact exists | Generated |
| Blocked | Broken reference or record requiring manual repair | Skipped, never auto-billed |

Manually uploaded sheets, storyboards, and videos track file content rather than prompt inputs, so editing prompts does not make them stale. Switching back to an AI-generated version re-evaluates the inputs used to generate it or last accepted for it.

## Limits at a glance {#limits-at-a-glance}

| Item | Rule or limit |
|---|---|
| Grid sizes | `2×2` and `3×3` by default; `4×4` and `5×5` require image model `4K` tier |
| Grid availability | Non-ad storyboard-to-video projects only |
| Shot ID format | `E1S01` for storyboard-to-video, `E1U1` for reference-to-video; stable on reorder, never reused after delete |
| Asset merge support | Characters, scenes, and props only; products cannot be merged |
| Reference image overflow | Blocks submission and lists overflowing assets |
| Product reference fallback | Uses uploaded product originals directly when no sheet exists |
| Trash retention | 30 days in project trash |
