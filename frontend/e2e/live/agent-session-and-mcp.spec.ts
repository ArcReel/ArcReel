import { expect, test, type APIRequestContext } from "@playwright/test";
import { createParser, type EventSourceMessage } from "eventsource-parser";

const API = "/api/v1";

test.use({ extraHTTPHeaders: { "Accept-Language": "zh" } });

async function post<T>(request: APIRequestContext, path: string, data?: unknown): Promise<T> {
  const response = await request.post(path, { data });
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as T;
}

async function readSsePrefix(
  url: string,
  headers: Record<string, string>,
  stopWhen: (message: EventSourceMessage) => boolean,
): Promise<EventSourceMessage[]> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10_000);
  try {
    const response = await fetch(url, { headers, signal: controller.signal });
    expect(response.status).toBe(200);
    const reader = response.body?.getReader();
    expect(reader).toBeTruthy();
    const decoder = new TextDecoder();
    const messages: EventSourceMessage[] = [];
    const parser = createParser({ onEvent: (message) => messages.push(message) });
    while (true) {
      const { value, done } = await reader!.read();
      if (done) throw new Error("Session stream closed before the expected event");
      parser.feed(decoder.decode(value, { stream: true }));
      if (messages.some(stopWhen)) return messages;
    }
  } finally {
    controller.abort();
    clearTimeout(timeout);
  }
}

test("agent session runs real loopback Session MCP tool call, supports SSE Last-Event-ID recovery, and persists to UI", async ({
  page,
  request,
  baseURL,
}) => {
  await post(request, `${API}/onboarding/seen`, {});

  const projectName = "live-agent-session-mcp";
  await post(request, `${API}/projects`, {
    name: projectName,
    title: "Agent 会话与 MCP 验证",
    generation_mode: "storyboard",
  });

  // 1. Register and activate a direct Claude Code connection backed by the loopback FakeEngineDriver.
  const connection = await post<{ id: number; is_active: boolean }>(request, `${API}/agent/connections`, {
    display_name: "Live E2E Claude Connection",
    auth_mode: "oauth",
    engine_kind: "claude_code",
    account_ref: "acct-live-e2e",
    account_label: "live-e2e@example.com",
    activate: true,
  });
  expect(connection.is_active).toBe(true);

  // 2. Send a turn that triggers a real JSON-RPC call into the bound Session MCP loopback server.
  const filename = "session-mcp-note.md";
  const memoryBody = "# Session MCP\nCreated inside a real embedded agent turn.";
  const sent = await post<{ session_id: string }>(request, `${API}/projects/${projectName}/assistant/sessions/send`, {
    content: `MCP_WRITE_MEMORY:${filename}|${memoryBody}`,
    source_kind: "direct",
    connection_id: connection.id,
  });
  expect(sent.session_id).toBeTruthy();

  // Approve only this replacement, using the pending request from the real session stream.
  const sessionPath = `${API}/projects/${projectName}/assistant/sessions/${sent.session_id}`;
  const sseUrl = `${baseURL}${sessionPath}/entries/stream`;
  const isApproval = (message: EventSourceMessage) => message.event === "approval";
  const pending = await readSsePrefix(sseUrl, { Accept: "text/event-stream" }, isApproval);
  const { approval } = JSON.parse(pending.find(isApproval)!.data) as { approval: { approval_id: string } };
  expect(approval).toMatchObject({
    category: "destructive",
    tool_name: "mcp__arcreel__write_project_memory",
    tool_input: { filename, mode: "replace" },
  });
  await post(request, `${sessionPath}/approvals/${approval.approval_id}/respond`, { decision: "allow_once" });

  // Wait until the assistant turn settles and persists entries on disk/DB.
  await expect
    .poll(async () => {
      const statusResp = await request.get(sessionPath);
      await expect(statusResp).toBeOK();
      const body = (await statusResp.json()) as { status: string };
      return body.status;
    })
    .toMatch(/^(idle|completed)$/);

  const entriesResp = await request.get(`${sessionPath}/entries`);
  await expect(entriesResp).toBeOK();
  const entriesPayload = (await entriesResp.json()) as {
    entries: { seq: number; entry_type?: string; data?: Record<string, unknown> }[];
  };
  expect(entriesPayload.entries.length).toBeGreaterThanOrEqual(3);
  const serializedEntries = JSON.stringify(entriesPayload.entries);
  expect(serializedEntries).toContain("mcp__arcreel__write_project_memory");
  expect(serializedEntries).toContain(`Saved project memory ${filename} via session MCP.`);

  // 3. Verify real SSE replay recovery with Last-Event-ID returns the complete ordered suffix after replayFromSeq.
  const allSeqs = entriesPayload.entries.map((entry) => entry.seq).sort((a, b) => a - b);
  const maxSeq = allSeqs[allSeqs.length - 1];
  const replayFromSeq = Math.max(0, maxSeq - 2);
  const expectedReplaySeqs = allSeqs.filter((seq) => seq > replayFromSeq);
  expect(expectedReplaySeqs.length).toBeGreaterThanOrEqual(2);
  const replayed = await readSsePrefix(
    sseUrl,
    { Accept: "text/event-stream", "Last-Event-ID": String(replayFromSeq) },
    (message) => Number(message.id) >= maxSeq,
  );
  const replayedIds = replayed.filter((message) => message.id !== undefined).map((message) => Number(message.id));
  expect(replayedIds).toEqual(expectedReplaySeqs);

  // 4. Verify the memory written via Session MCP renders in Project Settings → Memory after reload.
  await page.goto(`/app/studio/${projectName}/settings?tab=memory`);
  await page.reload();
  await page.getByRole("link", { name: new RegExp(filename) }).filter({ visible: true }).first().click();
  await expect(page.getByRole("textbox", { name: filename })).toHaveValue(memoryBody);
});

test("remote /mcp rejects anonymous calls, accepts UI-minted API key, writes project memory, and persists across reload", async ({
  page,
  request,
}) => {
  await post(request, `${API}/onboarding/seen`, {});

  const projectName = "live-remote-mcp";
  await post(request, `${API}/projects`, {
    name: projectName,
    title: "远程 MCP 验证项目",
    generation_mode: "storyboard",
  });

  // 1. Anonymous remote /mcp is always rejected (even when web UI AUTH_ENABLED=false).
  const anonMcp = await request.post("/mcp", {
    headers: { Accept: "application/json, text/event-stream" },
    data: {
      jsonrpc: "2.0",
      id: 1,
      method: "initialize",
      params: {
        protocolVersion: "2025-06-18",
        capabilities: {},
        clientInfo: { name: "live-e2e-anon", version: "1.0.0" },
      },
    },
  });
  expect(anonMcp.status()).toBe(401);

  // 2. Mint an API key via the real Access Tokens settings UI.
  await page.goto("/app/settings?section=access-tokens");
  await expect(page.getByRole("heading", { name: "复制提示词发给外部 Agent" })).toBeVisible();
  await page.getByRole("region", { name: "访问令牌" }).getByRole("button", { name: "创建访问令牌" }).click();
  const createDialog = page.getByRole("dialog", { name: "创建访问令牌" });
  await createDialog.getByRole("textbox", { name: "名称" }).fill("Live MCP Client");
  await createDialog.getByRole("button", { name: "创建" }).click();

  const createdDialog = page.getByRole("dialog", { name: "访问令牌已创建" });
  await expect(createdDialog).toBeVisible();
  const keyText = (await createdDialog.locator("code").textContent()) ?? "";
  const apiKey = keyText.trim();
  expect(apiKey).toMatch(/^arc-/);
  await createdDialog.getByRole("button", { name: "完成" }).click();
  await expect(createdDialog).toBeHidden();

  // 3. Call real POST /mcp initialize → tools/list → tools/call(write_project_memory).
  const mcpHeaders: Record<string, string> = {
    Accept: "application/json, text/event-stream",
    Authorization: `Bearer ${apiKey}`,
  };
  const initResp = await request.post("/mcp", {
    headers: mcpHeaders,
    data: {
      jsonrpc: "2.0",
      id: 1,
      method: "initialize",
      params: {
        protocolVersion: "2025-06-18",
        capabilities: {},
        clientInfo: { name: "live-e2e-mcp", version: "1.0.0" },
      },
    },
  });
  await expect(initResp).toBeOK();
  const mcpSessionId = initResp.headers()["mcp-session-id"];
  if (mcpSessionId) {
    mcpHeaders["mcp-session-id"] = mcpSessionId;
  }

  const listResp = await request.post("/mcp", {
    headers: mcpHeaders,
    data: { jsonrpc: "2.0", id: 2, method: "tools/list", params: {} },
  });
  await expect(listResp).toBeOK();
  expect(await listResp.text()).toContain("write_project_memory");

  const filename = "remote-mcp-note.md";
  const content = "# Remote MCP\nVerified via real /mcp JSON-RPC call.";
  const callResp = await request.post("/mcp", {
    headers: mcpHeaders,
    data: {
      jsonrpc: "2.0",
      id: 3,
      method: "tools/call",
      params: {
        name: "write_project_memory",
        arguments: {
          project: projectName,
          filename,
          content,
          mode: "replace",
        },
      },
    },
  });
  await expect(callResp).toBeOK();
  const callBody = await callResp.text();
  expect(callBody).toContain(filename);
  expect(callBody).not.toContain('"isError":true');

  // 4. Verify the written memory appears in the project memory UI after a full page reload.
  await page.goto(`/app/studio/${projectName}/settings?tab=memory`);
  await page.reload();
  await page.getByRole("link", { name: new RegExp(filename) }).filter({ visible: true }).first().click();
  await expect(page.getByRole("textbox", { name: filename })).toHaveValue(content);
});
