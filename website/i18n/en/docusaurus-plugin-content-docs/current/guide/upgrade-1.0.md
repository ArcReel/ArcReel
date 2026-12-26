---
id: upgrade-1.0
title: 1.0.0 Upgrade and Migration Guide
sidebar_label: Upgrade to 1.0.0
sidebar_position: 10
---

# 1.0.0 Upgrade and Migration Guide {#upgrade-1-0}

ArcReel 1.0.0 supports a direct upgrade from **`v0.40.0`**, moving projects from schema `v22` to `v23`. Intermediate development builds (`:edge`) are outside this compatibility guarantee.

**The upgrade discards unconfirmed script plans and converts structured prompts to plain text.** To keep material from a plan, generate and check the formal script in the old version or save the text separately. If you edited the script by hand, save a copy before regenerating it. [Back up the data root and database](../ops/deployment.md#backup-and-restore) first, then [review the upgrade report](#project-upgrade) after upgrading.

To switch from Docker or source to the 1.0 desktop app, finish the upgrade first, then follow [Move to the Desktop App](#migrate-to-desktop).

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
4. For Docker deployments, update your Compose file to mount the per-Harness state volumes (`claude_data`, `codex_data`, `gemini_data`, `pi_data`) and remove the legacy `seccomp:unconfined`, `apparmor:unconfined`, and `NET_ADMIN` settings. The 1.0 image no longer ships `bwrap`, so skip any legacy `bwrap` checks.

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
| Storyboards | The upgrade removes chapter breaks. Each shot now uses only its own references. Storyboards that matched their generation inputs remain current. Stale storyboards remain stale. When ArcReel can verify that an image belongs to a shot, it keeps the original file and fills in the missing working copy or version snapshot. You can export the image pack, storyboard PDF, and animatic without generating the image again. |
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
- **External Agent entry and default Harness changes**: 1.0 moves external Agent access to **Settings → Agent → External Access**, where you create `arc-` tokens and copy `/mcp` client configs (see [Connecting an External Agent to ArcReel](./agent-engines.md#external-agent-mcp)). If you only use unified provider API keys for text models and do not need a Claude Code OAuth subscription, Desktop builds and the official Docker image pre-bundle Pi—select **Pi** under **Settings → Agent → My Agents** without installing the Claude Code CLI (if CLI installation is blocked by network restrictions, see [When One-Click Installation Fails or Official Hosts Are Unreachable](./agent-engines.md#cli-install-network)).
- On first use, top-level Markdown files in each legacy memory directory are imported once by paragraph and list item. Originals are preserved. Later file edits do not sync. Review and edit imported notes in the memory panel.
- **Schema type unification and rollback**: 1.0.0 removes short `VARCHAR(N)` column length caps and unifies JSON and UTC timestamp column types. If you need to roll back to `v0.40.0` after writing data that exceeds legacy `VARCHAR(N)` limits, restore your pre-upgrade database backup instead of running `alembic downgrade`.

## 3. `legacy_sdk` Read-Only Session Archive {#legacy-sdk-archive}

1.0.0 removes the legacy Claude SDK JSONL transcript database mirror and no longer supports continuing conversations inside legacy SDK sessions:

- Before removing the legacy transcript mirror table, the migration backfills and verifies `agent_session_event_log` for every session (covering both database-stored and local-file histories, subagent timelines, titles, and branch pointers). The backfiller only scans the current `CLAUDE_CONFIG_DIR` and default config locations; if a legacy custom `CLAUDE_CONFIG_DIR` is not kept accessible, sessions whose JSONL only lived there may be marked empty and lose their workbench history.
- If verification fails for any session, its source record is preserved and flagged for inspection rather than silently cleared.
- Verified legacy sessions remain fully readable in the workbench as `legacy_sdk` read-only archives. Start a new session with any unified provider text model or direct Agent connection to continue creating.

## 4. Project Skills and Custom `.claude/skills/` Migration {#custom-skills-migration}

All content modes share the project’s `AGENTS.md`. ArcReel syncs active skills to `.agents/skills/`, creates relative symlinks or Windows junctions for Claude Code and includes `AGENTS.md` through `CLAUDE.md`.

During an upgrade, ArcReel compares files with the last distributed version, removes unchanged legacy files and preserves manual additions and edits. If you have custom skills in `.claude/skills/<name>/`, back up each directory outside the project before migrating it.

1. Review the name and description in `SKILL.md` and any included scripts. Package the directory as a ZIP.
2. Open **Project settings → Skills → Import skills** and select the ZIP. Choose **Global** to use the skill across projects. Check name conflicts and files that would be replaced before installing.
3. Check the active version in the skill list. Type `/` in chat to see manually invocable skills. If Claude Code still reads the old physical directory, verify your backup, move the directory outside the project, restart the service and check the link.

Project backups exclude unmanaged files placed directly in `.agents/skills/`. Use a [project skill](./agent-engines.md#skill-scope) to include it in a backup.

## 5. Move from Docker or Source to the Desktop App {#migrate-to-desktop}

The local workspace in the desktop app uses its own data folder and SQLite database. It does not read `.env`, `DATABASE_URL`, or the Harness state directories from your existing deployment. Choose a method for your current deployment:

| Current deployment | What to do |
|---|---|
| Default SQLite deployment, moving the entire instance | [Copy the data root](#migrate-data-root) |
| PostgreSQL deployment, or moving only some projects | [Move projects with backups](#migrate-project-zip) |
| Instance stays on the server | [Connect to it from the desktop app](#connect-remote-instance) without moving data |

The default desktop data folders are:

- macOS: `~/Library/Application Support/ArcReel/data`
- Windows: `%LOCALAPPDATA%\ArcReel\data`

### 5.1 Copy the Data Root {#migrate-data-root}

The data root of the default Docker deployment is `deploy/projects/`. Source deployments use `projects/` in the repository by default, or the directory set in `ARCREEL_DATA_DIR`. If `DATABASE_URL` points to a database outside the data root, or to a custom SQLite file name other than `arcreel.db` inside the data root, use [project backups](#migrate-project-zip) instead (the desktop app does not read `DATABASE_URL` and always uses `arcreel.db` in its data folder).

1. Upgrade the existing deployment to 1.0.0 and start it once. Check your projects, upgrade reports, and legacy sessions. The legacy session backfill reads the Claude state directory of the existing deployment, and the desktop app cannot read `claude_data/` from the container.
2. Install the desktop app. Its version must not be older than the existing deployment. ArcReel does not support opening newer data with an older version.
3. Wait for running generation tasks to finish and cancel any queued tasks, then stop the existing deployment. For Docker, run `docker compose stop arcreel` in the Compose directory. For a source deployment, stop the backend process.
4. Archive the actual data root directory with restrictive file permissions (`deploy/projects` for the default Docker deployment):

   ```bash
   data_dir="/path/to/your/data-root"   # e.g. deploy/projects or ARCREEL_DATA_DIR
   (umask 077 && tar -C "$data_dir" --exclude "./runtime/cli-bin" --exclude "./runtime/managed-cli" -czf arcreel-data.tar.gz .)
   ```

   The two excluded directories contain CLI programs for the original system, which do not run on a different system. If you are moving to Windows, also add `--exclude "*/.claude/skills"`. The desktop app recreates the skill links in that directory at startup. [Import any custom legacy skills as project skills](#custom-skills-migration) first. If Linux reports `Permission denied`, create the archive again with `sudo`.
5. If you have already used the desktop app, check the active folder under **Settings → Storage & Trash → Local data folder** first, then quit the desktop app and rename that folder to keep a copy. The two sets of data cannot be merged.
6. Copy the archive to the computer that has the desktop app, then extract it into the target data folder (the examples below use the default folder; if you previously chose a custom folder in the desktop app, extract there instead or switch to the extracted folder under **Local data folder**).

   macOS:

   ```bash
   desktop_data="$HOME/Library/Application Support/ArcReel/data"
   mkdir -p "$desktop_data"
   tar -C "$desktop_data" -xzf arcreel-data.tar.gz
   ```

   Windows PowerShell:

   ```powershell
   $desktopData = "$env:LOCALAPPDATA\ArcReel\data"
   New-Item -ItemType Directory -Force $desktopData | Out-Null
   tar -C $desktopData -xzf arcreel-data.tar.gz
   ```

   After extraction, `arcreel.db` must be directly inside the data folder, and projects must be under `data/projects/<project-name>/`.
7. Start the desktop app. Check the path under **Settings → Storage & Trash → Local data folder**, then open your projects and check images, videos, and version history.

Provider settings, projects, usage records, session history, and user memory move with the data root. Take care of the following in the desktop app:

- **Subscription sign-in**: sign in again under **Settings → Agent → My Agents**. Do not overwrite `~/.claude`, `~/.codex`, `~/.gemini`, or `~/.pi` on your computer with `claude_data/`, `codex_data/`, `gemini_data/`, or `pi_data/`. Doing so would damage the existing sign-ins and settings of your local CLIs.
- **Existing sessions**: you can still read the conversation history. Native session state stored in `claude_data/` and the other state directories does not move with the archive, so start a new session to continue creating.
- **CLIs and paths**: on macOS, install CLIs under **Settings → Agent → Harness**. On Windows, install them yourself first, then check the detected CLIs or enter their paths on that page. Clear or update container paths you entered earlier, including any custom `state_dir`. The desktop app includes the Pi CLI.
- **Environment variables**: the desktop app does not read `.env`. If you set an encryption key with `ARCREEL_SECRET_ENCRYPTION_KEY`, enter the secrets for third-party MCP servers again. Otherwise, ArcReel skips those servers.

The archive contains provider keys and other sensitive data. Delete every copy of the archive once you confirm that the move succeeded. Keep the original data directory until you finish checking. If the original deployment uses remote object storage (S3 / OSS / COS), the desktop app shares the same bucket; to keep rollback safe, enable bucket versioning or back up bucket objects before switching, and do not permanently delete projects or purge media in the desktop app until verification is complete. To go back, quit the desktop app and start the original deployment (restore deleted bucket objects from backup first if needed). Content you add in the desktop app after the move does not sync back.

If your source deployment and the desktop app are on the same computer, you can skip the copy. Stop the source service, click **Change folder** under **Local data folder** in the desktop app, and select the original data root. Do not let both programs use the same data folder at the same time.

### 5.2 Move Projects with Backups {#migrate-project-zip}

1. In the existing deployment, open **Project Settings → Files & backup** and click **Export backup**. To keep version records for media, choose **All Data**.
2. In the desktop app, create a project, choose **Import from backup**, and select the exported ZIP.
3. Import any other projects one at a time, then configure providers and Agents again.

Project backups exclude provider settings, task and cost records, Agent sessions, and deliverables such as final cuts. For the full scope, see [Project ZIP and full-instance backups](./faq.md#project-zip-vs-full-backup).

### 5.3 Connect to a Remote Instance from the Desktop App {#connect-remote-instance}

1. In the desktop app, open **Settings → General → Workspace connections**.
2. Enter the **Remote instance URL** and click **Test connection**.
3. Click **Connect and switch**. If authentication is enabled on the instance, sign in with your existing account.

Projects and data stay on the remote instance. Click **Switch to local** to return to the local workspace. Before connecting across networks, set up [HTTPS, a VPN, or a secure tunnel](../ops/deployment.md#reverse-proxy-and-https) for the instance.
