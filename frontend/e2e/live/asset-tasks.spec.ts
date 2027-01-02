import type { APIRequestContext, APIResponse, Locator, Page } from "@playwright/test";
import { expect, test } from "./live-fixture.ts";
import { post } from "./request.ts";
import { createReadStream } from "node:fs";

const API = "/api/v1";
const HERO = "Héro";
const PNG = new URL("../../public/android-chrome-192x192.png", import.meta.url);
const CONFLICT = "项目资产有任务正在排队或执行，无法覆盖。任务结束后再试。";

test.use({ extraHTTPHeaders: { "Accept-Language": "zh" } });

async function createProject(request: APIRequestContext, project: string, title: string, audioBackend?: string) {
  await post(request, `${API}/onboarding/seen`, {});
  await post(request, `${API}/projects`, {
    name: project, title, generation_mode: "storyboard", audio_backend: audioBackend,
  });
  return `${API}/projects/${project}`;
}

async function addCharacter(request: APIRequestContext, projectApi: string, name: string, sheet = false) {
  await post(request, `${projectApi}/characters`, { name, description: "一位博物馆讲解员。" });
  if (sheet) await expect(await uploadSheet(request, projectApi, name)).toBeOK();
  return `${projectApi}/characters/${encodeURIComponent(name)}`;
}

function uploadSheet(request: APIRequestContext, projectApi: string, name: string) {
  return request.post(`${projectApi}/upload/character`, {
    params: { name },
    multipart: { file: createReadStream(PNG) },
  });
}

async function recentIds(request: APIRequestContext, project: string) {
  const response = await request.get(`${API}/tasks`, { params: { project_name: project, page_size: 200 } });
  await expect(response).toBeOK();
  const { items } = await response.json() as { items: { task_id: string }[] };
  expect(items).toHaveLength(200);
  return items.map(({ task_id }) => task_id);
}

async function release(request: APIRequestContext, taskIds: string[], outcome: "success" | "failure" = "success") {
  await post(request, "/__playwright/release", { task_ids: taskIds, outcome });
}

type Submission = { generation_batch: { members: { task_id: string }[] } };

async function submit<T>(button: Locator, path: string): Promise<T> {
  const [response] = await Promise.all([
    button.page().waitForResponse((reply) => reply.request().method() === "POST" && new URL(reply.url()).pathname === path),
    button.click(),
  ]);
  expect(response.ok(), await response.text()).toBe(true);
  return await response.json() as T;
}

async function expectRunningTogether(request: APIRequestContext, projectApi: string, ids: string[]) {
  expect(new Set(ids).size).toBe(ids.length);
  await expect.poll(async () => {
    const response = await request.get(`${projectApi}/tasks/active`);
    await expect(response).toBeOK();
    const { items } = await response.json() as { items: { task_id: string; status: string }[] };
    const running = new Set(items.filter(({ status }) => status === "running").map(({ task_id }) => task_id));
    return ids.every((id) => running.has(id));
  }).toBe(true);
}

async function expectBusy(response: APIResponse) {
  expect(response.status()).toBe(409);
  expect(await response.json()).toMatchObject({ code: "asset_resource_busy" });
}

function assetMenu(page: Page, name: string) {
  return page.getByRole("button", { name: `「${name}」的更多操作` });
}

async function openCharacter(page: Page, name: string) {
  await page.getByRole("button", { name, exact: true }).click();
  return page.getByRole("complementary", { name: "检查器" });
}

async function selectLook(sheet: Locator, name: string) {
  await sheet.getByRole("button", { name, exact: true }).click();
}

test("an older active image appears in usage and blocks asset writes while allowing alias edits and previews", async ({ page, request }) => {
  const project = "long-assets";
  const projectApi = await createProject(request, project, "长项目资产");
  const characterApi = await addCharacter(request, projectApi, HERO, true);
  const { task_id } = await post<{ task_id: string }>(request, `${projectApi}/generate/character/${encodeURIComponent(HERO)}`);
  await post(request, `/__playwright/history/${project}`);
  expect(await recentIds(request, project)).not.toContain(task_id);

  await page.goto(`/app/studio/${project}/assets`);
  await page.goto("/app/settings?section=usage");
  await expect(page.getByRole("table").getByText("进行中 · 1", { exact: true })).toBeVisible();
  await page.goBack();
  const sheet = await openCharacter(page, HERO);
  await assetMenu(page, HERO).click();
  await expect(page.getByRole("menuitem", { name: "加入资产库" })).toBeDisabled();
  await page.keyboard.press("Escape");

  const nfd = HERO.normalize("NFD");
  await expectBusy(await uploadSheet(request, projectApi, nfd));
  const rename = { new_name: "新名字", dry_run: true };
  await post(request, `${characterApi}/rename`, rename);
  await expectBusy(await request.post(`${characterApi}/rename`, { data: { ...rename, dry_run: false } }));

  await sheet.getByRole("button", { name: "添加别名" }).click();
  const alias = page.getByRole("dialog").filter({ has: page.getByRole("textbox", { name: "别名" }) });
  await alias.getByRole("textbox", { name: "别名" }).fill("讲解员");
  await alias.getByRole("button", { name: "添加", exact: true }).click();
  await expect(sheet.getByRole("button", { name: "删除别名「讲解员」" })).toBeVisible();
  await expect(sheet.getByRole("button", { name: "关闭检查器" })).toHaveCount(0);
  await page.setViewportSize({ width: 1179, height: 800 });
  await page.getByRole("button", { name: "打开检查器" }).click();
  await sheet.getByRole("button", { name: "关闭检查器" }).click();
  await expect(sheet).toBeHidden();

  await release(request, [task_id]);
  await openCharacter(page, HERO);
  await assetMenu(page, HERO).click();
  const exportItem = page.getByRole("menuitem", { name: "加入资产库" });
  await expect(exportItem).toBeEnabled();
  await exportItem.click();
  await expect(page.getByRole("dialog", { name: `加入资产库：${HERO}` })).toBeVisible();
});

test("applying library assets reports a busy item and still applies an idle match", async ({ page, request }) => {
  const project = "apply-assets";
  const title = "覆盖目标";
  const projectApi = await createProject(request, project, title);
  const busy = "繁忙馆长";
  const idle = "空闲馆长";
  await addCharacter(request, projectApi, busy, true);
  await addCharacter(request, projectApi, idle, true);
  const ids = new Map<string, string>();
  for (const name of [busy, idle]) {
    const created = await request.post(`${API}/assets`, {
      multipart: { type: "character", name, description: "全局资产描述", image: createReadStream(PNG) },
    });
    await expect(created).toBeOK();
    const { asset } = await created.json() as { asset: { id: string } };
    ids.set(name, asset.id);
  }
  const { task_id } = await post<{ task_id: string }>(request, `${projectApi}/generate/character/${busy}`);

  await page.goto("/app/assets");
  await page.getByRole("button", { name: "资产", exact: true }).click();
  await assetMenu(page, busy).click();
  await page.getByRole("menuitem", { name: "应用到项目…" }).click();
  const dialog = page.getByRole("dialog", { name: `把「${busy}」应用到项目` });
  await dialog.getByRole("combobox", { name: "目标项目" }).click();
  await page.getByRole("option", { name: title }).click();
  await dialog.getByRole("radio", { name: "覆盖项目里的同类资产" }).check();
  await dialog.getByRole("button", { name: "应用", exact: true }).click();
  await expect(dialog.getByRole("alert")).toHaveText(CONFLICT);

  const result = await post(request, `${API}/assets/apply-to-project`, {
    asset_ids: [ids.get(busy), ids.get(idle)], target_project: project, conflict_policy: "overwrite",
  });
  expect(result).toMatchObject({
    succeeded: [{ id: ids.get(idle), name: idle }],
    failed: [{ id: ids.get(busy), reason: "resource_busy" }],
  });
  const projectResponse = await request.get(projectApi);
  await expect(projectResponse).toBeOK();
  expect(await projectResponse.json()).toMatchObject({
    project: { characters: {
      [busy]: { description: "一位博物馆讲解员。" },
      [idle]: { description: "全局资产描述" },
    } },
  });
  await release(request, [task_id]);
});

test("sibling derivatives can run together and voice can finish off the first task page during base image generation", async ({ page, request }) => {
  const project = "derivative-voice";
  await post(request, `${API}/providers/gemini-aistudio/credentials`, { name: "Local image fixture", api_key: "local-smoke-key" });
  await post(request, `${API}/providers/minimax/credentials`, { name: "Local audio fixture", api_key: "local-smoke-key" });
  const projectApi = await createProject(request, project, "角色并行", "minimax/speech-2.8-turbo");
  const characterApi = await addCharacter(request, projectApi, HERO, true);
  const first = "Été";
  const second = "冬装";
  for (const name of [first, second]) {
    await post(request, `${characterApi}/derivatives`, { name, description: "换一套外观。" });
  }
  const generateBase = `${projectApi}/generate/character/${encodeURIComponent(HERO)}`;
  const generateDerivative = (owner: string, name: string) =>
    `${projectApi}/generate/character/${encodeURIComponent(owner)}/derivatives/${encodeURIComponent(name)}`;
  const a = await post<{ task_id: string }>(request, generateDerivative(HERO.normalize("NFD"), first.normalize("NFD")));
  await expectBusy(await request.post(generateBase));

  await page.goto(`/app/studio/${project}/assets`);
  const sheet = await openCharacter(page, HERO);
  await selectLook(sheet, first);
  await expect(sheet.getByRole("button", { name: "生成中…", exact: true })).toBeDisabled();
  await selectLook(sheet, second);
  const { generation_batch: { members: [{ task_id: siblingId }] } } = await submit<Submission>(
    sheet.getByRole("button", { name: "生成造型设定图" }),
    `${projectApi}/generation/submit`,
  );
  await expectRunningTogether(request, projectApi, [a.task_id, siblingId]);
  await expect(sheet.getByRole("button", { name: "生成中…", exact: true })).toBeDisabled();
  await release(request, [a.task_id, siblingId]);

  await expect(sheet.getByRole("button", { name: "生成造型设定图" })).toBeEnabled();
  await selectLook(sheet, "基础造型");
  const { generation_batch: { members: [base] } } = await submit<Submission>(sheet.getByRole("button", { name: "重新生成设定图" }), `${projectApi}/generation/submit`);
  await selectLook(sheet, second);
  await expect(sheet.getByRole("button", { name: "生成造型设定图" })).toBeDisabled();
  await expectBusy(await request.post(generateDerivative(HERO.normalize("NFD"), first.normalize("NFD"))));

  await sheet.getByRole("button", { name: "可选：参考音频" }).click();
  await sheet.getByRole("button", { name: "用 TTS 生成参考音频" }).click();
  const voice = page.getByRole("dialog", { name: "生成语音参考样本" });
  const voiceTrigger = voice.getByRole("combobox", { name: "音色" });
  await expect(voiceTrigger).toBeEnabled();
  await voiceTrigger.click();
  await page.getByRole("combobox", { name: "搜索音色名称或 ID" }).fill("fixture-voice");
  await page.getByRole("option", { name: /fixture-voice/ }).click();
  const { task_id: voiceId } = await submit<{ task_id: string }>(
    voice.getByRole("button", { name: "生成", exact: true }), `${characterApi}/voice-sample`,
  );
  await expectRunningTogether(request, projectApi, [base.task_id, voiceId]);
  await expect(voice.getByRole("button", { name: "生成中…" })).toBeDisabled();

  await post(request, `/__playwright/history/${project}`);
  expect(await recentIds(request, project)).not.toContain(voiceId);
  await release(request, [voiceId]);
  await expect(voice.getByText("试听", { exact: true })).toBeVisible({ timeout: 15_000 });
  expect(await recentIds(request, project)).not.toContain(voiceId);
  await expectBusy(await request.post(generateDerivative(HERO, second)));
  await voice.getByRole("button", { name: "确认并保存" }).click();
  await expect(voice).toBeHidden();

  const response = await request.get(projectApi);
  await expect(response).toBeOK();
  expect(await response.json()).toMatchObject({
    project: { characters: { [HERO]: { reference_audio: `characters/refs_audio/${HERO}.wav` } } },
  });
  await release(request, [base.task_id]);
});

test("batch settlement sends a notification after task results fall off the recent page", async ({ page, request }) => {
  const project = "batch-workflow";
  await post(request, `${API}/providers/gemini-aistudio/credentials`, { name: "Batch image fixture", api_key: "local-smoke-key" });
  const projectApi = await createProject(request, project, "批次与制作进度");
  await post(request, `${projectApi}/episodes`, { title: "第一集" });
  await addCharacter(request, projectApi, "角色甲");
  await addCharacter(request, projectApi, "角色乙");
  const { script_file } = await post<{ script_file: string }>(request, `${projectApi}/episodes/1/blank-script`, {});
  const { revision } = await (await request.get(`${projectApi}/scripts/episode_1.json`)).json() as { revision: number };
  const { item, edit_result } = await post<{
    edit_result: { revision: number };
    item: { segment_id: string };
  }>(request, `${projectApi}/script-items`, {
    script_file, base_revision: revision, novel_text: "角色甲遇见角色乙。",
  });
  await expect(await request.patch(`${projectApi}/segments/${item.segment_id}`, {
    data: { script_file, base_revision: edit_result.revision, characters_in_segment: ["角色甲", "角色乙"] },
  })).toBeOK();

  await page.goto(`/app/studio/${project}/assets`);
  const inspector = await openCharacter(page, "角色甲");
  await inspector.getByRole("button", { name: `第 1 集 · ${item.segment_id}` }).click();
  await expect(page).toHaveURL(`/app/studio/${project}/episodes/1/shots?shot=${item.segment_id}`);
  await page.getByRole("button", { name: "返回原处" }).click();
  await expect(inspector.getByRole("heading", { name: "角色甲" })).toBeVisible();
  const scope = page.getByRole("combobox", { name: "分集" });
  await expect(scope).toContainText("全部分集");
  await scope.click();
  await page.getByRole("option", { name: /第 1 集/ }).click();
  await page.getByRole("button", { name: /^补本集设定图/ }).click();
  const batch = page.getByRole("dialog", { name: /补本集设定图/ });
  const { generation_batch: { members } } = await submit<Submission>(
    batch.getByRole("button", { name: /生成 2 张/ }), `${projectApi}/generation/submit`,
  );
  expect(members).toHaveLength(2);
  const ids = members.map(({ task_id }) => task_id);
  await page.getByRole("dialog", { name: /提交结果/ }).getByRole("button", { name: "关闭", exact: true }).last().click();
  await expect(batch).toBeHidden();

  await post(request, `/__playwright/history/${project}`);
  const before = await recentIds(request, project);
  for (const id of ids) expect(before).not.toContain(id);
  await page.getByTestId("studio-episode-list").getByRole("button").first().click();
  const studio = await page.context().newPage();
  const original = `/app/studio/${project}/episodes/1/shots`;
  await expectRunningTogether(request, projectApi, ids);
  await studio.goto(original);
  const selected = `${original}?shot=${item.segment_id}`;
  await expect(studio).toHaveURL(selected);
  await studio.getByRole("button", { name: "任务", exact: true }).click();
  await expect(studio.getByTestId("studio-tasks-popover")).toContainText("进行中 2 · 排队 0");
  await studio.keyboard.press("Escape");
  await release(request, ids, "failure");
  const recent = await recentIds(request, project);
  for (const id of ids) expect(recent).not.toContain(id);

  await page.getByRole("button", { name: /^工作区通知/ }).click();
  const notifications = page.getByRole("dialog").filter({ has: page.getByRole("heading", { name: "工作区通知" }) });
  await expect(notifications.getByText(/失败 2/)).toHaveCount(1);
  await expect(notifications.getByRole("listitem")).toHaveCount(1);

  await studio.getByRole("button", { name: "工作区通知，未读 1 条" }).click();
  const result = studio.getByRole("dialog", { name: "工作区通知" });
  await expect(result.getByRole("listitem")).toHaveCount(1);
  await expect(result).toContainText("失败 2");
  expect(new URL(studio.url()).pathname).toBe(original);
  await result.getByRole("button", { name: "查看" }).click();
  await expect(studio.getByRole("button", { name: /角色[甲乙]/, pressed: true })).toBeVisible();
  await studio.getByRole("button", { name: "返回原处" }).click();
  await expect(studio).toHaveURL(selected);
});

test("catalog preview formats and combined filters work before episode creation", async ({ page, request }) => {
  const project = "catalog";
  const api = await createProject(request, project, "美术设定");
  await addCharacter(request, api, "林夕");
  await post(request, `${api}/scenes`, { name: "庭院", description: "雨后的石阶" });
  await post(request, `${api}/props`, { name: "灯笼", description: "纸灯" });
  await page.goto(`/app/studio/${project}/assets`);
  const catalog = page.getByRole("main");
  const inspector = page.getByRole("complementary", { name: "检查器" });
  await expect(inspector.getByRole("heading", { name: "林夕" })).toBeVisible();
  await expect(page).toHaveURL(`/app/studio/${project}/assets`);
  await expect(catalog.getByRole("button", { name: /^补全项目设定图/ })).toBeVisible();
  for (const [name, ratio] of [["林夕", 3 / 4], ["庭院", 16 / 9], ["灯笼", 1]] as const) {
    const preview = catalog.getByRole("img", { name: `「${name}」的设定图` });
    await expect(preview).toBeVisible();
    const box = (await preview.boundingBox())!;
    expect(box.width / box.height).toBeCloseTo(ratio, 2);
  }
  await catalog.getByRole("button", { name: "场景", exact: true }).click();
  await expect(catalog.getByRole("button", { name: "林夕" })).toHaveCount(0);
  await expect(inspector.getByRole("heading", { name: "庭院" })).toBeVisible();
  await catalog.getByRole("searchbox").fill("林");
  await expect(catalog.getByRole("button", { name: "庭院" })).toHaveCount(0);
  await catalog.getByRole("button", { name: "角色", exact: true }).click();
  await expect(catalog.getByRole("button", { name: "林夕" })).toBeVisible();
});

test("character views stay with the selected look and open independently", async ({ page, request }) => {
  const project = "character-views";
  const projectApi = await createProject(request, project, "角色多角度");
  const character = await addCharacter(request, projectApi, HERO, true);
  await post(request, `${character}/derivatives`, { name: "closeup", description: "白衣" });
  await expect(await request.post(`${character}/views/side/upload`, {
    multipart: { file: createReadStream(PNG) },
  })).toBeOK();
  await page.goto(`/app/studio/${project}/assets`);
  const inspector = await openCharacter(page, HERO);
  const strip = inspector.getByTestId("asset-views-section");
  await expect(strip.getByTestId("asset-views-generate-pack")).toBeEnabled();
  await strip.getByTestId("asset-view-slot-side").getByRole("img", { name: "侧面" }).click();
  await expect(page.getByRole("dialog", { name: "侧面" })).toBeVisible();
  await page.keyboard.press("Escape");
  await selectLook(inspector, "closeup");
  await expect(strip.getByTestId("asset-views-generate-pack")).toBeDisabled();
  await expect(strip.getByTestId("asset-view-slot-side").getByRole("img")).toHaveCount(0);
});

test("shot inspector saves a character view and falls back after its removal", async ({ page, request }) => {
  const project = "shot-character-views";
  const api = await createProject(request, project, "视图选择");
  const character = await addCharacter(request, api, HERO, true);
  await expect(await request.post(`${character}/views/side/upload`, {
    multipart: { file: createReadStream(PNG) },
  })).toBeOK();
  await post(request, `${api}/episodes`, { title: "第一集" });
  const { script_file } = await post<{ script_file: string }>(request, `${api}/episodes/1/blank-script`, {});
  const script = `${api}/scripts/episode_1.json`;
  const { revision } = await (await request.get(script)).json() as { revision: number };
  const { item, edit_result } = await post<{ item: { segment_id: string }; edit_result: { revision: number } }>(
    request, `${api}/script-items`, { script_file, base_revision: revision, novel_text: "他侧过身。" });
  await expect(await request.patch(`${api}/segments/${item.segment_id}`, {
    data: { script_file, base_revision: edit_result.revision, characters_in_segment: [HERO], image_prompt: "侧脸", video_prompt: "转身" },
  })).toBeOK();
  await page.goto(`/app/studio/${project}/episodes/1/shots?shot=${item.segment_id}`);
  const picker = page.getByTestId(`shot-view-picker-trigger-${HERO}`);
  await picker.click();
  await expect(page.getByTestId("shot-view-option-back")).toBeDisabled();
  await page.getByTestId("shot-view-option-side").click();
  await expect(picker).toHaveText("侧面");
  await submit(page.getByTestId("shot-inspector-footer").getByRole("button", { name: "保存" }), `${api}/script-edits`);
  await page.reload();
  await expect(picker).toHaveText("侧面");
  expect(await (await request.get(script)).json()).toMatchObject({ script: { segments: [{ reference_views: { [HERO]: ["side"] } }] } });
  await expect(await request.delete(`${character}/views/side`)).toBeOK();
  await page.reload();
  await picker.click();
  await expect(page.getByTestId("shot-view-option-front")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByTestId("shot-view-option-side")).toBeDisabled();
});
