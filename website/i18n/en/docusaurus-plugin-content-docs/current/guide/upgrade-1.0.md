---
id: upgrade-1.0
title: 1.0.0 Upgrade and Migration Guide
sidebar_label: Upgrade to 1.0.0
sidebar_position: 10
---

# 1.0.0 Upgrade and Migration Guide {#upgrade-1-0}

ArcReel 1.0.0 supports a direct upgrade from **`v0.40.0`**, moving projects from schema `v22` to `v23`. Intermediate development builds (`:edge`) are outside this compatibility guarantee.

**The upgrade discards unconfirmed script plans and converts structured prompts to plain text.** To keep material from a plan, generate and check the formal script in the old version or save the text separately. If you edited the script by hand, save a copy before regenerating it. [Back up the data root and database](../ops/deployment.md#backup-and-restore) first, then [review the upgrade report](#project-upgrade) after upgrading.

## 1. Compatibility Baseline and Preparation {#before-upgrade}

### 1.1 Minimum Compatibility Baseline: `v0.40.0` (Project Schema `v22` & DB Baseline `e9a1c3f4d812`) {#compatibility-baseline}

ArcReel 1.0.0 directly supports upgrading from **`v0.40.0` (project schema `v22` and database Alembic revision `e9a1c3f4d812` or newer known revisions)**. Earlier deployments—project directories or ZIP archives with `schema_version < 22` / missing `schema_version`, or databases predating `v0.40.0` / Alembic—are no longer migrated in place by 1.0.0:

- **Non-destructive rejection**: if the database predates `v0.40.0` or lacks Alembic versioning, startup pre-flight refuses before any database write and leaves the database files untouched. When the database meets the `v0.40.0` baseline (and therefore upgrades normally at startup) while an individual project directory or uploaded ZIP archive is `< v22`, ArcReel refuses that project **before mutating any file inside it**, leaving the original directory and ZIP archive untouched with guidance to upgrade through `v0.40.0` first.
- **Live deployments older than `v0.40.0`**: upgrade to and start ArcReel `v0.40.0` first, verify that the database reached `v0.40.0` (`e9a1c3f4d812`), every project migrated cleanly to `schema_version = 22`, and the workbench opens normally, then upgrade to 1.0.0.

### 1.2 Upgrading Offline Legacy Project ZIP Archives (`< v22`) {#offline-zip-upgrade}

If you have offline `.zip` archives exported before `v0.40.0`, do not hand-edit `schema_version` inside `project.json`. Instead, run a temporary **isolated `v0.40.0` instance** to convert and re-export them without touching your 1.0.0 data root or database:

1. **Start an isolated `v0.40.0` instance** with a dedicated temporary data directory, isolated database, free loopback port (for example `18000`), and an explicit temporary login password (username `admin`):
   - **Docker**:
     ```bash
     mkdir -p /tmp/arcreel-v040-upgrade
     docker run --rm --name arcreel-v040-upgrade \
       -p 127.0.0.1:18000:1241 \
       -e AUTH_USERNAME=admin \
       -e AUTH_PASSWORD=upgrade-temp-pass \
       -v /tmp/arcreel-v040-upgrade:/app/projects \
       arcreel/arcreel:0.40.0
     ```
   - **From source**: check out the `v0.40.0` git tag in a separate directory, install dependencies and build the frontend (`frontend/dist`), then start in a clean environment (`env -i`) so parent-shell `DATABASE_URL`, `AUTH_USERNAME`, or provider API-key variables cannot leak into the temporary instance:
     ```bash
     mkdir -p /tmp/arcreel-v040-upgrade
     uv sync --frozen && pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend build
     env -i PATH="$PATH" HOME="$HOME" \
       PYTHON_DOTENV_DISABLED=1 \
       ARCREEL_DATA_DIR=/tmp/arcreel-v040-upgrade \
       DATABASE_URL=sqlite+aiosqlite:////tmp/arcreel-v040-upgrade/arcreel.db \
       AUTH_USERNAME=admin \
       AUTH_PASSWORD=upgrade-temp-pass \
       uv run uvicorn server.app:app --host 127.0.0.1 --port 18000
     ```
2. **Import the legacy ZIP into `v0.40.0`**: open `http://127.0.0.1:18000`, sign in with `admin` / `upgrade-temp-pass`, use **Import Project** to upload the legacy `.zip`, wait for `v0.40.0` to migrate it to `schema_version = 22`, and verify that episodes, assets, and version history are intact.
3. **Re-export a `v22` ZIP archive**: export the upgraded project from `v0.40.0`—use **Full archive** (`full`) to preserve version history, or **Current** (`current`) if you only need active files—and save the new `.zip`.
4. **Import into 1.0.0 and clean up**: stop the temporary `v0.40.0` container or process, import the newly exported `v22` `.zip` into ArcReel 1.0.0, verify the project opens normally, and then remove `/tmp/arcreel-v040-upgrade`.

### 1.3 Pre-Upgrade Checklist {#pre-upgrade-checklist}

1. Back up the entire data root (the directory specified by `ARCREEL_DATA_DIR`) and your database (`arcreel.db` for SQLite or a PostgreSQL dump). See [Backup and Restore](../ops/deployment.md#backup-and-restore).
2. Confirm that your deployment has already run `v0.40.0`, the database is at `v0.40.0` (`e9a1c3f4d812`) or a newer known revision, and all existing projects are on project schema `v22` with no pending migration failures.
3. If your legacy deployment pointed `CLAUDE_CONFIG_DIR` to a custom directory, keep that environment variable and continue mounting or preserving that directory before running the migration so the backfill can locate local JSONL transcripts.
4. For Docker deployments, update your Compose file to mount the per-Harness state volumes (`claude_data`, `codex_data`, `gemini_data`, `pi_data`) and remove the legacy `seccomp:unconfined`, `apparmor:unconfined`, and `NET_ADMIN` settings.

### 1.4 Project Content and Upgrade Report {#project-upgrade}

Startup, project import, and restoration of deleted projects follow the same upgrade rules. Restoring a legacy episode from project trash can add items to the report.

#### Review the report and retrieve originals {#review-report}

- **After startup or project restoration**, open the project and select **Upgrade report** in the top bar. In narrow spaces, look for a document icon and a count. **Close** or Esc keeps the notice. **Got it, don't show again** acknowledges only the current report. The button disappears when there is nothing left to review.
- **When importing a ZIP**, review any changes and copy paths in the preview. Canceling leaves the original ZIP intact. Once you confirm the import, Studio does not show the same notice again.
- **To retrieve a copy**, follow the backup path under **Changed**, relative to the project folder. For example, look for `source/episode_1.txt.kept.v22-1`. **Not carried over** lists files left in place by their paths relative to the project folder. Check whether the files are readable and upload or generate them again if needed. Administrators can find diagnostic details in `.migration_report.json` in the project folder. Copy the files outside the project to inspect them, then save edits through Studio.

#### Check scripts, sources, and media {#check-content}

| Content | What to check after upgrading |
| --- | --- |
| Formal scripts | Manual edits are preserved. An old plan never overwrites a script. An episode with only a plan keeps its source without generating a script. The report lists discarded unconfirmed plans. |
| Episode sources | Each episode has its own source. Existing files take priority. Even when a passage spans several files, a missing source is rebuilt only from a verified passage. Check the report for ambiguous, conflicting, or unrecoverable sources. |
| Books | If a book changed after splitting, ArcReel resumes from a verified snapshot and saves the replacement separately. Conflicting book filenames change without reordering the files. If the position is uncertain, [check the remaining text](#recover-split) first. |
| Prompts and dialogue | Image and video prompts become plain text with the original formatting. Edit drama dialogue in the dialogue list. Preview and generation add the lines automatically. Narration uses the original passage, ads use the voiceover copy, and reference videos take speech and references from the shot text. If an old prompt conflicts with edited dialogue, the list wins. Use the report to retrieve the old script. |
| Ads and grids | A nonempty brief becomes the sole episode’s source. A conflicting source is saved separately. ArcReel never infers a missing brief from voiceover copy. Products and original photos remain in Assets. The project-wide grid switch is removed. Composites, split images, and shots awaiting splitting remain available. Choose **Grid composite** per batch in **Storyboard**. |
| Storyboards | The upgrade removes chapter breaks. Each shot now uses only its own references. Storyboards that matched their generation inputs remain current. The upgrade leaves stale records unchanged. |
| Shots and media | Shot IDs, the highest number issued, media, and version history carry over. Reference-video shots keep IDs such as `E1U4`. Check references and selected media by shot ID. |
| Background music | Existing tracks become project materials and keep their track IDs and `bgm/` paths. Preview them on the original timeline. |
| Editing | Each timeline revision is stored separately under its original number. Migrated revisions are retained permanently. Existing clip notes remain readable. In and out points carry over. Full-length clips get new in and out points only when the original video can be identified. Clips with unknown durations retain their original records. Use the timeline, revision, and clip IDs in the report to verify the footage before setting those points. |

#### Check jobs submitted before the upgrade {#queued-jobs}

Queued legacy jobs for drama, narration, and reference-video script planning, episode replanning, splitting by a legacy range, and whole-episode script generation end with a failure record before execution. Check saved work before resuming splitting or writing. For video jobs already submitted to a provider, ArcReel only checks and retrieves the original result. If an interruption left no provider job ID, check the result and charges with the provider before resubmitting.

#### Backups, interruptions, and rollback {#rollback}

- When moving to another instance, choose a **full backup** to keep media history. **Current version only** trims media history by asset type. Both scopes preserve timeline revisions and exclude deliverables in `renders/`. Project trash is also excluded. Download original deliverables such as final cuts and Jianying drafts separately. Check for missing media before exporting again.
- If the upgrade stops, keep the project directory and original backup. Follow [Project Schema Migrations](../ops/deployment.md#project-schema-migrations) and restart the service. If an import never created the project, retry with the original ZIP. Check whether a project or file has already been restored before retrying a restore.
- To return to `v0.40.0`, stop the service and restore the full data root, database, and supporting storage from the same pre-upgrade snapshot. Save newer work separately first. Project ZIPs and individual migration backups cannot restore the entire instance. Do not open upgraded projects against a downgraded database or edit version numbers by hand.

#### Recover an unverified split position {#recover-split}

Suppose file A comes before B. Pause splitting. Compare the existing episode sources with the preserved copy listed in the report or a pre-upgrade backup. Identify the part of A still to split. **Do not append it as a new file.** That would put B first.

- **A exists and Source & episodes shows B or All chapters split.** A is for reference only. In the sidebar, select **+** (**New episode**) next to **Episodes**. In the new episode, open **Episode source**, paste one episode’s worth of text, check the source type and save. Repeat in order for the rest of A before returning to **Source & episodes** to process B.
- **A was missing at upgrade and Studio cannot read the source.** Ask the administrator to inspect `split_position` in the project’s `project.json` without editing it. Follow these steps only if there is text left to split, `offset` is `0`, `source_file` points to the missing `.txt` file (for example, `source/a.txt`), and `source/raw/` has no file of the same name.

  1. Save only the verified remainder of A as a UTF-8 file with the same name (`a.txt` here). Splitting starts at position 0, so uploading the entire backup would repeat earlier episodes.
  2. Open **Source & episodes**. If files are already listed, select **Import source**. Select the source type and use **Choose file** to upload the file. Do not paste the text or rename the file.
  3. Refresh and check that the file is `a.txt` and that the remaining character count and text match the excerpt you prepared. Click the end of the episode and select **Create episode N up to here**. Finish A before checking and splitting B.

If the missing file was fully split, do not upload an empty file. Stop splitting if the recovery conditions are not met, you cannot verify the remainder or the text after refresh differs. Keep the current project and ask the administrator to restore a separate copy from a complete backup. Check the episodes and their sources before resuming. Do not edit `project.json`.

## 2. Automatic Database and Config Migration {#database-migration}

On first startup of 1.0.0, Alembic runs a one-time upgrade migration without keeping the legacy Claude Agent SDK runtime or separate Agent API-key stack:

- **Settings and memory retained**: built-in and custom provider credentials, object storage and asset library settings, model catalog, existing project memory (`.arcreel/memory/`), and user memory (`users/<user_id>/memory/`).
- **Unified provider convergence and `ArcReel API` sunset**: legacy Agent API-key configurations (both `agent_anthropic_credentials` and `1.0.0-rc` `api_key` agent connections) are automatically migrated into matching built-in provider channels or custom providers (if a key, URL, or billing mode conflicts with an existing active credential, it is materialized as a standalone custom provider without overwriting the active credential). Existing `ArcReel API` preset records degrade cleanly into regular custom providers while preserving display name, URL, key, models, multiplier, and billing mode.
- **Subscription usage and historical charges**: existing built-in credentials on subscription channels such as Ark Agent Plan move to `billing_mode = subscription` (newly configured plan channels default to multiplier `1.0`; calls show as "Included in subscription", are excluded from estimated costs, and are never converted into an amount; migration does not overwrite a previously saved provider multiplier—if an older installation explicitly saved `0` and you later use a metered credential under that channel, check and adjust the provider multiplier under Settings → Providers & Models; likewise, if a legacy `ark-agent-plan` Agent API-key connection was saved as `metered` with multiplier `0`, migration materializes it as a custom provider keeping that billing mode and multiplier, so review it under Settings → Providers & Models and switch it to Plan / Subscription with an appropriate multiplier if needed; if over-quota postpaid billing is enabled in the provider console, over-quota calls are still billed separately by the provider—see [Ark Agent Plan billing](./providers.md#capability-matrix)). Before dropping legacy API-key connection rows, the migration backfills non-sensitive display names onto historical `agent-<id>` usage rows and retags historical bare `anthropic` assistant calls as `legacy-anthropic` to distinguish them from the new built-in `anthropic` provider.
- **Direct connections preserved and non-default user isolation**: existing official OAuth subscription and custom local ACP connections (and their `billing_mode`) remain under Settings → Agent. In multi-user historical databases, any non-default user's legacy `api_key` connection is skipped without cross-user merge (with a warning logged) and then deleted as `agent_connections` retires `api_key` mode (historical billing display names are still backfilled and bound sessions remain blocked from silent cross-credential reuse). Back up your database and credentials before upgrading, and have affected users reconfigure their keys under Settings → Providers & Models afterward.
- On first use, top-level Markdown files in each legacy memory directory are imported once by paragraph and list item. Originals are preserved. Later file edits do not sync. Review and edit imported notes in the memory panel.
- **Schema type unification and rollback**: 1.0.0 removes short `VARCHAR(N)` column length caps and unifies JSON and UTC timestamp column types. If you need to roll back to `v0.40.0` after writing data that exceeds legacy `VARCHAR(N)` limits, restore your pre-upgrade database backup instead of running `alembic downgrade`.

## 3. `legacy_sdk` Read-Only Session Archive {#legacy-sdk-archive}

1.0.0 removes the legacy Claude SDK JSONL transcript database mirror and no longer supports continuing conversations inside legacy SDK sessions:

- Before removing the legacy transcript mirror table, the migration backfills and verifies `agent_session_event_log` for every session (covering both database-stored and local-file histories, subagent timelines, titles, and branch pointers). The backfiller only scans the current `CLAUDE_CONFIG_DIR` and default config locations; if a legacy custom `CLAUDE_CONFIG_DIR` is not kept accessible, sessions whose JSONL only lived there may be marked empty and lose their workbench history.
- If verification fails for any session, its source record is preserved and flagged for inspection rather than silently cleared.
- Verified legacy sessions remain fully readable in the workbench as `legacy_sdk` read-only archives. Start a new session with any unified provider text model or direct Agent connection to continue creating.

## 4. Project Skills and Custom `.claude/skills/` Migration {#custom-skills-migration}

1.0.0 moves the single source of truth for project skills and instructions to Harness-agnostic `.agents/skills/` and `AGENTS.md`, projecting per-skill symlinks (POSIX) or NTFS junctions (Windows) plus a thin `CLAUDE.md` (`@AGENTS.md`) bridge for Claude Code.

When opening an existing project after upgrading:

- **Unmodified built-in `.claude/` files** are cleaned up against the legacy baseline and switched to `.agents/skills/` + `AGENTS.md`.
- **Custom skills you manually created or modified under `.claude/skills/<name>`** are preserved untouched.

If you want your custom or customized skills to be shared across **Codex, Pi, Antigravity, and other ACP Harnesses**, manually migrate them to `.agents/skills/<name>`. **Watch out for directory name collisions**: if you customized a built-in skill, `.agents/skills/<name>` may already exist after upgrading. Running `cp -R .claude/skills/<name> .agents/skills/<name>` against an existing directory nests it as `.agents/skills/<name>/<name>`, so deleting the old directory afterward would leave the stock `SKILL.md` active. Check whether the target directory already exists and merge or overwrite its top-level files before removing the old directory:

```bash
# Run inside the target project directory (replace <name> with your skill directory)
mkdir -p .agents/skills
# If .agents/skills/<name> does not exist yet, copy the directory directly:
cp -R .claude/skills/<name> .agents/skills/<name>
# If .agents/skills/<name> already exists (for example, a customized built-in skill),
# diff the files first, then copy the contents into .agents/skills/<name>/ (note the trailing slash):
# cp -R .claude/skills/<name>/. .agents/skills/<name>/
```

Before deleting the old directory, verify that `.agents/skills/<name>/SKILL.md` contains your customized version (and that no nested `.agents/skills/<name>/<name>` directory was created). Once verified, remove the old physical directory at `.claude/skills/<name>`, **restart the ArcReel service** (so startup `sync_all_agent_profiles` recreates missing projections), and verify that `.claude/skills/<name>` is projected back to `.agents/skills/<name>` for Claude Code, keeping a single source of truth.
