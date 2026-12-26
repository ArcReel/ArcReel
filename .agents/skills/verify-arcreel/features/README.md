# ArcReel verification map

This directory is the maintained verification map for user-facing behavior in ArcReel. Read this index first, then follow the feature file that matches your change.

## Baseline preconditions

- Start an isolated instance from the worktree root with `uv run python scripts/local_instance.py start` (capture `BASE_URL` and `DATA_DIR` from its JSON output).
- Create a dedicated evidence folder outside `DATA_DIR`, such as `EVIDENCE_DIR="/tmp/arcreel-verify-evidence-$RUN_ID"`.
- Run `uv run python .agents/skills/verify-arcreel/scripts/doctor.py --data-dir "$DATA_DIR"` and require exit code `0` (`"ok": true`).
- Bind one isolated `agent-browser` session per run (`SESSION="arcreel-verify-$RUN_ID"`) and set 2× Retina desktop viewport: `agent-browser --session "$SESSION" set viewport 1440 900 2`.
- Never drive `localhost:5173` or any instance not started by this run.

## Driving conventions

- Start every journey from a clean isolated instance unless the recipe's `Preconditions:` says otherwise.
- Prefer ARIA roles/accessible names (`find role ... --name ...`) and explicit `data-testid` handles over CSS class chains or coordinates.
- Use real in-app clicks for SPA navigation between views, episodes, stages, and settings. Do not replace clicks with `open`/`page.goto()` reloads.
- For Chinese UI labels below, keep browser locale `zh-CN` (default in ArcReel) or match the active locale strings.
- Confirm every write/mutation after a full page reload and with a read-only API check (`curl -sf "$BASE_URL/api/v1/..."`).
- Run cleanup (`agent-browser --session "$SESSION" close` and `local_instance.py stop --data-dir "$DATA_DIR"`) after pass or fail, and never delete `$EVIDENCE_DIR`.

## Proof and skip reporting

- Capture both the action and the resulting persisted state, not just a final screenshot.
- UI proof includes 2× Retina PNG screenshots (light and dark when styling changes), an ARIA snapshot (`snapshot -i`), and zero uncaught `errors` / unexpected 4xx–5xx logs.
- API or `/mcp` proof includes the HTTP status, key response fields, and readback verification.
- Record the feature ID and entry point alongside every artifact.
- If a precondition is missing or an entry point is unreachable, report failure with the exact command and unmet precondition and add the cause to that feature's `Gotchas`. Never weaken a journey to pass.

## Feature entry contract

Each feature file opens with an H1 title and one paragraph describing user-visible behavior, followed by four H2 sections in this exact order:

1. `Sub-features` lists short IDs with one line per behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with agent-browser` starts with `Preconditions:` and pairs each user action with literal commands and observable results.
4. `Gotchas` lists real traps that can waste or invalidate a run.

Keep implementation internals out of the map.

## Features

- [First-run onboarding and sample project](./onboarding-and-sample.md) covers the bottom-right first-run checklist, editable sample project launch with interactive workbench tour, dismissal persistence, and Settings → About replay.
- [Project lobby and archive](./project-lobby-and-archive.md) covers creating projects from the lobby, exporting/importing ZIP backups, and soft-delete recovery.
- [Source intake and episode manuscript](./source-and-manuscript.md) covers blank-project welcome canvas, source import/episode slicing, manual shot authoring, revision history, and source anchors.
- [Global and project asset library](./asset-library.md) covers the unified `/app/assets` library (`素材` / `资产` switch), managing global assets, inspector editing across reload, and applying assets to a project.
- [My Agents, providers, and remote MCP](./my-agents-and-mcp.md) covers cold-start Agent settings, default session controls, access token minting, and authenticated `/mcp` calls.
- [Auth login gate](./auth-gate.md) covers `AUTH_ENABLED=true` 401 gating, `/login` redirect flow, JWT persistence, and API key enforcement.
