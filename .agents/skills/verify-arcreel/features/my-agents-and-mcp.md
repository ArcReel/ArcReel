# My Agents, providers, and remote MCP

System settings let a creator configure providers, manage unified Agent entities (API provider, subscription OAuth, or local ACP) with default session model/effort/permission controls, and mint Bearer access tokens for external `/mcp` clients.

## Sub-features

- `agent-cold-start` shows the onboarding view (`添加你的第一个 Agent`) when no Agents exist and hides the default-session control strip.
- `agent-create-and-default` creates an Agent, exposes the top `新会话` defaults card (`默认模型`, `推理强度`, `权限`) and 2-column Agent card grid, and persists across reload.
- `agent-live-test-ui` triggers `发送测试消息` inline with streaming status and stop/abort handling without a billing confirmation modal.
- `remote-mcp-token` rejects anonymous `/mcp` requests with `401`, mints an `arc-...` token from Access Tokens settings, and succeeds on authenticated `initialize` + `tools/list`.

## How to get to it (user POV)

- Click the gear (`系统设置`) icon in the global top bar or open `/app/settings?section=arcreel-agent`.
- From inside a Studio project, open the Agent panel's model picker and click `管理 Agent`.
- Switch to `外部接入` (`/app/settings?section=access-tokens`) in the Settings sidebar to mint `/mcp` tokens.

## Driving it with agent-browser

Preconditions:

- Isolated instance is running at `$BASE_URL` and `doctor.py` exits `0`.
- Onboarding is dismissed (`POST $BASE_URL/api/v1/onboarding/seen`).

- **Check cold-start My Agents.** Run `agent-browser --session "$SESSION" open "$BASE_URL/app/settings?section=arcreel-agent"` and `agent-browser --session "$SESSION" snapshot -i`. Heading `添加你的第一个 Agent` is visible and no `新会话` default bar appears yet.
- **Verify anonymous `/mcp` is rejected.** Run `curl -s -o /dev/null -w "%{http_code}\n" -X POST "$BASE_URL/mcp" -H "Accept: application/json, text/event-stream" -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"verify","version":"1.0.0"}}}'`. Expected output is `401` even when `AUTH_ENABLED=false`.
- **Mint an access token in UI.** Click the Settings sidebar entry for external access (`外部接入`, or open `/app/settings?section=access-tokens` if starting directly). Click `创建访问令牌`, fill `名称` with `Verify MCP`, and click `创建`. Dialog `访问令牌已创建` shows a token matching `^arc-`; copy it and click `完成`.
- **Verify authenticated `/mcp` initialize.** Repeat the `POST $BASE_URL/mcp` `initialize` request with `-H "Authorization: Bearer <arc-token>"`. Expected HTTP status is `200` with JSON-RPC server capabilities.
- **Proof.** Capture light and dark 2× screenshots of My Agents (`$EVIDENCE_DIR/my-agents-light.png`, `$EVIDENCE_DIR/my-agents-dark.png`), ARIA snapshot, and `/mcp` HTTP status codes. Confirm `errors` is empty.

## Gotchas

- Remote `/mcp` always requires a Bearer API key (`arc-...`), even when web UI `AUTH_ENABLED=false`.
- The isolated instance strips parent provider API keys and sets `HOME=$DATA_DIR`, so live `发送测试消息` against external cloud providers or host-installed CLI OAuth sessions will report missing credentials/CLI unless explicitly configured inside the isolated instance.
- Settings deep links live under `/app/settings?section=<section>`, never `/settings`.
