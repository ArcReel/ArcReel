---
id: getting-started
title: Complete Getting Started Guide
sidebar_position: 1
---

# Complete Getting Started Guide {#getting-started}

This guide walks you through installing or deploying ArcReel from scratch and creating your first AI video that you can preview, roll back, and export.

## What You Will Build {#what-you-will-build}

You’ll create a short project, make a short video, and render the final cut or export a Jianying draft from the editing view. If you can already open ArcReel, you can go straight to [Initial Setup](#first-time-setup).

## Estimated Time and Cost {#time-and-cost}

For your first run, use a short chapter or script excerpt to try generating a few shots. Generation time depends on the model and provider queue. Text, image, video, and narration calls can incur charges. Review the estimate before submission and check [Usage Records](#tasks-and-cost) afterwards.

## 1. Prepare Your Environment {#prepare-environment}

### 1.1 System Requirements {#system-requirements}

Prepare your environment for the installation method you choose:

| Method | System | Requirements |
|---|---|---|
| Desktop app | macOS (Apple Silicon only, `arm64`) or Windows (x64) | The installer includes its own runtime. Docker is not required |
| Self-hosting with Docker | Linux, macOS, or WSL2 / Docker Desktop on Windows | Docker and Docker Compose. Start with at least 2 GB of available memory |

Both methods require:

- A network environment that can access your selected model providers
- Enough disk space for images, videos, project archives, and logs

The default workflow uses remote model APIs and normally does not require a local GPU. If you connect a local model service, its requirements determine the necessary CPU, GPU, and memory resources.

### 1.2 Prepare Model Credentials {#prepare-credentials}

ArcReel 1.0.0 manages all HTTP API keys under **Unified Providers**, with separate **Direct Agent Connections** for personal subscriptions and local ACP tools.

Open **Global settings** from the project lobby. In a project, click the account at the bottom of the sidebar and choose **Global settings**. Under **General**, change the language, check sign-in status or select the Light, Dark or System theme preview. Transparency and motion follow your system accessibility preferences.

Use **Storage & Trash** to restore deleted projects, or configure media storage. Download diagnostics from **About**. Choose generation defaults under **Providers & Models → Default models**.

#### Unified Provider Credentials {#media-and-text-credentials}

Configure built-in or custom provider keys under Settings → Providers & Models to drive text, image, video, narration audio (TTS), and ArcReel Agent from one place. See [Provider and Model Configuration](./providers.md#capability-matrix) for how built-in vendors and connection profiles are organized, and check Settings → Providers & Models for the models available in this version.

#### Direct Agent Connections (Optional) {#assistant-credentials}

If you prefer to drive ArcReel Agent with an official Claude Code, Codex, or Antigravity subscription OAuth account or a custom local ACP command, configure a direct connection under Settings → Agent without entering an API key. See [Harnesses, MCP, and Memory](./agent-engines.md).

## 2. Install or Deploy ArcReel {#deploy-arcreel}

To use ArcReel on your own computer, install the [desktop app](#install-desktop). To run it on a server, open it from several devices, or use an Intel Mac or Linux, deploy with Docker starting from [Clone the Repository](#clone-repository).

### 2.1 Install the Desktop App {#install-desktop}

The desktop app is in beta. Download the installer for your system from [GitHub Releases](https://github.com/ArcReel/ArcReel/releases/latest) or the [ArcReel website](https://arc-reel.com).

**macOS (Apple Silicon)**

1. Download `ArcReel-<version>-arm64.dmg`. The installer does not support Intel Macs.
2. Open the DMG and drag ArcReel to **Applications**.
3. Start ArcReel from **Applications**. The app is signed and notarized by Apple.

**Windows (x64)**

1. Download `ArcReel-<version>-x64-setup.exe`.
2. The installer is currently unsigned, so Windows SmartScreen may show a warning on first run. Check that the file came from one of the download pages above, then choose **More info → Run anyway**.
3. Choose an installation folder in the setup wizard, finish the installation, and start ArcReel.

To check that the installer is intact, compare its SHA-256 with `SHA256SUMS.txt` in the same release. Use `shasum -a 256 <file>` on macOS or `Get-FileHash <file>` in Windows PowerShell.

The local workspace in the desktop app does not require sign-in and opens the project lobby at startup. Projects, the database, and generated files are stored in these folders by default:

- macOS: `~/Library/Application Support/ArcReel/data`
- Windows: `%LOCALAPPDATA%\ArcReel\data`

After installation, go straight to [Initial Setup](#first-time-setup). To change the data folder, update the app, or connect to a remote instance, see [Desktop App](../ops/deployment.md#desktop-app). If you already run ArcReel with Docker or from source, read [Move to the Desktop App](./upgrade-1.0.md#migrate-to-desktop) first.

### 2.2 Clone the Repository {#clone-repository}

The following steps deploy ArcReel with Docker.

```bash
git clone https://github.com/ArcReel/ArcReel.git
cd ArcReel
```

### 2.3 Use the Default SQLite Deployment {#deploy-with-sqlite}

The default deployment is suitable for initial evaluation, personal creation, and light use.

```bash
cd deploy
cp .env.example .env
```

Edit `.env`:

```dotenv
AUTH_USERNAME=admin
AUTH_PASSWORD=set a strong password
AUTH_TOKEN_SECRET=set a long-lived random secret
```

You can generate `AUTH_TOKEN_SECRET` with this command:

```bash
openssl rand -hex 32
```

Start the service:

```bash
docker compose up -d
```

If your network cannot pull `arcreel/arcreel:latest`, or a registry mirror reports that the image is not in its allowlist, change `image` in `docker-compose.yml` to the same image on GitHub Container Registry and start the service again:

```yaml
image: ghcr.io/arcreel/arcreel:latest
```

If `ghcr.io` is also unreachable, configure a proxy for Docker, or replace the `image` line with `build: ../` to build from source. For the full steps, see [Alternatives When Image Pulls Fail](../ops/deployment.md#image-pull-alternatives).

Check its status:

```bash
docker compose ps
docker compose logs --tail=100 arcreel
curl http://localhost:1241/health
```

After the health check succeeds, open this address in your browser:

```text
http://localhost:1241
```

> When `AUTH_PASSWORD` is empty, ArcReel automatically generates a password on first startup and writes it back to `.env`. For regular use, you should still set and securely store a strong password yourself.

### 2.4 Use the PostgreSQL Production Deployment {#deploy-with-postgresql}

For a long-running or production instance, we recommend PostgreSQL. Follow the [production deployment instructions](../ops/deployment.md#postgresql-deployment), then return here for initial setup. Share the ArcReel instance only with users you trust.

## 3. Complete the Initial Setup {#first-time-setup}

The first time you enter the project lobby, a **Get started** checklist in the lower-right corner lists three milestones: connect an image or video provider, enable the creative Agent, and create a project and take the first creative step. Each item checks itself off once it is really done. Clicking an item first takes you to the right page, then walks you through it in two or three short steps. You can hide the checklist and reopen it later with **Reopen guide** in **Settings → About**. To see a finished result first, click **Open sample project** in the empty lobby: it is an editable short drama with a script, assets, storyboard images and an edit, and it costs nothing in API usage. To try writing a shot by hand, create a blank project. You can do this without configuring a model.

Then open **Settings**.

### 3.1 Configure Unified Providers and Default Models {#configure-media-providers}

Add keys under Settings → Providers & Models (different plans from the same vendor, such as Pay-as-you-go and Plan / Subscription, can be configured independently with their own billing mode), enable the text, image, video, or audio models you need, and choose image, video and narration defaults under Settings → Providers & Models → Default models. Text authoring uses the Agent selected in the project conversation. Before creating the project, check that the video model supports your [generation method](./workflows.md#video-production-routes). Enabled text models on supported API protocols with an available Harness driver become available to ArcReel Agent automatically (excluding service-account channels such as Vertex AI); see [Configuration Layers](./providers.md#configuration-layers) for global and project precedence. The desktop app and the default Docker image pre-bundle the Pi CLI so unified provider API-key users work out of the box; if you want to use Claude Code, Codex, or Antigravity, install or configure the matching CLI under Settings → Agent → Harness.

### 3.2 Confirm Agent CLI Readiness and Optional Direct Connections {#configure-assistant}

Under **Settings → Agent → My Agents**, click **Add Agent**. Choose provider models, a subscription account (OAuth) or a local ACP program. Set the default model, reasoning effort and permissions for new sessions. Open **Agent → Harness** to inspect detected local CLIs or [configure executable paths](./agent-engines.md#cli-lifecycle).

### 3.3 Configure Concurrency and Cost {#configure-concurrency-and-cost}

Run a small batch first so you can check the provider quota, turnaround time, and reference costs before scaling up. If you hit rate limits, check instance concurrency and account limits in [Provider Troubleshooting](./providers.md#frequent-rate-limits).

## 4. Create Your First Project {#create-first-project}

In the lobby, click **New project**. Press ⌘K or Ctrl+K to search by name, filter by status, or sort by title or activity. **Continue creating** opens the most recently active project at the source, asset, script, shot, or timeline clip last viewed on this device. Searching or filtering puts every matching project in the list. The four progress indicators show script shots, asset sheets, ready videos, and timeline clips with video. Hover over the shots indicator for storyboard counts. Exported means the project has a final cut or a Jianying draft. Choose **Duplicate project** from a card menu for an independent copy with the same contents as a full backup.

Narration and drama projects without episodes open in **Source & episodes**. Projects with episodes open at the first episode on your first visit. Later visits open the most recent episode you viewed on this device that still exists. The **Agent** menu in the top bar lists running and failed sessions and those waiting for your answer or approval. Select a session to return to its project and conversation. If the referenced episode still exists, it opens too.

### 4.1 Choose a Starting Point {#choose-project-source}

#### Novel {#source-novel}

Select **Novel**. Choose a file, drop it onto the text area, or paste text. After creation, open **Source & episodes** to split the full source. You can import text without a model. In the right panel, select **Fill in manually** or **Generate story setting with AI**. The latter sends a request to the project Agent to read the source and save the setting.

In the project sidebar, open **Project Settings → Basics**, edit the story setting, and click **Save**. Future episode planning and script writing use the new setting. Existing scripts stay unchanged. If another window saves the same field first, your edits remain in the form. Copy any text you want to keep before clicking **Discard changes** to see the latest version.

#### Existing Screenplay {#source-screenplay}

If the original already contains scenes and dialogue, choose **Existing screenplay** and import it the same way. Each episode has an independent copy of its source. You can change its source type separately.

#### One-line Idea {#source-idea}

Enter a project title and click **Create and start shaping**. The new Episode 1 session starts with your idea or, if blank, the project title. The default message asks the Agent to pose one question at a time and save the prose as the episode source once you approve the outline. Follow the replies in **Story draft**. To skip the prose, edit the message before sending it. Try "Write the opening scene directly from this idea. Keep the ending unresolved. Write shots only, without generating images."

#### Blank Project {#source-blank}

Choose **Blank project** to start in the Episode 1 script draft. Add the first shot manually or fill in the episode source later. Only **One-line idea** requires an Agent.

#### Ad {#source-ad}

An ad has one episode. Starting from **Blank project** saves your optional ad brief as the episode source. With **One-line idea**, the Agent asks about your audience and selling points and saves the ad brief after you confirm the concept. To show a product, add it in **Project assets** and upload its original photos.

#### Import from Backup {#source-backup}

Choose **Import from backup** and select your project ZIP. Review any upgrade notices. If the project ID is already in use, import under a new ID to keep the existing project. Check the episodes, files, and cuts after import.

### 4.2 Choose a Content Mode {#choose-content-mode}

Enter the project title and adjust the content mode, aspect ratio, and video generation method as needed. Novels default to Narration/Commentary. Screenplays, ideas, and blank projects default to Drama. Once you choose a content mode, switching starting points preserves it. Video generation defaults to Storyboard to Video. The content mode determines the script structure independently of the source type. The generation method determines whether to create storyboard images first or generate video directly from references. **You cannot change the content mode or video generation method after creation.** See the [mode selection table](./workflows.md#mode-selection-table).

You can adjust the visual style, models, and voiceover in project settings. In **Project settings → Style**, choose a preset template or select **Custom style** to write and save a description. A reference image is optional. If source import or episode creation fails after the project has been created, retry in the dialog or open the existing project to check its contents.

## 5. Run the Workflow with the Agent {#run-workflow-with-assistant}

Open an Agent session from the project sidebar. Send a short message and check that the Agent responds.

**Project assets** in the sidebar is shared across episodes. You can add characters and scenes before creating an episode. Narration and drama projects also have **Source & episodes**, where you can import the full text. If the project has no source files or episodes, import a novel or screenplay or select **Start Episode 1 directly**. To provide your own details first, select **Fill in manually** and save. Importing preserves your saved details.

After you import a file or create an episode, use **Story setting & episodes** on the right to edit the story setting, track episode progress and see imported files. When space is tight, select **Open story setting & episodes** in the top bar. Select **+** (**New episode**) beside **Episodes** in the sidebar to open a new episode. Use the menu on a sidebar episode to rename, move or delete it. Review the impact list before confirming deletion.

Inside an episode, the top bar switches between **Script**, **Storyboard** and **Edit**.

In **Script**, click the episode title in the header to rename it. Press Enter to save or Esc to discard the change. Drag the divider to the right of the Agent panel or to the left of the inspector to resize it. You can also focus the divider with Tab and use the left and right arrow keys. Your device remembers each width. Double-click the divider to restore the default.

One project Agent can split episodes, register assets, write the script, review footage and export the video. For a first test, try "Adapt the opening scene only. Register the characters and location, write the shots, then check the pacing. Hold off on images." Once the direction works, try "Generate missing asset sheets and videos for this episode, then edit and export the final cut." Generation may cost money. Check [session permissions](./agent-engines.md#session-permissions) first.

### 5.1 Content Analysis {#content-analysis}

Tell the Agent the aspect ratio, audience, and target duration. In Narration or Drama projects, confirm the source text and production scope in Script. For an ad, check the audience and selling points in the episode source.

### 5.2 Episodes and Script {#episodes-and-script}

For a long work, open **Source & episodes** and import the book. Click where you want an episode to end, check the marker and character count, then choose **Create episode N up to here**. You can also select **Split with AI** and follow the Agent’s progress in the project conversation. Both options append episodes. Select **Import** to add chapters after any text still waiting to be split. Editing, moving or deleting an episode leaves the split position unchanged. Writing and splitting work without a video model.

In **Compare**, select the paragraph number on a shot card to find its source passage. If the excerpt is missing, the shot shows **Not linked yet**. Use a selection to create a shot or send it directly to the project Agent to break it into shots.

If another window or the Agent changed this episode’s source, your input stays in the editor. Review the latest text before saving again. Only the current source is kept.

Choose an episode. Start with a blank script or ask the Agent to edit the existing script. Check shot durations, dialogue and asset references. For an ad, also check product references.

### 5.3 Character, Scene, and Prop Assets {#character-scene-prop-assets}

In **Project assets**, select a card to review its sheet or choose **Fill missing sheets for this episode** to generate the sheets you select. You can also upload an existing picture as an asset sheet. Continue once key character looks and product details are ready.

To try an image or video, open **Materials** and enter a prompt at the bottom. To use an existing image, select **Use as reference** on its thumbnail. Review the estimate, then select **Generate** or press Ctrl + Enter (⌘ + Enter on macOS) in the prompt field.

### 5.4 Storyboard Images {#storyboard-images}

For Storyboard to Video, write visual prompts for a few shots and produce their storyboard images. Check the composition and assets before generating more. For Reference to Video, go to [Video Clips](#video-clips).

In the storyboard stage, select a shot without an image. The frame uses the project aspect ratio and shows the shot ID and prompt. Click **Generate storyboard image**, choose **Pick storyboard** to use an existing image, or drop an image into the frame.

If a generation button is disabled, check the hint below the generate button in the inspector. You can select an available model for this shot in the inspector. If no models are available, click **Set up** to open **Providers** in global settings. Return to the same shot after configuring a provider.

### 5.5 Video Clips {#video-clips}

Select a shot in **Storyboard**. If the video model offers a continuous range of at least five whole-second values, drag the slider or enter the duration in seconds in the inspector. Press Enter or leave the field to bring an out-of-range value back to the nearest limit. Click **Save** to keep the change.

Generate one video first: in Storyboard to Video, pick a shot and generate from its selected storyboard image; in Reference to Video, pick a video clip entry and generate from the images and other references in the script. Review motion, duration, and audio before submitting the remaining clips. See [Generation methods](./workflows.md#video-production-routes) for grids and reference selection.

Links to storyboards or video units in Agent replies can be opened in a new tab or pasted into the address bar. When the episode page loads, it selects the linked unit and scrolls it into view. If the link includes a timestamp, the preview seeks to that point.

Expanded storyboard and video unit lists display each item's stable ID (such as `E1S01` or `E1U1`), which stays unchanged when you reorder items. Use the list search box to filter by stable ID, current list position, or body text, and reference the ID directly when asking the Agent to operate on a specific item.

### 5.6 Narration and TTS {#narration-and-tts}

In a Narration project, select TTS narration in Project Settings and choose the model, voice, and speed. Preview or generate a short sample to check pronunciation before generating the rest. Choose Post-production voiceover if you plan to add narration after export. See the [voice-over FAQ](./faq.md#voice-over-support).

## 6. Monitor Tasks and Costs {#tasks-and-cost}

The **Next step** button in the header shows the current pending count; click it to open the list grouped by stage, then select an item to jump straight to that gap. After jumping to a different location, choose **Back to where I was** to return.

Open **Tasks** in the project sidebar to see running, queued, failed, and completed tasks. When you cancel a queued task, review any affected dependencies before confirming. Bulk cancellation applies only to queued tasks in the current project. Tasks that have started cannot be cancelled. Open **Tasks** in the lobby header to see tasks across projects. Each lobby row identifies the project or global library. Click any task with a destination to open its shot, asset, or stage, even while the task is queued or running.

Open **Global settings → Usage & cost** to see calls in progress, outcomes, usage, and reference costs. If the active task list is marked incomplete, it shows only some of the queued and running tasks. The estimate covers only eligible targets for this operation. You can still submit when the price is unknown.

If generation fails, expand the error and task details. When a finished video cannot be retrieved, use Retry Download if the task panel offers it. See [task states and recovery](./faq.md#task-states) for other failures.

## 7. Edit and Export {#compose-and-export}

### 7.1 Edit and render the final cut {#compose-final-video}

Switch to the **Edit** stage at the top of the workbench. An episode can have several edit timelines, each an independent cut. Switch between them with the drop-down in the stage header, or click **+** to create one from the current script without changing the existing cuts. You can also ask the Agent for a cut. Initial assembly uses the measured duration of each selected video. For shots without video, the storyboard image takes the duration in the script. If no duration is set, ArcReel estimates it from speech and reading speed. If there is too little information, enter a positive whole number of seconds for the indicated shot in the script.

The timeline keeps clip order, durations, and source in and out points. Reordering the storyboard leaves the cut intact. New shots appear only in the media bin. A deleted shot leaves a gap in place. If a replacement video is too short, the issue list shows how many seconds each affected clip lacks. Select a longer version or adjust the in and out points. If the video is still available but its duration could not be read, ask the Agent to check the version number and select that version again. ArcReel retries the measurement without generating another video. Clips from older versions whose original duration is unknown appear as dashed blocks. Select one and set its in and out points in the inspector to restore it.

Below the stage are four tracks for video, narration, subtitles, and music. Edit them directly:

- Drag a shot from the media bin onto the timeline. Click **+** on a shot to insert it after the selected clip, or at the end when nothing is selected.
- Drag a clip to reorder it, or drag its edges to change the in and out points. Dragging only previews the change locally and saves once when you release. Press Esc to cancel without saving.
- Move the playhead into a clip and press S, or click **Split** in the timeline toolbar. Use Tab to move focus, press Enter or Space to select a clip, then press Delete to remove it. In a narrow media bin, click **Music** at the top to upload or place a track.
- Set the original audio volume, hold duration, and transition to the next clip in the inspector on the right. After typing a time or adjusting the volume with the arrow keys, press Enter or move focus away to save. Press Esc to cancel. Dragging the volume slider saves when you release it.

Select a clip while paused to see its first frame on its own. Click the button above a cut to choose a transition. Play the timeline or drag the playhead back and forth along the ruler to preview the transition. The magnet toggles snapping to cuts and the playhead while trimming. Hold Alt to bypass snapping. **Undo** and **Redo** each append a revision to the current timeline. Once another window or the Agent saves a change, earlier actions are no longer available to undo.

Open the missing video count in the timeline toolbar and choose a shot and timecode to jump to the start of that clip. Waveforms help distinguish audio clips. The wedges at the ends of a music clip show the scheduled fades. Select a clip and click **Edit prompt** at the top of the inspector to edit the source shot. After saving, you can regenerate it. Other clips using that shot also follow the new version.

Select a clip to edit its subtitles by timecode in the inspector. Select a line on the subtitle track to see the original text. The change applies only to the selected line. A repeated line in the same shot and the same shot reused elsewhere are not affected. When you split a clip, the second half keeps the rewritten text. If you trim a line out of a clip, its rewrite reappears when you extend the clip to include it again. When you delete a clip, its rewrites are removed too. The change is saved only in the current edit timeline. The script dialogue stays the same and no voiceover is generated again. Click **Restore original** to undo it. If the script dialogue changes later, the old rewrite no longer applies and the subtitle shows the new dialogue. Subtitle style applies to the whole video and cannot be set per line. The final cut, animatic, and Jianying draft use the rewritten text. Earlier revisions still show the original line.

After typing, click **Save**. If the original line in the script changes before you save, ArcReel rejects the entire edit. Check the new line before editing the subtitle again. Closing the inspector keeps your input. Until you save, **Export** is unavailable and you cannot insert media or drag clips. Selecting another line or clip, or switching cut or stage, asks whether to save or discard.

If another window or the Agent saves the same edit timeline first, your change is not submitted. The page keeps it as a draft and shows the latest revision number and change summary. Check it, then click **Redo on latest revision** or **Discard changes**. If loading the latest revision fails, the draft stays and leaving still asks first. Click **Retry**; you can redo only after the latest revision loads. While a draft exists or a save is in progress, **Export** is unavailable until the latest revision loads. If reloading fails after a successful save, click **Retry** to read the result without submitting the edit again. Updates to other cuts in the same episode preserve your selected export format.

If another window deletes the current cut, this page keeps your unsaved input and drafts without switching to another cut. Keep this page open and restore the original cut from the project trash in another window. If this page still shows the cut as missing, click **Retry**. To drop your edits, click **Discard changes**.

In **Edit**, select a timeline, save your changes, and click **Export**. Check the timeline name, revision, and counts of video clips, stills, and placeholders before choosing a format.

- **Final cut** renders an MP4. Open a **Jianying draft** in Jianying Desktop to continue editing. Both need video covering each clip’s in and out points.
- **Images ZIP** includes original images in clip order. **Storyboard PDF** shows each image, shot ID, start time, and duration. **Preview MP4** plays the boards with the edit’s timing, holds, transitions, available narration, subtitles, and music. These three formats require a storyboard image and a known range for each clip. They work without an Agent or video model. Reference video projects can export a final cut or a Jianying draft.

The dialog lists issues that affect the selected format and options, such as overlapping narration, long holds, or characters missing from the subtitle font. Yellow items are warnings and do not stop you from exporting. Red items block the current selection, such as a final cut with narration that is missing its voiceover. Fix the issue, or choose a format or option it does not affect. Click an issue to go to its clip.

Check missing clips and per-shot prices under **Final cut MP4** or **Jianying draft**. Click **Locate clip** to return to the timeline. Follow the prompts to add a missing storyboard image or set up a video model. A shot used three times can leave three gaps, but it is quoted and generated once. If the expected video ends before the out point, select a longer version or adjust the cut. Generating missing videos is a separate action.

ArcReel creates tasks only for shots you confirmed that still lack video when each task is submitted. If another window adds the video first, the receipt lists the skipped shot. If the submission check finds that the video is too short, the receipt flags it. Check the clip and select a longer version or adjust the out point. If the cut changes during submission, tasks already queued continue to run. Reopen **Export** and check the latest revision and remaining gaps before submitting again.

Click **Download** when the task finishes. Reopen the timeline to see progress and results. If another revision is exporting the same output, wait for it to finish. Images ZIP, Storyboard PDF, and Preview MP4 show the revision of the available file. Click **Download previous file** to retrieve the previous export. Exporting again replaces the previous file for that format and option set. Download it first if you need to keep it.

With authentication enabled, each click on **Download** or **Download previous file** requests a single-use link. If the download is interrupted, click the button again. If another export has replaced the selected file, the download stops. Reopen **Export** and check the file version before downloading again.

Each combination of **Final cut** options is saved separately.

- **Narration version**: available only to TTS voiceover projects, defaulting to **With narration**. A narration longer than its clip is mixed in at its full length; it is not shortened, later narrations are not shifted, and the issue list reports the overlap. Whatever runs past the end of the final cut is cut off.
- **Burn in subtitles**: checked by default. Subtitles are drawn into the video frames and cannot be turned off during playback; the font is the bundled Source Han Sans. When subtitles contain characters this font lacks, the issue list names those characters.

For background music, open **Audio** in the media bin, click the upload button next to **Music**, and upload MP3, WAV, or M4A audio (up to 100 MB). ArcReel measures the loudness once during upload and brings every BGM to the same loudness level; near-silent audio cannot be uploaded. BGM belongs to the whole project, so edit timelines in every episode can use it. Click the play button to audition a track, then click **+** beside its name to place it at the playhead. Drag it on the music track to move it, or drag its edges to trim it. Adjust its start, in and out points, volume, and fades in the inspector, or delete the placement. You can also ask the Agent to place BGM; when the BGM is shorter than the timeline, the Agent places another section after it. Only one BGM plays at a time; any part past the end of the edit timeline is cut off with a 1-second fade-out at the cut. Both the final cut and the Jianying draft mix in the BGM. Uploaded BGM files cannot be deleted from the page yet.

Waveforms on the narration and music tracks show audio peaks for the active portion of each clip. They update when you trim music or zoom the timeline. A thin line appears while audio loads or if the browser cannot decode it.

Before exporting, check the following items.

- clip order;
- aspect ratio;
- the actual duration of each clip;
- alignment between narration and visuals;
- whether background music is needed;
- whether adjacent clips need transitions.

In the inspector, choose **Dissolve**, **Fade through black**, or **Fade through white** between a clip and the next one. Other transitions from earlier versions are kept and exported but cannot be newly selected. Dissolve blends the two pictures across the cut. The other two transitions fade through black or white in the preview.

### 7.2 Export a Jianying draft {#export-jianying-draft}

To refine the edit in Jianying, click **Export** and select **Jianying draft**. See the [Jianying Draft Export guide](./jianying-export.md) for detailed steps.

To move a project, export a backup from project settings. The project ZIP includes timelines and their revision history but excludes files you can export again. To keep the exact files you delivered, download and save them separately.

## 8. First Project Completion Checklist {#first-project-checklist}

Do not define completion as "every asset has been generated once." At a minimum, make sure that:

- Character designs have been reviewed;
- References for key props and scenes have been reviewed;
- The shot structure is sound;
- Subjects and directions of motion connect across adjacent shots;
- Video clips have no obvious generation failures;
- Costs are within the expected range;
- At least one episode can be rendered successfully;
- The project has been backed up or archived at least once.

## 9. Next Steps {#next-steps}

- Read [Workflows and Modes](./workflows.md) to choose a more suitable production path;
- Read [Provider and Model Configuration](./providers.md) to establish quality, speed, and cost tiers;
- Read [Deployment and Operations](../ops/deployment.md) to configure a production environment and backups;
- If you encounter a problem, see the [FAQ](./faq.md).
