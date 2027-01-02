import { createReadStream } from "node:fs";
import { postOk } from "./request.ts";
import { buildSilentWavBuffer } from "./wav.ts";
import { expect, test } from "./live-fixture.ts";

const PNG = new URL("../../public/android-chrome-192x192.png", import.meta.url);

test("富文本镜头编辑器：@资产胶囊、行内角色台词、画外音色不污染参考图与独立后期旁白持久化", async ({ page, request }) => {
  const name = "live-richtext-speech";
  const projectApi = `/api/v1/projects/${name}`;
  const wavBuffer = buildSilentWavBuffer();

  const credRes = await postOk(request, "/api/v1/providers/ark/credentials", {
    name: "Ark R2V fixture",
    api_key: "local-smoke-key",
  });
  const { id: credId, is_active: credActive } = (await credRes.json()) as { id: number; is_active: boolean };
  try {
  if (!credActive) {
    await postOk(request, `/api/v1/providers/ark/credentials/${credId}/activate`);
  }

  await postOk(request, "/api/v1/onboarding/seen", {});
  await postOk(request, "/api/v1/projects", {
    name,
    title: "雨夜站台",
    content_mode: "drama",
    generation_mode: "reference_video",
    video_backend: "ark/doubao-seedance-2-0-260128",
  });
  expect((await request.patch(projectApi, { data: { video_generate_audio: true } })).ok()).toBe(true);

  await postOk(request, `${projectApi}/scenes`, { name: "站台", description: "雨夜老旧火车站台" });
  expect(
    (
      await request.post(`${projectApi}/upload/scene`, {
        params: { name: "站台" },
        multipart: { file: createReadStream(PNG) },
      })
    ).ok(),
  ).toBe(true);

  for (const [charName, desc, voiceStyle] of [
    ["林晓", "年轻女记者", "清亮坚定的青年女声"],
    ["陆远", "穿风衣的侦探", "低沉温和的青年男声"],
  ] as const) {
    await postOk(request, `${projectApi}/characters`, { name: charName, description: desc, voice_style: voiceStyle });
    expect(
      (
        await request.post(`${projectApi}/upload/character`, {
          params: { name: charName },
          multipart: { file: createReadStream(PNG) },
        })
      ).ok(),
    ).toBe(true);
    expect(
      (
        await request.post(`${projectApi}/upload/character_audio_ref`, {
          params: { name: charName },
          multipart: {
            file: {
              name: `${charName}.wav`,
              mimeType: "audio/wav",
              buffer: wavBuffer,
            },
          },
        })
      ).ok(),
    ).toBe(true);
  }

  await postOk(request, `${projectApi}/characters/${encodeURIComponent("林晓")}/derivatives`, {
    name: "劲装",
    description: "黑色防雨劲装造型",
  });
  expect(
    (
      await request.post(
        `${projectApi}/characters/${encodeURIComponent("林晓")}/derivatives/${encodeURIComponent("劲装")}/upload`,
        { multipart: { file: createReadStream(PNG) } },
      )
    ).ok(),
  ).toBe(true);

  await expect(await request.post(`${projectApi}/characters/${encodeURIComponent("林晓")}/views/back/upload`, {
    params: { derivative: "劲装" }, multipart: { file: createReadStream(PNG) },
  })).toBeOK();
  await postOk(request, `${projectApi}/episodes`, { title: "第一集", source_text: "雨夜站台告别。" });
  await postOk(request, `${projectApi}/episodes/1/blank-script`, {});
  const initialSnap = (await (await request.get(`${projectApi}/scripts/episode_1.json`)).json()) as {
    revision: number;
  };
  await postOk(request, `${projectApi}/script-edits`, {
    episode: 1,
    expected_revision: initialSnap.revision,
    operations: [
      {
        op: "append",
        items: [
          { text: "@[站台] 雨丝斜落。", duration_seconds: 5 },
          { text: "@[站台] 列车缓缓驶离月台。", duration_seconds: 4 },
        ],
      },
    ],
  });

  async function openShot(id: string, reload = false) {
    if (reload) await page.reload();
    else await page.goto(`/app/studio/${name}/episodes/1/shots?shot=${id}`);
    await page.waitForFunction(
      expected => document.querySelector('[data-testid="shot-inspector-id"]')?.textContent === expected,
      id, { timeout: 5000 },
    );
  }

  await openShot("E1U1");
  const inspector = page.getByTestId("studio-inspector");
  const editor = inspector.getByRole("combobox", { name: "文稿" });
  await expect(editor).toBeVisible();
  await expect(inspector.getByTestId("mention-pill-站台")).toBeVisible();

  await editor.click();
  await page.keyboard.press("End");
  await page.keyboard.type(" @劲");
  await page.getByRole("option", { name: /劲装.*林晓/ }).click();
  await expect(inspector.getByTestId("mention-pill-林晓/劲装")).toBeVisible();

  await page.keyboard.type("冲到车门前喊道快上车");
  await editor.evaluate((el) => {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let node: Node | null = walker.nextNode();
    while (node) {
      const text = node.textContent ?? "";
      const idx = text.indexOf("快上车");
      if (idx >= 0) {
        const range = document.createRange();
        range.setStart(node, idx);
        range.setEnd(node, idx + "快上车".length);
        const sel = window.getSelection();
        sel?.removeAllRanges();
        sel?.addRange(range);
        document.dispatchEvent(new Event("selectionchange"));
        break;
      }
      node = walker.nextNode();
    }
  });
  await inspector.getByTestId("rich-prompt-wrap-say").click();
  await expect(page.getByTestId("speaker-option-林晓/劲装")).toHaveCount(0);
  await page.getByTestId("speaker-option-林晓").click();
  await expect(inspector.getByTestId("say-speaker-badge")).toContainText("林晓");

  await editor.click();
  await page.keyboard.press("End");
  await page.keyboard.type("，车窗内传来 @陆");
  await page.getByTestId("picker-say-陆远").click();
  await page.keyboard.type("别等我了");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.type("，汽笛长鸣。");

  const refsStrip = inspector.getByRole("region", { name: "当前参考图" });
  const refItems = refsStrip.getByRole("listitem");
  await expect(refItems).toHaveCount(2);
  await expect(refItems.nth(0)).toContainText("站台");
  await expect(refItems.nth(1)).toContainText("林晓 / 劲装");
  await expect(inspector.getByTestId("offscreen-voices-badge")).toContainText("画外音色 · 陆远");

  await inspector.getByRole("button", { name: /查看最终提示词/ }).click();
  const previewDialog = page.getByRole("dialog", { name: "参考生视频提示词" });
  await expect(previewDialog).toBeVisible();
  await expect(previewDialog).toContainText("<林晓/劲装>@图片2");
  await expect(previewDialog).toContainText("<林晓/劲装>的声音特征：清亮坚定的青年女声");
  await expect(previewDialog).toContainText("<陆远>的声音特征：低沉温和的青年男声");
  await expect(previewDialog).toContainText('<林晓/劲装>说：“快上车”');
  await expect(previewDialog).toContainText('<陆远>说：“别等我了”，汽笛长鸣。');
  await expect(previewDialog).not.toContainText("<陆远>@图片");
  await page.keyboard.press("Escape");
  await expect(previewDialog).toBeHidden();
  await expect(page.getByTestId("studio-stage")).not.toContainText("<say");
  await expect(page.getByTestId("studio-stage")).toContainText("林晓：“快上车”");

  const views = inspector.getByTestId("shot-view-picker-trigger-林晓/劲装");
  await views.click();
  await page.getByTestId("shot-view-toggle-multi-back").click();
  await expect(refItems).toHaveCount(3);
  await inspector.getByRole("button", { name: /查看最终提示词/ }).click();
  await expect(previewDialog).toContainText("<林晓/劲装（正面）>@图片2、<林晓/劲装（背面）>@图片3");
  await page.keyboard.press("Escape");
  await expect(inspector.getByTestId("shot-inspector-footer")).toBeVisible();
  await inspector.getByTestId("shot-inspector-footer").getByRole("button", { name: "保存" }).click();
  await expect(inspector.getByTestId("shot-inspector-footer")).toHaveCount(0);
  await openShot("E1U1", true);
  await expect(views).toHaveText("正面+背面");

  const voBox = inspector.getByRole("textbox", { name: "画外音" });
  await voBox.fill("这一别便是三年。");
  await expect(inspector.getByTestId("mixed-speech-alert")).toBeVisible();
  await inspector.getByTestId("shot-inspector-footer").getByRole("button", { name: "放弃" }).click();
  await expect(inspector.getByTestId("mixed-speech-alert")).toHaveCount(0);

  await openShot("E1U2");
  const voBox2 = inspector.getByRole("textbox", { name: "画外音" });
  await voBox2.fill("那班列车终究没有停下。");
  await expect(inspector.getByTestId("mixed-speech-alert")).toHaveCount(0);
  await inspector.getByTestId("shot-inspector-footer").getByRole("button", { name: "保存" }).click();
  await expect(inspector.getByTestId("shot-inspector-footer")).toHaveCount(0);

  await openShot("E1U2", true);
  await expect(inspector.getByRole("textbox", { name: "画外音" })).toHaveValue("那班列车终究没有停下。");
  await inspector.getByRole("textbox", { name: "画外音" }).fill("");
  await inspector.getByTestId("shot-inspector-footer").getByRole("button", { name: "保存" }).click();
  await expect(inspector.getByTestId("shot-inspector-footer")).toHaveCount(0);
  await openShot("E1U2", true);
  await expect(inspector.getByRole("textbox", { name: "画外音" })).toHaveValue("");

  await openShot("E1U1");
  await expect(inspector.getByTestId("mention-pill-站台")).toBeVisible();
  await expect(inspector.getByTestId("mention-pill-林晓/劲装")).toBeVisible();
  await expect(inspector.getByTestId("say-speaker-badge")).toHaveCount(2);
  await expect(inspector.getByTitle("林晓", { exact: true })).toHaveText("快上车");
  await expect(inspector.getByTitle("陆远", { exact: true })).toHaveText("别等我了");

  await page.getByRole("navigation", { name: "阶段", exact: true }).getByRole("button", { name: /脚本/ }).click();
  await expect(page.getByTestId("studio-stage")).not.toContainText("<say");
  await expect(page.getByTestId("studio-stage")).toContainText("快上车");
  } finally {
    await expect.soft(await request.delete(`/api/v1/providers/ark/credentials/${credId}`)).toBeOK();
  }
});
