import { expect, test, type APIRequestContext } from "@playwright/test";

async function post<T = unknown>(request: APIRequestContext, path: string, data?: unknown): Promise<T> {
  const result = await request.post(path, { data });
  expect(result.ok(), await result.text()).toBe(true);
  return await result.json() as T;
}

async function seed(request: APIRequestContext, name: string) {
  const project = `/api/v1/projects/${name}`;
  await post(request, "/api/v1/onboarding/seen", {});
  await post(request, "/api/v1/projects", { name, title: name, content_mode: "narration", generation_mode: "storyboard" });
  await post(request, `${project}/episodes`, { title: "第 1 集", source_text: "雨停了。" });
  await post(request, `${project}/episodes/1/blank-script`);
  const { revision } = await (await request.get(`${project}/scripts/episode_1.json`)).json() as { revision: number };
  await post(request, `${project}/script-items`, { script_file: "episode_1.json", base_revision: revision, novel_text: "雨停了。" });
  const created = await post<{ timeline: { id: string }; revision: number }>(
    request, `${project}/episodes/1/edit-timelines`, { from: "script", name: "初剪" },
  );
  return { project, created, timeline: `${project}/edit-timelines/${created.timeline.id}` };
}

test("剪辑舞台：另一处先保存时整批留作草稿且不能导出，读到最新版后重做只再提交一次", async ({ page, request }) => {
  const name = "live-edit-conflict";
  const { project, created, timeline } = await seed(request, name);

  const stream = page.waitForResponse((r) => new URL(r.url()).pathname === `${project}/events/stream` && r.ok());
  const posts: number[] = [];
  page.on("response", (response) => {
    if (response.request().method() === "POST" && new URL(response.url()).pathname === `${timeline}/edit`) posts.push(response.status());
  });
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}&clip=c1`);
  const exportButton = page.locator('[data-studio-mount="export"] button');
  await expect(exportButton).toBeEnabled();

  await stream;
  const hold = page.getByTestId("studio-inspector").getByRole("spinbutton", { name: "定格" });
  const clip = page.getByTestId("edit-tracks").getByRole("button", { name: "c1" });
  await hold.fill("0.5");
  await post(request, `${timeline}/edit`, {
    base_revision: created.revision, summary: "外部修改定格与音量",
    operations: [{ op: "set_hold", clip: "c1", hold: 0.8 }, { op: "set_volume", clip: "c1", volume: 0.5 }],
  });
  // SSE 已把片段时长刷新到新版，尚未提交的输入仍以开始修改时的修订为准。
  await expect(clip).toHaveAccessibleName(/1\.8 秒/);
  await expect(hold).toHaveValue("0.5");
  await expect(exportButton).toBeDisabled();
  // 冲突后的列表重读失败：草稿与离开保护仍按原剪法保留，读到最新版之前不能重做
  const list = `**${project}/edit-timelines?*`;
  await page.route(list, (route) => route.fulfill({ status: 503, json: { detail: "controlled failure" } }));
  await hold.press("Enter");
  await expect(page.getByTestId("edit-draft")).toBeVisible();
  await expect(exportButton).toBeDisabled();
  expect(posts).toEqual([409]);
  const redo = page.getByRole("button", { name: "在最新修订上重做" });
  await expect(redo).toBeDisabled();
  await page.getByRole("navigation", { name: "阶段" }).getByRole("button", { name: "资产" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "继续编辑" }).click();
  await page.unroute(list);
  await page.getByTestId("studio-stage").getByRole("button", { name: "重试", exact: true }).click();

  await redo.click();
  await expect(page.getByTestId("edit-draft")).toHaveCount(0);
  await expect(exportButton).toBeEnabled();
  expect(posts).toEqual([409, 200]);
  const latest = await (await request.get(timeline)).json() as { revision: number; clips: { id: string; hold: number; source_volume: number }[] };
  expect(latest.revision).toBe(created.revision + 2);
  expect(latest.clips[0]).toMatchObject({ id: "c1", hold: 0.5, source_volume: 0.5 });
});

test("剪辑舞台：字幕改字未保存时不能导出，换选中先询问并保留输入，保存只改这一句", async ({ page, request }) => {
  const name = "live-edit-subtitle";
  const { created, timeline } = await seed(request, name);
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  const exportButton = page.locator('[data-studio-mount="export"] button');
  await expect(exportButton).toBeEnabled();

  await page.getByTestId("edit-tracks").getByRole("button", { name: "雨停了。" }).click();
  const text = page.getByTestId("studio-inspector").getByRole("textbox", { name: "显示文字" });
  await text.fill("雨终于停了。");
  await expect(exportButton).toBeDisabled();
  await page.getByTestId("edit-tracks").getByRole("button", { name: "c1" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("字幕改字尚未保存");
  await dialog.getByRole("button", { name: "继续编辑" }).click();
  await expect(text).toHaveValue("雨终于停了。");
  await page.getByTestId("studio-session-new").click();
  await expect(page).toHaveURL(/session=new/);
  await expect(text).toHaveValue("雨终于停了。");

  await page.getByTestId("studio-inspector").getByRole("button", { name: "保存" }).click();
  await expect(exportButton).toBeEnabled();
  const latest = await (await request.get(timeline)).json() as { revision: number; subtitle_overrides: unknown[] };
  expect(latest.revision).toBe(created.revision + 1);
  expect(latest.subtitle_overrides).toEqual([
    expect.objectContaining({ clip: "c1", index: 0, source: "雨停了。", text: "雨终于停了。", active: true }),
  ]);
});

test("外部删除正在改字幕的剪法后仍拦截离开，放弃输入后才切换并允许导出", async ({ page, request }) => {
  const name = "live-edit-deleted";
  const { project, created, timeline } = await seed(request, name);
  const other = await post<{ timeline: { id: string } }>(request, `${project}/episodes/1/edit-timelines`, { from: "script", name: "备选" });
  const stream = page.waitForResponse((r) => new URL(r.url()).pathname === `${project}/events/stream` && r.ok());
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  await stream;
  await page.getByTestId("edit-tracks").getByRole("button", { name: "雨停了。" }).click();
  const text = page.getByTestId("studio-inspector").getByRole("textbox", { name: "显示文字" });
  await text.fill("雨终于停了。");
  expect((await request.delete(timeline)).ok()).toBe(true);

  const discard = page.getByTestId("studio-stage").getByRole("button", { name: "放弃修改" });
  await expect(discard).toBeVisible();
  expect(new URL(page.url()).searchParams.get("tl")).toBe(created.timeline.id);
  await expect(text).toHaveValue("雨终于停了。");
  const exportButton = page.locator('[data-studio-mount="export"] button');
  await expect(exportButton).toBeDisabled();
  await page.getByRole("navigation", { name: "阶段" }).getByRole("button", { name: "资产" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "继续编辑" }).click();
  await discard.click();
  await expect(page.getByTestId("edit-timeline-picker")).toContainText("备选");
  await expect(exportButton).toBeEnabled();
  expect(new URL(page.url()).searchParams.get("tl")).toBe(other.timeline.id);
});

test("剪辑舞台：系统组合键和 Tab 移焦不误删，激活片段后可直接删除", async ({ page, request }) => {
  const name = "live-edit-keys";
  const { created, timeline } = await seed(request, name);
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  await page.getByTestId("studio-bin").getByRole("button", { name: /剪入时间线/ }).click();
  const tracks = page.getByTestId("edit-tracks");
  const first = tracks.getByRole("button", { name: /^片段 c1/ });
  const second = tracks.getByRole("button", { name: /^片段 c2/ });
  await expect(second).toBeVisible();
  await first.click();
  await expect(first).toHaveAttribute("aria-pressed", "true");
  await page.keyboard.press("Meta+Backspace");
  await page.keyboard.press("Tab");
  await expect(second).toBeFocused();
  await page.keyboard.press("Backspace");
  await page.keyboard.press("Enter");
  await expect(second).toHaveAttribute("aria-pressed", "true");
  await page.keyboard.press("Delete");
  await expect(second).toHaveCount(0);
  const latest = await (await request.get(timeline)).json() as { revision: number; clips: { id: string }[] };
  expect(latest.revision).toBe(created.revision + 2);
  expect(latest.clips).toEqual([expect.objectContaining({ id: "c1" })]);
});

test("剪辑舞台：助手展开时可从窄素材库打开音乐并返回", async ({ page, request }) => {
  const name = "live-edit-bin";
  const { created } = await seed(request, name);
  await page.setViewportSize({ width: 1180, height: 720 });
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}&session=new`);
  const music = page.getByTestId("studio-bin").getByRole("button", { name: "音乐" });
  await expect(music).toBeVisible();
  await music.click();
  await expect(page.getByRole("button", { name: "上传 BGM" })).toBeEnabled();
  await page.keyboard.press("Escape");
  await expect(music).toBeFocused();
});

test("字幕选择随导出缺口定位到另一个片段而失效", async ({ page, request }) => {
  const name = "live-edit-locate";
  const { created } = await seed(request, name);
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  await page.getByTestId("studio-bin").getByRole("button", { name: /剪入时间线/ }).click();
  const tracks = page.getByTestId("edit-tracks");
  const second = tracks.getByRole("button", { name: /^片段 c2/ });
  await expect(second).toBeVisible();
  await tracks.getByRole("button", { name: "雨停了。" }).first().click();
  const inspector = page.getByTestId("studio-inspector");
  await expect(inspector.getByRole("textbox", { name: "显示文字" })).toBeVisible();
  await page.locator('[data-studio-mount="export"] button').click();
  await page.getByRole("dialog").getByRole("button", { name: /^c2 ·/ }).click();
  await expect(page).toHaveURL(/clip=c2/);
  await expect(second).toHaveAttribute("aria-pressed", "true");
  await expect(inspector.getByTestId("edit-clip-inspector")).toContainText("c2");
  await page.goBack();
  await expect(page).toHaveURL(/clip=c1/);
  await expect(inspector.getByTestId("edit-clip-inspector")).toContainText("c1");
});

test("预览安排读取失败可重试，重试成功才允许导出", async ({ page, request }) => {
  const name = "live-edit-preview-retry";
  const { created, timeline } = await seed(request, name);
  const preview = `**${timeline}/preview-media?*`;
  await page.route(preview, (route) => route.fulfill({ status: 503 }));
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  const retry = page.getByTestId("studio-stage").getByRole("button", { name: "重试", exact: true });
  await expect(retry).toBeVisible();
  const exportButton = page.locator('[data-studio-mount="export"] button');
  await expect(exportButton).toBeDisabled();
  await page.unroute(preview);
  await retry.click();
  await expect(exportButton).toBeEnabled();
});

test("保存并离开时写入后读回失败仍留在剪辑，重试不重提", async ({ page, request }) => {
  const name = "live-edit-reread";
  const { created, timeline } = await seed(request, name);
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  await page.getByTestId("edit-tracks").getByRole("button", { name: "雨停了。" }).click();
  const text = page.getByTestId("studio-inspector").getByRole("textbox", { name: "显示文字" });
  await text.fill("雨终于停了。");
  let writes = 0;
  page.on("request", (req) => {
    if (req.method() === "POST" && new URL(req.url()).pathname === `${timeline}/edit`) writes++;
  });
  const detail = `**${timeline}`;
  await page.route(detail, (route) => route.fulfill({ status: 503 }));
  const assets = page.getByRole("navigation", { name: "阶段" }).getByRole("button", { name: "资产" });
  await assets.click();
  await page.getByRole("alertdialog").getByRole("button", { name: "保存并离开" }).click();
  const retry = page.getByTestId("studio-stage").getByRole("button", { name: "重试", exact: true });
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  await expect(page).toHaveURL(/\/edit\?/);
  await expect(retry).toBeVisible();
  await expect(page.getByTestId("studio-stage")).toContainText("操作已完成");
  await expect(page.locator('[data-studio-mount="export"] button')).toBeDisabled();
  await page.unroute(detail);
  await retry.click();
  await expect(text).toHaveValue("雨终于停了。");
  await expect(page.locator('[data-studio-mount="export"] button')).toBeEnabled();
  await assets.click();
  await expect(page).toHaveURL(/\/assets/);
  expect(writes).toBe(1);
  const latest = await (await request.get(timeline)).json() as { revision: number };
  expect(latest.revision).toBe(created.revision + 1);
});

test("定格失焦触发保存，读回失败时取消在途的阶段切换，新发起的切换不再询问", async ({ page, request }) => {
  const name = "live-edit-blur";
  const { created, timeline } = await seed(request, name);
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}&clip=c1`);
  await expect(page.locator('[data-studio-mount="export"] button')).toBeEnabled();
  await page.getByTestId("studio-inspector").getByRole("spinbutton", { name: "定格" }).fill("0.5");
  await page.route(`**${timeline}`, (route) => route.fulfill({ status: 503 }));
  const assets = page.getByRole("navigation", { name: "阶段" }).getByRole("button", { name: "资产" });
  await assets.click();
  await expect(page.getByTestId("studio-stage")).toContainText("操作已完成");
  await expect(page).toHaveURL(/\/edit\?/);
  await assets.click();
  await expect(page).toHaveURL(/\/assets/);
  const latest = await (await request.get(timeline)).json() as { revision: number; clips: { hold: number }[] };
  expect(latest.revision).toBe(created.revision + 1);
  expect(latest.clips[0].hold).toBe(0.5);
});
