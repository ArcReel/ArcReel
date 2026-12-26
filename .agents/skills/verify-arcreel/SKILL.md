---
name: verify-arcreel
description: Launch an isolated local ArcReel instance, run the read-only Doctor check, drive the Web Studio, REST API, or /mcp like a real user, capture durable proof, and clean up. Use when verifying ArcReel UI, interaction, motion, auth, or cross-layer persistence changes.
---

# Verify ArcReel

Drive a real, isolated ArcReel instance from user entry points instead of mocks or Vite dev proxies. Start from the feature map at [features/README.md](features/README.md) to pick the journey that matches your change. Local troubleshooting lives in [references/local-run.md](references/local-run.md); deployed staging smoke rules live in [references/deployed-smoke.md](references/deployed-smoke.md).

## Surfaces and isolation

- **Primary surface:** React SPA Web Studio served with FastAPI on the same loopback port (`/app/studio`, `/app/studio/:project/{source,assets,episodes/:n/{script,shots,edit},settings}`, `/app/assets`, `/app/settings`, `/login`).
- **Secondary surfaces:** REST API (`/api/v1/*`) and remote MCP JSON-RPC endpoint (`/mcp`).
- **Isolation:** Each `local_instance.py start` creates a disposable `data_dir` with an `.arcreel-local-instance` sentinel, picks a free loopback port, disables `.env`, strips parent API keys and `DATABASE_URL`, skips catalog sync, and migrates a fresh SQLite database to Alembic head. Multiple runs can run side by side without touching each other or the developer's live session. Never drive `localhost:5173` or any instance you did not start.

## Launch

Run from the target worktree root. Always build `frontend/dist` unless you already confirmed it is newer than every frontend source file (Doctor enforces this).

macOS / Linux (Bash/Zsh):

```bash
RUN_ID="$(date +%Y%m%d-%H%M%S)-$$"
SESSION="arcreel-verify-${RUN_ID}"
EVIDENCE_DIR="/tmp/arcreel-verify-evidence-${RUN_ID}"
mkdir -p "$EVIDENCE_DIR"

STATE_JSON="$(uv run python scripts/local_instance.py start)"
echo "$STATE_JSON" > "$EVIDENCE_DIR/instance.json"
BASE_URL="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["base_url"])' "$STATE_JSON")"
DATA_DIR="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["data_dir"])' "$STATE_JSON")"
# Suppress the first-run onboarding checklist by default on unauthenticated instances so screenshots and ARIA snapshots stay clean (skip only when testing onboarding itself; on --auth instances pass -H "Authorization: Bearer $TOKEN" after login or click 「隐藏引导」 in UI).
curl -sf -X POST "$BASE_URL/api/v1/onboarding/seen" > /dev/null
```

Windows (PowerShell — uses the same variable names as Bash; use `curl.exe` instead of PowerShell's `curl` alias):

```powershell
$env:PYTHONUTF8 = "1"
$RUN_ID = "$(Get-Date -Format 'yyyyMMdd-HHmmss')-$PID"
$SESSION = "arcreel-verify-$RUN_ID"
$EVIDENCE_DIR = Join-Path $env:TEMP "arcreel-verify-evidence-$RUN_ID"
New-Item -ItemType Directory -Force -Path $EVIDENCE_DIR | Out-Null

$STATE_JSON = uv run python scripts/local_instance.py start
if ($LASTEXITCODE -ne 0) { throw "local_instance start failed" }
Set-Content -Encoding utf8 (Join-Path $EVIDENCE_DIR "instance.json") $STATE_JSON
$STATE = $STATE_JSON | ConvertFrom-Json
$BASE_URL = $STATE.base_url
$DATA_DIR = $STATE.data_dir
# Suppress the first-run onboarding checklist by default on unauthenticated instances (on --auth instances pass Authorization: Bearer <token> after login or click 「隐藏引导」 in UI).
curl.exe -sf -X POST "$BASE_URL/api/v1/onboarding/seen" | Out-Null
```

- **Defaults and flags:** `local_instance.py start` builds `frontend/dist` and outputs JSON to stdout by default — there is no `--build` or `--json` flag. Pass `--skip-build` / `--no-build` only when `frontend/dist` is already fresh. Omit `--data-dir` (auto-creates a temp dir) or pass a non-existent/empty directory, since non-empty directories without `.arcreel-local-instance` are rejected. Never place `$EVIDENCE_DIR` inside `$DATA_DIR`.
- **Readiness:** `local_instance.py start` exits `0` only after Vite finishes building `frontend/dist`, Uvicorn runs database migrations and startup hooks, and `GET /health` returns `{"status": "ok"}`.
- **Suppress onboarding by default:** a fresh DB opens a non-blocking bottom-right onboarding checklist (`.sg-onboarding-checklist`, auto-expanding once on the empty lobby). Keep the `POST "$BASE_URL/api/v1/onboarding/seen"` call in Launch on every fresh instance so snapshots and screenshots stay uncluttered unless you are testing onboarding itself.
- **Auth-gated runs:** pass `--auth --username admin --password <pass>` to `start` (default password is `arcreel-local-verify`).

## Doctor

Run the read-only Doctor check immediately after Launch and whenever anything looks off:

```bash
uv run python .agents/skills/verify-arcreel/scripts/doctor.py --data-dir "$DATA_DIR"
```

Doctor exits `0` only when all seven checks pass:

1. `process_alive` — the exact `(pid, created_at)` process started by Launch is running.
2. `worktree_matches` — the running backend process's working directory matches `--repo-root` (preventing cross-worktree verification drift).
3. `port_listening` — the assigned loopback port is bound.
4. `health_ok` — `GET /health` returns `status: "ok"`.
5. `dist_fresh` — `frontend/dist/index.html` is at least as new as every file under `frontend/src`, `frontend/public`, `frontend/index.html`, `frontend/package.json`, `frontend/pnpm-lock.yaml`, `frontend/vite.config.*`, and `frontend/tsconfig.json`.
6. `spa_served` — `GET /` returns the Vite SPA HTML and its referenced `/assets/*.js` bundle returns HTTP `200`.
7. `auth_status_matches` — `GET /api/v1/auth/status` matches `instance.json`'s `auth_enabled`.

If `dist_fresh` fails, stop the instance and restart without `--skip-build`.

## Drive

Use an isolated `agent-browser` session per run so concurrent verifications never share cookies, tabs, or `localStorage`:

```bash
agent-browser --session "$SESSION" set viewport 1440 900 2
agent-browser --session "$SESSION" open "$BASE_URL/app/studio"
agent-browser --session "$SESSION" snapshot -i
```

- **Never use `wait --load networkidle`:** ArcReel Web Studio keeps persistent SSE/polling connections open, so `networkidle` always times out after 25s. Use `wait --text "..."` or `wait <selector>` instead.
- **Never reuse `@e<N>` refs across clicks, fills, or navigation:** DOM changes invalidate previous refs (`Unknown ref`). Re-run `snapshot -i` after each state change, or prefer stable `find role ...` / `data-testid` handles.
- **Prefer stable handles:** use ARIA roles/names (`find role button click --name "新建项目"`), pass `--exact` when a label is a prefix of another control (such as `原文` vs `原文与分集`), and use explicit `data-testid` (`[data-testid="studio-stage"]`, `[data-testid="studio-sidebar"]`, `[data-testid="lobby-topbar"]`) and URL routes over coordinates or CSS class chains.
- **Stretched-card and custom-radio `::after` hit-tests:** `agent-browser` rejects clicking controls covered by their own `::after` pseudo-element (such as global asset card buttons or custom radio cards). Use `focus <selector>` + `press Enter`/`Space` (or click the enclosing `<label>` / menu item) instead.
- **Test real SPA navigation:** once inside the app, switch tabs, stages, episodes, and settings by clicking real links/buttons. Do not substitute `open`/`page.goto()` reloads for in-app navigation — reloads trigger full document teardown and create false-positive white flashes.
- **Dual themes:** test both light and dark themes (`--color-scheme dark` or the in-app theme switch).
- **Automated multi-step or motion runs:** when driving complex drag/selection/SSE flows or running the existing regression suite, use Playwright from `frontend/` (`pnpm --dir frontend e2e:live`, with a separate backend and automatic port per worker).
- **Feature recipes:** check [features/README.md](features/README.md) for concrete user journeys, exact selectors, and known gotchas.

## Evidence

Store all proof artifacts in `$EVIDENCE_DIR` (outside `$DATA_DIR` and never inside the git repo):

- **Real user path:** exercise the UI, API, or `/mcp` the way a user does; never call test-only setters or bypass validation.
- **Action + resulting state + reload:** for any write/mutation, capture the interaction, reload the page (`agent-browser --session "$SESSION" reload`), and confirm both the UI and a read-only API check (`curl -sf "$BASE_URL/api/v1/..."`) reflect the persisted state.
- **Visual proof:** save 2× Retina PNGs (`set viewport 1440 900 2`) in light and dark themes plus ARIA snapshots (`snapshot -i > "$EVIDENCE_DIR/<step>.aria.txt"`).
- **Runtime cleanliness:** inspect `agent-browser --session "$SESSION" errors` and `agent-browser --session "$SESSION" console` (and backend `<data_dir>/backend.log`) and require zero uncaught page errors or unexpected 4xx/5xx responses.
- **Motion proof:** when verifying animations or transitions, do not rely on static screenshots. Capture a 60fps H.264 MP4 and inspect frames for white/black flashes, single-frame exits, layout jumps, and actual distinct poses per second. Note: headless Playwright `recordVideo` on macOS often drops to ~25 distinct poses/sec even when muxed at 60fps; for strict motion audits prefer CDP `HeadlessExperimental.beginFrame` capture and verify frame cadence with `ffprobe`/`ffmpeg`.

## Cleanup

Always run cleanup at the end of a run — including after failed runs (wrap PowerShell drives in `try { ... } finally { ... }`) — and never kill processes by name (`pkill`/`killall`/`Stop-Process -Name`):

```bash
agent-browser --session "$SESSION" close || true
uv run python scripts/local_instance.py stop --data-dir "$DATA_DIR"
```

```powershell
try { agent-browser --session $SESSION close } catch {}
uv run python scripts/local_instance.py stop --data-dir $DATA_DIR
```

- **Never run shell `rm` or `rm -rf` for cleanup:** unattended runs hit destructive-command approval deadlocks. Always let `local_instance.py stop --data-dir "$DATA_DIR"` remove `$DATA_DIR` safely, and keep `$EVIDENCE_DIR` in `/tmp/...` intact.
- Close any extra browser sessions or probe child processes you started before stopping the backend.
- `local_instance.py stop` verifies `(pid, created_at)` ownership, waits for port release, and deletes `$DATA_DIR` only after checking `.arcreel-local-instance`.
- **Preserve evidence:** `$EVIDENCE_DIR` lives outside `$DATA_DIR` and must survive cleanup intact. Confirm `ls -la "$EVIDENCE_DIR"` after teardown.

## Helpers

| Helper | Purpose | Invocation |
| --- | --- | --- |
| [scripts/local_instance.py](../../../scripts/local_instance.py) | Start, inspect, and stop isolated ArcReel instances | `uv run python scripts/local_instance.py {start,status,stop} ...` |
| [scripts/doctor.py](scripts/doctor.py) | Read-only 7-point readiness and build-freshness check | `uv run python .agents/skills/verify-arcreel/scripts/doctor.py --data-dir "$DATA_DIR"` |
