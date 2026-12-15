import { expect, test } from "@playwright/test";

test("原文选段建镜后保留本地草稿，核对另一窗口的修订再保存", async ({ page, request }) => {
  const name = "live-manuscript";
  const project = `/api/v1/projects/${name}`;
  const post = async (url: string, data: unknown) => expect(await request.post(url, { data })).toBeOK();
  await post("/api/v1/onboarding/seen", {});
  await post("/api/v1/projects", { name, title: name, content_mode: "narration", generation_mode: "storyboard" });
  const excerpt = "窗外天亮了。小雨还在下。";
  await post(`${project}/episodes`, { title: "初晨", source_text: `${excerpt}\n\n雨声渐远。` });
  await page.goto(`/app/studio/${name}/episodes/1/script`);
  const stage = page.getByTestId("studio-stage");
  const click = (name: string | RegExp) => stage.getByRole("button", { name, exact: typeof name === "string" }).click();
  await click("原文");
  await stage.getByRole("searchbox").fill("雨");
  await expect(stage.locator("mark")).toHaveCount(2);
  await click("下一处");
  await expect(stage.getByText("2 / 2")).toBeVisible();
  await stage.locator("[data-offset]").first().evaluate(node => {
    const range = document.createRange();
    range.selectNodeContents(node);
    window.getSelection()!.removeAllRanges();
    window.getSelection()!.addRange(range);
  });
  await click("从选段创建首镜");
  const box = (name: string) => stage.getByRole("textbox", { name });
  await expect(box("旁白原文")).toHaveValue(excerpt);
  await box("分镜图提示词").fill("窗前");
  await box("视频提示词").fill("缓推");
  await click("保存");
  const card = stage.getByRole("article", { name: "E1S01" });
  await expect(card).toBeVisible();
  await box("分镜图提示词").fill("雾中的窗户");
  const { revision } = await (await request.get(`${project}/scripts/episode_1.json`)).json() as { revision: number };
  await post(`${project}/script-edits`, {
    episode: 1, expected_revision: revision,
    operations: [{ op: "update", id: "E1S01", fields: { image_prompt: "另一扇窗", video_prompt: "手持跟拍" } }],
  });
  const reply = page.waitForResponse(r => r.url().endsWith(`${project}/script-edits`));
  await click("保存");
  expect((await reply).status()).toBe(409);
  await expect(box("分镜图提示词")).toHaveValue("雾中的窗户");
  await click(/基于此版/);
  await expect(box("视频提示词")).toHaveValue("手持跟拍");
  await click("保存");
  await expect(stage.getByRole("button", { name: "添加一镜" })).toBeEnabled();
  await page.reload();
  await expect(box("分镜图提示词")).toHaveValue("雾中的窗户");
  await expect(box("视频提示词")).toHaveValue("手持跟拍");
  await click("对照");
  await stage.locator(".paper").getByRole("button", { name: "E1S01" }).click();
  await expect(card).toBeFocused();
});
