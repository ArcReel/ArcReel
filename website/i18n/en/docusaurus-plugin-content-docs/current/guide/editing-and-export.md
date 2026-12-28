---
id: editing-and-export
title: Editing, voiceover, and export
description: Assemble multi-track timelines, configure voiceover, subtitles, and background music, and export preview MP4s, final cuts, or Jianying drafts.
sidebar_position: 4
---

# Editing, voiceover, and export {#editing-and-export}

This guide covers assembling timelines in the **Edit** stage, configuring voiceover, proofing subtitles, adding background music, and exporting deliverables.

## Assemble and edit a timeline {#assemble-and-edit-timeline}

Switch to **Edit** in the episode top bar. Each episode supports multiple named timelines. Switch cuts from the dropdown, click **+** or **Build edit timeline from script** to create another cut, or ask the Agent to assemble one.

Initial assembly uses each shot's measured video duration when available, falls back to script duration for storyboard stills, and estimates duration from speech rate when untimed. Reordering shots in **Storyboard** later does not alter an existing timeline, newly added shots appear in the media bin, and deleted shots stay in place as **Shot deleted** gaps keeping their duration.

The timeline has four tracks (**Video**, **Narration**, **Subtitles**, and **Music**):

- **Insert and trim.** Drag shots from the media bin or click **+** to insert after the selected clip (or at the end if none is selected). Drag clips to reorder or drag their edges to trim in and out points. Toggle snapping in the toolbar, or hold `Alt` while dragging to disable snapping temporarily.
- **Split and delete.** Move the playhead inside a clip and press `S` or click **Split**. Select a clip and press `Delete` to remove it. Undo and redo append new revisions to the active timeline.
- **Volume, hold, and transitions.** Use the **Inspector** to adjust source audio volume, end **Hold** duration, and the **Transition** to the next clip. Selectable transitions for new cuts are **Hard cut**, **Dissolve**, **Fade through black**, and **Fade through white**.
- **Fix missing clips and edit shots.** Click the missing-video badge in the toolbar to jump to gaps. If a swapped video is shorter than the clip's out point, the issue list shows the shortfall so you can choose a longer version or trim the out point. Click **Edit prompt** in the inspector to revise and regenerate the underlying shot; every clip reusing that shot receives the new version.

### Trim the ending on a timeline {#trim-ending}

1. In **Edit**, select a flagged clip on the timeline. You can also clear the selection and pick a clip under **Quality alerts** in the inspector. In **Trim & hold**, the alert strip below **In**, **Out**, and **Hold** shows issues with the current video version.
2. If you see an alert such as **Tail anomaly from 3.79s**, play the clip to check the final action and listen for the end of the last line. If the clip is silent or lacks an audio track, check for missing dialogue separately.
3. If the suggested cut falls between the clip’s in and out points, click **Trim to** on the strip to move the out point to the cut. The in point, source video, and other clips that use the same video stay unchanged.

When the clip ends at or before the cut, the alert disappears from the clip inspector and the **Quality alerts** list. Click **Undo** in the toolbar to restore the original out point and the alert. If a split clip starts at or after the cut, the inspector shows the alert without a **Trim to** button.

ArcReel rejects the trim if the video version or recommendation has changed. Review the clip and the current recommendation before trying again. For **Dialogue cut off** or **Visual defect**, compare other versions before regenerating.

## Voiceover and character speech {#voiceover-and-speech}

- **Narration audio (TTS).** Available for **Narration/Commentary** projects. In project settings, pick **TTS narration** or **Post-production voiceover**. **TTS narration** defaults to **Follow global settings** for TTS model, voice ID, and speed, or you can switch to **Project override** (some models do not support speed control). Audition one line to check pronunciation on names before batching an episode. If a narration clip runs longer than its video clip, ArcReel mixes it at full length with an overlap warning and trims only audio extending past the end of the timeline. **Post-production voiceover** skips audio generation so you can record externally.
- **Character speech.** Video generation defaults to text-described voices written into prompts. To reuse a specific character voice, set **Character voice binding** in project settings to **Reference audio**. This requires a reference-to-video project, a video model that supports reference audio, and reference audio configured on every speaking character.

TTS and media calls are recorded under **Global settings**, **Usage & cost**. See [Billing and cost estimation](./providers.md#billing).

## Proof subtitles {#subtitles}

Select a clip or a line on the **Subtitles** track to edit displayed text in the inspector, then save.

- Edits apply only to that single line in the active edit timeline. Script dialogue and synthesized narration stay unchanged.
- Click **Restore original** to revert an edit. If the script dialogue changes later, the override stops applying and the new line appears.
- Splitting a clip carries the edited text to the second half; deleting a clip deletes its overrides.
- Subtitle styling is global across the project. **Burn in subtitles** draws text directly into the video with bundled Noto Sans CJK; pre-export checks flag any missing characters.

## Add background music {#background-music}

Open the **Audio** tab in the media bin and click **Upload BGM** to upload `.mp3`, `.wav`, or `.m4a` files up to `100 MB`. ArcReel normalizes loudness once during upload and rejects near-silent files.

Uploaded BGM is shared across all episodes in the project. Click **+** next to a track to place it at the playhead, drag to move or trim on the **Music** track, and adjust start time, volume, and fade-in or fade-out in the inspector, or ask the Agent to place BGM. Only one BGM track plays at a time. Music extending past the timeline end is trimmed with a `1 s` fade-out. BGM is mixed into both final cut MP4s and Jianying drafts.

## Preview and export deliverables {#preview-and-export}

Save your timeline edits and click **Export** to review the revision number, clip counts, and pre-export checks. Yellow warnings (such as overlapping narration or missing subtitle glyphs) do not block export. Red blockers (such as missing video or missing narration when exporting with narration) must be resolved first.

| Deliverable | Purpose and requirements |
|---|---|
| **Final cut MP4** | Publishable MP4 video. Requires video covering every clip's in and out points. TTS narration projects can choose **With narration** or **Without narration**, and **Burn in subtitles** is enabled by default. |
| **Jianying draft** | Draft package for further editing in Jianying desktop. Requires video for every clip. See [Jianying draft export](./jianying-export.md). |
| **Preview MP4** | Animatic built from storyboard frames with holds, transitions, available narration, subtitles, and music. Needs no video model. Storyboard-to-video projects only. |
| **Images ZIP** and **Storyboard PDF** | Original storyboard frames in clip order, or a shot sheet with shot IDs, start times, and durations. Storyboard-to-video projects only. |

When **Final cut MP4** or **Jianying draft** detects missing videos, the dialog lists gaps and per-shot estimates. You can submit a separate batch to generate those missing shots (a shot reused multiple times is generated and billed once). Clicking export never triggers paid video generation automatically.

Click **Download** once rendering finishes. Re-exporting the same format and option combination overwrites the previous file, so click **Download previous file** first if you want to keep it. Project backup ZIPs exclude rendered MP4s and Jianying drafts, so download deliverables separately for long-term archiving.

## Limits at a glance {#limits-at-a-glance}

| Item | Rule or limit |
|---|---|
| BGM formats and size | `.mp3`, `.wav`, `.m4a`, max `100 MB` per file |
| BGM tracks and cutoff | 1 track active at a time; cutoff past timeline end gets a `1 s` fade-out |
| Selectable transitions | **Hard cut**, **Dissolve**, **Fade through black**, **Fade through white** |
| Burned-in subtitle font | Bundled Noto Sans CJK (drawn into frames, cannot be toggled off) |
| Timeline name | Unique per episode, max `40` characters |
| Standalone TTS narration | **Narration/Commentary** projects only |
| Character reference audio | Reference-to-video projects with a model that supports reference audio |
| Storyboard exports | **Preview MP4**, **Images ZIP**, and **Storyboard PDF** are unavailable in reference-to-video projects |
