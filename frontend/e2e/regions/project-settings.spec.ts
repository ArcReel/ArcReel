import type { Page } from "@playwright/test";
import { loadRecordedResponses } from "../support/recorded.ts";
import { defineRegionScenarios } from "../support/scenarios.ts";
import { expect, type ApiOverrides } from "../support/test.ts";


const RECORDED = loadRecordedResponses();
const PROJECT_KEY = "GET /api/v1/projects/demo/workspace";

function settings(tab?: string) {
  return tab ? `/app/studio/demo/settings?tab=${tab}` : "/app/studio/demo/settings";
}

function projectWith(fields: Record<string, unknown>): ApiOverrides {
  const recorded = RECORDED.get(PROJECT_KEY)!.body as { project: Record<string, unknown> };
  return { [PROJECT_KEY]: { status: 200, body: { ...recorded, project: { ...recorded.project, ...fields } } } };
}




const QUALITY_MODEL = "openai/gpt-image-2";

function staleImageQualityOverrides(): ApiOverrides {
  const config = RECORDED.get("GET /api/v1/system/config")!.body as {
    settings: Record<string, unknown>;
    options: Record<string, unknown>;
  };
  const catalog = RECORDED.get("GET /api/v1/providers")!.body as {
    providers: { id: string; models: Record<string, Record<string, unknown>> }[];
  };
  const [providerId, modelId] = QUALITY_MODEL.split("/");
  return {
    "GET /api/v1/system/config": {
      status: 200,
      body: { ...config, options: { ...config.options, image_backends: [QUALITY_MODEL] } },
    },
    "GET /api/v1/providers": {
      status: 200,
      body: {
        ...catalog,
        providers: catalog.providers.map((provider) =>
          provider.id !== providerId
            ? provider
            : {
                ...provider,
                models: {
                  ...provider.models,
                  [modelId]: { ...provider.models[modelId], resolutions: ["1K", "2K"], qualities: ["low", "medium", "high"] },
                },
              },
        ),
      },
    },
    "GET /api/v1/projects/demo/video-capabilities?resolution=&uses_reference_images=false":
      RECORDED.get("GET /api/v1/projects/demo/video-capabilities")!,
    ...projectWith({
      default_image_backend: QUALITY_MODEL,
      model_settings: { [QUALITY_MODEL]: { resolution: "512px", quality: "LOW" } },
    }),
  };
}

const CUSTOMIZED_PROFILE: ApiOverrides = {
  "GET /api/v1/projects/demo/agent-profile": {
    status: 200,
    body: {
      customized: true,
      customized_files: [
        "CLAUDE.md",
        ...Array.from(
          { length: 24 },
          (_, i) => `.claude/agents/custom-subagent-${i + 1}-with-a-very-long-descriptive-name-for-wrapping.md`,
        ),
      ],
    },
  },
};

const sidebar = (page: Page) => page.getByRole("navigation", { name: "项目设置" });

async function tabReady(page: Page, title: string) {
  await page.getByRole("heading", { level: 2, name: title }).waitFor();
}

defineRegionScenarios("项目设置", [
  {
    name: "基础分页：改动后侧栏标出修改，外壳底行的保存栏在表单滚到底时完整可见",
    viewports: "both",
    a11y: true,
    path: settings(),
    ready: (page) => tabReady(page, "基础"),
    act: async (page) => {
      await page.getByText("横屏 16:9").click();
      await expect(sidebar(page).getByRole("button", { name: /^基础.*有未保存的修改/ })).toBeVisible();
      const main = page.getByRole("main").locator(":scope > .overflow-y-auto");
      await main.evaluate((el) => el.scrollTo({ top: el.scrollHeight }));
      await expect(page.getByRole("button", { name: "保存", exact: true })).toBeInViewport({ ratio: 1 });
      await expect(page.getByRole("button", { name: "保存", exact: true })).toBeEnabled();
    },
  },
  {
    name: "广告项目的基础分页：目标总时长自定义输入无效时的行内提示",
    path: settings(),
    api: projectWith({ content_mode: "ad", target_duration: 45 }),
    ready: (page) => tabReady(page, "基础"),
    act: async (page) => {
      const group = page.getByRole("radiogroup", { name: "目标总时长" });
      await expect(group.getByRole("radio", { name: "自定义" })).toBeChecked();
      await page.getByRole("spinbutton", { name: /目标总时长/ }).fill("0");
      await page.getByRole("main").locator(":scope > .overflow-y-auto").evaluate((el) => el.scrollTo({ top: el.scrollHeight }));
    },
  },
  {
    name: "模型分页：图片模型的画质下拉，已失效的分辨率与画质各有提示与一键恢复",
    path: settings("models"),
    api: staleImageQualityOverrides(),
    ready: async (page) => {
      await tabReady(page, "模型");
      await page.getByText(/已保存的画质 LOW/).waitFor();
    },
    act: async (page) => {
      await expect(page.getByText(/已保存的分辨率 512px/)).toBeVisible();
      await expect(page.getByRole("combobox", { name: "画质" })).toContainText("LOW");
      await page.getByRole("button", { name: "恢复自动" }).scrollIntoViewIfNeeded();
    },
  },
  {
    name: "配音分页：参考生视频项目使用 TTS 配音，显示角色声音绑定",
    path: settings("voice"),
    api: {
      "GET /api/v1/system/tts-model-capabilities?backend=gemini-aistudio/gemini-2.5-flash-preview-tts": {
        status: 200,
        body: { supports_speed: true, voices: [] },
      },
      ...projectWith({
        generation_mode: "reference_video",
        narration_delivery: "use_tts",
        audio_backend: "gemini-aistudio/gemini-2.5-flash-preview-tts",
        narration_voice: "Kore-with-a-very-long-custom-voice-identifier-for-wrapping-checks",
        narration_speed: 1.1,
      }),
    },
    ready: (page) => tabReady(page, "配音"),
    act: async (page) => {
      await page.getByRole("radiogroup", { name: "角色声音绑定方式" }).waitFor();
      await page.getByRole("main").locator(":scope > .overflow-y-auto").evaluate((el) => el.scrollTo({ top: el.scrollHeight }));
    },
  },
  {
    name: "Agent 配置状态行（压力）：很多定制文件，打开恢复确认",
    path: settings("memory"),
    api: CUSTOMIZED_PROFILE,
    ready: async (page) => {
      await tabReady(page, "项目记忆");
      await page.getByText("CLAUDE.md").waitFor();
    },
    act: async (page) => {
      await page.getByRole("button", { name: "恢复内置配置" }).click();
      await page.getByRole("alertdialog", { name: "恢复内置 Agent 配置？" }).waitFor();
    },
  },
]);
