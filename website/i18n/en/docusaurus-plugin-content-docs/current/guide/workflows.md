---
id: workflows
title: Workflows and modes
description: Choose the right content mode, video generation method, and review gates before spending on generation.
sidebar_position: 2
---

# Workflows and modes {#workflows}

ArcReel breaks video production into reviewable stages so you lock down text and still frames before spending on video generation. This guide explains how to pick a content mode, a generation method, and review checkpoints before you start.

## Two independent choices {#two-dimensions}

When you create a project, you choose both a **content mode** and a **generation method**. They are independent and cannot be changed after creation:

- **Content mode** controls how scripts and speech are structured (dialogue-driven, narration-driven, or single-episode ad copy). It is separate from whether your source file is a novel or a screenplay.
- **Generation method** controls what the video model receives, either a storyboard frame as the first frame or asset reference images directly.

### Mode selection table {#mode-selection-table}

| Goal | Content mode | Recommended generation method |
|---|---|---|
| Novel recaps, storytelling, commentary shorts | Narration | Storyboard to Video to approve each frame before animating |
| Serialized drama, character dialogue, scripted shorts | Drama | Storyboard to Video to lock framing, or Reference to Video to anchor characters directly from asset sheets |
| Product demos, conversion spots, fixed-length ads | Ad | Match your video model's image-input support and validate product accuracy with real photos first |
| Multiple shots in one scene that need shared framing and style | Narration or Drama | Storyboard to Video with Grid composites during batch image generation |

Before creating a project, verify that your video model supports the chosen generation method and input limits in [Provider and model configuration](./providers.md).

## Content modes compared {#content-modes}

| Aspect | Drama | Narration | Ad |
|---|---|---|---|
| Narrative unit | Scenes, character action, and dialogue | Voiceover pacing paired with visuals | Audience, selling points, and call to action |
| Episode count | Multiple episodes | Multiple episodes | Single episode |
| Speech handling | The video model voices dialogue. Separate narration supports TTS or post-production recording | TTS narration or post-production recording | TTS for voiceover copy or post-production recording |
| Review focus | Wardrobe continuity, eyelines, spatial layout, dialogue fit | Narration length per shot, visual variety beyond literal text, proper-noun pronunciation | Product shape and logo fidelity, opening hook, claim compliance |
| Best fit | Novel adaptations, animated series, finished screenplays | Story recaps, history or explainer videos, narrated product intros | Product spots, feature demos, brand shorts |

Your source material also shapes early work:

- **Novels** work well with Agent-assisted episode splitting and adaptation. Start with one self-contained chapter to validate style and providers instead of importing a full book at once.
- **Finished screenplays** keep dialogue and voiceover verbatim and follow the author's cast list. Keep extras and establishing shots out of long-term assets.
- **Product material** works best with multi-angle real product photos plus a brief covering audience, selling points, and prohibited claims. Ad projects feed uploaded product originals directly as references without requiring generated sheets.

## Video generation methods compared {#video-production-routes}

| Aspect | Storyboard to Video (one by one) | Storyboard to Video (Grid) | Reference to Video |
|---|---|---|---|
| Video input | One storyboard image as the first frame (optional end frame) | Multi-shot composite image split into individual first frames | Asset images referenced with `@` directly in shot text |
| Strengths | Predictable framing, widest provider coverage, simple single-shot redo | Stronger wardrobe, style, and camera consistency across consecutive shots | Skips storyboard generation and anchors characters or products directly |
| Trade-offs | Constrains mainly the opening frame; motion can still drift | Lower per-cell resolution; unavailable for Ad projects | Requires multi-reference video models; composition is less constrained |
| Best fit | First projects, standalone shots, switching video providers | Continuous dialogue scenes and multi-shot beats where drift hurts | Mature reference-video models, strong asset sheets, identity-critical shots |

In the workbench Storyboard to Video workflow, asset sheets are used during storyboard generation and video generation sends only the storyboard image as the first frame and any selected end frame by default. Reference to Video sends `@`-referenced asset sheets directly to the video model. For step-by-step asset sheets, grid sizing rules, reference caps, and batch queues, see [Assets and storyboard production](./assets-and-storyboard.md). For continuous long takes and end-frame chaining, see [Long shots and continuous transitions](./assets-and-storyboard.md#long-shots).

## Four workbench stages and review gates {#production-stages}

Work moves through **Script**, **Assets**, **Storyboard**, and **Edit**. You or the Agent can draft at any stage, then review before moving forward.

```mermaid
flowchart LR
    A["Script"] --> B["Assets"]
    B --> C["Storyboard"]
    C --> D["Edit and export"]
    C -. "Revise prompts or assets" .-> B
    D -. "Fill missing clips or redo shots" .-> C
```

1. **Script.** Import source text, split episodes, and write shot text, dialogue, durations, and asset mentions. You can complete scripts without configuring a video model.
2. **Assets.** Set the appearance of characters, looks, scenes, variants, props, and products across episodes in **Project assets**. Compare versions using the reference images and scores out of 100.
3. **Storyboard.** Generate storyboard images, videos, and narration for individual shots or in batches. Check **Auto-picked** versions against the script and first frame. After a batch finishes, ArcReel waits up to 8 seconds before waking the Agent with the available [evaluation summary](./assets-and-storyboard.md#media-evaluation). The Agent can check pending evaluations or selections later for free. It can ask shot-specific plot or product questions with `evaluate_media`, which may incur charges.
4. **Edit.** Assemble the timeline, arrange clips, and [check the source video and cut points](./editing-and-export.md#trim-ending). Adjust transitions, [preview narration](./editing-and-export.md#voiceover-and-speech), proofread subtitles, and add music. You can fill missing narration on this timeline before exporting a final video or Jianying draft.

You can collaborate with the embedded Agent in any stage. State the exact stopping point in your prompt, such as drafting the first scene and registering assets without generating images yet. To apply genre or model-specific guidelines, enable skills under [creative skills](./agent-engines.md#skills).

### Review gates {#review-gates}

Reviewing early prevents expensive rework downstream.

| Review gate | Pass criteria | What to do when it fails |
|---|---|---|
| Script check | Clear episode arc, accurate asset mentions, realistic line lengths | Edit shots or split long lines instead of generating all sheets |
| Asset sheet check | Accurate character identity, outfit, and product details | Regenerate or upload sheets instead of batching storyboards on flawed references |
| Small sample | 2 to 4 shots hit target framing, style, motion, and duration | Refine prompts, references, or models instead of running the full episode |
| Narration audition | Natural voice, pace, and pronunciation on proper nouns | Adjust the text, voice, or speed. Preview one shot before selecting the rest for batch generation. |
| Edit preview | Smooth pacing, accurate subtitles, balanced music, target runtime | Fill gaps, trim clips, or adjust transitions before final render |

## Consistency practices {#consistency-practices}

### Characters {#consistency-characters}

- Keep age, hairstyle, build, and core wardrobe fixed in the base description instead of rewriting appearance per shot.
- Use clean, uncluttered backgrounds on reference sheets so unrelated objects do not leak into shots.
- Give main characters distinct silhouettes and color palettes so models separate them reliably.
- Register outfit changes or transformations as separate looks under **Character looks** rather than changing clothes ad hoc inside shot prompts.

### Scenes {#consistency-scenes}

- Build scene sheets for recurring locations to anchor layout and signature landmarks.
- When one location needs a reverse angle, a corner of the room, or different light such as night, register it as a [scene variant](./assets-and-storyboard.md#scene-variants) of that scene rather than adding another scene or rewriting it ad hoc inside one shot prompt.
- Keep lighting and time of day steady within a scene unless the story transitions.
- State character facing and spatial position in shot descriptions to prevent jump cuts in shot-reverse-shot dialogue.

### Props and products {#consistency-props}

- Create prop assets for plot-critical objects.
- Supply multi-angle real photos for ad products and avoid asking models to invent text, logos, or structural details.
- When details drift in one shot, redo that shot rather than trying to hide drift in later cuts.

## Cost control principles {#cost-control-practices}

- **Validate small before batching.** Test 1 to 2 characters and 2 to 4 shots to confirm style, model fit, and turnaround time before scaling up.
- **Match model tier to shot importance.** Use higher-tier models for reference sheets and hero shots, and balanced models for routine cuts.
- **Approve stills before video.** Video costs far more than images. Confirm storyboard frames before starting video generation.
- **Redo only what changed or failed.** Default batch runs fill missing items only and preserve approved outputs.
- **Keep Agent sessions lean.** Start a new session across stages or isolated shot edits, lower reasoning effort for routine tasks, and use a decision model for media screening. See [Manage session context and token spend](./agent-engines.md#session-cost-and-context).
- **Check estimates before and usage after.** Inspect pre-submission estimates and review actual records in **Usage & cost**. See [Billing and cost estimation](./providers.md#billing).
