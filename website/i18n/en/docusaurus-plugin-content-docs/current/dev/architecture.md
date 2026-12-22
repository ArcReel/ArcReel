---
id: architecture
title: Architecture
sidebar_position: 1
---

# Architecture {#architecture}

This page introduces ArcReel's system boundaries, data flow, and extension points for contributors. For local development and testing, see the [contributing guide](./contributing.md).

## System boundaries {#overview}

ArcReel organizes assets, scripts, generation, and editing into a reviewable production workflow. Each stage leaves results that creators can continue editing. Provider selection, billing, and recovery for external generation are independent of the creative workflow.

```mermaid
flowchart TB
    CREATOR["Creator"] --> UI["React workspace"]
    UI --> API["FastAPI · REST / SSE"]
    EXTERNAL["External agent"] --> MCP["Remote MCP"]
    API --> AGENT["Embedded Agent Runtime"]
    AGENT --> TOOLS["Agent tool declarations"]
    MCP --> TOOLS
    API --> SERVICES["Application services"]
    TOOLS --> SERVICES
    SERVICES --> CORE["Core library · projects, artifacts, and billing"]
    SERVICES --> QUEUE["Generation queue"]
    QUEUE --> CALLS["Backends"]
    CORE --> FILES["Project data and material storage"]
    CORE --> DB["SQLite / PostgreSQL"]
    QUEUE --> DB
```

| Layer | Entry points and responsibilities |
| --- | --- |
| `frontend/` | The React workspace reads and writes projects and configuration over REST and receives conversation and project updates over SSE. |
| `server/` | Wires HTTP, the embedded Agent, and remote MCP, and coordinates use cases across domains. |
| `lib/` | Owns rules for projects, artifacts, and tasks and provides database, material storage, and provider access. |

### Core library and server boundary {#core-server-boundary}

Dependencies point from `server/` to `lib/`. The core library owns domain logic and infrastructure. The server owns HTTP routes, the SDK integration, SSE, and use case coordination. Simple routes can call the core library directly. Application services handle use cases shared across entry points or requiring coordinated transactions and compensation. The import-linter contracts in `pyproject.toml` check this dependency direction and keep HTTP frameworks out of the core library.

## Workspace and API {#frontend-layer}

`server/routers/` exposes HTTP endpoints for projects, tasks, and settings. Conversation SSE streams Agent replies, and project SSE tells the workspace when to reread a project. Task queries and active task snapshots provide execution progress and restore the display after reloads, disconnects, or across projects. For reverse proxy configuration, see [Reverse Proxy and HTTPS](../ops/deployment.md#reverse-proxy-and-https).

`frontend/src/components` organizes interfaces by page and workspace. `frontend/src/stores` holds state shared across views. The backend determines task and artifact status.

| Change | Entry points |
| --- | --- |
| Page layout and scrolling | The lobby, asset library, and global settings share `components/studio/shared/GlobalShell.tsx` and its persistent top bar. `components/studio/system-settings/` manages settings sections and save bars. The project workbench lives in `components/studio/StudioWorkbench.tsx`. |
| Settings deep links and return targets | Project settings live at `/app/studio/:project/settings?tab=` and are rendered by `components/studio/settings/` in six parts: Basics, Style, Models, Voice, Project memory, and Files & backup. The four form parts share the edit unit from `components/studio/settings/useProjectSettingsEditor.tsx`; **Back to workbench** in the sidebar returns to the latest workbench location of the same project recorded on this device. If local storage is unavailable, the return target stays in memory. After a reload, the project settings page falls back to the current project’s entry point. Global settings deep links and return targets are in `frontend/src/app-routes.ts` and `components/studio/shared/return-to.ts`, the project files and trash components live in `components/studio/settings/files/`, and the legacy project `/files` address only redirects |
| Project refresh and configuration issues | `frontend/src/stores/projects-store.ts` coalesces refreshes. Writes refresh through `components/canvas/shared/refreshAfterWrite.ts`. `frontend/src/stores/config-status-store.ts` exposes issues by settings section. |
| Workbench **Storyboard** stage | `components/studio/shots/`: `episode-shots.ts` provides the current episode's shot read model, revision, and browsing state (filter, episode grid, selection) shared by the filmstrip, inspector, episode grid, and viewer. `shot-draft.ts` keeps per-shot drafts keyed by project, episode, and shot ID. On a conflict within the same shot, it retains the draft. After the author accepts the latest revision, only fields that still differ are submitted. Paid buttons and batch lists share `generation/estimate`; submissions are enqueued only through `actions/generation.ts`, and estimate and per-item receipt copy lives in `components/shared/generation/generation-text.ts`. |

The workspace endpoint `GET /api/v1/projects/{name}/workspace` returns the project ledger, episode summaries, and asset fingerprints. Its summary uses `currency: "registered"`, counting available artifacts from manifest registration and file presence and reporting video units requiring replanning without returning all episode script bodies, evaluating project-wide artifact currency, or scanning all scripts for derivative references. Episode scripts and asset-sheet currency come from their respective detail endpoints on demand. The legacy project-detail endpoint `GET /api/v1/projects/{name}` remains available during the transition and continues to return all episode script bodies, `verified` summary counts evaluated against artifact bases, and project-wide derivative reference annotations; it carries significantly higher overhead on large projects, so new consumers should prefer `/workspace` paired with per-episode and asset endpoints. Opening an episode directly fetches the ledger and the default episode script in parallel. When the script request includes `X-ArcReel-Optional-Read: 1`, a missing file returns HTTP 200 with JSON `null`. An ordinary read of a missing file returns 404. The initial request can include `X-ArcReel-Script-Version: include` to receive a file identity in the matching response header, or `missing` when the optional-read header is also present and the file is absent. A stream opened with `X-ArcReel-Active-Episode` includes that episode, its bound filename and its file identity in the initial `snapshot.episode_script`. The workspace checks the speculative read against this baseline before using the script. When the stream is delayed, `X-ArcReel-Script-Version: only` checks just the target file identity. The asset page can request `asset-sheets/status?include=appearances`. The response lists appearances in broadcast and script order. An incomplete scan returns `appearances: null` and `referenced: null` for derivatives without a known reference.

Project settings save the story before the aspect ratio and other settings. `PATCH /api/v1/projects/{name}/overview` returns the full `overview` and the project's `updated_at` from the same write. If the subsequent refresh fails, the editor compares that timestamp with `project.metadata.updated_at` in the workspace snapshot to keep the newer story. Discarding unsaved edits preserves confirmed changes.

When a project has a complete, nonempty, unacknowledged upgrade report, `/workspace` includes a top-level `migration_report` even for lightweight and episode-specific reads. Keep it separate from `project`. Send the exact `migrated_at` value you received to `POST /api/v1/projects/{name}/migration-report/acknowledge`. On `acknowledged: false`, reload the workspace to check whether the report was updated or already acknowledged.

Each workbench page generates its own window ID and sends it in `X-ArcReel-Window-Id` on writes. Project SSE `changes` events identify the writer through `origin.kind` as `webui` (optional `window_id`), `agent` (required `session_id`), external MCP (`mcp`), or a background task (`worker` with optional `task_id`). Ambiguous sources use `unknown`. Each change can list affected `fields` and carry a `target` with the object type, stable IDs within the project, and an optional version. Shots use `shot_id` for navigation. Shot numbers are for display only. The workbench refreshes the affected data and skips change notifications for its own writes. Background updates preserve the current view and selection until the user opens a notification.

When a task reaches a terminal state, the workbench uses `POST /api/v1/projects/{name}/generation/batches` to look up its generation batches. The request body `{"task_ids":["…"]}` accepts up to 200 task IDs. The response includes only the current user's batches in that project, with submission state, completion flag, per-target counts, and members linked to tasks. A task can cover multiple shots and belong to multiple batches. The workbench groups notifications by the generation batch's `batch_id`. The field of the same name in project events identifies a single broadcast. For grid composites submitted from the workbench, each batch member’s `task.origin_window_id` identifies the window that started the task. Reusing the task preserves that ID. When multiple batches share a grid task, the workbench highlights each target of that task once and sends a separate completion notification for each batch. The originating window receives the completion notification without a change highlight. If an older task has no associated batch, the workbench highlights the target from the project event. On reconnect, task snapshots help recover tasks that finished during the interruption.

For episode changes, clients pass repeated `episodes` query parameters. The response still includes the full episode list in `project.episodes`, while `summary.episodes` and `asset_fingerprints` cover only the requested episodes and `summary.episodes_summary` is `null`. Clients merge the summary rows and recompute project totals. On a cold workbench home open, clients can request a lightweight snapshot with `include_episodes=false` to load only the project ledger, project-level asset counts, and ad-mode product image fingerprints—skipping per-episode summaries and full media fingerprint scans—while a background full `/workspace` request fills in episode summaries; combining `include_episodes=false` with `episodes` returns HTTP 400.

To locate visible items, send up to 200 IDs to `POST /api/v1/projects/{name}/item-locations`, for example `{"item_ids":["E2S01","S01"]}`. The response lists `items` in request order. Only `found` has a one-based `position`; for `deleted`, `ambiguous`, and `unloaded`, `position` is `null`. While the index is cold, an existing item can also return `unloaded` with `position` set to `null`. This endpoint only queries the existing index, and repeated calls do not build it; wait for the project event snapshot to become ready, then re-query the items that are still visible.

Both `/` and `/app` open the lobby at `/app/studio`. The workbench uses `/app/studio/:project/episodes/:episode/:stage` with `script`, `shots`, or `edit` as the stage. Project source and assets use `/app/studio/:project/source` and `/app/studio/:project/assets`. The compatibility layer in `utils/app-link.ts` maps old bookmarks and conversation links to the locations defined by `components/studio/studio-location.ts`. Review links measure `t` in seconds from the start of the timeline for `edit?tl=…&t=…` and from the start of the shot video for `shots?shot=…&preview=video&t=…`.

When a legacy edit link specifies a timeline and clip, Studio keeps the exact time if `t` falls within the clip and otherwise seeks to its start. If the timeline or clip is missing, Studio still uses a valid `t`. Legacy clip links without a valid time gain `preview=clip` during conversion. In Studio, `tl` and `clip` alone only select the clip.

The workspace reads pending items through `GET /api/v1/projects/{name}/pending-items`. Embedded agents and external MCP clients get the project overview, asset summary and the same `pending_items` through `get_project_context`. The server orders items by stage (Script, Assets, Storyboard, Edit). Each item includes the stage, reason, suggested action, and focus target. Shot numbers are for display only and are `null` for episode-level items such as a missing script. Suggestions never block saves.

Embedded sessions read project files with native tools. Only external hosts offer `list_project_files`, `read_project_file`, `list_projects` and `create_project`. Embedded sessions offer `retry_project_migration` only when the current project fails to upgrade. Both hosts read the full project ledger with `get_project_context(section="project", detail="full")` and the formal script and its revision with `get_episode_script`. `patch_episode_script` commits changes atomically against that revision. Episode planning and timeline creation each check their own inputs.

`upload_source` saves the source without calling a model. `read_source_window` reads the current uncut file. For the next page, pass the same `revision` and use `next_cursor` as `offset`. With that revision, `cut_episodes` splits consecutive episodes from the first uncut range. Each `cuts[].end` is an increasing, exclusive Unicode code point offset from the start of the file. The entire batch commits under the project lock.

In `patch_episode_script`, `append` adds shots in array order. Only the first append to an episode without a script can omit `base_revision` or pass 0. Then pass the integer `revision` returned by `get_episode_script`. Register assets and character looks before referencing them or the batch fails. Replacing the entire script requires a separate destructive `replace` operation.

Read the episode source with `GET /episodes/{episode}/source` or `get_episode_source`. For a full rewrite (`text`), local changes (`replacements`) or a type change (`source_kind`), send the returned `revision` to `PUT` on the same path or to `edit_source_text`. The server checks it under the project lock. A stale write returns HTTP 409. Only the current source is stored. Its revision is independent of the script revision. `GET /whole-source` returns `null` when there are no source files. While text remains, it returns `exhausted: false`, the next remaining text and its revision. After the final split it returns only `exhausted: true` and the full read-only `text`, with a blank line between files in import order. For manual splitting, send that `revision` and an exclusive `end` measured in Unicode code points from the start of the remainder to `POST /whole-source/cut`. Agent-assisted splitting checks progress under the same lock before appending episodes.

Each episode script has a monotonically increasing positive integer revision. Project routes use the prefix `/api/v1/projects/{name}`. `GET /scripts/{file}` returns the script and its `revision`. Pass the revision you read as `expected_revision` to `POST /script-edits`, or as `base_revision` to single-shot routes and MCP. The writer checks shot IDs and insertion points under the write lock. Omitting `after_id` or passing `null` inserts at the beginning. Edits to different shots can proceed concurrently. Reverting an edit still counts as a change. On conflict, HTTP returns 409 with `revision` and `changes` for review. The entire batch remains unapplied.

`GET /scripts/{file}/history` and `get_episode_script(history=true)` list revisions. Supply `revision` to read a complete snapshot. Submit `undo` or `restore` alone, with the operation’s `revision` identifying the target. Restoring the entire script requires the latest revision as the base. Each episode retains its 200 most recent revisions, plus imported history, restored source revisions and revisions still referenced by running tasks.

Auxiliary tasks share the `text_generation_model` system setting. An empty value tries lightweight HTTP models first, then other HTTP models, then connected Agents. Set `http:<provider_id>/<model_id>` or `agent:<agent_id>[:<model_id>]` to try a specific target first. Agents run a single turn in a temporary directory without MCP servers. Episode conversations store `episode_id` in `handoff_metadata_json` at creation so the binding survives process restarts.

`workspace` and legacy `GET /api/v1/projects/{name}` share `RequestCoalescer` in the service layer to coalesce in-flight read requests: each key holds at most one running computation and one waiting slot, sharing unlocalized domain snapshots across concurrent callers and localizing at the HTTP boundary without caching results across requests.

### Edit units and navigation guard {#edit-unit-and-leave-guard}

`components/shared/edit-unit/useEditUnit` holds saved content, unsaved changes, and the save result. `LeaveGuardProvider` handles unsaved changes on navigation. Immediate actions are independent of the edit unit's save operation.

Forms place the save bar at the bottom of the page shell or detail pane. Canvas views show unsaved changes below the content they belong to.

## Agent Runtime {#agent-runtime}

Embedded Agents run through a shared driver interface in `server/agent_runtime/`. The Harness handles the conversation. ArcReel coordinates delegation and permission checks. See [ADR 0017](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0017-engine-and-session-binding.md) and [ADR 0019](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0019-tool-risk-and-authorization.md).

| Responsibility | Entry point |
| --- | --- |
| Read and write projects, submit tasks, search memory, and export | `server/agent_toolset/` declares tool contracts and self-explaining errors once. The session-scoped loopback MCP (`server/mcp/session_mcp.py`) and external `/mcp` register tools from the same declarations, and long tasks always submit asynchronously and return a batch handle on both hosts. [ADR 0010](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0010-generation-batch-receipts.md) and [ADR 0027](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0027-agent-host-trust.md) |
| Project state and next steps | The workbench and Agent use the same project facts to determine what needs attention. See [ADR 0009](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0009-action-admission.md). |
| Creative skills | `agent_runtime_profile/.agents/skills/` holds the shared creative guidance published to `ArcReel/skills` for external Agents. |
| Single-level delegation | Loopback MCP exposes `delegate_task` to the main session only. Children inherit its connection, model and permission ceiling. |
| Session serialization and persistent completion wakeups | Per-session locks (`keyed_locks.py`) serialize user messages, config switches, branching, and autonomous wakeups; async batches reconcile via `submission_state` and `wakeup_delivery`. [ADR 0018](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0018-conversation-delivery.md) |
| Global and project memory | Each scope uses locked atomic writes to `users/<user_id>/memory-facts.json` or `.arcreel/memory-facts.json`. Search reads facts directly. The first snapshot records the legacy Markdown import. Calling `/clear` removes the facts and legacy files in that scope. It keeps the enable setting and an empty snapshot so restored files are not imported again. [ADR 0020](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0020-portable-agent-context.md) |

All projects share `agent_runtime_profile/AGENTS.md`. The session prompt in `server/agent_runtime/session_models.py` supplies the shot structure for the project's content mode and generation method. One project Agent uses the shared tools to split episodes, register assets, write in batches, review footage and export. `SessionPermissions` sets the [session permission mode](../guide/agent-engines.md#session-permissions). The highest risk in a mixed request determines approval. Skills add no separate approval step.

`lib/agent/skill_files.py` reads built-in skills, instance skills in `global_skills/` and project skills in `.arcreel/skills/`. For a given name, an enabled project version takes precedence over global and built-in versions. `lib/agent/profile_manifest.py` syncs active versions to `.agents/skills/`, preserves local edits and creates links or NTFS junctions and an `@AGENTS.md` bridge for Claude Code. The project root's `skills-lock.json` interoperates with `npx skills`. Project backups include managed project skills and their source lock. Import rebuilds runtime copies. See [ADR 0020](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0020-portable-agent-context.md).

The [market](../guide/market.md#browse-entries) distributes indexed skill directories. Installation checks file lists and digests and uses the same skill manager as GitHub and ZIP imports. Separately, `sync-public-skills.yml` rebuilds the public `ArcReel/skills` mirror from the release tag with the five built-in skills and `skills/setup-arcreel-skills/`. Maintain its README and plugin manifest in the main repository's `skills/` directory. After editing built-in skills, run `uv run python scripts/lint_agent_runtime_profile.py` to check links, tool names and evals.

## Project data and materials {#project-and-asset-model}

Each project directory contains `project.json` along with source files, scripts, version records, and artifacts. `lib/infra/data_root_layout.py` defines where projects, the global asset library, and user memory live under the data root. See [Deployment and Operations](../ops/deployment.md) for backup and restore coverage.

Projects reference material identities. Material storage holds the bytes, and each provider asset association belongs to a specific content version. Changing only the storage location preserves the content identity and artifact currency. See [ADR 0021](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0021-material-retention.md), [ADR 0022](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0022-provider-asset-scope.md), and [ADR 0023](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0023-portable-projects.md).

The project records owned materials in `materials/index.json`. Both full and current-version backups include all owned materials. The instance database stores global entries in `global_materials`. Copying between scopes assigns a new material ID and content version ID. Deleted project materials can be restored from project trash. Source listings are read-only. Saving a source as a material creates an independently managed copy.

`lib/db/` uses SQLAlchemy's async ORM to store runtime state such as accounts, credentials, and tasks. The server upgrades the database with Alembic at startup. See [Deployment and Operations](../ops/deployment.md) and the [database migration guide](../ops/migrate-to-postgres.md) for configuration and migration.

`lib/artifacts/` manages version records, current versions, and artifact registration. Starting with project schema v21, each project stores its version history in `versions/history.sqlite3` (SQLite WAL mode) inside the project directory, isolated from the instance-level SQLite or PostgreSQL database; project ZIP archives still exchange version records as logical `versions/versions.json` files generated from consistent snapshots on export and rebuilt in a staging directory on import, without packaging live database, `-wal`, or `-shm` files. Creators can compare newly generated or imported versions with earlier versions and select an earlier version as current. ArcReel evaluates artifact currency against the recorded inputs. See [ADR 0012](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0012-artifact-selection-and-currency.md).

## Requests, tasks, and billing {#generation-queue}

`lib/generation/` persists and schedules generation tasks. The worker limits image, video and audio concurrency per provider and runs local renders serially. Startup recovery marks queued text tasks from older releases as failed.

Web uses the project endpoints `POST generation/estimate` and `POST generation/submit`. MCP exposes `estimate_generation` and `submit_generation`. Set `target` to `asset_sheets`, `storyboards`, `image_edits`, `narration_audio`, `videos`, `reference_videos` or `timeline_missing_videos`. Free generation (`free_image` or `free_video`) requires a `prompt` and saves results in the current project library. Set `count` to request one to eight candidates per target. Reuse `client_request_id` when retrying the same submission.

- For `single`, specify one target in `unit_ids`. For `batch`, you can specify several. Storyboards and videos require an `episode_id`. By default, only missing outputs are generated. To regenerate named targets, pass `force: true`. A storyboard `batch` can pass `storyboard_method: "grid"` to generate composite grids that are split after review. An asset `batch` without named targets covers the whole project; pass `asset_type` to cover only that category.
- Estimate an `export` with `action: video` and `timeline_id`. Each clip has its own gap, with one entry per shot in `targets`. Web submission also requires the reviewed `revision` and selected `unit_ids`. Only selected shots still missing video qualify. MCP defaults these fields to the latest revision and all missing shots. The batch lists a selected shot in the cut under `skipped` with its `unit_id` and `reason: "no_longer_missing"` if all its clips are ready at submission or if it leaves the eligible set between admission and enqueueing. If the submission check finds a gap that generating missing videos cannot fix, such as a video that is too short, the receipt is `blocked` and `problem.params.clip_status` identifies the issue. Neither case creates a task.

The workbench requests `GET /grids?review_episode=1` to list composites awaiting review in episode 1. This list and the batch estimate use the same artifact manifest. Only completed, unsplit composites that are still usable appear in the list. Omit the parameter for all records.

For composite review, `GET /grids/{grid_id}/preview` returns a PNG and its SHA-256 digest in the `X-ArcReel-SHA256` response header. The workbench sends this digest as `expected_sha256` to `POST /grids/{grid_id}/split`. The server checks the digest against the snapshot it uses for splitting. If the digest differs, the composite has already been split, its manifest entry is no longer valid, or all member shots have been removed from the episode, the server returns HTTP 409 and leaves storyboard images and their versions unchanged. Omitting the field still splits the current composite.

The read-only estimate returns eligible `targets` (with `kind: "new" | "redo"` for storyboards and videos), `calls` grouping the new upstream calls, `skipped` items with reasons, `estimated_cost` by currency, and the number of unpriced targets in `unpriced_count`. Totals include only known prices. The server groups grid composites by script section and model. If a group is skipped or blocked, the server regroups the remaining shots until the eligible set is stable and prices the final groups. The workbench submits only selected shots listed in the current estimate’s `targets` and any confirmed durations for those shots. Individual shots can override `image_model` or `video_model` (reference video units support `video_model` only) and inherit project defaults when unset; estimation, admission, and execution all read the same fields, and submission reads current inputs and models again with no quote required.

When renaming a provider model, the server checks that the new ID is valid in shot references, then updates global settings, project settings and current scripts. Historical revisions retain the original ID. Both model renames and image version saves acquire the project lock before writing to the runtime database. If a project update or the database commit fails, the rename rolls back. Fix the underlying problem and retry with the original ID. The runtime database commits a rename ID together with the provider model. If journal cleanup fails, the next project access checks that ID and preserves the committed rename. The server settles pending journals before the next rename. Project deletion and imports that replace a project share the rename lock so that pending journals stay out of Deleted Projects.

For asset batches, pass `episode_id` to limit the list to script references. Each row carries `shots` and `depends_on`. Targets include `billing_mode` and a per-row `estimated_cost` when priced. Send the same episode and only the selected `unit_ids` to submit. The server rechecks references, existing images and jobs. A missing dependency does not add an unselected task.

For a generated sheet with a verifiable description change, `GET asset-sheets/status` (`get_asset_sheet_status`) returns the selected snapshot, current description and `keep_token`. After reviewing them, send the token and `unit_id` to `POST asset-sheets/keep` or the `keep_asset_sheet` MCP tool (EDIT). The server substitutes only the description in the generation inputs and saves the resulting digest in the manifest and the selected version’s metadata. It preserves the original generation record. If the version or description changes, read the status again and review the new pair before retrying.

For reference videos, shots that need a different duration tier appear in `skipped` until the creator confirms the change. Each entry lists the proposed duration in `request_duration_seconds` and a separate estimate excluded from the total. After confirmation, pass the durations by shot ID in `confirmed_request_durations`. If the whole batch uses the same tier, you can set `confirmed_request_duration_seconds` for the batch. Per-shot values take precedence.

Submission immediately returns `generation_batch.batch_id` and a receipt for each target in `members[].receipt`. Both `submitted` and `existing` include a task row. If a queued or running task for the same target has different inputs, `conflict` indicates that no new task was submitted. The existing task ID is in `problem.params.task_id`. Once the task finishes, the creator can regenerate the output.

Clients can use `GET /api/v1/tasks/active` to read queued and running tasks. The optional `project_name` query parameter limits the snapshot to one project. `GET /api/v1/projects/{project_name}/tasks/active` provides the same project snapshot. The response contains `items` and `truncated`. When more than 5,000 visible tasks are active, the snapshot returns 5,000 rows and sets `truncated` to `true`. The recent task list remains paginated by update time.

`POST /api/v1/tasks/lookup` takes a `task_ids` string array and an optional `project_name`. Each ID is processed once, and requests with more than 200 distinct IDs return HTTP 400. The `items` field follows the visibility and localization rules of the single-task endpoint. `missing_ids` contains IDs that do not exist or are outside the lookup scope. Task rows report `updated_at` in UTC ISO 8601 with microsecond precision. Retrying a download moves the task back to running with a strictly later timestamp than the failed row. See [ADR 0010](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0010-generation-batch-receipts.md).

Studio uses `useStudioAgent` to send story settings, episode splitting, script writing and style extraction requests to the project conversation. Agent tools submit episodes and shots against a revision. Project events refresh the committed content in Studio.

Project asset writes and generation requests share an asset admission lock. If an upload, provider asset import, version restore, or asset identity change conflicts with an active task, the API returns HTTP 409 with the code `asset_resource_busy`. Retry after the task using the target finishes. Character sheets and reference audio have independent checks. Asset merges check both the source and the retained asset. Text edits, unchanged field values, voice notice acknowledgements, appending product reference images, and `dry_run` previews can proceed during generation.

When a generation batch includes both busy and idle asset sheets, busy items return `asset_resource_busy` and idle items can still be queued. The Agent sees the same reason when it reads the batch. When applying assets from the global library to a project, a provider asset link copy failure rolls back the whole batch and preserves the artifact manifest.

Task identity correlates results and costs. A resumed video task looks up the original job using its submitted context, avoiding a second submission and charge. See [ADR 0011](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0011-generation-recovery.md).

### Provider abstraction {#provider-abstraction}

Cross-media capability resolution and backend assembly follow a directed acyclic layering enforced by the `import-linter` contracts in `pyproject.toml`:

| Module | Responsibility |
| --- | --- |
| `lib/capabilities/` | Pure capability kernel (free of config, assembly, backends, database, or network dependencies) that evaluates catalog entries, endpoint protocol hard bounds, and capability overrides into immutable capability snapshots. |
| `lib/config/` | Low-level configuration reading for global/project settings, credentials, and project preferences, without cross-builtin/custom target selection, capability synthesis, or project capability projection. |
| `lib/backends/` and `lib/custom_provider/` | Text, image, video, and audio backend protocols, built-in and custom endpoint descriptions, standalone endpoint-definition decoding, and settings capability views. |
| `lib/video_runtime/` | Resolves media models and capabilities, assembles provider backends and supports video recovery and individual model probes. |

A provider model pairs an API model name with an endpoint, while the backend provider registry serves as the single source of truth for vendor grouping, flat built-in channels, connection profile labels, default `billing_mode`, and supported Agent wire protocols across both media/text pipelines and ArcReel Agent. A catalog entry holds model facts and pricing, the endpoint declares protocol hard bounds and execution facts, and capability overrides express channel differences within those bounds. Video preflight, cost estimation, and execution share the same pure synchronous video request-fact evaluation. See [ADR 0015](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0015-request-capabilities.md), [ADR 0013](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0013-catalog-and-provider-models.md), and [ADR 0017](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0017-engine-and-session-binding.md).

For code entry points and upstream sources, see the [provider API index](https://github.com/ArcReel/ArcReel/tree/main/docs/api-docs). For setup, see [Providers and Models](../guide/providers.md).

### Cancellation and interruption {#cancellation-sources}

Creators can cancel queued generation tasks, and in-flight tasks continue when a client disconnects. When the service receives a shutdown signal, it immediately closes admission for new queued tasks and download retries, proactively closes active project-event and Agent-session SSE streams (clients reconnect and resynchronize automatically, while remote MCP streams exit under the same shutdown lifecycle), and waits in parallel within the shutdown grace period for in-flight generation tasks and resident Agent sessions to exit cleanly.

Timeouts or process termination past the grace period can interrupt in-flight generation. Shutdown does not actively cancel in-flight tasks on timeout; after a restart, video tasks that remain `running` with a recorded provider job ID and valid checkpoint on resumable backends automatically resume polling and download their original results, while other interrupted tasks are marked failed for the creator to retry. See `lib/generation/restart_recovery.py` for recovery and `lib/infra/async_thread.py` for cancellation helpers around threaded writes and settlement. Trial runs and Agent sessions have their own cancellation entry points. See [ADR 0011](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0011-generation-recovery.md).

### Usage and cost {#usage-and-cost}

The read-only tool `get_project_cost` summarizes finished generation and Agent calls in the current project by default. Pass `view="usage"` to page through individual calls.

Backends and Harnesses report usage for individual requests. The 1.0 usage view estimates costs from API prices in the catalog. Subscription usage does not count toward the amount. An unknown price does not block generation. See [ADR 0016](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0016-usage-and-api-estimates.md).

## Editing, rendering, and export {#video-composition-and-export}

Each episode can have multiple named timelines. In 1.0, edits require the latest revision of the target timeline. After initial assembly, the timeline owns clip order and duration. Each clip follows the video version currently selected for its shot. Preview and export share the same schedule. See [ADR 0007](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0007-independent-timeline-revisions.md) and [ADR 0008](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0008-shared-playback-schedule.md).

ArcReel records track information and durations per content version when generating or importing video and narration. Selecting a version with missing measurements again verifies and probes its original file. Clearing the local cache of a registered remote video keeps that shot out of paid gap filling. The timeline detail uses seconds in `clips`. The original `trim.basis_version` records the version used when cutting. Switching versions preserves both endpoints. Clip status `video_short` marks insufficient footage, `unit_deleted` a deleted shot, and `range_unknown` an unverified legacy range.

Within a project, `GET /edit-timelines/{id}/preview-media` accepts an optional `revision` and defaults to the latest revision. The `schedule` uses integer microseconds. Use `clip_id` to distinguish repeated shots and `content_version_id` to reuse visuals. Preview, animatic, final video, and Jianying draft share the pictures, holds, transitions, narration, subtitles, and music placed by `place_timeline`. Both MP4 formats map absolute boundaries to output frames.

Within a project, `GET /edit-timelines/{id}` and `get_timeline(view="detail")` accept `revision` to read a historical snapshot. Both `POST /edit-timelines/{id}/edit` and `edit_timeline` accept `base_revision`, `summary`, and `operations`. To restore a snapshot, send the current cut’s `base_revision` and the target `revision` to `POST /edit-timelines/{id}/restore` or `restore_timeline_revision`.

The `split` operation takes `source_at` in seconds from the start of the source. Both halves retain subtitle edits. A clip added with `insert` starts with the original lines. To remove an inactive edit, use the clip ID, index, and original line from `subtitle_overrides` and set `text` to `null` in `set_subtitle`. Each music clip reports the full track length in seconds as `source_duration`, or `null` for a missing track.

The service checks the base revision under a lock for that timeline. A stale base rejects the entire batch even if the edits affect different clips. HTTP returns 409 with `revision_conflict`, `latest_revision`, and the latest `summary` in `diagnostic`. The web app keeps the draft for review. The Agent reads the latest cut and plans the edits again. Each timeline keeps its latest 200 revisions, plus imported history, revisions used as restore sources, and revisions referenced by queued or running renders.

Under each timeline, `POST storyboards/{kind}?revision=N` exports images (`images`), a storyboard (`pdf`), or an animatic (`animatic`). A GET on the same path checks freshness against the requested revision and reports the file’s timeline `revision` and file `version`. Downloads check both identifiers before taking a snapshot. Both MP4 formats use FFmpeg in `lib/final_cut/`. All five exports share the local render queue. See [ADR 0008](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0008-shared-playback-schedule.md) and [Jianying Draft Export](../guide/jianying-export.md).

Agents query project materials, global materials and read-only project sources with `list_materials`. Use `inspect_media` for images, video contact sheets and optional signal detection. Use `manage_material` to adopt or save independent copies. External MCP clients upload a multipart `file` to `POST /api/v1/projects/{project_name}/materials/upload-ticket` and redeem the single-use `upload_ticket` with `import_material` within ten minutes using the same credentials.

## Access control and trust boundaries {#sandbox-and-security}

The workspace uses username and password sign-in to obtain a JWT. External agents call tools at `/mcp` using revocable `arc-` access tokens. The server returns the full token at creation and stores its hash. Settings links to the instance's `/agent-installation-guide.md` for connection steps. See [ADR 0027](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0027-agent-host-trust.md).

Embedded sessions use four ordered permission modes. The 1.0 permission model assigns risk categories to tools and leaves intent to the Harness when native automatic review is available. The parent session sets the permission ceiling for delegated tasks. See [ADR 0001](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0001-project-write-boundary.md) and [ADR 0019](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0019-tool-risk-and-authorization.md). See the [threat model](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md) and [deployment guide](../ops/deployment.md) for deployment limits.

## Extension points {#related-docs}

Before changing behavior, check the [domain glossary](https://github.com/ArcReel/ArcReel/blob/main/GLOSSARY.md) and [architecture decisions](https://github.com/ArcReel/ArcReel/tree/main/docs/adr).

### Add a provider {#extend-provider}

1. Use the [provider API index](https://github.com/ArcReel/ArcReel/tree/main/docs/api-docs) to find the official protocol and existing code entry points.
2. Implement authentication, requests, results, and error handling in an endpoint or backend. For asynchronous calls, verify timeouts, polling, and resumption.
3. Maintain official models, capabilities, and prices in the catalog data repository. The release workflow updates the model catalog snapshot shipped with the application. See [ADR 0013](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0013-catalog-and-provider-models.md).
4. Verify entry points, requests, usage, and failure handling against [ADR 0011](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0011-generation-recovery.md) and [ADR 0015](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0015-request-capabilities.md), and update the user-facing setup guidance.

### Add a workflow stage {#extend-workflow-stage}

Start with inputs, completion conditions, and artifacts that can be verified from project state. Define creator confirmation, billing admission, recovery, and version behavior. Implement the rules in the core library, expose the use case through the server, then connect the workflow skill or interface. Follow the [creative workflow](../guide/workflows.md) to verify that creators can see the stage status and advance to the next step.
