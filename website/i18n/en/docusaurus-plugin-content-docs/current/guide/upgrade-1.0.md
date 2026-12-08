---
id: upgrade-1.0
title: 1.0.0 Upgrade and Migration Guide
sidebar_position: 10
---

# 1.0.0 Upgrade and Migration Guide {#upgrade-1-0}

ArcReel 1.0.0 introduces the unified API provider system, site-wide dual-plane billing, multi-agent engine decoupling, the unified MCP server registry, the `.agents/skills/` skill projection baseline, dual-scope LLM Wiki memory, and the sunset of the legacy `ArcReel API` preset. This page explains automatic upgrade behavior, `legacy_sdk` read-only session archiving, and how to migrate custom skills.

## 1. Before You Upgrade {#before-upgrade}

1. Back up the full data root (`projects/`) and your database (`arcreel.db` for SQLite or a PostgreSQL dump). See [Backup and Restore](../ops/deployment.md#backup-and-restore).
2. If your legacy deployment pointed `CLAUDE_CONFIG_DIR` to a custom directory, keep that environment variable and continue mounting or preserving that directory before running the migration so the backfill can locate local JSONL transcripts.
3. For Docker deployments, update your Compose file to mount the per-engine state volumes (`claude_data`, `codex_data`, `gemini_data`, `pi_data`) and remove the legacy `seccomp:unconfined`, `apparmor:unconfined`, and `NET_ADMIN` settings.

## 2. Automatic Database and Config Migration {#database-migration}

On first startup of 1.0.0, Alembic runs a one-time upgrade migration without keeping the legacy Claude Agent SDK runtime or separate Agent API-key stack:

- **100% preserved data**: all project creative data, built-in and custom provider credentials, object storage and asset library settings, model catalog, existing project memory (`.arcreel/memory/`), and user memory (`users/<user_id>/memory/`).
- **Unified provider convergence and `ArcReel API` sunset**: legacy Agent API-key configurations (both `agent_anthropic_credentials` and `1.0.0-rc` `api_key` agent connections) are automatically migrated into matching built-in provider channels or custom providers (if a key, URL, or billing mode conflicts with an existing active credential, it is materialized as a standalone custom provider without overwriting the active credential). Existing `ArcReel API` preset records degrade cleanly into regular custom providers while preserving display name, URL, key, models, multiplier, and billing mode.
- **Site-wide dual-plane billing and historical billing readability**: existing built-in credentials on subscription channels such as Ark Agent Plan move to `billing_mode = subscription` (newly configured plan channels default to multiplier `1.0`; calls are excluded from cash totals and summarized on the subscription plane as API-equivalent estimates at catalog list prices with fixed multiplier `1`; migration does not overwrite a previously saved provider multiplier—if an older installation explicitly saved `0` and you later use a metered credential under that channel, check and adjust the provider multiplier under Settings → Providers; likewise, if a legacy `ark-agent-plan` Agent API-key connection was saved as `metered` with multiplier `0`, migration materializes it as a custom provider keeping that billing mode and multiplier, so review it under Settings → Providers and switch it to Plan / Subscription with an appropriate multiplier if needed; if over-quota postpaid billing is enabled in the provider console, over-quota calls are still billed separately by the provider—see [Ark Agent Plan billing](./providers.md#capability-matrix)). Before dropping legacy API-key connection rows, the migration backfills non-sensitive display names onto historical `agent-<id>` usage rows and retags historical bare `anthropic` assistant calls as `legacy-anthropic` to distinguish them from the new built-in `anthropic` provider.
- **Direct connections preserved and non-default user isolation**: existing official OAuth subscription and custom local ACP connections (and their `billing_mode`) remain under Settings → ArcReel Agent. In multi-user historical databases, any non-default user's legacy `api_key` connection is skipped without cross-user merge (with a warning logged) and then deleted as `agent_connections` retires `api_key` mode (historical billing display names are still backfilled and bound sessions remain blocked from silent cross-credential reuse). Back up your database and credentials before upgrading, and have affected users reconfigure their keys under Settings → Providers afterward.
- **LLM Wiki memory search index**: existing project and user memory files stay in place and automatically populate `agent_memory_search_docs` across both SQLite and PostgreSQL.

## 3. `legacy_sdk` Read-Only Session Archive {#legacy-sdk-archive}

1.0.0 removes the legacy Claude SDK JSONL transcript database mirror and no longer supports continuing conversations inside legacy SDK sessions:

- Before removing the legacy transcript mirror table, the migration backfills and verifies `agent_session_event_log` for every session (covering both database-stored and local-file histories, subagent timelines, titles, and branch pointers). The backfiller only scans the current `CLAUDE_CONFIG_DIR` and default config locations; if a legacy custom `CLAUDE_CONFIG_DIR` is not kept accessible, sessions whose JSONL only lived there may be marked empty and lose their workbench history.
- If verification fails for any session, its source record is preserved and flagged for inspection rather than silently cleared.
- Verified legacy sessions remain fully readable in the workbench as `legacy_sdk` read-only archives. Start a new session with any unified provider text model or direct Agent connection to continue creating.

## 4. Project Skills and Custom `.claude/skills/` Migration {#custom-skills-migration}

1.0.0 moves the single source of truth for project skills and instructions to engine-agnostic `.agents/skills/` and `AGENTS.md`, projecting per-skill symlinks (POSIX) or NTFS junctions (Windows) plus a thin `CLAUDE.md` (`@AGENTS.md`) bridge for Claude Code.

When opening an existing project after upgrading:

- **Unmodified built-in `.claude/` files** are cleaned up against the legacy baseline and switched to `.agents/skills/` + `AGENTS.md`.
- **Custom skills you manually created or modified under `.claude/skills/<name>`** are preserved untouched.

If you want your custom or customized skills to be shared across **Codex, Pi, Antigravity, and other ACP engines**, manually migrate them to `.agents/skills/<name>`. **Watch out for directory name collisions**: if you customized a built-in skill, `.agents/skills/<name>` may already exist after upgrading. Running `cp -R .claude/skills/<name> .agents/skills/<name>` against an existing directory nests it as `.agents/skills/<name>/<name>`, so deleting the old directory afterward would leave the stock `SKILL.md` active. Check whether the target directory already exists and merge or overwrite its top-level files before removing the old directory:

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
