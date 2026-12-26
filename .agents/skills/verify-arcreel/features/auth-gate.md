# Auth login gate

Auth login gate protects a self-hosted ArcReel deployment when `AUTH_ENABLED=true`, rejecting unauthenticated API and `/mcp` calls with `401`, redirecting browser routes to `/login?from=...`, and preserving JWT sessions across reloads.

## Sub-features

- `auth-api-401` returns `401` on unauthenticated `/api/v1/projects`, `/api/v1/auth/verify`, and `/mcp`.
- `auth-browser-redirect` redirects unauthenticated visits to guarded `/app/*` routes (`/app/studio`, `/app/assets`, `/app/settings`, `/app/studio/:project/*`) to `/login?from=<encoded-path>`.
- `auth-login-flow` rejects wrong passwords with an inline alert and signs in with valid credentials, returning to `from` and surviving reload.

## How to get to it (user POV)

- Visit any guarded `/app/*` route (for example `/app/settings?section=general`, `/app/studio`, or `/app/assets`) without an active session when `AUTH_ENABLED=true`.
- Visit `/login` directly to test theme/language controls and sign-in form behavior.

## Driving it with agent-browser

Preconditions:

- Isolated instance started with auth enabled: `uv run python scripts/local_instance.py start --auth --username admin --password arcreel-local-verify`.
- `doctor.py --data-dir "$DATA_DIR"` exits `0` with `checks.auth_status_matches.ok == true` and `checks.auth_status_matches.actual_enabled == true`.

- **Confirm unauthenticated API and `/mcp` rejection.** Verify `GET "$BASE_URL/api/v1/auth/status"` returns `200` `{"enabled":true}`, while unauthenticated `GET "$BASE_URL/api/v1/projects"`, `GET "$BASE_URL/api/v1/auth/verify"`, and `POST "$BASE_URL/mcp"` (with `Accept: application/json, text/event-stream`) all return `401`.
- **Confirm browser redirect to `/login`.** Run `agent-browser --session "$SESSION" open "$BASE_URL/app/settings?section=general"`. URL redirects to `/login?from=%2Fapp%2Fsettings%3Fsection%3Dgeneral` and `[data-testid="login-page"]` is visible.
- **Reject wrong password.** Fill `用户名` with `admin` and `密码` with `wrong-pass`, click `登录`. An `alert` appears and the browser stays on `/login`.
- **Sign in and confirm persistence.** Replace `密码` with `arcreel-local-verify` and click `登录`. The browser lands on `/app/settings?section=general` with `界面语言` combobox visible. Run `agent-browser --session "$SESSION" reload` and confirm the authenticated settings page remains loaded without redirecting back to `/login`.
- **Proof.** Save light and dark 2× screenshots of `/login` (`$EVIDENCE_DIR/login-light.png`, `$EVIDENCE_DIR/login-dark.png`), post-login ARIA snapshot, and `401` status check output. Confirm `errors` is empty.

## Gotchas

- Never reuse an unauthenticated instance (`AUTH_ENABLED=false`) to verify login behavior; start a separate `--auth` instance so `doctor.py` confirms `checks.auth_status_matches.ok == true` and `checks.auth_status_matches.actual_enabled == true`.
- `local_instance.py start --auth` defaults to username `admin` and password `arcreel-local-verify` unless overridden.
- Remote `/mcp` always enforces an `arc-` API key (rejecting both anonymous requests and JWTs with `401`, even when `AUTH_ENABLED=false`), whereas `/api/v1/api-keys` requires a creator JWT when `AUTH_ENABLED=true` and rejects `arc-` keys with `403`.
- Public `/api/v1/*` exemptions include `GET /api/v1/auth/status`, `POST /api/v1/auth/token`, whitelisted static media under `/api/v1/files/`, `/api/v1/global-assets/*`, and `/api/v1/global-materials/*`; download and external-image-relay endpoints authenticate via per-request query tokens.
- Unmatched `/app/<unknown>` routes render `NotFoundPage` without redirecting to `/login`.
- The UI detects browser locale (`fallbackLng: 'zh'`); on an `en-*` browser with empty `localStorage`, switch `Interface language` (`界面语言`) on `/login` if matching Chinese labels.
