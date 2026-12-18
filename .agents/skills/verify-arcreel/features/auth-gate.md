# Auth login gate

Auth login gate protects a self-hosted ArcReel deployment when `AUTH_ENABLED=true`, rejecting unauthenticated API and `/mcp` calls with `401`, redirecting browser routes to `/login?from=...`, and preserving JWT sessions across reloads.

## Sub-features

- `auth-api-401` returns `401` on unauthenticated `/api/v1/projects`, `/api/v1/auth/verify`, and `/mcp`.
- `auth-browser-redirect` redirects unauthenticated visits to `/app/*` to `/login?from=<encoded-path>`.
- `auth-login-flow` rejects wrong passwords with an inline alert and signs in with valid credentials, returning to `from` and surviving reload.

## How to get to it (user POV)

- Visit any `/app/*` route (for example `/app/settings?section=general`) without an active session when `AUTH_ENABLED=true`.
- Visit `/login` directly to test theme/language controls and sign-in form behavior.

## Driving it with agent-browser

Preconditions:

- Isolated instance started with auth enabled: `uv run python scripts/local_instance.py start --auth --username admin --password arcreel-local-verify`.
- `doctor.py --data-dir "$DATA_DIR"` exits `0` with `auth_status_matches.actual_enabled == true`.

- **Confirm unauthenticated API rejection.** Run `curl -s -o /dev/null -w "%{http_code}\n" "$BASE_URL/api/v1/projects"` and confirm output is `401`.
- **Confirm browser redirect to `/login`.** Run `agent-browser --session "$SESSION" open "$BASE_URL/app/settings?section=general"`. URL redirects to `/login?from=%2Fapp%2Fsettings%3Fsection%3Dgeneral` and `[data-testid="login-page"]` is visible.
- **Reject wrong password.** Fill `用户名` with `admin` and `密码` with `wrong-pass`, click `登录`. An `alert` appears and the browser stays on `/login`.
- **Sign in and confirm persistence.** Replace `密码` with `arcreel-local-verify` and click `登录`. The browser lands on `/app/settings?section=general` with `界面语言` combobox visible. Run `agent-browser --session "$SESSION" reload` and confirm the authenticated settings page remains loaded without redirecting back to `/login`.
- **Proof.** Save light and dark 2× screenshots of `/login` (`$EVIDENCE_DIR/login-light.png`, `$EVIDENCE_DIR/login-dark.png`), post-login ARIA snapshot, and `401` status check output. Confirm `errors` is empty.

## Gotchas

- Never reuse an unauthenticated instance (`AUTH_ENABLED=false`) to verify login behavior; start a separate `--auth` instance so `doctor.py` confirms `auth_status_matches: true`.
- `local_instance.py start --auth` defaults to username `admin` and password `arcreel-local-verify` unless overridden.
- Static media files under `/api/v1/files/` are public by design once resolved, whereas `/api/v1/*` and `/mcp` require Bearer credentials.
