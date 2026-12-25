import type { APIRequestContext } from "@playwright/test";
import { expect, test } from "./live-fixture.ts";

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
  const clip = page.getByTestId("edit-tracks").getByRole("button", { name: /^片段 E1S01 · 0:00/ });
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
  await page.getByTestId("studio-sidebar").getByRole("button", { name: "项目资产" }).click();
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

test("剪辑舞台：字幕改字未保存时不能导出，换选中先询问并保留输入，保存只改这一句且末尾空格不影响撤销", async ({ page, request }) => {
  const name = "live-edit-subtitle";
  const { created, timeline } = await seed(request, name);
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  const exportButton = page.locator('[data-studio-mount="export"] button');
  await expect(exportButton).toBeEnabled();

  await page.getByTestId("edit-tracks").getByRole("button", { name: "雨停了。" }).click();
  const text = page.getByTestId("studio-inspector").getByRole("textbox", { name: "显示文字" });
  await text.fill("雨终于停了。");
  await expect(exportButton).toBeDisabled();
  await page.getByTestId("edit-tracks").getByRole("button", { name: /^片段 E1S01 · 0:00/ }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("字幕改字尚未保存");
  await dialog.getByRole("button", { name: "继续编辑" }).click();
  await expect(text).toHaveValue("雨终于停了。");
  await page.getByTestId("studio-session-new").click();
  await expect(page).toHaveURL(/session=new/);
  await expect(text).toHaveValue("雨终于停了。");

  const save = page.getByTestId("studio-inspector").getByRole("button", { name: "保存" });
  await save.click();
  await expect(exportButton).toBeEnabled();
  await text.fill("雨终于停了。 ");
  await save.click();
  await expect(exportButton).toBeEnabled();
  const latest = await (await request.get(timeline)).json() as { revision: number; subtitle_overrides: unknown[] };
  expect(latest.revision).toBe(created.revision + 1);
  expect(latest.subtitle_overrides).toEqual([
    expect.objectContaining({ clip: "c1", index: 0, source: "雨停了。", text: "雨终于停了。", active: true }),
  ]);
  await page.getByTestId("studio-stage").getByRole("button", { name: "撤销", exact: true }).click();
  await expect(text).toHaveValue("雨停了。");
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
  await page.getByTestId("studio-sidebar").getByRole("button", { name: "项目资产" }).click();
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
  const first = tracks.getByRole("button", { name: /^片段 E1S01 · 0:00/ });
  const second = tracks.getByRole("button", { name: /^片段 E1S01 · 0:01/ });
  await expect(second).toBeVisible();
  const box = (await second.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await expect(page.getByTestId("edit-playback-clock")).toHaveText("00:01.0");
  await page.mouse.up();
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

test("切点按钮不遮挡两侧裁剪手柄，点击只修改前一段的转场", async ({ page, request }) => {
  const name = "live-edit-transition";
  const { created, timeline } = await seed(request, name);
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  await page.getByTestId("studio-bin").getByRole("button", { name: /剪入时间线/ }).click();
  const tracks = page.getByTestId("edit-tracks");
  const cut = tracks.getByRole("button", { name: "转场 · 硬切" });
  await expect(cut).toBeEnabled();
  const box = (await cut.boundingBox())!;
  for (const [id, edge] of [["c1", "out"], ["c2", "in"]]) {
    const handle = tracks.locator(`[data-clip-id="${id}"] [data-handle="${edge}"]`);
    await expect(handle).toBeVisible();
    expect((await handle.boundingBox())!.y).toBeGreaterThanOrEqual(box.y + box.height);
  }
  await cut.click();
  await page.getByRole("button", { name: "叠化", exact: true }).click();
  await expect(tracks.getByRole("button", { name: "转场 · 叠化" })).toBeVisible();
  const latest = await (await request.get(timeline)).json() as {
    revision: number; clips: { id: string; transition_to_next: { type: string } | null }[];
  };
  expect(latest.revision).toBe(created.revision + 2);
  expect(latest.clips).toMatchObject([{ id: "c1", transition_to_next: { type: "dissolve" } }, { id: "c2" }]);
});

test("剪辑舞台：助手展开时可从窄素材库打开音乐并返回", async ({ page, request }) => {
  const name = "live-edit-bin";
  const { created } = await seed(request, name);
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}&session=new`);
  const bin = page.getByTestId("studio-bin");
  await expect(bin).toHaveAttribute("data-state", "full");
  await bin.getByRole("button", { name: "项目素材", exact: true }).click();
  await expect(bin.getByRole("button", { name: "上传素材" })).toBeEnabled();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(bin).toHaveAttribute("data-state", "narrow");
  await expect(page.getByTestId("studio-shell")).toHaveAttribute("data-sidebar", "full");
  await page.setViewportSize({ width: 1180, height: 800 });
  await expect(page.getByTestId("studio-inspector")).toBeVisible();
  await expect(bin).toHaveAttribute("data-state", "narrow");
  const music = bin.getByRole("button", { name: "项目素材" });
  await expect(music).toBeVisible();
  await music.click();
  await expect(page.getByRole("button", { name: "上传素材" })).toBeEnabled();
  await page.keyboard.press("Escape");
  await expect(music).toBeFocused();
});

test("字幕选择随导出缺口定位到另一个片段而失效", async ({ page, request }) => {
  const name = "live-edit-locate";
  const { created } = await seed(request, name);
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  await page.getByTestId("studio-bin").getByRole("button", { name: /剪入时间线/ }).click();
  const tracks = page.getByTestId("edit-tracks");
  const second = tracks.getByRole("button", { name: /^片段 E1S01 · 0:01/ });
  await expect(second).toBeVisible();
  await tracks.getByRole("button", { name: "雨停了。" }).first().click();
  const inspector = page.getByTestId("studio-inspector");
  await expect(inspector.getByRole("textbox", { name: "显示文字" })).toBeVisible();
  await page.locator('[data-studio-mount="export"] button').click();
  const delivery = page.getByRole("dialog");
  await expect(delivery.getByRole("button", { name: "去补分镜图" })).toBeEnabled();
  await expect(delivery.getByRole("button", { name: "生成视频" })).toHaveCount(0);
  await delivery.getByRole("button", { name: /定位片段 · E1S01 · 0:01/ }).click();
  await expect(page).toHaveURL(/clip=c2/);
  await expect(second).toHaveAttribute("aria-pressed", "true");
  await expect(inspector.getByRole("heading", { name: /E1S01 0:01 ·/ })).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/clip=c1/);
  await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click();
  await expect(inspector.getByRole("heading", { name: /E1S01 0:00 ·/ })).toBeVisible();
  await page.getByRole("button", { name: "缺 2 段视频" }).click();
  await page.getByRole("dialog").getByRole("button", { name: /E1S01 · 0:01/ }).click();
  await expect(page.getByTestId("edit-playback-clock")).toHaveText("00:01.0");
  const inline = inspector.getByRole("textbox", { name: "显示文字 · 0:01" });
  await inline.fill("路面还湿着。");
  await inspector.getByRole("button", { name: "保存" }).click();
  await expect(tracks.getByRole("button", { name: "路面还湿着。" })).toBeVisible();
});

test("换片时补片提示跟随选中项，收起期间保留内容但不能再操作", async ({ page, request }) => {
  const name = "live-edit-generation";
  const { created, timeline } = await seed(request, name);
  await post(request, `${timeline}/edit`, {
    base_revision: created.revision, summary: "复用第一镜",
    operations: [{ op: "insert", unit_id: "E1S01", after: "c1" }, { op: "insert", unit_id: "E1S01", after: "c2" }],
  });
  // 用两种缺口区分复用同一镜头的片段，第三段可播放。
  const detail = `**${timeline}`;
  await page.route(detail, async (route) => {
    const response = await route.fetch();
    const json = await response.json() as { clips: { status: string }[] };
    json.clips[1].status = "video_unreadable";
    json.clips[2].status = "ready";
    await route.fulfill({ response, json });
  });
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await Promise.all([
    page.waitForResponse(detail),
    page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}&clip=c1`),
  ]);
  const tracks = page.getByTestId("edit-tracks");
  const footer = page.getByTestId("studio-inspector").locator("footer");
  await expect(footer).toContainText("当前片段缺分镜图");
  await tracks.getByRole("button", { name: /^片段 E1S01 · 0:01/ }).click();
  await expect(footer).toContainText("视频无法读取");
  const ready = tracks.getByRole("button", { name: /^片段 E1S01 · 0:02/ });
  // 在选中变化的同一帧检查，避免依赖机器速度或动画时长。
  const switchToReady = () => ready.evaluate(async (button) => {
    (button as HTMLButtonElement).click();
    await new Promise(requestAnimationFrame);
    const panel = document.querySelector('[data-testid="studio-inspector"] footer');
    return { text: panel?.textContent, inert: !!panel?.closest("[inert]") };
  });
  const exiting = await switchToReady();
  expect(exiting.text).toContain("视频无法读取");
  expect(exiting.inert).toBe(true);
  await expect(footer).toHaveCount(0);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await tracks.getByRole("button", { name: /^片段 E1S01 · 0:00/ }).click();
  await expect(footer).toBeVisible();
  expect((await switchToReady()).text).toBeUndefined();
});

test("预览安排重试成功后才允许导出，并恢复旧审片链接的片段位置", async ({ page, request }) => {
  const name = "live-edit-preview-retry";
  const { created, timeline } = await seed(request, name);
  await post(request, `${timeline}/edit`, {
    base_revision: created.revision, summary: "复用第一镜",
    operations: [{ op: "insert", unit_id: "E1S01", after: "c1" }],
  });
  const link = `/app/projects/${name}/episodes/1?view=edit&tl=${created.timeline.id}&clip=c2`;
  const preview = `**${timeline}/preview-media?*`;
  await page.route(preview, (route) => route.fulfill({ status: 503 }));
  await Promise.all([page.waitForResponse(preview), page.goto(link)]);
  const retry = page.getByTestId("studio-stage").getByRole("button", { name: "重试", exact: true });
  await expect(retry).toBeVisible();
  const exportButton = page.locator('[data-studio-mount="export"] button');
  await expect(exportButton).toBeDisabled();
  await page.unroute(preview);
  await retry.click();
  await expect(exportButton).toBeEnabled();
  const clock = page.getByTestId("edit-playback-clock");
  await expect(page.getByTestId("studio-inspector").getByRole("heading", { name: /E1S01 0:01 ·/ })).toBeVisible();
  await expect(clock).toHaveText("00:01.0");
  await page.goto(link + "&t=0");
  await expect(clock).toHaveText("00:01.0");
  await page.goto(link + "&t=1.5");
  await expect(clock).toHaveText("00:01.5");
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
  const assets = page.getByTestId("studio-sidebar").getByRole("button", { name: "项目资产" });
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
  const assets = page.getByTestId("studio-sidebar").getByRole("button", { name: "项目资产" });
  await assets.click();
  await expect(page.getByTestId("studio-stage")).toContainText("操作已完成");
  await expect(page).toHaveURL(/\/edit\?/);
  await assets.click();
  await expect(page).toHaveURL(/\/assets/);
  const latest = await (await request.get(timeline)).json() as { revision: number; clips: { hold: number }[] };
  expect(latest.revision).toBe(created.revision + 1);
  expect(latest.clips[0].hold).toBe(0.5);
});

// 4 秒单声道 PCM，缩到每秒 12px 时音乐块占 48px，修剪到最短 1 秒后只占 12px。
function musicFile() {
  const rate = 16000;
  const buffer = Buffer.alloc(44 + rate * 4 * 2);
  buffer.write("RIFF");
  buffer.writeUInt32LE(buffer.length - 8, 4);
  buffer.write("WAVEfmt ", 8);
  buffer.writeUInt32LE(16, 16);
  buffer.writeUInt16LE(1, 20);
  buffer.writeUInt16LE(1, 22);
  buffer.writeUInt32LE(rate, 24);
  buffer.writeUInt32LE(rate * 2, 28);
  buffer.writeUInt16LE(2, 32);
  buffer.writeUInt16LE(16, 34);
  buffer.write("data", 36);
  buffer.writeUInt32LE(buffer.length - 44, 40);
  // 后半段静音，裁到最后一秒时波形应只剩基线。
  for (let i = 0; i < rate * 2; i++) buffer.writeInt16LE(4000 * Math.sin(2 * Math.PI * 440 * i / rate), 44 + i * 2);
  return { name: "tone.wav", mimeType: "audio/wav", buffer };
}

test("上传时切到资产，点击通知返回窄栏并打开音乐库一次", async ({ page, request }) => {
  const name = "live-edit-music-return";
  const { project, created } = await seed(request, name);
  await page.setViewportSize({ width: 630, height: 900 });
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  const bin = page.getByTestId("studio-bin");
  const music = bin.getByRole("button", { name: "项目素材" });
  const assets = page.getByTestId("studio-sidebar").getByRole("button", { name: "项目资产" });
  const release = Promise.withResolvers<void>();
  await page.route(`**${project}/materials/upload`, async (route) => {
    await release.promise;
    await route.continue();
  });
  await music.click();
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "上传素材" }).click();
  await (await chooser).setFiles(musicFile());
  await page.keyboard.press("Escape");
  await assets.click();
  await expect(bin).toHaveCount(0);
  release.resolve();
  await page.getByRole("button", { name: "项目素材", exact: true }).click();
  await expect(page.getByRole("button", { name: /把 tone 剪入时间线/ })).toBeVisible();
  await page.keyboard.press("Escape");
  await assets.click();
  await expect(bin).toHaveCount(0);
  await page.goBack();
  await expect(music).toHaveAttribute("aria-expanded", "false");
});

for (const kind of ["video", "bgm"] as const) {
  test(`${kind} 入点拖到手柄消失后仍可在块外取消和松手`, async ({ page, request }) => {
    const name = `live-edit-trim-${kind}`;
    const { project, created, timeline } = await seed(request, name);
    if (kind === "bgm") {
      const upload = await request.post(`${project}/materials/upload`, { multipart: { file: musicFile() } });
      expect(upload.ok(), await upload.text()).toBe(true);
      const material = await upload.json() as { id: string };
      await post(request, `${timeline}/edit`, {
        base_revision: created.revision, summary: "延长画面并插入音乐",
        operations: [{ op: "set_hold", clip: "c1", hold: 3 }, { op: "add_audio", role: "music", material_id: material.id, start: 0, fade_in: 0, fade_out: 2 }],
      });
    }
    await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}&clip=c1`);
    const block = page.locator(kind === "video" ? '[data-clip-id="c1"]' : '[data-audio-id]');
    const ready = page.locator('[data-studio-mount="export"] button');
    await expect(ready).toBeEnabled();
    const zoomOut = page.getByRole("button", { name: "缩小", exact: true });
    // 48px 占时减去片段间隙后按钮宽 46px。
    for (let i = 0; i < 4 && (await block.boundingBox())!.width > 46; i++) await zoomOut.click();
    const box = (await block.boundingBox())!;
    expect(box.width).toBe(46);
    // 4 秒音乐的 2 秒淡出占一半，拖到只剩 1 秒时应铺满且不越界。
    const waveform = block.locator("svg");
    const peakHeight = () => waveform.locator("path:not([data-fade])").evaluate(node => (node as SVGPathElement).getBBox().height);
    const fade = block.locator('[data-fade="out"]');
    if (kind === "bgm") {
      await expect.poll(peakHeight).toBeGreaterThan(15);
      await expect(block.locator('[data-fade="in"]')).toHaveCount(0);
      expect((await fade.boundingBox())!.width).toBeCloseTo((await waveform.boundingBox())!.width / 2, 0);
    }
    let writes = 0;
    page.on("request", (req) => {
      if (req.method() === "POST" && new URL(req.url()).pathname === `${timeline}/edit`) writes++;
    });
    for (const cancel of [true, false]) {
      await page.mouse.move(box.x + 4, box.y + box.height / 2);
      await page.mouse.down();
      await page.mouse.move(box.x + 40, box.y - 8);
      await expect(block).toHaveCSS("width", "12px");
      if (kind === "bgm") {
        expect((await fade.boundingBox())!.width).toBeCloseTo((await waveform.boundingBox())!.width, 0);
        expect(await peakHeight()).toBeLessThan(2);
      }
      await expect(ready).toBeDisabled();
      if (cancel) await page.keyboard.press("Escape");
      await page.mouse.up();
      await expect(ready).toBeEnabled();
      expect(writes).toBe(cancel ? 0 : 1);
      await expect(block).toHaveCSS("width", cancel ? "46px" : "12px");
    }
    const latest = await (await request.get(timeline)).json() as {
      clips: { trim: { source_in: number } }[]; audio_clips: { source_in: number }[];
    };
    if (kind === "video") expect(latest.clips[0].trim.source_in).toBe(0.75);
    else expect(latest.audio_clips[0].source_in).toBe(3);
  });
}

test("原声音量在回车后保存，取消静音恢复之前的音量", async ({ page, request }) => {
  const name = "live-edit-volume";
  const { created, timeline } = await seed(request, name);
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}&clip=c1`);
  const inspector = page.getByTestId("studio-inspector");
  const volume = inspector.getByRole("slider", { name: "音量" });
  await volume.press("End");
  await volume.press("ArrowLeft");
  await expect(volume).toHaveValue("99");
  await volume.press("Enter");
  await inspector.getByRole("button", { name: "静音", exact: true }).click();
  await expect(volume).toHaveValue("0");
  await inspector.getByRole("button", { name: "取消静音" }).click();
  await expect(volume).toHaveValue("99");
  const latest = await (await request.get(timeline)).json() as { revision: number; clips: { source_volume: number }[] };
  expect(latest.revision).toBe(created.revision + 3);
  expect(latest.clips[0].source_volume).toBe(0.99);
});
