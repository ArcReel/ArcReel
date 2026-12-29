---
id: jianying-export
title: Export Jianying drafts
description: Export an episode edit timeline as a Jianying draft, inspect tracks, and fix import issues.
sidebar_position: 5
---

# Export Jianying drafts {#jianying-export}

Export an episode edit timeline as a Jianying draft to refine pacing, subtitle styles, transitions, and audio in Jianying Desktop. The draft shares the same timeline schedule as the final cut, so clip order, in and out trims, source volume, freeze-frame holds, and transitions match.

ArcReel exports the Mainland China Jianying Desktop draft format. CapCut is a separate product, and ArcReel has not verified compatibility with it.

## Prerequisites {#prerequisites}

Meet these requirements before exporting.

- Every clip on the timeline has video covering its in and out points.
- Every audio clip references a project audio material that still exists in the project. Missing materials block export.
- To export the **With narration** version, the project must use TTS narration and every clip carrying narration must have generated audio. Non-TTS projects only export the **Without narration** version.
- **Jianying Desktop** (5.x or 6.0 and above) is installed on your machine.

## Steps {#steps}

### 1. Locate the Jianying draft directory {#locate-draft-directory}

Find your local Jianying draft directory before downloading. Check the draft location in Jianying's settings if you moved it from the default path.

Default macOS path.

```text
/Users/<username>/Movies/JianyingPro/User Data/Projects/com.lveditor.draft
```

Default Windows path.

```text
C:\Users\<username>\AppData\Local\JianyingPro\User Data\Projects\com.lveditor.draft
```

### 2. Open the episode edit view {#open-edit-view}

Open the **Edit** stage for the target episode and select the edit timeline to export. If the episode has no timeline yet, create one from the script. You can arrange clips before all videos exist, then fill missing videos before export.

### 3. Export the draft {#start-export}

1. Save changes to the edit timeline, then click **Export**.
2. Select **Jianying draft**. For TTS projects, choose **With narration** or **Without narration**. ArcReel stores both versions separately.
3. If an up-to-date draft already exists, download it directly. Otherwise click **Export Jianying draft** or **Re-export** and wait for rendering to finish. Download the previous draft first if you want to keep it.

If export is blocked, see [Troubleshoot blocked exports](#render-blocked).

### 4. Fill in download parameters and download {#export-parameters}

ArcReel substitutes the draft directory path and Jianying version only when packaging the download. To open the same draft on another computer, enter the new values and download again without re-exporting.

| Parameter | Description |
| --- | --- |
| Draft directory path | Enter the local Jianying draft folder from Step 1. ArcReel remembers it after the first entry. |
| Jianying version | Select **Jianying 6.0 and above** or **Jianying 5.x** to match your installed app. |

In the desktop app, click **Install draft** to write the draft directly into your selected Jianying draft folder and skip Step 5. In the browser version, click **Download** to save the ZIP archive and continue to Step 5.

### 5. Extract to the draft directory {#unzip-to-draft-directory}

Extract the ZIP directly into the draft directory from Step 1 so the layout matches this tree.

```text
com.lveditor.draft/
├── ... (other existing drafts)
└── {two-digit-order}_{episode-title}_{timeline-name}/
    ├── draft_info.json        (Jianying 6.0+) or draft_content.json (5.x)
    ├── draft_meta_info.json
    ├── draft_cover.jpg
    └── assets/
        └── ...                (videos, audio, and freeze-frame stills)
```

The folder name starts with the two-digit episode order and episode title (or `Episode N` when untitled), followed by the timeline name. Choosing **With narration** appends `_带旁白` to the folder name.

### 6. Open in Jianying {#open-in-jianying}

1. Open or restart Jianying Desktop.
2. Find the new entry in the drafts list.
3. Double-click the draft to inspect and edit all tracks on the timeline.

## Export contents {#export-contents}

The draft follows the selected timeline revision and uses the same playback rules as final cut export. See [Editing and export](./editing-and-export.md).

- **Video track.** Clips appear in timeline order with trims, source volume, freeze-frame holds, and transitions preserved. Each clip uses the shot's current video version. Uploaded videos keep their original audio and do not go stale when prompts change.
- **Subtitle track.** Generated from narration and dialogue. Subtitles follow narration duration in the narration version and video duration otherwise. Overlapping subtitles stack onto extra tracks (`字幕 2`, and so on) shifted upward.
- **Narration track.** Included only in the **With narration** version. Narration starts with its host clip at full length and trims only past the end of the timeline. Overlapping narration stacks onto extra tracks (`旁白 2`, and so on).
- **Audio tracks (BGM, SFX, Ambience, Voiceover).** Included when the timeline has audio clips. Tracks are named by role (`BGM`, `音效`, `环境音`, `外部配音`, or `音频` when a lane mixes roles); overlapping clips split onto extra lanes, and lanes sharing a name are numbered sequentially (`BGM 2`, `音效 2`, and so on). Each clip preserves start time, trim range, fades, and clip volume (multiplied by loudness-normalized gain for **Music** clips). Audio past the timeline end is trimmed, and truncated **Music** clips receive a fade-out of up to `1 s`.

### Canvas size {#canvas-size}

ArcReel calculates the draft canvas from the project aspect ratio with a fixed `1080` pixel short edge and an even long edge. For example, `9:16` becomes `1080×1920`, `16:9` becomes `1920×1080`, and other ratios scale proportionally to a `1080` short edge.

If no aspect ratio is set on the project, ArcReel falls back by content mode. Narration and ad projects default to `9:16`, and other projects default to `16:9`.

## Troubleshooting {#troubleshooting}

### Draft does not appear in Jianying {#draft-not-visible}

- Confirm that you extracted the ZIP into the active Jianying draft directory.
- Confirm that the draft folder sits directly inside `com.lveditor.draft/` without an extra wrapper folder.
- Restart Jianying Desktop to reload the draft list.

### Version mismatch {#version-mismatch}

Jianying 6.0 and above read `draft_info.json`, while Jianying 5.x reads `draft_content.json`. If you chose the wrong version, select the matching version in the export dialog and download again without re-exporting.

### Troubleshoot blocked exports {#render-blocked}

Switch to **Final cut** in the **Export** dialog to inspect per-clip gaps and blockers.

- If a clip is missing video or its trim exceeds source duration, click the shot number to generate, switch versions, or adjust in and out points.
- If the source shot was deleted, replace or remove the clip.
- If an audio clip references a deleted material, use **Rebind material** in the right inspector to pick an audio file covering the original trim range, or remove that audio clip.
- Missing narration audio blocks only the **With narration** version. Generate the missing audio or choose **Without narration**.
