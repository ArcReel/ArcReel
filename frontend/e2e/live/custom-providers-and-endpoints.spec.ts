import type { Page } from "@playwright/test";
import { expect, test } from "./live-fixture.ts";
import { post } from "./request.ts";

const API = "/api/v1";

test.use({ extraHTTPHeaders: { "Accept-Language": "zh" } });

async function expectDetail(page: Page, name: string) {
  await page.waitForFunction(
    title => document.querySelector("main")?.textContent?.includes(title),
    name, { timeout: 5000 },
  );
  await expect(page.getByRole("heading", { name })).toBeVisible();
}

function relayVideoEndpointDefinition(name: string) {
  return {
    kind: "declarative",
    schema_version: "1.2.0",
    meta: { name, author: "e2e-live", version: "1.0.0" },
    media_type: "video",
    auth: { headers: { Authorization: "Bearer {{ api_key }}" } },
    submit: {
      method: "POST",
      url: "{{ base_url }}/v1/video/create",
      body: { model: "{{ model }}", prompt: "{{ prompt }}", duration: "{{ duration }}" },
      extract: { task_id: ["$.task_id"] },
    },
    poll: {
      method: "GET",
      url: "{{ base_url }}/v1/video/fetch/{{ task_id }}",
      extract: { status: ["$.status"], video_url: ["$.video_url"] },
    },
    status_map: { pending: "queued", processing: "running", completed: "succeeded", failed: "failed" },
    capabilities: { text_to_video: true },
  };
}

test("custom endpoint CRUD, edit reload readback, and real trial run over relay transport", async ({
  page,
  request,
  baseURL,
}) => {
  await post(request, `${API}/onboarding/seen`, {});

  const initialName = "Live Relay Video Endpoint";
  const updatedName = "Live Relay Video Endpoint（已更新）";
  const created = await post<{ id: number; key: string }>(
    request,
    `${API}/custom-endpoints`,
    relayVideoEndpointDefinition(initialName),
  );
  expect(created.key).toMatch(/^ce-\d+$/);

  // Open endpoint editor in UI, rename, save, and verify readback after full reload.
  await page.goto(`/app/settings?section=endpoints&endpoint=${created.key}`);
  await expectDetail(page, initialName);
  const nameField = page.getByRole("main").getByRole("textbox").first();
  await nameField.fill(updatedName);
  const saveReply = page.waitForResponse(
    (resp) => resp.request().method() === "PUT" && new URL(resp.url()).pathname === `${API}/custom-endpoints/${created.id}`,
  );
  await page.getByRole("button", { name: "保存", exact: true }).click();
  expect((await saveReply).ok()).toBe(true);

  await page.reload();
  await expectDetail(page, updatedName);

  // Execute a real endpoint trial run against the loopback relay transport stub.
  const trialStart = await post<{ id: string }>(request, `${API}/custom-endpoints/trial-runs`, {
    definition: relayVideoEndpointDefinition(updatedName),
    parameters: { model: "live-video-1", prompt: "live e2e trial shot", duration_seconds: 5, aspect_ratio: "9:16" },
    credentials: { base_url: `${baseURL}/__playwright/relay`, api_key: "live-relay-key" },
  });
  await expect
    .poll(async () => {
      const poll = await request.get(`${API}/custom-endpoints/trial-runs/${trialStart.id}`);
      await expect(poll).toBeOK();
      const body = (await poll.json()) as { status: string; has_artifact?: boolean };
      return `${body.status}:${String(Boolean(body.has_artifact))}`;
    })
    .toBe("succeeded:true");

  const artifactResp = await request.get(`${API}/custom-endpoints/trial-runs/${trialStart.id}/artifact`);
  await expect(artifactResp).toBeOK();
  expect(artifactResp.headers()["content-type"]).toBe("video/mp4");
  expect(await artifactResp.body()).toEqual(
    Buffer.from("00000018667479706d703432000000006d70343269736f6d0000000866726565", "hex"),
  );

  // Delete the custom endpoint via UI and verify persistence after reload.
  await page.getByRole("button", { name: "更多操作" }).click();
  await page.getByRole("menuitem", { name: "删除端点" }).click();
  const confirmDialog = page.getByRole("alertdialog");
  const deleteReply = page.waitForResponse(
    (resp) =>
      resp.request().method() === "DELETE" && new URL(resp.url()).pathname === `${API}/custom-endpoints/${created.id}`,
  );
  await confirmDialog.getByRole("button", { name: "删除", exact: true }).click();
  expect((await deleteReply).ok()).toBe(true);

  await page.reload();
  const remaining = (await (await request.get(`${API}/custom-endpoints`)).json()) as {
    endpoints: { id: number }[];
  };
  expect(remaining.endpoints.some((item) => item.id === created.id)).toBe(false);
});

test("custom provider CRUD, real connectivity probe, model discovery, reload readback, and deletion", async ({
  page,
  request,
  baseURL,
}) => {
  await post(request, `${API}/onboarding/seen`, {});
  const relayBase = `${baseURL}/__playwright/relay`;

  // Negative & positive connectivity probes against the real relay transport stub.
  const failedProbe = await post<{ success: boolean }>(request, `${API}/custom-providers/test`, {
    discovery_format: "openai",
    base_url: relayBase,
    api_key: "bad-key",
  });
  expect(failedProbe.success).toBe(false);

  const okProbe = await post<{ success: boolean }>(request, `${API}/custom-providers/test`, {
    discovery_format: "openai",
    base_url: relayBase,
    api_key: "live-relay-key",
  });
  expect(okProbe.success).toBe(true);

  // Create custom provider and verify UI detail, discovery, edit, reload, and delete.
  const provider = await post<{ id: number; display_name: string }>(request, `${API}/custom-providers`, {
    display_name: "Live Relay Gateway",
    discovery_format: "openai",
    base_url: relayBase,
    api_key: "live-relay-key",
    models: [],
  });

  await page.goto(`/app/settings?section=providers&custom=${provider.id}`);
  await expectDetail(page, "Live Relay Gateway");

  // Sync over real HTTP from /__playwright/relay/v1/models.
  await page.getByRole("region", { name: "模型" }).getByRole("button", { name: "同步模型" }).click();
  const discoverDialog = page.locator('[role="dialog"][data-slot="dialog-content"]');
  await discoverDialog.getByRole("button", { name: "同步模型" }).click();
  await expect(discoverDialog.getByText(/新增 [1-9]/)).toBeVisible();
  await discoverDialog.getByRole("button", { name: "关闭", exact: true }).click();
  await expect(discoverDialog).toBeHidden();

  // Update provider display name, save, and verify both name + discovered model survive reload.
  const updatedName = "Live Relay Gateway Updated";
  await page.getByRole("main").getByLabel("名称").fill(updatedName);
  const saveReply = page.waitForResponse(
    (resp) => resp.request().method() === "PUT" && new URL(resp.url()).pathname === `${API}/custom-providers/${provider.id}`,
  );
  await page.getByRole("button", { name: "保存", exact: true }).click();
  expect((await saveReply).ok()).toBe(true);

  await page.reload();
  await expectDetail(page, updatedName);
  await expect(page.getByRole("region", { name: "模型" }).getByText("live-chat-1").first()).toBeVisible();

  // Delete provider via UI and confirm removal persists after reload.
  await page.getByRole("main").getByRole("button", { name: "更多操作" }).click();
  await page.getByRole("menuitem", { name: "删除供应商" }).click();
  const deleteDialog = page.getByRole("alertdialog");
  const deleteReply = page.waitForResponse(
    (resp) =>
      resp.request().method() === "DELETE" && new URL(resp.url()).pathname === `${API}/custom-providers/${provider.id}`,
  );
  await deleteDialog.getByRole("button", { name: "删除供应商" }).click();
  expect((await deleteReply).ok()).toBe(true);
  await expect(page.getByRole("searchbox", { name: "搜索厂商或方案" })).toBeVisible();

  // Deletion also refreshes the old document. Only observe the request made by the reopened settings page.
  const reopened = await page.context().newPage();
  const [response] = await Promise.all([
    reopened.waitForResponse(
      (reply) => reply.request().method() === "GET" && new URL(reply.url()).pathname === `${API}/custom-providers`,
    ),
    reopened.goto(page.url()),
  ]);
  expect(response.ok()).toBe(true);
  const listed = (await response.json()) as { providers: { id: number }[] };
  expect(listed.providers.some((item) => item.id === provider.id)).toBe(false);
  await expect(reopened.getByRole("searchbox", { name: "搜索厂商或方案" })).toBeVisible();
  await expect(reopened.getByText(updatedName, { exact: true })).toHaveCount(0);
});

test("manually added video model keeps its duration range through reload and re-edit", async ({ page, request, baseURL }) => {
  await post(request, `${API}/onboarding/seen`, {});
  const provider = await post<{ id: number }>(request, `${API}/custom-providers`, {
    display_name: "Duration Relay",
    discovery_format: "openai",
    base_url: `${baseURL}/__playwright/relay`,
    api_key: "live-relay-key",
    models: [],
  });
  const name = "HappyWan-live";
  const modelPath = `${API}/providers/custom-${provider.id}/models/${name}`;
  const savedFacts = async () => {
    const response = await request.get(modelPath);
    await expect(response).toBeOK();
    const model = (await response.json()) as { entry: { facts: Record<string, unknown> } | null };
    return model.entry?.facts;
  };
  const expected = Array.from({ length: 44 }, (_, i) => i + 2);
  await page.goto(`/app/settings?section=providers&custom=${provider.id}`);
  await expectDetail(page, "Duration Relay");
  const models = page.getByRole("region", { name: "模型" });
  await models.getByRole("button", { name: "添加模型" }).click();
  await page.getByRole("dialog").getByRole("button", { name: /高级/ }).click();
  await page.getByRole("button", { name: "手动填写", exact: true }).click();
  const manual = page.getByRole("dialog", { name: "手动填写模型信息" });
  await manual.getByLabel("模型厂商").fill("live");
  await manual.getByLabel("模型名称", { exact: true }).fill(name);
  await manual.getByRole("button", { name: "视频", exact: true }).click();
  // 按模型名预填会替换输入框，等建议值显示后再覆盖它。
  const manualDurations = manual.getByLabel("「可选时长」的值");
  await expect(manualDurations).toHaveValue(/\d/);
  await manualDurations.fill("2-45");
  await manual.getByLabel("「分辨率」的值").fill("720p");
  await expect(manualDurations).toHaveValue("2-45");
  const confirm = manual.getByRole("button", { name: "确定" });
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await page.getByRole("dialog").getByRole("button", { name: /高级/ }).click();
  const durations = page.getByRole("textbox", { name: "「可选时长」的值" });
  await expect(durations).toHaveValue("2-45");
  expect(await savedFacts()).toMatchObject({ durations: expected });

  await page.reload();
  await expectDetail(page, "Duration Relay");
  await models.getByRole("button", { name: new RegExp(name) }).click();
  await page.getByRole("dialog").getByRole("button", { name: /高级/ }).click();
  await expect(durations).toHaveValue("2-45");
  await durations.fill("2-30,31-45");
  await page.getByRole("textbox", { name: "720p的可选时长" }).fill("2-45");
  await page.getByRole("dialog").getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(savedFacts).toMatchObject({
    durations: expected,
    duration_constraints: { by_resolution: { "720p": expected } },
  });
  await page.reload();
  await expectDetail(page, "Duration Relay");
  await models.getByRole("button", { name: new RegExp(name) }).click();
  await page.getByRole("dialog").getByRole("button", { name: /高级/ }).click();
  await expect(durations).toHaveValue("2-45");
  await expect(page.getByRole("textbox", { name: "720p的可选时长" })).toHaveValue("2-45");
});

test("ModelGo 赞助商卡片完整显示首充说明，并以预设新建自定义供应商", async ({ page }) => {
  await page.goto("/app/settings?section=providers");
  const description = page.getByText(/新用户首充最高赠 25 美元/);
  await expect(description).toBeVisible();
  expect(await description.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight)).toBe(true);

  await page.getByRole("link", { name: "ModelGo", exact: true }).click();
  await expect(page).toHaveURL(/custom=new&sponsor=modelgo/);
  await expect(page.getByRole("textbox", { name: "名称" })).toHaveValue("ModelGo");
  await expect(page.getByRole("textbox", { name: "接口地址" })).toHaveValue("https://api.modelgo.ai");
  await expect(page.getByRole("region", { name: "赞助商" }).getByRole("link", { name: /获取 API Key/ }))
    .toHaveAttribute("href", /^https:\/\/modelgo\.ai\//);
});
