import type { APIResponse } from "@playwright/test";
import { expect, test } from "./live-fixture.ts";
import { post } from "./request.ts";
import { createParser, type EventSourceMessage } from "eventsource-parser";

const API = "/api/v1";

test.use({ extraHTTPHeaders: { "Accept-Language": "zh" } });

async function rpcResult(response: APIResponse, id: number) {
  await expect(response).toBeOK();
  type Reply = { id?: number; result?: Record<string, unknown> };
  const messages: Reply[] = [];
  if (response.headers()["content-type"].startsWith("text/event-stream")) {
    const parser = createParser({
      onEvent: ({ data }) => {
        if (data) messages.push(JSON.parse(data) as Reply);
      },
    });
    parser.feed(await response.text());
  } else {
    messages.push(await response.json() as Reply);
  }
  const reply = messages.find((message) => message.id === id);
  expect(reply).toMatchObject({ jsonrpc: "2.0", result: expect.any(Object) });
  expect(reply).not.toHaveProperty("error");
  return reply!.result!;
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
  const connection = await post<{ id: number; is_default: boolean }>(request, `${API}/agent/agents`, {
    display_name: "Live E2E Claude Connection",
    source_kind: "oauth",
    engine_kind: "claude_code",
    account_ref: "acct-live-e2e",
    account_label: "live-e2e@example.com",
    is_default: true,
  });
  expect(connection.is_default).toBe(true);

  // 2. Send a turn that triggers a real JSON-RPC call into the bound Session MCP loopback server.
  const filename = "session-mcp-note.md";
  const memoryBody = "# Session MCP\nCreated inside a real embedded agent turn.";
  const sent = await post<{ session_id: string }>(request, `${API}/projects/${projectName}/assistant/sessions/send`, {
    content: `MCP_WRITE_MEMORY:${filename}|${memoryBody}`,
    agent_id: connection.id,
    permission_mode: "approval-required",
  });
  expect(sent.session_id).toBeTruthy();

  // Approve only this edit, using the pending request from the real session stream.
  const sessionPath = `${API}/projects/${projectName}/assistant/sessions/${sent.session_id}`;
  const sseUrl = `${baseURL}${sessionPath}/entries/stream`;
  const isApproval = (message: EventSourceMessage) => message.event === "approval";
  const pending = await readSsePrefix(sseUrl, { Accept: "text/event-stream" }, isApproval);
  const { approval } = JSON.parse(pending.find(isApproval)!.data) as { approval: { approval_id: string } };
  expect(approval).toMatchObject({
    category: "edit",
    tool_name: "mcp__arcreel__memory_save",
    tool_input: { text: memoryBody, kind: "fact", scope: "project" },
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
  expect(serializedEntries).toContain("mcp__arcreel__memory_save");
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
  await expect(page.getByRole("article")).toContainText(memoryBody);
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

  // 3. Call real POST /mcp initialize → tools/list → tools/call(memory_save).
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
  await rpcResult(initResp, 1);
  const mcpSessionId = initResp.headers()["mcp-session-id"];
  if (mcpSessionId) {
    mcpHeaders["mcp-session-id"] = mcpSessionId;
  }

  const listResp = await request.post("/mcp", {
    headers: mcpHeaders,
    data: { jsonrpc: "2.0", id: 2, method: "tools/list", params: {} },
  });
  const list = await rpcResult(listResp, 2);
  expect(list.tools).toContainEqual(expect.objectContaining({ name: "memory_save" }));

  const filename = "remote-mcp-note.md";
  const content = "# Remote MCP\nVerified via real /mcp JSON-RPC call.";
  const callResp = await request.post("/mcp", {
    headers: mcpHeaders,
    data: {
      jsonrpc: "2.0",
      id: 3,
      method: "tools/call",
      params: {
        name: "memory_save",
        arguments: {
          project: projectName,
          text: content,
          why: filename,
          kind: "fact",
          scope: "project",
        },
      },
    },
  });
  const result = await rpcResult(callResp, 3);
  expect(result.isError ?? false).toBe(false);
  expect(JSON.stringify(result)).toContain(filename);

  // 4. Verify the written memory appears in the project memory UI after a full page reload.
  await page.goto(`/app/studio/${projectName}/settings?tab=memory`);
  await page.reload();
  await expect(page.getByRole("article")).toContainText(content);
});

test("Agent composer keeps explicit episode references out of titles and preserves sidebar width", async ({ page, request }) => {
  await post(request, `${API}/onboarding/seen`, {});
  const project = "live-agent-mentions";
  await post(request, `${API}/projects`, { name: project, title: project, content_mode: "narration", generation_mode: "storyboard" });
  await post(request, `${API}/projects/${project}/episodes`, { title: "雨夜", source_text: "雨停了。" });
  await post(request, `${API}/agent/agents`, {
    display_name: "Mention test", source_kind: "oauth", engine_kind: "claude_code", is_default: true,
    models: ["first", "second"],
  });
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.goto(`/app/studio/${project}/episodes/1/script`);
  const sidebar = page.locator("[data-sidebar-inner]");
  await expect(sidebar).toBeVisible();
  const before = await sidebar.evaluate(node => {
    const shell = node.closest('[data-testid="studio-shell"]')!;
    const observer = new MutationObserver(() => {
      if (!shell.hasAttribute("data-agent-morphing")) return;
      node.setAttribute("data-measured-width", String(node.getBoundingClientRect().width));
      observer.disconnect();
    });
    observer.observe(shell, { attributes: true, attributeFilter: ["data-agent-morphing"] });
    return node.getBoundingClientRect().width;
  });
  await page.getByTestId("studio-session-new").click();
  const input = page.getByRole("combobox", { name: "Agent 输入" });
  await expect(input).toBeVisible();
  await expect(sidebar).toHaveAttribute("data-measured-width", String(before));
  await expect(page.getByTestId("studio-agent-draft-ref")).toHaveCount(0);
  await page.getByTestId("agent-model-switcher-trigger").click();
  const picker = page.getByTestId("agent-model-picker");
  await expect(picker.getByRole("tab", { selected: true })).toHaveText("Mention test");
  await expect(picker.getByRole("tab", { selected: true })).toBeFocused();
  await picker.getByRole("button", { name: "first", exact: true }).click();
  await expect(picker).toBeHidden();
  await expect(page.getByTestId("agent-model-switcher-trigger")).toContainText(/first.*中/);
  await page.getByTestId("agent-model-switcher-trigger").click();
  await expect(picker).toBeVisible();
  await picker.getByRole("radio", { name: "高", exact: true }).click();
  await expect(picker).toBeHidden();
  await expect(page.getByTestId("agent-model-switcher-trigger")).toContainText(/first.*高/);
  await expect(page.getByTestId("agent-model-switcher-trigger")).toBeEnabled();
  await input.fill("检查剧本@雨夜");
  await expect(page.getByRole("option", { selected: true })).toContainText("当前视图");
  await input.press("Enter");
  await expect(input).toHaveValue("检查剧本");
  await expect(page.getByTestId("studio-agent-draft-ref")).toContainText("第 1 集");
  const response = page.waitForResponse(res => res.url().endsWith("/assistant/sessions/send"));
  await input.press("Enter");
  const sent = await response;
  expect(sent.ok()).toBe(true);
  expect(sent.request().postDataJSON()).toMatchObject({
    content: "检查剧本", references: [{ kind: "episode", episode_id: 1 }], model: "first", reasoning_effort: "high",
  });
  const { session_id } = await sent.json() as { session_id: string };
  const session = await request.get(`${API}/projects/${project}/assistant/sessions/${session_id}`);
  expect(await session.json()).toMatchObject({ title: "检查剧本" });

  await page.goto("/app/settings?section=arcreel-agent");
  const permissions = page.getByRole("group", { name: "权限", exact: true });
  const original = await permissions.getByRole("button", { pressed: true }).getAttribute("aria-label");
  await permissions.getByRole("button", { name: "完全访问" }).click();
  await expect(permissions.getByRole("button", { name: "完全访问" })).toHaveAttribute("aria-pressed", "true");
  expect(await permissions.evaluate(node => {
    const thumb = node.querySelector("[aria-hidden]")!;
    for (const animation of thumb.getAnimations()) animation.finish();
    return node.scrollWidth - node.clientWidth;
  })).toBe(0);
  if (original) await permissions.getByRole("button", { name: original, exact: true }).click();
});

test("Agent stages a WAV, sends only its ID and plays it from history", async ({ page, request }) => {
  await post(request, `${API}/onboarding/seen`, {});
  const project = "live-agent-attachments";
  await post(request, `${API}/projects`, { name: project, title: project, generation_mode: "storyboard" });
  await post(request, `${API}/agent/agents`, {
    display_name: "Media test", source_kind: "oauth", engine_kind: "claude_code", is_default: true,
  });
  await page.goto(`/app/studio/${project}`);
  await page.getByTestId("studio-session-new").click();
  const input = page.getByRole("combobox", { name: "Agent 输入" });
  await expect(input).toBeVisible();
  const header = Buffer.from("524946464403000057415645666d74201000000001000100401f0000401f0000010008006461746120030000", "hex");
  const wav = Buffer.concat([header, Buffer.alloc(800, 128)]);
  const upload = page.waitForResponse(res => res.url().includes("/assistant/attachments?"));
  await page.getByLabel("上传图片、音频或视频").setInputFiles({ name: "silence.wav", mimeType: "audio/wav", buffer: wav });
  const { attachment_id } = await (await upload).json() as { attachment_id: string };
  await expect(page.getByRole("button", { name: "预览 silence.wav" })).toBeVisible();
  const sent = page.waitForResponse(res => res.url().endsWith("/assistant/sessions/send"));
  await input.press("Enter");
  const response = await sent;
  expect(response.ok()).toBe(true);
  expect(response.request().postDataJSON()).toMatchObject({ content: "", images: [], attachments: [{ attachment_id }] });
  const { session_id } = await response.json() as { session_id: string };
  await expect(page).toHaveURL(new RegExp(session_id));
  await page.reload();
  await page.getByRole("button", { name: "预览 silence.wav" }).click();
  const audio = page.getByLabel("silence.wav", { exact: true });
  await expect.poll(() => audio.evaluate(node => (node as HTMLAudioElement).duration)).toBeCloseTo(0.1);
});
