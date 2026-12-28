---
id: architecture
title: Architecture
description: Understand ArcReel module boundaries across frontend, backend, Agent runtime, generation queue, and extension points.
sidebar_position: 1
---

# Architecture {#architecture}

This guide is for ArcReel contributors. It maps system layers, data storage, the generation queue, and extension entry points. For local setup and test commands, see the [Contributing guide](./contributing.md).

## System layers {#overview}

ArcReel organizes source text, scripts, assets, storyboards, and editing into a reviewable pipeline where every stage leaves editable outputs. Provider calls, cost estimation, and failure recovery stay decoupled from creative stages.

```mermaid
flowchart TB
    CREATOR["Creator"] --> UI["React workbench"]
    UI --> API["FastAPI · REST / SSE"]
    EXTERNAL["External Agent"] --> MCP["Remote MCP"]
    API --> AGENT["Embedded Agent runtime"]
    AGENT --> TOOLS["Agent tool definitions"]
    MCP --> TOOLS
    API --> SERVICES["Application services"]
    TOOLS --> SERVICES
    SERVICES --> CORE["Core library · Projects, artifacts, billing"]
    SERVICES --> QUEUE["Generation queue"]
    QUEUE --> CALLS["Provider channels"]
    CORE --> FILES["Project files and material store"]
    CORE --> DB["SQLite / PostgreSQL"]
    QUEUE --> DB
```

| Layer | Responsibilities and entry points |
| --- | --- |
| `frontend/` | React SPA (`frontend/src/main.tsx` and `frontend/src/router.tsx`) that calls REST endpoints and receives chat and project updates over SSE. |
| `server/` | FastAPI routers, application services, the embedded Agent runtime, and the remote `/mcp` endpoint. |
| `lib/` | Domain rules for projects, artifacts, generation queues, capability evaluation, and storage infrastructure. |

### Core library and server boundary {#core-server-boundary}

Dependencies point strictly from `server/` to `lib/`. Domain rules and infrastructure live in `lib/`, while HTTP routers, SSE streaming, and cross-domain orchestration live in `server/`. `import-linter` contracts in `pyproject.toml` enforce this direction and keep HTTP framework imports out of `lib/`.

## Workbench and API {#frontend-layer}

`server/routers/` exposes HTTP routes for projects, tasks, generation, timelines, and settings. Chat streams and project updates flow over SSE so the workbench refreshes only affected scopes and skips highlight notices for its own window writes. For proxy buffering rules, see [Remote access and HTTPS](../ops/remote-access.md).

`frontend/src/components/studio/` organizes UI components by workspace and stage, and `frontend/src/stores/` holds shared client state. Task and artifact status is decided by the backend.

| Area | Entry points |
| --- | --- |
| Shell and navigation | `components/studio/shared/GlobalShell.tsx`, `components/studio/StudioWorkbench.tsx`, and `components/studio/system-settings/` |
| Project settings and trash | `components/studio/settings/` (`useProjectSettingsEditor.tsx` shared edit unit) and `components/studio/settings/files/` |
| Post-write refresh and config status | `frontend/src/stores/projects-store.ts`, `frontend/src/actions/refreshAfterWrite.ts`, and `frontend/src/stores/config-status-store.ts` |
| Storyboards and batch generation | `components/studio/shots/` (`episode-shots.ts`, `shot-draft.ts`) and `frontend/src/actions/generation.ts` |

The workbench loads the initial project view via `GET /api/v1/projects/{name}/workspace` (manifest, episode summaries, and asset fingerprints) and fetches episode scripts and asset details on demand. Concurrent identical reads coalesce in the service layer through `RequestCoalescer`. Script, source-text, and timeline writes check revision numbers under project or timeline write locks and return HTTP 409 on stale revisions.

### Split composites and keep images {#grid-and-image-review}

The workbench requests `GET /grids?review_episode=1` to list composites awaiting review in episode 1. This list and the batch estimate use the same artifact manifest. It lists only completed, usable composites that have yet to be split. Omit the parameter for all records.

For composite review, `GET /grids/{grid_id}/preview` returns a PNG and its SHA-256 digest in the `X-ArcReel-SHA256` response header. The workbench sends this digest as `expected_sha256` to `POST /grids/{grid_id}/split`. The server checks the digest against the snapshot it uses for splitting. If the digest differs, the composite has already been split, its manifest entry is no longer valid, or all member shots have been removed from the episode, the server returns HTTP 409 and leaves storyboard images and their versions unchanged. Omitting the field still splits the current composite.

The Storyboard stage shows the entire composite. The split endpoint and the MCP tool `split_grids` apply each composite to every member shot still in the script. Each shot receives a new storyboard version. The tool takes composite IDs in `grid_ids`. **Discard** calls `DELETE /grids/{grid_id}` to move an unsplit composite and its versions to Project Trash.

Each cell depends on the opening image prompt, independently of the video prompt. After splitting, you can regenerate one shot or run an `image_edit` task to create a version based on its current storyboard image. Editing preserves the original prompt.

Asset sheet status rows and the shot status field `storyboard_stale_diff` provide the reasons for changes in `reasons`, the original and saved text in `previous_text` and `current_text`, and the image snapshot in `snapshot`. The banner at the top of the card expands inline to show phrase-level edits and the snapshot. Keeping an image uses `keep_token` to verify the selected version and its inputs. Read the status again if either changes. The original generation record stays intact. Both manual version switches and **Keep existing image** record `manual_selection_at` so background selection respects the creator’s choice.

To keep affected images when editing assets or scripts, pass `keep_existing_images: true` to the MCP tool `upsert_project_assets` or `patch_episode_script`. The REST `PATCH` endpoints for asset items and derivatives also accept this flag when updating descriptions.

To keep an asset sheet separately, read `unit_id` and `keep_token` from the same row of `GET .../asset-sheets/status` or `get_asset_sheet_status`. Send both to `POST .../asset-sheets/keep` or `keep_asset_sheet`. For a storyboard image, read `storyboard_stale_diff.keep_token` from `GET .../episodes/{episode}/shot-status`. Send the token with `episode_id` and `unit_id` to `POST .../storyboards/keep`.

### Edit units and leave guards {#edit-unit-and-leave-guard}

`components/shared/edit-unit/useEditUnit` manages saved snapshots, dirty state, and save lifecycles for forms, while `LeaveGuardProvider` prompts before leaving a view with unsaved changes. Immediate actions run outside edit units.

### Mobile layout and touch contract {#mobile-layout-contract}

Desktop and mobile share the same routes, state projections, and component trees rather than maintaining parallel pages:

- **Single breakpoint**: JavaScript (`MOBILE_BREAKPOINT_PX`, `planStudioLayout`) and CSS (`--breakpoint-md`, `@media (width < 768px)`) share `768px`. Below `768px`, the workbench enters `mode: "mobile"` with a full-width stage.
- **Mutually exclusive overlays**: The mobile sidebar, inspector, edit bin, and Agent panel coordinate through `mobileOverlay` in `useStudioStore` and reuse `MobileSheet`. New mobile overlays must integrate with this model or `Dialog` instead of adding ad-hoc booleans.
- **Touch and gestures**: Hover-only reveals must be gated behind `@media (hover: hover) and (pointer: fine)` (enforced by ESLint `arcreel/no-ungated-hover-reveal`). Reordering uses `SortableList` with `TouchSensor` or explicit tap controls, and canvas or timeline views separate native scroll from drag `touch-action`.
- **Regression guard**: `frontend/e2e/live/mobile-smoke.spec.ts` checks zero horizontal overflow, zero clipped overlays, full-width stage geometry, and notification sheet return on a `390×844` touch viewport.

## Agent runtime {#agent-runtime}

Embedded Agents run through the unified driver interface in `server/agent_runtime/` supporting Claude Code, Codex, Pi, and shared ACP harnesses. See [ADR 0017](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0017-engine-and-session-binding.md) and [ADR 0019](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0019-tool-risk-and-authorization.md).

| Capability | Entry points and contracts |
| --- | --- |
| Shared tool definitions | `server/agent_toolset/` defines tool schemas and risk levels once for both embedded loopback MCP (`server/mcp/session_mcp.py`) and external `/mcp`, with unified async batch handles. See [ADR 0010](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0010-generation-batch-receipts.md) and [ADR 0027](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0027-agent-host-trust.md). |
| Session serialization and wakeup | `keyed_locks.py` serializes user turns, model switches, forks, and autonomous wakeups per session; durable completion tracking reconciles async batch wakeups. See [ADR 0018](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0018-conversation-delivery.md). |
| Single-level delegation | Loopback MCP exposes `delegate_task` only to top-level sessions. Child sessions inherit the parent connection, model, and permission ceiling. |
| Portable memory | Global facts live in `users/<user_id>/memory-facts.json` and project facts in `.arcreel/memory-facts.json`, written atomically under per-scope locks. See [ADR 0020](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0020-portable-agent-context.md). |

All projects share `agent_runtime_profile/AGENTS.md`. `lib/agent/skill_files.py` resolves skills in order of enabled project, global, and built-in versions, and `lib/agent/profile_manifest.py` syncs active skills into `.agents/skills/` alongside Claude Code links and a `CLAUDE.md` bridge.

`agent_runtime_profile/.agents/skills/` maintains six built-in creative and adapter skills (`generate-script`, `generate-assets`, `generate-storyboard`, `edit-video`, `skill-creator`, and `adapt-custom-endpoint`). On release, `.github/workflows/sync-public-skills.yml` publishes all six built-in skills plus `skills/setup-arcreel-skills/` (seven skills total) to the public `ArcReel/skills` mirror. After editing built-in skills, run `uv run python scripts/lint_agent_runtime_profile.py` to check tool names, links, and eval fixtures.

### Media evaluation tool {#evaluate-media}

Both MCP hosts expose the read-only `evaluate_media` tool only when the active decision model accepts images or video. Discovery reads the cached target. After configuration changes, clients subscribed to `notifications/tools/list_changed` should refresh the list. Other clients can call `tools/list` again. The schema reflects the active input types and question kinds.

Send up to 32 `targets` of kind `target` or `material`, optional shared `context`, and a `questions` map keyed by question name. Each entry has `instructions` and a `kind` of `binary`, `choice` (with `choices`), or `score` (with ordered `levels`). External clients also specify `project`. Each entry in `evaluation.items` contains named answers and, for video, local signals. The ledger records one `media_evaluation` call.

Saving an output immediately frees its generation slot. `PostGenerationCoordinator` evaluates versions in the background and selects a candidate once the group finishes generation and evaluation. Each automatic evaluation sends a quality score request and independent yes-or-no questions (`BinaryQuestion`, encoded as `noul`) in one request. For native video, the model checks roughly one-second windows without seeing local detection results. ArcReel combines the answers with FFmpeg measurements and frame presentation timestamps (PTS) to locate a safe out-point. A cut qualifies only if `before_cut_intact` confirms that the picture is intact just before it and stays broken afterward. Contact sheets support visual screening only. They cannot verify dialogue or yield a suggested out-point.

Single-target and multi-candidate batches share the same eight-second wait limit, measured from the last task’s completion. Background work continues after the deadline. At wakeup, ArcReel rereads the versions and states for `generation_result.items[]`. If `evaluation_state` or `selection_state` is `pending`, use `list_resource_versions` later to read the saved `evaluation` for free. Avoid repeating the check with `evaluate_media`. Pending and dismissed results (`dismissed=true`) omit `recommended_out_sec`.

The workbench uses `MediaInspectionCard` to show quality alerts for a media version. In Assets, the strip sits below the asset image preview or look thumbnail. In Storyboard, it sits below the stage preview and follows the selected media. Side-by-side mode labels each alert by media type. The prompt editor opened from Edit also shows alerts.

In Edit, the inspector matches findings to the clip’s video version and shows the alert strip below **In**, **Out**, and **Hold** in **Trim & hold**. If the clip ends at or before the suggested cut, both the overview and the clip inspector hide the ending alert. If the clip starts at or after the cut, the inspector shows the alert without a trim button. The inspector offers `SetTrim` only when the cut falls strictly between the in and out points. The usual revision checks, undo, and redo apply.

For shot videos, `split` and `set_trim` accept `expected_video_version`. To apply a recommendation, pass the evaluated version and `use_recommended_out=true` to `set_trim`. Keep `trim.source_in` and shorten `trim.source_out` to the suggested value. On HTTP 409 (`video_version_conflict` or `recommendation_conflict`), reread `get_timeline` and `list_resource_versions`. Only **Dismiss** hides the alert for that version across all stages.

## Project data and materials {#project-and-asset-model}

`lib/infra/data_root_layout.py` is the single source of truth for data-root paths. Each project folder contains `project.json`, source files, scripts, material indices, and output artifacts.

- **Material identity vs. storage location.** Projects reference material identities while raw bytes live in local storage or S3-compatible object storage, and provider asset-library links bind to specific content versions. Moving storage preserves content identity and artifact currency. See [ADR 0021](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0021-material-retention.md), [ADR 0022](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0022-provider-asset-scope.md), and [ADR 0023](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0023-portable-projects.md).
- **Instance database vs. project version history.** `lib/db/` stores accounts, credentials, tasks, and usage with async SQLAlchemy and Alembic (SQLite or PostgreSQL; see [Deployment and operations](../ops/deployment.md) and [Migrate to PostgreSQL](../ops/migrate-to-postgres.md)). `lib/artifacts/` stores each project's version history in its own `versions/history.sqlite3` (WAL mode) and exports logical `versions/versions.json` inside project ZIP archives rather than live SQLite files. See [ADR 0012](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0012-artifact-selection-and-currency.md).

## Generation queue and providers {#generation-queue}

`lib/generation/` persists generation jobs and schedules worker concurrency per provider and media type, while local FFmpeg renders run serially. Web and MCP share one pipeline of read-only estimation (`generation/estimate`), admission and queueing (`generation/submit`), and batch receipts, coordinated with asset admission locks. See [ADR 0009](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0009-action-admission.md) and [ADR 0010](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0010-generation-batch-receipts.md).

### Provider layering {#provider-abstraction}

Cross-media capability evaluation and channel assembly follow an acyclic dependency order enforced by `import-linter`:

| Module | Responsibility |
| --- | --- |
| `lib/capabilities/` | Pure capability kernel combining model catalog entries, endpoint protocol limits, and overrides into immutable snapshots without config, database, or network access. |
| `lib/config/` | Low-level reads for global/project settings, credentials, and preferences. |
| `lib/backends/` and `lib/custom_provider/` | Text, image, video, audio, and decision backend protocols, built-in and custom endpoint descriptions, standalone endpoint-definition decoding, and settings capability views. |
| `lib/video_runtime/` | Provider channel assembly, single-model connectivity checks, and video job recovery. |

See [ADR 0013](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0013-catalog-and-provider-models.md), [ADR 0015](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0015-request-capabilities.md), and [docs/api-docs](https://github.com/ArcReel/ArcReel/tree/main/docs/api-docs).

### Cancellation, recovery, and usage {#cancellation-and-cost}

Creators can cancel queued jobs, and client disconnects do not cancel running jobs. On shutdown, ArcReel stops claiming queued jobs, closes active SSE streams, and waits within the grace period for short tasks and embedded Agent sessions to finish. After restart, `lib/generation/restart_recovery.py` polls eligible running video jobs using their saved provider job IDs to avoid double billing, and marks other interrupted tasks failed. See [ADR 0011](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0011-generation-recovery.md).

Channels and harnesses report actual request usage. Cost estimates match usage against catalog pricing, while subscription usage is excluded from metered totals. See [ADR 0016](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0016-usage-and-api-estimates.md).

## Editing and export {#video-composition-and-export}

Each episode can hold multiple independent timelines. Timeline writes validate the base revision under a per-timeline write lock and keep revision snapshots. Preview playback, animatics, final video renders, and Jianying drafts share one schedule builder (`place_timeline`), and video exports share the FFmpeg pipeline in `lib/final_cut/`. See [ADR 0007](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0007-independent-timeline-revisions.md), [ADR 0008](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0008-shared-playback-schedule.md), and [Jianying export](../guide/jianying-export.md).

## Access control and trust boundaries {#sandbox-and-security}

The web workbench authenticates with username/password login and JWT Bearer tokens (`Authorization: Bearer`), while external Agents call `/mcp` with revocable `arc-` access tokens. Embedded sessions expose four permission levels based on server-declared tool risks, and delegated child sessions cannot exceed their parent's ceiling. See [ADR 0001](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0001-project-write-boundary.md), [threat-model.md](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md), and [Session permissions](../guide/agent-engines.md#permissions).

## Extension points {#related-docs}

Before starting a new feature, review [GLOSSARY.md](https://github.com/ArcReel/ArcReel/blob/main/GLOSSARY.md) and [docs/adr/](https://github.com/ArcReel/ArcReel/tree/main/docs/adr).

### Add a provider {#extend-provider}

1. Document the upstream API and existing entry points in [docs/api-docs](https://github.com/ArcReel/ArcReel/tree/main/docs/api-docs).
2. Implement authentication, request formatting, response parsing, error mapping, and async polling/recovery in `lib/backends/` or endpoint definitions.
3. Add model definitions, capability metadata, and pricing to the official catalog repository; the release workflow syncs and validates built-in providers automatically. See [ADR 0013](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0013-catalog-and-provider-models.md).
4. Add tests for capability evaluation, usage reporting, and error paths, and update [Providers and models](../guide/providers.md).

### Add a workflow stage {#extend-workflow-stage}

Define verifiable inputs, completion criteria, and outputs derived from project state. Once human review checkpoints, billing admission, and version semantics are settled, implement rules in `lib/`, expose services and Agent tools in `server/`, wire the workbench UI and creative skill, and verify end-to-end flow against [Workflows](../guide/workflows.md).
