# My Agents, providers, and remote MCP

System settings let a creator configure providers, manage unified Agent entities (API provider, subscription OAuth, or local ACP) with default session model/effort/permission controls, and mint Bearer access tokens for external `/mcp` clients.

## Sub-features

- `agent-cold-start` shows the onboarding view (`添加你的第一个 Agent`) when no Agents exist and hides the default-session control strip.
- `agent-create-and-default` creates an Agent, exposes the top `新会话` defaults card (`默认模型` with its inline `推理强度` column inside the picker popover, plus `权限`) and 2-column Agent card grid, and persists across reload.
- `agent-live-test-ui` triggers `发送测试消息` inline with streaming status and stop/abort handling without a billing confirmation modal.
- `remote-mcp-token` rejects anonymous `/mcp` requests with `401`, mints an `arc-...` token from Access Tokens settings, and succeeds on authenticated `initialize` + `tools/list`.

## How to get to it (user POV)

- Click the gear (`全局设置`) link in the global top bar (opens `/app/settings` → `通用`, then click `Agent` in the Settings sidebar) or open `/app/settings?section=arcreel-agent` directly.
- From inside a Studio project, open the Agent panel's model picker and click `管理 Agent`.
- Inside the `Agent` settings page, switch to the `外部接入` horizontal subnav tab (`/app/settings?section=external-agent`; legacy deep link `/app/settings?section=access-tokens` also opens this tab and scrolls to `访问令牌`) to mint `/mcp` tokens.

## Driving it with agent-browser

Preconditions:

- Isolated instance is running at `$BASE_URL` and `doctor.py` exits `0`.
- Onboarding is dismissed (`POST $BASE_URL/api/v1/onboarding/seen`).

- **Check cold-start My Agents.** Run `agent-browser --session "$SESSION" open "$BASE_URL/app/settings?section=arcreel-agent"` and `agent-browser --session "$SESSION" snapshot -i`. Heading `添加你的第一个 Agent` is visible and no `新会话` default bar appears yet.
- **Verify anonymous `/mcp` is rejected.** Run `curl -s -o /dev/null -w "%{http_code}\n" -X POST "$BASE_URL/mcp" -H "Accept: application/json, text/event-stream" -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"verify","version":"1.0.0"}}}'`. Expected output is `401` even when `AUTH_ENABLED=false`.
- **Mint an access token in UI.** Click `agent-browser --session "$SESSION" find role link click --name "外部接入"` in the `Agent` horizontal subnav (URL moves to `/app/settings?section=external-agent`; deep link `/app/settings?section=access-tokens` also lands on `访问令牌`). Click `创建访问令牌`, fill `名称` with `Verify MCP`, and click `创建` (`--exact`). Dialog `访问令牌已创建` shows a token matching `^arc-`; copy it from `<code>` and click `完成` (`--exact`).
- **Verify authenticated `/mcp` `initialize` and `tools/list`.** Repeat the `POST $BASE_URL/mcp` `initialize` request with `-H "Authorization: Bearer <arc-token>"`, then send `{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}`. Both return HTTP `200` with `Content-Type: text/event-stream` SSE framing (`data: {"jsonrpc":"2.0",...}`) containing `serverInfo.name: "arcreel"` and the MCP tool list.
- **Proof.** Capture light and dark 2× screenshots of My Agents (`$EVIDENCE_DIR/my-agents-light.png`, `$EVIDENCE_DIR/my-agents-dark.png`), ARIA snapshot, and `/mcp` HTTP status codes. Confirm `errors` is empty.

## Gotchas

- Remote `/mcp` always requires a Bearer API key (`arc-...`), even when web UI `AUTH_ENABLED=false`, and returns `text/event-stream` SSE-framed JSON-RPC responses (requiring `Accept: application/json, text/event-stream`).
- When zero active tokens exist on `外部接入`, two buttons labeled `创建访问令牌` render simultaneously (in Step 1 and the `访问令牌` section header); both open the same creation dialog.
- The isolated instance strips parent provider API keys and sets `HOME=$DATA_DIR`, so live `发送测试消息` against external cloud providers or host-installed CLI OAuth sessions will report missing credentials/CLI unless explicitly configured inside the isolated instance.
- Settings deep links live under `/app/settings?section=<section>`, never `/settings`.
