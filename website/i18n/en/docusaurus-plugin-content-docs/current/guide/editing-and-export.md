---
id: editing-and-export
title: Editing, voiceover, and export
description: Assemble multi-track timelines, configure voiceover, subtitles, and background audio (music, SFX, ambience, and external voiceover), and export preview MP4s, final cuts, or Jianying drafts.
sidebar_position: 4
---

# Editing, voiceover, and export {#editing-and-export}

This guide covers assembling timelines in the **Edit** stage, configuring voiceover, proofing subtitles, adding background audio and adjusting volume, and exporting deliverables.

## Assemble and edit a timeline {#assemble-and-edit-timeline}

Switch to **Edit** in the episode top bar. Each episode supports multiple named timelines. Switch cuts from the dropdown, click **+** or **Build edit timeline from script** to create another cut, or ask the Agent to assemble one.

Initial assembly uses each shot's measured video duration when available, falls back to script duration for storyboard stills, and estimates duration from speech rate when untimed. Reordering shots in **Storyboard** later does not alter an existing timeline, newly added shots appear in the media bin, and deleted shots stay in place as **Shot deleted** gaps keeping their duration.

The timeline contains **Video**, **Narration**, **Subtitles**, and one or more **Audio** tracks (**Audio 1**, **Audio 2**, and more when audio clips overlap).

- **Insert and trim.** Drag shots from the media bin or click **+** to insert after the selected clip (or at the end if none is selected). Drag clips to reorder or drag their edges to trim in and out points. Toggle snapping in the toolbar, or hold `Alt` while dragging to disable snapping temporarily.
- **Split and delete.** Move the playhead inside a clip and press `S` or click **Split**. Select a clip and press `Delete` to remove it. Undo and redo append new revisions to the active timeline.
- **Source volume, hold, and transitions.** Select a shot clip on the **Video** track, then use the right **Inspector** to drag the **Volume** slider (`0%` to `100%`) or click **Mute** for the shot's original audio (voiceover shots default to `30%`, and other shots default to `100%`). Set end **Hold** duration and the **Transition** to the next clip in the same panel. Selectable transitions for new cuts are **Hard cut**, **Dissolve**, **Fade through black**, and **Fade through white**.
- **Fix missing clips and edit shots.** Click the missing-video badge in the toolbar to jump to gaps. If a swapped video is shorter than the clip's out point, the issue list shows the shortfall so you can choose a longer version or trim the out point. Click **Edit prompt** to revise and regenerate the shot. Every clip using that shot receives the new version.

Use the speed menu next to the preview timecode to choose 0.5x, 0.75x, 1x, 1.25x, 1.5x, or 2x. Try 2x to review an episode and switch to 0.5x to check a cut. Your browser remembers the speed when you switch episodes or timelines or reload the page. Changing the preview speed creates no revision and leaves the timing of exported videos and Jianying drafts unchanged.

### Check the source video and cut points {#trim-ending}

Select a shot clip on the timeline. The top of the inspector shows the source video version and its [media evaluation](./assets-and-storyboard.md#media-evaluation) score when available, such as **92/100**. A version chosen automatically carries the **Auto-picked** badge. The score covers the entire source video and stays the same when you trim a clip.

Play through the cut to check that the action finishes and listen for the end of the last line. Drag the clip edges to adjust the in and out points. If you need different footage, compare existing versions first. Check which clips share the shot before switching versions.

## Voiceover and character speech {#voiceover-and-speech}

Drama, Narration, and Ad projects all support separate narration. The video model receives character dialogue, but the narrator's words stay out of the video prompt. Put dialogue and narration in separate shots.

1. Open **Voice** in project settings and select **TTS narration**. **Follow global settings** uses the global TTS model, voice, and speed. To change the voice for this project, choose **Project override**, select a model, then pick a voice or enter the provider's **Narration Voice ID**. Set the speed if the model supports it. Save the settings.
2. In **Storyboard**, select a shot. For Drama or Reference to Video, enter the **Voiceover** in the **Narration** card. In storyboard-based Narration and Ad projects, open **Script & source** to edit **Narration text** or **Voiceover copy**. Save your changes.
3. In **Narration**, click **Generate narration**. Play the result to check pronunciation and pacing. After changing the text or voice, click **Regenerate narration**.
4. To work on several shots, open **All shots**, click **Select**, check the shots you want, then choose **Narration**. **Fill missing** keeps usable audio. **Regenerate** also replaces narration on selected shots that already have it. Review the counts and skipped shots before submitting.

In **Edit**, click a missing narration issue to select the clip that plays the narration. Click **Generate** under **Narration** even if the video is ready. Once the audio is ready, play it back or click **Regenerate** beside the heading. When exporting **With narration**, click **Fill 2 missing narration clips** if this timeline needs two recordings. Shots outside the timeline stay unchanged. Choose **Without narration** to skip them.

If a line runs past its clip, ArcReel warns about overlaps and trims only the part past the end of the timeline. Choose **Post-production voiceover** if you plan to record the narration yourself.

**Character speech.** By default, the video model uses each character’s voice description. To use samples, open the voice tab in project settings and check whether the current video model supports reference audio. For storyboard videos, the model must accept audio alongside the first frame and any end frame. For reference videos that use images, the model must accept the images and audio together.

Select **Reference audio (optional)** and save. Upload a sample for each speaking character or generate one with TTS. Characters without a sample or beyond the model’s sample limit use their voice description. If you override a shot with a model that can produce speech but cannot use the sample, the shot inspector explains the fallback. The project setting stays unchanged.

TTS and media calls are recorded under **Global settings**, **Usage & cost**. See [Billing and cost estimation](./providers.md#billing).

## Proof subtitles {#subtitles}

Select a clip or a line on the **Subtitles** track to edit the displayed text, then save.

- Edits apply only to that single line in the active edit timeline. Script dialogue and synthesized narration stay unchanged.
- Click **Restore original** to revert an edit. If the script dialogue changes later, the override stops applying and the new line appears.
- Splitting a clip carries the edited text to the second half; deleting a clip deletes its overrides.
- Subtitle styling is global across the project. **Burn in subtitles** draws text directly into the video with bundled Noto Sans CJK; pre-export checks flag any missing characters.

## Add background audio, music, and SFX {#background-music}

Upload project audio from the left media bin and place it on the **Audio** tracks to add background music (BGM), sound effects, ambience, or external voiceover. Use the right **Inspector** to adjust volume and fades.

1. **Open Project materials and upload audio.** In the left media bin, switch to the **Project materials** tab (in narrow layouts, click the music-note **Project materials** button to open the popover). Click **Upload material** to upload `.mp3`, `.wav`, or `.m4a` files. Uploaded materials are shared across all episodes in the project. The same uploader also accepts `.mp4` videos and `.png`, `.jpeg`, `.jpg`, or `.webp` images for the video track.
2. **Choose an audio role and insert at the playhead.** Once audio files are listed, select an **Audio role** (**Music**, **SFX**, **Ambience**, or **Voiceover**). Click play to audition a file, move the playhead to the target timestamp, and click **+** to place it on an **Audio** track (the timeline must have at least one clip with non-zero duration first). You can also ask the Agent to place music or sound effects.
3. **Arrange and layer overlapping audio.** Multiple audio clips can play at the same time. Overlapping clips stack onto extra lanes (**Audio 1**, **Audio 2**, and so on). Drag an audio clip on the track to move its start time, or drag its left and right edges to trim.
4. **Adjust volume and fades in the Inspector.** Click an audio clip on the track to open its controls in the right **Inspector**:
   - Change **Audio role**.
   - Edit **Start**, **In**, **Out**, **Fade in**, and **Fade out** (in seconds) under **Trim & hold**.
   - Drag the **Volume** slider (`0%` to `100%`) or click **Mute** and **Unmute**.
   - Click **Delete** (or press `Delete` while the track clip is selected) to remove the audio clip. If the source file was deleted from the project, the inspector shows **Rebind material** so you can switch to another audio file long enough to cover the original trim range.

Default volume and loudness behavior depend on the role:

- **Music.** New clips default to `25%` volume with `1 s` fade-in and `1 s` fade-out. ArcReel measures integrated loudness during upload and normalizes **Music** clips louder than `-70 LUFS` to `-16 LUFS` before applying clip volume. Near-silent files still upload and play without loudness boost. Music extending past the timeline end is trimmed with a fade-out of up to `1 s` (or the remaining clip length when shorter than `1 s`).
- **SFX, Ambience, and Voiceover.** New clips default to `100%` volume with `0 s` fade and do not apply music loudness normalization. Clips extending past the timeline end are trimmed at the end.

All placed audio clips are mixed into **Final cut MP4**, **Preview MP4**, and **Jianying draft** exports. To lower or mute a shot's original video sound instead, select the clip on the **Video** track and adjust **Volume** in the right **Inspector**.

## Preview and export deliverables {#preview-and-export}

Save your timeline edits and click **Export** to review the revision number, clip counts, and pre-export checks. Yellow warnings (such as overlapping narration, missing subtitle glyphs, or draft videos still on the timeline) do not block export. Red blockers (such as missing video or missing narration when exporting with narration) must be resolved first. When draft clips remain on the timeline, the warning banner links straight to **Go to draft shots**, while still allowing preview export.

| Deliverable | Purpose and requirements |
|---|---|
| **Final cut MP4** | Publishable MP4 video. Requires video covering every clip's in and out points. TTS narration projects can choose **With narration** or **Without narration**, and **Burn in subtitles** is enabled by default. |
| **Jianying draft** | Draft package for further editing in Jianying desktop. Requires video for every clip. See [Jianying draft export](./jianying-export.md). |
| **Preview MP4** | Animatic built from storyboard frames with holds, transitions, available narration, subtitles, and audio tracks. Needs no video model. Storyboard-to-video projects only. |
| **Images ZIP** and **Storyboard PDF** | Original storyboard frames in clip order, or a shot sheet with shot IDs, start times, and durations. Storyboard-to-video projects only. |

When **Final cut MP4** or **Jianying draft** detects missing videos, the dialog lists gaps and per-shot estimates. You can submit a separate batch to generate those missing shots (a shot reused multiple times is generated and billed once). Clicking export never triggers paid video generation automatically.

Click **Download** once rendering finishes. Re-exporting the same format and option combination overwrites the previous file, so click **Download previous file** first if you want to keep it. Project backup ZIPs exclude rendered MP4s and Jianying drafts, so download deliverables separately for long-term archiving.

## Limits at a glance {#limits-at-a-glance}

| Item | Rule or limit |
|---|---|
| Project audio formats | `.mp3`, `.wav`, `.m4a` (shared across the project) |
| Audio tracks and cutoff | Overlapping clips stack onto extra lanes; clips past timeline end are trimmed, and **Music** gets a fade-out of up to `1 s` |
| Selectable transitions | **Hard cut**, **Dissolve**, **Fade through black**, **Fade through white** |
| Burned-in subtitle font | Bundled Noto Sans CJK (drawn into frames, cannot be toggled off) |
| Timeline name | Unique per episode, max `40` characters |
| Standalone TTS narration | Narrator text in Drama, Narration, and Ad projects |
| Character reference audio | The video model must accept reference audio together with the shot’s visual inputs |
| Storyboard exports | **Preview MP4**, **Images ZIP**, and **Storyboard PDF** are unavailable in reference-to-video projects |
