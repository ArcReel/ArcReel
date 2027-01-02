import { expect, test } from "./live-fixture.ts";

function selectContents(node: Element) {
  const range = document.createRange();
  range.selectNodeContents(node);
  const selection = window.getSelection()!;
  selection.removeAllRanges();
  selection.addRange(range);
}

test("原文选段建镜后保留本地草稿，核对另一窗口的修订再保存", async ({ page, request }) => {
  const name = "live-manuscript";
  const project = `/api/v1/projects/${name}`;
  const post = async (url: string, data: unknown) => expect(await request.post(url, { data })).toBeOK();
  await post("/api/v1/onboarding/seen", {});
  await post("/api/v1/projects", { name, title: name, content_mode: "narration", generation_mode: "storyboard" });
  const excerpt = "窗外天亮了。小雨还在下。";
  await post(`${project}/episodes`, { title: "初晨", source_text: `${excerpt}\n\n${excerpt}` });
  await page.goto(`/app/studio/${name}/episodes/1/script`);
  const stage = page.getByTestId("studio-stage");
  const click = (name: string | RegExp) => stage.getByRole("button", { name, exact: typeof name === "string" }).click();
  await post("/api/v1/agent/agents", {
    display_name: "Manuscript Agent", source_kind: "oauth", engine_kind: "claude_code",
    account_ref: "acct-manuscript", account_label: "manuscript@example.com", is_default: true,
  });
  const sent = page.waitForRequest(req => req.url().endsWith("/sessions/send") && req.method() === "POST");
  await click("生成脚本");
  const composer = page.locator("[data-agent-composer]");
  await expect(composer).toHaveValue("请根据第 1 集原文拆分镜头，保留已写好的镜头。");
  await expect(composer).toBeFocused();
  await page.keyboard.press("Enter");
  expect((await sent).postDataJSON()).toMatchObject({
    content: "请根据第 1 集原文拆分镜头，保留已写好的镜头。",
    references: [{ kind: "episode", episode_id: 1 }],
    title: "第 1 集拆分镜头",
  });
  await expect(page.getByTestId("studio-agent").getByText(/Agent reply: 请根据第 1 集原文/)).toBeVisible();
  await page.goto(`/app/studio/${name}/episodes/1/script`);
  await click("原文");
  await expect(stage.getByRole("button", { name: "保存" })).toHaveCount(0);
  await stage.locator("[data-par]").first().focus();
  await page.keyboard.press("Control+f");
  const search = stage.getByRole("searchbox");
  await expect(search).toBeFocused();
  await expect(search).toHaveCSS("outline-style", "none");
  await expect(search.locator("..")).not.toHaveCSS("box-shadow", "none");
  expect((await search.locator("..").boundingBox())!.width).toBeLessThan((await stage.boundingBox())!.width);
  await stage.getByRole("searchbox").fill("雨");
  await expect(stage.locator("mark")).toHaveCount(2);
  await click("下一处");
  await expect(stage.getByText("2 / 2")).toBeVisible();
  await stage.locator("[data-offset]").last().evaluate(selectContents);
  await click("用选段建镜");
  const box = (name: string) => stage.getByRole("textbox", { name });
  await expect(box("旁白原文")).toHaveValue(excerpt);
  await stage.getByRole("combobox", { name: "分镜图提示词" }).fill("窗前");
  await box("视频提示词").fill("缓推");
  await click("保存");
  const card = stage.getByRole("article", { name: "E1S01" });
  const addShot = stage.getByRole("button", { name: "添加一镜", exact: true });
  await expect(addShot).toBeEnabled();

  // Start the conflict from the persisted shot, after the insert's workspace refresh.
  await page.reload();
  const imagePrompt = card.getByRole("combobox", { name: "分镜图提示词" });
  await expect(imagePrompt).toHaveText("窗前");
  await imagePrompt.fill("雾中的窗户");
  await expect(imagePrompt).toHaveText("雾中的窗户");
  await expect(stage.getByRole("button", { name: "保存", exact: true })).toBeEnabled();
  const { revision } = await (await request.get(`${project}/scripts/episode_1.json`)).json() as { revision: number };
  await post(`${project}/script-edits`, {
    episode: 1, expected_revision: revision,
    operations: [{ op: "update", id: "E1S01", fields: { image_prompt: "另一扇窗", video_prompt: "手持跟拍" } }],
  });
  const [reply] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith(`${project}/script-edits`)),
    click("保存"),
  ]);
  expect(reply.status()).toBe(409);
  await expect(stage.getByRole("combobox", { name: "分镜图提示词" })).toHaveText("雾中的窗户");
  await click(/基于此版/);
  await expect(box("视频提示词")).toHaveText("手持跟拍");
  await click("保存");
  await expect(addShot).toBeEnabled();
  await page.reload();
  await expect(stage.getByRole("combobox", { name: "分镜图提示词" })).toHaveText("雾中的窗户");
  await expect(box("视频提示词")).toHaveText("手持跟拍");
  await click(/修订历史 #/);
  const history = page.getByRole("dialog", { name: "修订历史" });
  await expect(history.getByText("雾中的窗户", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(history).toBeHidden();
  await click("对照");
  await stage.locator("[data-par]").last().getByRole("button", { name: "E1S01" }).click();
  await expect(card).toBeFocused();
});

test("项目页管理分集，旧资产书签能返回原集", async ({ page, request }) => {
  const name = "live-source";
  const root = `/app/studio/${name}`;
  await request.post("/api/v1/onboarding/seen", { data: {} });
  await expect(await request.post("/api/v1/projects", { data: { name, title: name, content_mode: "narration", generation_mode: "storyboard" } })).toBeOK();
  await page.goto(root);
  await expect(page).toHaveURL(root + "/source");
  const sidebar = page.getByTestId("studio-sidebar");
  const stage = page.getByTestId("studio-stage");
  const stages = page.getByRole("navigation", { name: "阶段", exact: true });
  await expect(stages).toHaveCount(0);
  await expect(stage.getByRole("button", { name: "直接新建第 1 集" })).toBeVisible();
  await sidebar.getByRole("button", { name: "项目资产" }).click();
  await expect(page).toHaveURL(root + "/assets");
  await sidebar.getByRole("button", { name: "新建一集" }).click();
  await expect(page).toHaveURL(root + "/episodes/1/script");
  await expect(stages.getByRole("button")).toHaveCount(3);
  await expect(stage.getByRole("button", { name: "直接手写第一镜" })).toBeEnabled();
  await sidebar.getByRole("button", { name: "原文与分集" }).click();
  await expect(stage.getByRole("button", { name: "直接新建第 1 集" })).toHaveCount(0);
  await page.getByRole("button", { name: "新建一集" }).click();
  await expect(page).toHaveURL(root + "/episodes/2/script");
  await page.goto(root + "/episodes/2/assets?asset=character%3AAlice");
  await expect(page).toHaveURL(root + "/assets?asset=character%3AAlice");
  await page.getByRole("button", { name: "返回原处" }).click();
  await expect(page).toHaveURL(root + "/episodes/2/script");
  const list = sidebar.getByTestId("studio-episode-list");
  await list.getByRole("button", { name: /第 2 集.*的操作/ }).click();
  await page.getByRole("menuitem", { name: "上移" }).click();
  await expect(list.locator("[data-episode]").first()).toHaveAttribute("data-episode", "2");
  await list.getByRole("button", { name: /第 1 集.*的操作/ }).click();
  await page.getByRole("menuitem", { name: "重命名" }).click();
  const rename = page.getByRole("dialog", { name: "编辑分集标题" });
  await rename.getByRole("textbox").fill("新标题");
  await rename.getByRole("button", { name: "保存" }).click();
  await list.getByRole("button", { name: /新标题.*的操作/ }).click();
  await page.getByRole("menuitem", { name: "删除" }).click();
  const dialog = page.getByRole("dialog", { name: /删除/ });
  await expect(dialog).toBeVisible();
  await expect(list.locator("[data-episode]")).toHaveCount(2);
  await expect(await request.post(`/api/v1/projects/${name}/episodes/2/blank-script`, { data: {} })).toBeOK();
  await dialog.getByRole("button", { name: "删除", exact: true }).click();
  await expect(dialog.getByRole("alert")).toContainText("更新后的清单");
  await expect(list.locator("[data-episode]")).toHaveCount(2);
  await dialog.getByRole("button", { name: "删除", exact: true }).click();
  await expect(page).toHaveURL(root + "/source");
  await expect(list.locator("[data-episode]")).toHaveCount(1);
});

test("整本续切只复制选定原文，保留出处和后续进度", async ({ page, request }) => {
  const name = "live-source-cut";
  await request.post("/api/v1/onboarding/seen", { data: {} });
  await expect(await request.post("/api/v1/projects", {
    data: { name, title: name, content_mode: "narration", generation_mode: "storyboard" },
  })).toBeOK();
  await page.goto(`/app/studio/${name}/source`);
  const stage = page.getByTestId("studio-stage");
  const inspector = page.getByTestId("studio-inspector");
  await stage.getByRole("button", { name: "手动填写" }).click();
  await expect(inspector).toHaveCount(0);
  await expect(stage.getByRole("heading", { name: "原文与分集" })).toHaveCount(0);
  const inlineSynopsis = stage.getByRole("textbox", { name: "故事梗概" });
  await inlineSynopsis.fill("一场雨。");
  await stage.getByRole("button", { name: "直接新建第 1 集" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "继续编辑" }).click();
  await page.setViewportSize({ width: 1100, height: 760 });
  await expect(page.getByRole("button", { name: "打开故事设定与分集" })).toHaveCount(0);
  await expect(inlineSynopsis).toHaveValue("一场雨。");
  await stage.getByRole("button", { name: "保存" }).click();
  await expect(stage.getByText("一场雨。")).toBeVisible();
  await expect(stage.getByText("首次导入会自动生成故事设定")).toHaveCount(0);
  await page.setViewportSize({ width: 1440, height: 900 });
  const manuscript = stage.getByRole("textbox", { name: "导入", exact: true });
  const footer = stage.locator("footer");
  await expect(manuscript).toBeVisible();
  const dock = await footer.boundingBox();
  await manuscript.fill("雨声渐远。\n".repeat(500));
  expect(await manuscript.evaluate(el => el.scrollHeight > el.clientHeight)).toBe(true);
  expect((await footer.boundingBox())!.y).toBe(dock!.y);
  await manuscript.fill("🌧雨落。\n\n天晴。");
  await stage.getByRole("button", { name: "导入", exact: true }).click();
  await expect(inspector.getByText("一场雨。")).toBeVisible();
  await expect(inspector.getByRole("heading", { name: "故事设定与分集" })).toBeVisible();
  const resize = page.getByRole("separator", { name: "检查器" });
  const width = (await inspector.boundingBox())!.width;
  await resize.press("ArrowLeft");
  await expect.poll(async () => (await inspector.boundingBox())?.width).toBe(width + 16);
  await inspector.getByRole("button", { name: "编辑", exact: true }).click();
  const synopsis = inspector.getByRole("textbox", { name: "故事梗概" });
  await synopsis.fill("一场春雨。");
  await page.setViewportSize({ width: 1100, height: 760 });
  const openOverview = page.getByRole("button", { name: "打开故事设定与分集" });
  await openOverview.click();
  await expect(inspector).toHaveAttribute("data-overlay", "true");
  await expect(synopsis).toHaveValue("一场春雨。");
  await inspector.getByRole("button", { name: "保存" }).click();
  await expect(inspector.getByText("一场春雨。")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(inspector).toBeHidden();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(stage.getByRole("button", { name: "辅助切分" })).toBeEnabled();
  await expect(stage.getByRole("heading", { name: "book.txt" })).toBeVisible();
  await expect(stage).not.toContainText("source/");
  await expect(stage.getByText("待分集 · 约 9 字")).toBeVisible();
  await stage.getByRole("button", { name: "导入", exact: true }).click();
  await expect(stage.getByText(/排在待分集的原文之后/)).toBeVisible();
  await stage.getByRole("button", { name: "取消" }).click();
  await expect(inspector.getByText("book.txt")).toBeVisible();
  const cut = stage.getByRole("button", { name: "手动在此切出一集" });
  await expect(cut).toBeDisabled();
  await stage.getByRole("searchbox").fill("雨");
  await expect(stage.locator("mark")).toHaveText("雨");
  const selectFirst = () => stage.locator("[data-offset]").first().evaluate(selectContents);
  await selectFirst();
  await expect(stage.getByText("已选至切点（约 4 字）")).toBeVisible();
  await page.getByTestId("studio-session-new").click();
  await expect(inspector).toBeHidden();
  await openOverview.click();
  await expect(inspector.getByRole("heading", { name: "各集进度" })).toBeVisible();
  await expect(cut).toBeEnabled();
  await expect(stage.getByRole("searchbox")).toHaveValue("雨");
  await page.setViewportSize({ width: 1180, height: 720 });
  await expect(inspector).toBeVisible();
  await expect(stage.locator("header")).toHaveCSS("height", "48px");
  for (const bar of [stage.locator("header"), stage.locator("footer")]) {
    expect(await bar.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await cut.click();
  await expect(inspector.getByText("1 集 · 0 镜")).toBeVisible();
  await inspector.getByRole("button", { name: /^第 1 集/ }).click();
  await stage.getByRole("button", { name: "原文", exact: true }).click();
  await expect(stage.locator(".paper")).toContainText("雨落。");
  await expect(stage.locator(".paper")).not.toContainText("天晴。");
  await stage.getByRole("button", { name: /切自 book.txt/ }).click();
  await expect(stage.locator(".paper")).toContainText("天晴。");
  // 分段的两个换行符仍属于待分集的原文。
  await expect(stage.getByText("待分集 · 约 5 字")).toBeVisible();
  await selectFirst();
  await stage.getByRole("button", { name: "手动在此切出一集" }).click();
  await expect(stage.getByText("原文已全部分集")).toBeVisible();
  await expect(stage.locator(".paper")).toContainText("雨落。");
  await expect(stage.locator(".paper")).toContainText("天晴。");
  await expect(footer).toHaveCount(0);
  const search = stage.getByRole("searchbox");
  await search.fill("雨落");
  await expect(search).toHaveCSS("outline-style", "none");
  await expect(search.locator("..")).not.toHaveCSS("box-shadow", "none");
  await expect(stage.locator("mark")).toHaveText("雨落");
  await stage.getByRole("button", { name: "导入", exact: true }).click();
  await stage.getByRole("textbox", { name: "导入", exact: true }).fill("星光。");
  await stage.getByRole("button", { name: "导入", exact: true }).click();
  await expect(stage.locator(".paper")).toContainText("星光。");
});

test("故事设定和风格提炼独立生成，辅助切分可在发送前追加要求", async ({ page, request }) => {
  const name = "live-agent-authoring";
  const project = `/api/v1/projects/${name}`;
  await expect(await request.post("/api/v1/onboarding/seen", { data: {} })).toBeOK();
  await expect(await request.post("/api/v1/agent/agents", { data: {
    display_name: "Story Agent", source_kind: "oauth", engine_kind: "claude_code",
    account_ref: "acct-story", account_label: "story@example.com", is_default: true,
  } })).toBeOK();
  await expect(await request.post("/api/v1/projects", { data: { name, title: name, content_mode: "narration", generation_mode: "storyboard" } })).toBeOK();
  const sent: unknown[] = [];
  page.on("request", req => {
    if (req.url().endsWith(`${project}/assistant/sessions/send`)) sent.push(req.postDataJSON());
  });
  await page.goto(`/app/studio/${name}/source`);
  const stage = page.getByTestId("studio-stage");
  await stage.getByRole("textbox", { name: "导入", exact: true }).fill("山雨欲来。\n\n古城灯灭。");
  await stage.getByRole("button", { name: "导入", exact: true }).click();

  const inspector = page.getByTestId("studio-inspector");
  const synopsis = inspector.getByText("雨夜古城停电。");
  await expect(synopsis).toBeVisible();
  await inspector.getByRole("button", { name: "编辑", exact: true }).click();
  await inspector.getByRole("textbox", { name: "故事梗概" }).fill("");
  await inspector.getByRole("button", { name: "保存" }).click();
  await inspector.getByRole("button", { name: "生成故事设定" }).click();
  await expect(synopsis).toBeVisible();
  await expect(page.getByTestId("studio-sidebar").getByText("还没有会话")).toBeVisible();

  await stage.getByRole("button", { name: "辅助切分" }).click();
  const composer = page.locator("[data-agent-composer]");
  await expect(composer).toHaveValue(/剩余整本原文/);
  await expect(composer).toBeFocused();
  expect(sent).toHaveLength(0);
  await page.keyboard.insertText("每集保留悬念。");
  await page.getByRole("button", { name: "发送消息", exact: true }).click();
  await expect(page.getByTestId("studio-agent").getByText(/Agent reply: .*剩余整本原文.*每集保留悬念。/)).toBeVisible();
  await page.getByRole("button", { name: "关闭 Agent 面板" }).click();

  await page.getByRole("button", { name: "项目设置" }).click();
  await page.getByRole("button", { name: "风格", exact: true }).click();
  await page.getByRole("button", { name: "自定义风格" }).click();
  const description = page.getByRole("textbox", { name: "风格描述" });
  const save = page.getByRole("button", { name: "保存", exact: true });
  const readStyle = async () => {
    const response = await request.get(project);
    await expect(response).toBeOK();
    const data = await response.json() as { project: { style_description?: string; style_image?: string } };
    return data.project;
  };
  await description.fill("细腻的纸张纹理");
  await save.click();
  await expect(save).toBeHidden();
  expect((await readStyle()).style_description).toBe("细腻的纸张纹理");

  await page.locator('input[type="file"]').setInputFiles("public/android-chrome-192x192.png");
  await save.click();
  await page.getByRole("button", { name: "AI 提炼风格描述", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("蓝灰色水彩");
  expect((await readStyle()).style_description).toBe("细腻的纸张纹理");
  await page.getByRole("button", { name: "追加", exact: true }).click();
  await expect(description).toHaveValue("细腻的纸张纹理\n蓝灰色水彩");
  await page.getByRole("button", { name: "移除风格参考图" }).click();
  await save.click();
  await expect(save).toBeHidden();
  const saved = await readStyle();
  expect(saved.style_image).toBeUndefined();
  expect(saved.style_description).toBe("细腻的纸张纹理\n蓝灰色水彩");
  await expect(page.locator("[data-agent-composer]")).not.toBeVisible();
  expect(sent).toMatchObject([{ content: expect.stringMatching(/剩余整本原文.*每集保留悬念。$/), title: "切分剩余原文" }]);
  expect(sent[0]).not.toHaveProperty("references");
});
