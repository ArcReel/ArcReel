---
id: upgrade-from-0.x
title: Upgrading from 0.x
description: Upgrade ArcReel 0.x instances and legacy project ZIP archives to 1.x, verify the compatibility baseline, and migrate custom skills.
sidebar_position: 5
---

# Upgrading from 0.x {#upgrade-from-0-x}

This guide is for administrators upgrading from ArcReel `0.x` or migrating project archives exported before `v0.40.0`. For routine 1.x updates, see [Backup and upgrade](./backup-and-upgrade.md). To move from Docker or source to the desktop app, complete this upgrade first and then follow [Move to the desktop app](./deployment.md#migrate-to-desktop).

Before upgrading, note that **the upgrade discards unconfirmed script plans and converts structured prompts to plain text**. Generate formal scripts or export copies of any draft text you want to keep before you start. Development (`:edge`) intermediate formats are not supported.

## Compatibility baseline {#compatibility-baseline}

ArcReel 1.x upgrades directly from **`v0.40.0`** (project schema `v22`, Alembic revision `e9a1c3f4d812`).

- **Rejection scope for incompatible versions.** If a database is older than `v0.40.0` or not managed by Alembic, startup checks reject it before writing anything; ZIP imports also reject `< v22` archives (or missing `schema_version`) before writing. If the database is already at the `v0.40.0` baseline while a `< v22` project exists in the data root, startup upgrades the database to head first (Alembic downgrade is not supported, so back up first), then rejects that project with a migration failure record while starting the rest of the service.
- **Online instances older than `v0.40.0`.** Upgrade in two steps. First upgrade to `v0.40.0` and start it once so data-root layout and `v22` migrations finish, then upgrade to 1.x.
- **Offline legacy ZIP archives (`< v22`).** Never edit `schema_version` in `project.json` by hand. Convert the archive through a throwaway `v0.40.0` instance using the steps below.

## Pre-upgrade checklist {#pre-upgrade-checklist}

1. Take a full backup following [Backup and upgrade](./backup-and-upgrade.md), including the data root, database, `.env`, and any object-storage bucket objects; if your old deployment mounts separate `./logs` or `./vertex_keys` directories, archive them while writes are paused as well.
2. If your previous deployment used a custom `CLAUDE_CONFIG_DIR`, keep that variable and host mount in place during the upgrade so legacy session transcripts can backfill.
3. For Docker deployments, update your `docker-compose.yml` against the latest template. Add the `claude_data`, `codex_data`, `gemini_data`, and `pi_data` mounts, and remove obsolete `seccomp:unconfined`, `apparmor:unconfined`, and `NET_ADMIN` options (1.x no longer ships `bwrap`).

## Two-step upgrade for versions below v0.40.0 {#two-step-upgrade}

### Online instances via v0.40.0 {#online-via-0-40}

Older releases stored projects, `.arcreel.db`, logs, and Vertex keys across separate directories. Starting `v0.40.0` consolidates them into one data root (moving projects into `projects/`, renaming `.arcreel.db` to `arcreel.db`, renaming `_global_assets/` to `global_assets/`, and merging logs and keys).

1. **Pin `v0.40.0` with legacy mounts intact.** Keep your existing `./logs` and `./vertex_keys` mounts in Compose, set the image to `arcreel/arcreel:0.40.0` (not `latest`), and run `docker compose pull && docker compose up -d`.
2. **Verify the intermediate state.** Check logs to confirm layout migration finished, verify logs and keys appear under `projects/logs/` and `projects/vertex_keys/`, and open your projects in the workbench (`schema_version = 22`).
3. **Switch to the 1.x Compose file and upgrade.** Remove the `./logs` and `./vertex_keys` mounts, add the four Harness state volumes, set the target 1.x release tag, and run `docker compose pull && docker compose up -d`. Remove the old `logs/` and `vertex_keys/` folders only after verifying the 1.x instance.

### Offline legacy ZIP archives (`< v22`) via v0.40.0 {#offline-zip-via-0-40}

Run an isolated throwaway `v0.40.0` container on a separate loopback port (such as `18000`) and temporary directory so your live 1.x instance is untouched:

```bash
mkdir -p /tmp/arcreel-v040-upgrade
docker run --rm --name arcreel-v040-upgrade \
  -p 127.0.0.1:18000:1241 \
  -e AUTH_USERNAME=admin \
  -e AUTH_PASSWORD=upgrade-temp-pass \
  -v /tmp/arcreel-v040-upgrade:/app/projects \
  arcreel/arcreel:0.40.0
```

1. Open `http://127.0.0.1:18000`, sign in, import the old `.zip` archive, and wait for automatic `v22` migration to complete.
2. Export the migrated project from **Project Settings → Files & Backup → Export backup** using **All data** to keep version history.
3. Stop the temporary container, import the new `v22` `.zip` into ArcReel 1.x, and delete `/tmp/arcreel-v040-upgrade` once verified.

## Key changes in 1.x {#key-changes-in-1-x}

- **Project schema `v23`.** Formal scripts, storyboards, generated shots, and version history are preserved. Unconfirmed script plans are dropped, structured prompts become plain text, ad briefs become episode 1 source text, project-level grid toggles and chapter split markers are removed, and edit timeline revisions move to `revisions/timeline/`. Queued legacy text-writing tasks fail before execution, while already-submitted provider video jobs poll for existing results without re-submitting.
- **Providers and billing.** Legacy Agent API key entries merge into **Providers & Models** (or materialize as separate custom providers on conflicts without overwriting active credentials), and the retired `ArcReel API` preset converts to a standard custom provider. Subscription channels such as Ark Agent Plan default to subscription billing. See [Providers and billing](../guide/providers.md#billing).
- **Legacy sessions and memory.** Legacy session transcripts are preserved in the studio as read-only history archives. Start a new session to continue editing. Legacy Markdown memory files import once into `memory-facts.json` on first use and are not synced again.
- **External Agent entry and pre-bundled Pi.** 1.x consolidates external Agent access under **Settings → Agent → External access**, where you create `arc-` tokens and copy `/mcp` client snippets (see [Connect an external Agent to `/mcp`](../guide/agent-engines.md#external-mcp)). If you use unified provider API keys and do not need a Claude Code subscription login, both Desktop builds and the official Docker image pre-bundle Pi—select **Pi** under **Settings → Agent → My Agents** without installing the Claude Code CLI (see [Restricted networks and proxy setup](../guide/agent-engines.md#cli-install-network)).
- **Database rollback.** 1.x drops short column length limits and standardizes native JSON and UTC timestamp columns. Do not run `alembic downgrade`. To revert to `v0.40.0`, stop the service and restore your pre-upgrade database and data-root backups.
- **Windows CLI management.** Starting with 1.1.0, ArcReel installs and updates the Pi CLI automatically on Windows. Only Claude Code, Codex, and Antigravity require separate installation.

## Review upgrade reports and split recovery {#review-upgrade-report}

- **Check the upgrade report.** After startup or restore, select **Upgrade report** in the project top bar to inspect changes, preserved backup copies (such as `source/episode_1.txt.kept.v22-1`), and skipped files. After acknowledging the banner, administrators can still inspect `.migration_report.json` inside the project folder.
- **Recovering unverified whole-source splits.** Pause further splitting and compare existing episodes against your backup to identify the remaining text. Do not append the remainder as a new file. If the original file still exists while the workbench already moved to the next file, create episodes manually from the **Episodes** sidebar and paste each episode's remainder into **Source**. If the original file was missing during upgrade, have an administrator inspect `split_position` in `project.json`. Only when `offset` is `0` and `source_file` names the missing `.txt` file, save the verified remainder as a UTF-8 file with that exact filename, upload it under **Source & Episodes**, and split manually. Otherwise restore from a full backup without editing `project.json`.

## Migrate custom skills {#migrate-custom-skills}

ArcReel 1.x uses `AGENTS.md` at the project root and syncs enabled skills to `.agents/skills/` (maintaining links and a `CLAUDE.md` bridge for Claude Code). If you kept custom skills under `.claude/skills/<name>/`:

1. Copy the skill folder outside the project as a backup, verify `SKILL.md`, and zip the folder.
2. Open **Project Settings → Skills → Import skill** and upload the ZIP (or import it as a global skill to share across projects).
3. Type `/` in a session to confirm the skill loads, then move the old folder out of `.claude/skills/` and restart the service.
