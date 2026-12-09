// FROZEN (B-line retirement): bound to legacy workbench layout/DOM (@workbench-frozen).
// Keep passing until B-line replaces this surface; do not add new coverage here.
import { readFileSync } from "node:fs";
import { box, viewport, waitForEntrance, clearAgentOverlay } from "../support/region-helpers.ts";
import type { Page } from "@playwright/test";
import { FROZEN_WORKBENCH_TAG } from "../support/region-triage.ts";
import { defineRegionScenarios, defineViewportContracts } from "../support/scenarios.ts";
import { expect, test, type ApiOverrides } from "../support/test.ts";
import { RECORDED_ACCESS_TOKEN } from "../support/recorded.ts";
import { recordedDemoScript, workspaceOverride } from "../support/workspace-override.ts";

const landscapeVideo = readFileSync(new URL("../fixtures/landscape.webm", import.meta.url));
const BOARD_PATH = "/app/projects/demo/episodes/1";

const recordedScript = recordedDemoScript().script;

const shotId = (n: number) => `E1S${String(n).padStart(2, "0")}`;

function portraitSvg(hue: number) {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="360" height="640" viewBox="0 0 90 160"><rect width="90" height="160" fill="hsl(${hue} 30% 22%)"/><circle cx="45" cy="62" r="20" fill="hsl(${hue} 35% 55%)"/><rect x="18" y="96" width="54" height="48" rx="6" fill="hsl(${hue} 30% 40%)"/></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

function refSvg(hue: number) {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" fill="hsl(${hue} 35% 40%)"/><circle cx="32" cy="26" r="12" fill="hsl(${hue} 35% 70%)"/></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

const CHARACTERS = ["林夕", "陈默", "巡夜人老周", "林夕的母亲（回忆）"];
const SCENE = "旧城茶馆二楼临街的雕花木窗与窗下那张总被老主顾占着的方桌";
const PROPS = ["青铜罗盘", "巡夜人提着的那盏蒙着油纸、灯芯总也剪不齐的旧马灯"];

const LONG_IMAGE_PROMPT =
  "竖构图中景。夜色压低了城墙的轮廓，林夕站在茶馆二楼临街的雕花木窗边，半边脸被街上马灯的暖光照亮，另半边落在阴影里；她手里攥着一枚青铜罗盘，指针微微颤动。窗外雨丝斜落，远处箭楼的剪影只剩一道深色的边，楼下巡夜人提灯走过，光斑在湿漉漉的石板路上拖出长长的倒影。色调偏冷，只有灯光是暖的，画面颗粒感明显，景深浅，焦点落在罗盘与她的手指上。";
const LONG_VIDEO_PROMPT =
  "镜头从窗外缓慢推近，穿过雨幕停在林夕的手上；罗盘指针先是轻颤，随后猛地转向箭楼方向。她抬眼望向窗外，呼吸一滞，镜头随她的视线微微上摇，楼下马灯的光斑随着巡夜人的脚步一晃一晃地移出画面。全程无硬切，节奏由慢到稍快，结尾停在她收紧的手指上。";
const LONG_SOURCE =
  "那夜的雨下得没完没了。林夕倚在茶馆二楼的窗边，看着巡夜人老周提着那盏旧马灯从箭楼下走过，灯芯总也剪不齐，光一跳一跳的。她低头去看手里的罗盘——母亲留下的唯一一件东西——指针原本死气沉沉，此刻却像被什么拽住了似的，一点一点转向城北。她忽然想起母亲临走前说过的话：等它自己动起来的那天，你就知道该往哪儿走了。楼下有人推门进来，带进一股潮湿的冷风，她没回头，只是把罗盘握得更紧了些。";

const UTTERANCES = [
  { kind: "voiceover", text: "那夜的雨下得没完没了，像是要把整座旧城都泡软。" },
  { kind: "dialogue", speaker: "林夕", text: "它动了……娘，你说的那一天，是今天吗？" },
  { kind: "dialogue", speaker: "陈默", text: "别靠窗太近，楼下那个提灯的人已经第三次从这儿经过了。" },
  { kind: "dialogue", speaker: "林夕", text: "我知道。可罗盘指的就是箭楼，我总得去看一眼。" },
  { kind: "dialogue", speaker: "巡夜人老周", text: "二楼的姑娘，雨大，早些关窗歇着吧——夜里的城北不太平。" },
  { kind: "voiceover", text: "她没有回答，只是把罗盘握得更紧了些。" },
];

const SHOT_COUNT = 40;

const scenes = Array.from({ length: SHOT_COUNT }, (_, i) => {
  const id = shotId(i + 1);
  if (i === 0) {
    return {
      scene_id: id,
      duration_seconds: 8,
      segment_break: true,
      characters_in_scene: CHARACTERS,
      scenes: [SCENE],
      props: PROPS,
      image_prompt: LONG_IMAGE_PROMPT,
      video_prompt: LONG_VIDEO_PROMPT,
      utterances: UTTERANCES,
      source_text: LONG_SOURCE,
      note: "这一镜的罗盘特写要和第 12 镜呼应，指针方向保持一致。",
      generated_assets: {
        storyboard_image: portraitSvg(210),
        storyboard_last_image: null,
        grid_id: null,
        grid_cell_index: null,
        video_clip: null,
        video_thumbnail: null,
        video_uri: null,
        status: "storyboard_ready",
      },
    };
  }
  return {
    scene_id: id,
    duration_seconds: 4,
    segment_break: i % 8 === 0,
    characters_in_scene: [CHARACTERS[i % 2]],
    scenes: [],
    props: [],
    image_prompt: `${id}：雨夜旧城的街景，${CHARACTERS[i % 2]}从画面一侧走过，马灯的光落在石板路上。`,
    video_prompt: `${id}：镜头跟随人物平移，雨丝斜落。`,
    utterances: [{ kind: "dialogue", speaker: CHARACTERS[i % 2], text: `${id} 的台词。` }],
    source_text: `${id} 对应的原文。`,
  };
});

const API: ApiOverrides = {
  "GET /api/v1/projects/demo/events/stream": { status: 404, body: { detail: "页面级套件不回放事件流" } },
  ...workspaceOverride(
    {
      content_mode: "drama",
      characters: Object.fromEntries(
        CHARACTERS.map((name, i) => [name, { description: `${name}的设定`, character_sheet: refSvg(i * 50) }]),
      ),
      scenes: { [SCENE]: { description: "茶馆二楼", scene_sheet: refSvg(200) } },
      props: Object.fromEntries(PROPS.map((name, i) => [name, { description: name, prop_sheet: refSvg(260 + i * 40) }])),
    },
    {
      scripts: {
        "episode_1.json": { ...recordedScript, content_mode: "drama", segments: undefined, scenes },
      },
    },
  ),
  "GET /api/v1/projects/demo/versions/storyboards/E1S01": {
    status: 200,
    body: {
      resource_type: "storyboards",
      resource_id: "E1S01",
      current_version: 3,
      versions: [1, 2, 3].map((version) => ({
        version,
        filename: `scene_E1S01_v${version}.png`,
        file: `versions/storyboards/E1S01_v${version}.png`,
        created_at: `2026-02-0${version} 21:3${version}`,
        file_size: 1024,
        is_current: version === 3,
        prompt: version === 1 ? LONG_IMAGE_PROMPT : `第 ${version} 版分镜图`,
        file_url: portraitSvg(version * 70),
        source: version === 2 ? "image_edit" : "generate",
      })),
    },
  },
  "POST /api/v1/projects/demo/script-items/E1S02/move": { status: 200, body: { success: true } },
};

const API_WITH_DURATIONS: ApiOverrides = {
  ...API,
  "GET /api/v1/projects/demo/video-capabilities": {
    status: 200,
    body: {
      provider_id: "gemini-aistudio",
      model: "veo-3.1-generate-preview",
      supported_durations: [4, 6, 8],
      max_duration: 8,
      max_reference_images: 3,
      first_frame: true,
      last_frame: true,
      source: "registry",
      voice_consistency: "none",
      duration_constraints: { resolution: null, uses_reference_images: false, allowed: [4, 6, 8], planning: [4, 6, 8], excluded: {} },
    },
  },
};


const shotList = (page: Page) => page.getByRole("navigation", { name: "分镜列表" });
const agentToggle = (page: Page) => page.getByRole("button", { name: "Agent", exact: true });
const storyboard = (page: Page) => page.getByRole("img", { name: "分镜 1 分镜图" });

async function boardReady(page: Page) {
  await shotList(page).waitFor();
  await page.getByRole("heading", { name: "引用" }).waitFor();
}

test("全项目摘要晚到仍保留当前分镜的提示词草稿", { tag: FROZEN_WORKBENCH_TAG }, async ({ page, api }) => {
  api.override(API);
  let release = () => {};
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/v1/projects/demo/workspace", async (route) => {
    await delayed;
    await route.fallback();
  });
  await page.addInitScript((token) => localStorage.setItem("arcreel_auth_token", token), RECORDED_ACCESS_TOKEN);
  await page.goto(BOARD_PATH);
  const prompt = page.getByRole("textbox", { name: "分镜图提示词" });
  try {
    await boardReady(page);
    await prompt.fill("保留这次修改");
    const cost = page.waitForResponse("**/api/v1/projects/demo/cost-estimate");
    release();
    await cost;
    await expect(prompt).toHaveValue("保留这次修改");
    await expect(page.getByRole("button", { name: /^保存并生成/ }).first()).toBeAttached();
  } finally {
    release();
  }
});

defineRegionScenarios("分镜详情", [
  {
    name: "中栏先引用后提示词与台词，媒体栏放分镜图与视频",
    path: BOARD_PATH,
    api: API,
    viewports: "both",
    a11y: true,
    ready: boardReady,
    act: async (page) => {
      await expect(shotList(page).getByRole("button", { name: /^E1S01\s/ })).toHaveAttribute("aria-current", "true");
      const shotIdLabel = shotList(page).getByText("E1S01", { exact: true });
      await expect(shotIdLabel).toBeVisible();
      expect(await shotIdLabel.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
      const idBounds = await box(shotIdLabel);
      const listBounds = await box(shotList(page));
      expect(idBounds.x).toBeGreaterThanOrEqual(listBounds.x);
      expect(idBounds.x + idBounds.width).toBeLessThanOrEqual(listBounds.x + listBounds.width);
      await expect(shotList(page).getByRole("img", { name: /^分镜 \d+$/ })).toHaveCount(0);
      if (viewport(page).width === 1440) {
        await expect(agentToggle(page)).toHaveAttribute("aria-pressed", "true");
        await expect(page.getByRole("heading", { name: "引用" })).toBeInViewport();
        await expect(page.getByRole("heading", { name: "发声序列" })).toBeInViewport();
      }
      await expect(page.getByRole("button", { name: "对应原文与参考" })).toHaveAttribute("aria-expanded", "false");
      await clearAgentOverlay(page);
    },
  },
  {
    name: "收起分镜列表后只剩序号列，详情跟着变宽",
    path: BOARD_PATH,
    api: API,
    viewports: "both",
    ready: boardReady,
    act: async (page) => {
      const before = await box(shotList(page));
      await shotList(page).getByRole("button", { name: "收起分镜列表" }).click();
      await expect(shotList(page).getByRole("button", { name: "展开分镜列表" })).toBeVisible();
      const after = await box(shotList(page));
      expect(after.width).toBeLessThan(before.width / 3);
      await expect(page.getByRole("heading", { name: "引用" })).toBeVisible();
    },
  },
  {
    name: "展开对应原文与参考，长原文在中栏内滚动可达",
    path: BOARD_PATH,
    api: API,
    ready: boardReady,
    act: async (page) => {
      const trigger = page.getByRole("button", { name: "对应原文与参考" });
      await trigger.scrollIntoViewIfNeeded();
      await trigger.click();
      await expect(trigger).toHaveAttribute("aria-expanded", "true");
      const source = page.getByText(LONG_SOURCE);
      await source.scrollIntoViewIfNeeded();
      await expect(source).toBeInViewport();
    },
  },
  {
    name: "打开分镜备注弹层",
    path: BOARD_PATH,
    api: API,
    ready: boardReady,
    act: async (page) => {
      await clearAgentOverlay(page);
      await page.getByRole("button", { name: "备注", exact: true }).click();
      const popover = page.getByRole("dialog", { name: "备注" });
      await expect(popover.getByRole("textbox")).toBeFocused();
      await waitForEntrance(popover);
    },
  },
  {
    name: "打开分镜图的版本历史并预览旧版本",
    path: BOARD_PATH,
    api: API,
    viewports: "both",
    ready: boardReady,
    act: async (page) => {
      await clearAgentOverlay(page);
      const trigger = page.getByRole("button", { name: "版本" }).first();
      await trigger.scrollIntoViewIfNeeded();
      await trigger.click();
      const popover = page.getByRole("dialog", { name: "历史版本" });
      await popover.getByRole("button", { name: "v1", exact: true }).click();
      await expect(popover.getByRole("img", { name: "版本 v1 预览" })).toBeVisible();
      await expect(popover.getByRole("button", { name: "切换到此版本" })).toBeEnabled();
      await waitForEntrance(popover);
      const rect = await box(popover);
      const { width, height } = viewport(page);
      expect(rect.y + rect.height).toBeLessThanOrEqual(height);
      expect(rect.x + rect.width).toBeLessThanOrEqual(width);
    },
  },
  {
    name: "改了提示词后出现未保存提示条，生成按钮改为保存并生成",
    path: BOARD_PATH,
    api: API,
    ready: boardReady,
    act: async (page) => {
      await clearAgentOverlay(page);
      const prompt = page.getByRole("textbox", { name: "分镜图提示词" });
      await prompt.fill(`${LONG_IMAGE_PROMPT}\n\n${LONG_VIDEO_PROMPT}`);
      await expect(page.getByRole("status").filter({ hasText: "有未保存的修改" })).toBeVisible();
      await expect(page.getByRole("button", { name: "放弃修改" })).toBeVisible();
      await expect(page.getByRole("button", { name: /^保存并生成/ }).first()).toBeAttached();
    },
  },
  {
    name: "从单集返回项目概览时可继续编辑并保留草稿",
    path: BOARD_PATH,
    api: API,
    ready: boardReady,
    act: async (page) => {
      await clearAgentOverlay(page);
      const prompt = page.getByRole("textbox", { name: "分镜图提示词" });
      await prompt.fill("保留这次修改");
      await page.getByRole("link", { name: "项目概览", exact: true }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "继续编辑" }).click();
      await expect(prompt).toHaveValue("保留这次修改");
      await expect(page).toHaveURL(/episodes\/1/);
    },
  },
  {
    name: "有未保存修改时按 J 切换分镜先询问",
    path: BOARD_PATH,
    api: API,
    ready: boardReady,
    act: async (page) => {
      await page.getByRole("textbox", { name: "分镜图提示词" }).fill("雨停后的旧城街景");
      await page.getByRole("textbox", { name: "分镜图提示词" }).blur();
      await page.keyboard.press("j");
      const dialog = page.getByRole("alertdialog", { name: "「分镜 1」有未保存的修改" });
      await expect(dialog.getByRole("button", { name: "保存并切换" })).toBeVisible();
      await waitForEntrance(dialog);
    },
  },
  {
    name: "打开时长弹层",
    viewports: "both",
    path: BOARD_PATH,
    api: API_WITH_DURATIONS,
    ready: boardReady,
    act: async (page) => {
      await page.getByRole("button", { name: /^8 秒/ }).click();
      const popover = page.getByRole("dialog", { name: "时长选择" });
      await expect(popover).toBeVisible();
      await waitForEntrance(popover);
      const rect = await box(popover);
      const { width, height } = viewport(page);
      expect(rect.y + rect.height).toBeLessThanOrEqual(height);
      expect(rect.x + rect.width).toBeLessThanOrEqual(width);
    },
  },
  {
    name: "打开引用编辑对话框并改动引用",
    path: BOARD_PATH,
    api: API,
    a11y: true,
    ready: boardReady,
    act: async (page) => {
      await clearAgentOverlay(page);
      await page.getByRole("button", { name: "编辑引用" }).click();
      const dialog = page.getByRole("dialog", { name: /引用/ });
      await dialog.getByRole("button", { name: /^陈默/ }).click();
      await expect(dialog.getByText("引用有改动，确定后生效")).toBeVisible();
      await waitForEntrance(dialog);
    },
  },
  {
    name: "把文本提示词切回结构化前确认",
    path: BOARD_PATH,
    api: API,
    ready: boardReady,
    act: async (page) => {
      await clearAgentOverlay(page);
      await page.getByRole("button", { name: "清空文本并改用结构化编辑", exact: true }).first().click();
      const dialog = page.getByRole("alertdialog", { name: "清空文本并改用结构化编辑？" });
      await expect(dialog.getByRole("button", { name: "清空文本并改用结构化编辑" })).toBeVisible();
      await waitForEntrance(dialog);
    },
  },
  {
    name: "分镜列表长 ID 在窄栏安全折行不溢出，搜索支持完整 ID、位置与正文且纯数字不误命中 ID",
    path: BOARD_PATH,
    api: {
      ...API,
      ...workspaceOverride(
        { content_mode: "drama" },
        {
          scripts: {
            "episode_1.json": {
              ...recordedScript,
              content_mode: "drama",
              segments: undefined,
              scenes: Array.from({ length: 12 }, (_, i) => {
                const id = i === 0 ? "E1S01_split_long_suffix_1234567890" : shotId(i + 1);
                return {
                  ...scenes[i === 0 ? 0 : 1],
                  scene_id: id,
                  image_prompt: i === 1 ? "清晨码头的薄雾与孤舟" : "雨夜旧城茶馆木窗微开",
                  video_prompt: "镜头缓慢推进。",
                  utterances: [{ kind: "dialogue", speaker: CHARACTERS[0], text: "窗外还在下雨。" }],
                  source_text: "雨夜无声。",
                };
              }),
            },
          },
        },
      ),
    },
    viewports: "both",
    ready: boardReady,
    act: async (page) => {
      const list = shotList(page);
      const longId = list.getByText("E1S01_split_long_suffix_1234567890", { exact: true });
      await expect(longId).toBeVisible();
      expect(await longId.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
      const idBounds = await box(longId);
      const listBounds = await box(list);
      expect(idBounds.x).toBeGreaterThanOrEqual(listBounds.x);
      expect(idBounds.x + idBounds.width).toBeLessThanOrEqual(listBounds.x + listBounds.width);
      expect(
        await list.locator("div.overflow-y-auto").evaluate((node) => node.scrollWidth <= node.clientWidth),
      ).toBe(true);
      await expect(list.getByRole("img", { name: /^分镜 \d+$/ })).toHaveCount(0);

      const searchbox = list.getByRole("searchbox", { name: "搜索分镜…" });
      await searchbox.fill("  e1s12  ");
      await expect(list.getByRole("listitem")).toHaveCount(1);
      await expect(list.getByText("E1S12", { exact: true })).toBeVisible();

      await searchbox.fill("2");
      await expect(list.getByRole("listitem")).toHaveCount(1);
      await expect(list.getByText("E1S02", { exact: true })).toBeVisible();

      await searchbox.fill("清晨码头");
      await expect(list.getByRole("listitem")).toHaveCount(1);
      await expect(list.getByText("E1S02", { exact: true })).toBeVisible();

      await searchbox.fill("   ");
      await expect(list.getByRole("listitem")).toHaveCount(12);
    },
  },
  {
    name: "用键盘把第二个分镜移到最前",
    path: BOARD_PATH,
    api: API,
    ready: boardReady,
    act: async (page) => {
      const move = page.waitForRequest(
        (request) => request.method() === "POST" && request.url().endsWith("/script-items/E1S02/move"),
      );
      const refreshed = page.waitForResponse(
        (response) => response.request().method() === "GET" && response.url().endsWith("/scripts/episode_1.json"),
      );
      await page.route("**/api/v1/projects/demo/scripts/episode_1.json", async (route) => {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            script: {
              ...recordedScript,
              content_mode: "drama",
              segments: undefined,
              scenes: [scenes[1], scenes[0], ...scenes.slice(2)],
            },
            revision: "rev-after-move",
          }),
        });
      });
      await shotList(page).getByRole("button", { name: "调整「分镜 2」的顺序" }).focus();
      await page.keyboard.press("Space");
      await expect(page.getByText(/已拿起「分镜 2」/)).toBeAttached();
      await page.keyboard.press("ArrowUp");
      await expect(page.getByText(/「分镜 2」移到第 1 项/)).toBeAttached();
      await page.keyboard.press("Space");
      expect((await move).postDataJSON()).toEqual({ script_file: "episode_1.json", after_id: null });
      await refreshed;
      await expect(shotList(page).getByRole("button", { name: "调整「分镜 1」的顺序" })).toBeEnabled();
      const items = shotList(page).getByRole("listitem");
      await expect(items.first().getByText("E1S02", { exact: true })).toBeVisible();
      await expect(items.nth(1).getByText("E1S01", { exact: true })).toBeVisible();
    },
  },
], { spec: "shot-detail.spec.ts" });

defineViewportContracts("分镜详情", [
  {
    name: "窄媒体栏的双行字幕完整显示，并避开版本标签与原生控件",
    viewport: { width: 1440, height: 900 },
    path: BOARD_PATH,
    api: {
      ...API,
      ...workspaceOverride(
        { content_mode: "drama", aspect_ratio: "16:9" },
        {
          scripts: {
            "episode_1.json": {
              ...recordedScript, content_mode: "drama", segments: undefined,
              scenes: [{
                ...scenes[0],
                generated_assets: { ...scenes[0].generated_assets, video_clip: "videos/scene_E1S01.mp4" },
              }],
            },
          },
        },
      ),
      "GET /api/v1/projects/demo/presentations/videos/E1S01?variant=post_production": {
        status: 200,
        body: {
          selection: "current", currency: "current", timing: "mechanical", speech_mode: "narrator_voiceover",
          video: {
            artifact_path: "data:video/webm;base64," + landscapeVideo.toString("base64"),
            start_microseconds: 0, duration_microseconds: 2_000_000, audio_enabled: true, gain: 1,
          },
          subtitles: [{ start_microseconds: 0, duration_microseconds: 2_000_000, text: "第一行字幕\n第二行字幕" }],
        },
      },
    },
    ready: boardReady,
    act: async (page) => {
      const video = page.getByLabel("分镜 1 成片预览");
      await video.scrollIntoViewIfNeeded();
      await expect.poll(() => video.evaluate((el) => (el as HTMLVideoElement).readyState)).toBeGreaterThanOrEqual(2);
      await expect(video).toHaveJSProperty("controls", true);
      await video.hover();
      const overlay = page.getByTestId("presentation-subtitle-overlay");
      const cue = overlay.getByText("第一行字幕 第二行字幕", { exact: true });
      await expect(cue).toBeVisible();
      const frame = await box(video);
      const caption = await box(cue);
      const badges = await box(page.getByRole("button", { name: "下载可编辑包" }).locator(".."));
      expect(Math.abs(frame.width - 268)).toBeLessThanOrEqual(1);
      expect(Math.abs(frame.height - 151)).toBeLessThanOrEqual(1);
      const text = await cue.evaluate((el) => ({
        clientHeight: el.clientHeight,
        scrollHeight: el.scrollHeight,
        lineHeight: parseFloat(getComputedStyle(el).lineHeight),
      }));
      expect(text.clientHeight).toBeGreaterThanOrEqual(2 * text.lineHeight);
      expect(text.scrollHeight).toBeLessThanOrEqual(text.clientHeight);
      expect(caption.y).toBeGreaterThanOrEqual(badges.y + badges.height);
      expect(await overlay.evaluate((el) => el.scrollHeight <= el.clientHeight)).toBe(true);
      const nativeControlsReservePx = 72;
      expect(frame.y + frame.height - caption.y - caption.height).toBeGreaterThanOrEqual(nativeControlsReservePx);
    },
  },
  {
    name: "宽屏下分镜图与视频并排展示",
    viewport: { width: 1920, height: 1080 },
    path: BOARD_PATH,
    api: API,
    ready: boardReady,
    act: async (page) => {
      const image = await box(storyboard(page));
      const video = await box(page.getByRole("heading", { name: "视频", exact: true }));
      expect(video.x).toBeGreaterThan(image.x + image.width - 1);
      expect(Math.abs(video.y - image.y)).toBeLessThan(80);
    },
  },
  {
    name: "500 镜仍可流畅滚动并用单次方向键排序",
    viewport: { width: 1440, height: 900 },
    path: BOARD_PATH,
    api: {
      ...API,
      ...workspaceOverride(
        { content_mode: "drama" },
        {
          scripts: {
            "episode_1.json": {
              ...recordedScript,
              content_mode: "drama",
              segments: undefined,
              scenes: Array.from({ length: 500 }, (_, i) => ({ ...scenes[1], scene_id: shotId(i + 1) })),
            },
          },
        },
      ),
      "POST /api/v1/projects/demo/script-items/E1S500/move": { status: 200, body: { success: true } },
    },
    ready: boardReady,
    layout: false,
    slow: true,
    act: async (page) => {
      const list = shotList(page);
      await expect(list.getByRole("button", { name: /^调整「分镜 \d+」的顺序$/ })).toHaveCount(500);
      const scroll = list.locator("div.overflow-y-auto");
      const frames = await scroll.evaluate(async (el) => {
        const intervals: number[] = [];
        let previous = performance.now();
        for (let i = 1; i <= 30; i++) {
          el.scrollTop = (el.scrollHeight - el.clientHeight) * i / 30;
          await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
          const now = performance.now();
          intervals.push(now - previous);
          previous = now;
        }
        return intervals;
      });
      if (test.info().config.workers === 1) {
        expect(Math.max(...frames), `500 镜滚动帧间隔：${JSON.stringify(frames)}`).toBeLessThan(500);
        expect(frames.reduce((sum, value) => sum + value, 0)).toBeLessThan(2000);
      } else {
        test.info().annotations.push({ type: "skip-frame-budget", description: `多 worker 并行，未断言帧耗时：${JSON.stringify(frames)}` });
      }
      const handle = list.getByRole("button", { name: "调整「分镜 500」的顺序" });
      await handle.scrollIntoViewIfNeeded();
      await handle.focus();
      const move = page.waitForRequest((request) => request.method() === "POST" && request.url().endsWith("/script-items/E1S500/move"));
      await handle.evaluate((el) => {
        for (const [key, code] of [[" ", "Space"], ["ArrowUp", "ArrowUp"]]) {
          el.dispatchEvent(new KeyboardEvent("keydown", { key, code, bubbles: true, cancelable: true }));
        }
      });
      await expect(page.getByText(/「分镜 500」移到第 499 项/)).toBeAttached();
      await page.keyboard.press("Space");
      expect((await move).postDataJSON()).toEqual({ script_file: "episode_1.json", after_id: "E1S498" });
    },
  },
], { spec: "shot-detail.spec.ts" });
