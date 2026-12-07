---
id: upgrade-1.0
title: 1.0.0-rc Upgrade and Migration Guide
sidebar_position: 10
---

# 1.0.0-rc Upgrade and Migration Guide {#upgrade-1-0}

ArcReel 1.0.0-rc introduces multi-agent engine decoupling, the unified MCP server registry, the `.agents/skills/` skill projection baseline, and dual-scope LLM Wiki memory. This page explains automatic upgrade behavior, `legacy_sdk` read-only session archiving, and how to migrate custom skills.

## 1. Before You Upgrade {#before-upgrade}

1. Back up the full data root (`projects/`) and your database (`arcreel.db` for SQLite or a PostgreSQL dump). See [Backup and Restore](../ops/deployment.md#backup-and-restore).
2. If your legacy deployment pointed `CLAUDE_CONFIG_DIR` to a custom directory, keep that environment variable and continue mounting or preserving that directory before running the migration so the backfill can locate local JSONL transcripts.
3. For Docker deployments, update your Compose file to mount the per-engine state volumes (`claude_data`, `codex_data`, `gemini_data`, `pi_data`) and remove the legacy `seccomp:unconfined`, `apparmor:unconfined`, and `NET_ADMIN` settings.

## 2. Automatic Database and Config Migration {#database-migration}

On first startup of 1.0.0-rc, Alembic runs a one-time upgrade migration without keeping the legacy Claude Agent SDK runtime stack:

- **100% preserved data**: all project creative data, media providers and keys, object storage and asset library settings, model catalog, existing project memory (`.arcreel/memory/`), and user memory (`users/<user_id>/memory/`).
- **Legacy Agent credentials migrated to Agent connections**: existing rows in `agent_anthropic_credentials` are migrated once into Anthropic-protocol `agent_connection` records, preserving main/sub/routing models, legacy system-setting fallbacks, entry bindings, price multipliers, new-session defaults, and historical `agent-<id>` billing labels before dropping the legacy table.
- **LLM Wiki memory search index**: existing project and user memory files stay in place and automatically populate `agent_memory_search_docs` across both SQLite and PostgreSQL.

## 3. `legacy_sdk` Read-Only Session Archive {#legacy-sdk-archive}

1.0.0-rc removes the legacy Claude SDK JSONL transcript database mirror and no longer supports continuing conversations inside legacy SDK sessions:

- Before removing the legacy transcript mirror table, the migration backfills and verifies `agent_session_event_log` for every session (covering both database-stored and local-file histories, subagent timelines, titles, and branch pointers). The backfiller only scans the current `CLAUDE_CONFIG_DIR` and default config locations; if a legacy custom `CLAUDE_CONFIG_DIR` is not kept accessible, sessions whose JSONL only lived there may be marked empty and lose their workbench history.
- If verification fails for any session, its source record is preserved and flagged for inspection rather than silently cleared.
- Verified legacy sessions remain fully readable in the workbench as `legacy_sdk` read-only archives. Start a new session with any Agent connection to continue creating.

## 4. Project Skills and Custom `.claude/skills/` Migration {#custom-skills-migration}

1.0.0-rc moves the single source of truth for project skills and instructions to engine-agnostic `.agents/skills/` and `AGENTS.md`, projecting per-skill symlinks (POSIX) or NTFS junctions (Windows) plus a thin `CLAUDE.md` (`@AGENTS.md`) bridge for Claude Code.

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
