import type { Page } from "@playwright/test";
import { defineRegionScenarios } from "../support/scenarios.ts";
import { recorded } from "../support/recorded.ts";
import { expect, type ApiOverrides } from "../support/test.ts";


const PROVIDERS_PATH = "/app/settings?section=providers";

interface RecordedProvider {
  id: string;
  credential_count: number;
  status: "ready" | "unconfigured";
}

const recordedProviders = recorded<{ providers: RecordedProvider[] }>("providers.json");

const PROVIDERS_WITH_KEYS: ApiOverrides = {
  "GET /api/v1/providers": {
    status: 200,
    body: {
      providers: recordedProviders.providers.map((provider, index) => {
        const credentialCount = provider.id === "gemini-aistudio" ? 12 : index % 3 === 0 ? index + 1 : 0;
        return {
          ...provider,
          credential_count: credentialCount,
          status: credentialCount > 0 ? "ready" : "unconfigured",
        };
      }),
    },
  },
};



const recordedAiStudioModels = recorded<{ models: Record<string, unknown>[] }>("provider-gemini-aistudio-models.json");

const MODEL_LIST_STATES: ApiOverrides = {
  "GET /api/v1/providers/gemini-aistudio/models": {
    status: 200,
    body: {
      discoverable: true,
      models: [
        ...recordedAiStudioModels.models,
        {
          model_id: "gemini-2.0-flash-experimental-image-generation-legacy-2025-03-preview",
          api_model_name: "gemini-2.0-flash-experimental-image-generation-legacy-2025-03-preview",
          display_name: "Gemini 2.0 Flash 图片生成（实验版，已停止维护的旧接口）",
          media_type: "image",
          enabled: false,
          is_default: false,
          official: true,
          flags: ["discontinued", "unpriced"],
          price: null,
          lifecycle: { status: "discontinued", shutdown_date: "2026-03-31", successor: null },
          endpoint: null,
          min_app_version: null,
          min_app_version_satisfied: true,
        },
      ],
    },
  },
};


const CUSTOM_PROVIDER_ID = 7;
const CUSTOM_PROVIDER_PATH = `${PROVIDERS_PATH}&custom=${CUSTOM_PROVIDER_ID}`;
const CUSTOM_PROVIDER_NAME = "自建 OpenAI 兼容网关 · 华东二区备用线路（按量计费，月底结算）";

const VIDEO_CAPABILITIES = {
  first_frame: true,
  last_frame: true,
  max_reference_images: 0,
  reference_audio_mode: "none",
  max_reference_audio_count: 0,
};

const entry = (maker: string, name: string, media_type: string, display_name: string, priced = true) => ({
  maker,
  name,
  media_type,
  display_name,
  priced,
});

const customModel = (id: number, model_id: string, endpoint: string, extra: Record<string, unknown> = {}) => ({
  id,
  model_id,
  display_name: model_id,
  endpoint,
  is_default: false,
  is_enabled: true,
  resolution: null,
  multiplier: 1,
  entry_binding: null,
  matched_entry: null,
  system_capabilities: null,
  capability_overrides: null,
  ...extra,
});

const customProvider = {
  id: CUSTOM_PROVIDER_ID,
  display_name: CUSTOM_PROVIDER_NAME,
  discovery_format: "openai",
  base_url: "https://gateway-east-2.internal.example.com/openai-compatible/v1/very/long/path/for/regional/failover",
  api_key_masked: "sk-****",
  models: [
    customModel(1, "deepseek-ai/DeepSeek-V3.2-Exp-Thinking-128k-2026-09-preview", "openai-chat", {
      is_default: true,
      multiplier: 0.8,
      matched_entry: entry("deepseek", "deepseek-v3.2-exp", "text", "DeepSeek V3.2 Exp"),
      capability_overrides: { max_output_tokens: 32768 },
    }),
    customModel(2, "qwen3-max-preview", "openai-chat", { is_enabled: false }),
    customModel(3, "gemini-3-pro-image-preview", "gemini-image", {
      is_default: true,
      resolution: "2K",
      matched_entry: entry("google", "gemini-3-pro-image-preview", "image", "Gemini 3 Pro Image Preview"),
    }),
    customModel(4, "gpt-image-1", "openai-images", {
      matched_entry: entry("openai", "gpt-image-1", "image", "GPT Image 1", false),
    }),
    customModel(5, "kling-v2-6-master-image-to-video-pro-1080p", "kling-video-pro-audio", {
      is_default: true,
      resolution: "1080p",
      multiplier: 1.25,
      matched_entry: entry("kling", "kling-v2-6-master", "video", "Kling v2.6 Master"),
      system_capabilities: VIDEO_CAPABILITIES,
      capability_overrides: { last_frame: false, durations: [5, 10] },
    }),
    customModel(6, "doubao-seedance-1-0-pro-250528", "ark-seedance-1", {
      matched_entry: entry("bytedance", "doubao-seedance-1-0-pro", "video", "Doubao Seedance 1.0 Pro"),
      system_capabilities: VIDEO_CAPABILITIES,
    }),
    customModel(7, "MiniMax-Hailuo-02", "minimax-hailuo-v1", { system_capabilities: VIDEO_CAPABILITIES }),
    customModel(8, "tts-1-hd", "openai-tts", { is_default: true }),
    customModel(9, "wan2.5-i2v-preview", "dashscope-video", { is_enabled: false }),
  ],
  created_at: "2026-09-01T00:00:00Z",
  image_max_workers: 4,
  video_max_workers: null,
  audio_max_workers: null,
};

const ENDPOINT_MEDIA: Record<string, string> = {
  "openai-chat": "text",
  "gemini-image": "image",
  "openai-images": "image",
  "kling-video-pro-audio": "video",
  "ark-seedance-1": "video",
  "minimax-hailuo-v1": "video",
  "openai-tts": "audio",
  "dashscope-video": "video",
};

const customListItems = customProvider.models.map((m) => ({
  model_id: m.model_id,
  api_model_name: m.model_id,
  display_name: null,
  media_type: ENDPOINT_MEDIA[m.endpoint],
  enabled: m.is_enabled,
  is_default: m.is_default,
  official: false,
  flags: m.matched_entry && (m.matched_entry as { priced: boolean }).priced ? [] : ["unpriced"],
  price:
    m.endpoint === "kling-video-pro-audio"
      ? { currency: "CNY", items: [{ meter: "output_seconds", min_price: 0.5, max_price: 1, per: 1 }] }
      : null,
  lifecycle: { status: "available", shutdown_date: null, successor: null },
  endpoint: m.endpoint,
  min_app_version: null,
  min_app_version_satisfied: true,
}));

const KLING_ID = "kling-v2-6-master-image-to-video-pro-1080p";

const KLING_FACTS = {
  durations: [5, 10],
  resolutions: ["720p", "1080p"],
  duration_constraints: { by_resolution: { "1080p": [5] }, with_reference_images: [5] },
};

const KLING_OFFICIAL_PRICE = {
  currency: "CNY",
  meters: [
    {
      meter: "output_seconds",
      dims: ["resolution", "audio"],
      rows: [
        { when: { resolution: "720p", audio: false }, price: 0.6 },
        { when: { resolution: "720p", audio: true }, price: 0.8 },
        { when: { resolution: "1080p", audio: false }, price: 0.8 },
        { when: { resolution: "1080p", audio: true }, price: 1 },
      ],
      defaults: { resolution: "720p", audio: false },
    },
    { meter: "input_images", dims: [], rows: [{ when: {}, price: 0.05 }], free_allowance: 2 },
  ],
};

const klingDetail = {
  model: customListItems.find((m) => m.model_id === KLING_ID),
  multiplier: 1.25,
  provider_multiplier: 0.9,
  entry: {
    maker: "kling",
    name: "kling-v2-6-master",
    display_name: "Kling v2.6 Master（中转站自用，最长 15 秒）",
    media_type: "video",
    aliases: ["kling-v2.6-master", "kling-v2-6-master-image-to-video"],
    discontinued: false,
    context_length: null,
    facts: { ...KLING_FACTS, durations: [5, 10, 15], resolutions: ["720p", "1080p", "2160p"] },
    price: {
      ...KLING_OFFICIAL_PRICE,
      meters: [
        {
          ...KLING_OFFICIAL_PRICE.meters[0],
          rows: KLING_OFFICIAL_PRICE.meters[0].rows.map((row) => ({ ...row, price: row.price + 0.1 })),
        },
        KLING_OFFICIAL_PRICE.meters[1],
      ],
    },
    source: "modified",
    official: { display_name: "Kling v2.6 Master", facts: KLING_FACTS, price: KLING_OFFICIAL_PRICE },
    shared_with: [
      { provider_id: "kling", display_name: "可灵" },
      { provider_id: "custom-8", display_name: "海外备用中转站（按量计费，晚高峰限流）" },
    ],
  },
  entry_binding: "kling/kling-v2-6-master-image-to-video-pro-1080p-with-a-long-binding-name",
  capabilities: {
    media_type: "video",
    editable: [
      "durations",
      "duration_constraints",
      "resolutions",
      "text_to_video",
      "first_frame",
      "last_frame",
      "max_reference_images",
      "reference_audio_mode",
      "max_reference_audio_count",
      "max_reference_audio_total_seconds",
      "max_prompt_chars",
      "has_audio_track",
    ],
    displayed: [
      "durations",
      "duration_constraints",
      "resolutions",
      "text_to_video",
      "first_frame",
      "last_frame",
      "max_reference_images",
      "reference_audio_mode",
      "max_reference_audio_count",
      "max_reference_audio_total_seconds",
      "max_prompt_chars",
      "audio_switch_controllable",
      "reference_route_audio_switch_controllable",
      "has_audio_track",
      "reference_route_has_audio_track",
    ],
    base: {
      durations: [5, 10],
      duration_constraints: { by_resolution: { "1080p": [5] }, with_reference_images: [5] },
      resolutions: ["720p", "1080p"],
      text_to_video: true,
      first_frame: true,
      last_frame: true,
      max_reference_images: 4,
      reference_audio_mode: "none",
      max_reference_audio_count: 0,
      max_reference_audio_total_seconds: null,
      max_prompt_chars: 2500,
      audio_switch_controllable: true,
      reference_route_audio_switch_controllable: false,
      has_audio_track: true,
      reference_route_has_audio_track: false,
    },
    overrides: { last_frame: false, durations: [5, 10] },
    effective: {},
  },
  endpoint: "kling-video-pro-audio",
  resolution: "1080p",
  path_overrides: null,
  requests: [],
  endpoint_options: [],
};

const gptImageDetail = {
  model: customListItems.find((m) => m.model_id === "gpt-image-1"),
  multiplier: 1,
  provider_multiplier: 0.9,
  entry: null,
  entry_binding: null,
  capabilities: {
    media_type: "image",
    editable: ["text_to_image", "image_to_image", "resolutions"],
    displayed: ["text_to_image", "image_to_image", "resolutions"],
    base: { text_to_image: true, image_to_image: true, resolutions: null },
    overrides: {},
    effective: {},
  },
  endpoint: "openai-images",
  resolution: null,
  path_overrides: null,
  requests: [],
  endpoint_options: [],
};

const CUSTOM_PROVIDER_DETAIL: ApiOverrides = {
  "GET /api/v1/custom-providers": { status: 200, body: { providers: [customProvider] } },
  [`GET /api/v1/custom-providers/${CUSTOM_PROVIDER_ID}`]: { status: 200, body: customProvider },
  [`GET /api/v1/providers/custom-${CUSTOM_PROVIDER_ID}/multiplier`]: { status: 200, body: { multiplier: 0.9, default: 1 } },
  [`GET /api/v1/providers/custom-${CUSTOM_PROVIDER_ID}/models`]: {
    status: 200,
    body: { discoverable: true, models: customListItems },
  },
  [`GET /api/v1/providers/custom-${CUSTOM_PROVIDER_ID}/models/${KLING_ID}`]: { status: 200, body: klingDetail },
  [`GET /api/v1/providers/custom-${CUSTOM_PROVIDER_ID}/models/gpt-image-1`]: { status: 200, body: gptImageDetail },
};

const fetched = (model_id: string, media_type: string, recognized: boolean, matched_entry: unknown = null) => ({
  model_id,
  display_name: model_id,
  media_type,
  recognized,
  model_key: null,
  matched_entry,
  endpoint: media_type === "video" ? "openai-video" : media_type === "image" ? "openai-images" : "openai-chat",
  endpoint_by_media_type: {
    text: "openai-chat",
    image: "openai-images",
    video: "openai-video",
    audio: "openai-tts",
  },
  is_default: false,
});

const CUSTOM_DISCOVERY: ApiOverrides = {
  [`POST /api/v1/providers/custom-${CUSTOM_PROVIDER_ID}/models/discover`]: {
    status: 200,
    body: {
      not_applicable: false,
      reason: null,
      models: [
        fetched("gpt-image-1", "image", true, entry("openai", "gpt-image-1", "image", "GPT Image 1")),
        fetched("gpt-5.5", "text", true, entry("openai", "gpt-5.5", "text", "GPT-5.5")),
        fetched(
          "doubao-seedance-2-0-pro-260128-relay-cn-east-2-high-priority",
          "video",
          true,
          entry("bytedance", "doubao-seedance-2-0-pro-260128", "video", "Seedance 2.0 Pro"),
        ),
        fetched("house-chat-internal-finetune-2026-09-customer-support-zh", "text", false),
        fetched("acme-video-pro", "video", false),
      ],
    },
  },
};


async function customDetailReady(page: Page) {
  await page.getByRole("heading", { name: CUSTOM_PROVIDER_NAME }).waitFor();
  await page.getByRole("region", { name: "模型" }).getByRole("listitem").first().waitFor();
}

async function openModelSheet(page: Page, modelId: string) {
  const row = page.getByRole("region", { name: "模型" }).getByRole("button", { name: new RegExp(modelId) });
  await row.scrollIntoViewIfNeeded();
  await row.click();
  const sheet = page.getByRole("dialog");
  await sheet.getByRole("heading", { name: "供应商设置" }).waitFor();
  await sheet.getByRole("button", { name: /高级/ }).click();
  return sheet;
}


async function presetDetailReady(page: Page) {
  await page.getByRole("heading", { name: "AI Studio" }).waitFor();
  await page.getByRole("button", { name: "添加密钥" }).waitFor();
}

defineRegionScenarios("供应商", [
  {
    name: "预置供应商详情：模型列表按类型分组，筛选「已启用」后停用的模型不再出现，长名称与状态标记换行",
    path: PROVIDERS_PATH,
    api: { ...PROVIDERS_WITH_KEYS, ...MODEL_LIST_STATES },
    ready: presetDetailReady,
    act: async (page) => {
      const models = page.getByRole("region", { name: "模型" });
      await models.scrollIntoViewIfNeeded();
      const legacy = models.getByRole("listitem").filter({ hasText: "gemini-2.0-flash-experimental-image-generation-legacy-2025-03-preview" });
      await expect(legacy.getByText("已下线")).toBeVisible();
      await models.getByRole("button", { name: /已启用/ }).click();
      await expect(models.getByText("已下线")).toHaveCount(0);
      await expect(models.getByRole("switch").first()).toBeChecked();
      await models.getByRole("button", { name: /全部/ }).click();
      await legacy.scrollIntoViewIfNeeded();
      await expect(legacy).toBeInViewport();
    },
  },
  {
    name: "自定义供应商「获取模型」：目录名匹配与未收录分组，长模型 ID 换行，每行可选调用端点",
    path: CUSTOM_PROVIDER_PATH,
    api: { ...CUSTOM_PROVIDER_DETAIL, ...CUSTOM_DISCOVERY },
    ready: customDetailReady,
    act: async (page) => {
      await page.getByRole("region", { name: "模型" }).getByRole("button", { name: "获取模型" }).click();
      const dialog = page.getByRole("dialog");
      await dialog.getByRole("button", { name: "高级", exact: true }).click();
      const catalogMatched = dialog.getByRole("region", { name: /目录名匹配/ });
      const unlisted = dialog.getByRole("region", { name: /未收录/ });
      await expect(catalogMatched.getByRole("checkbox", { name: /gpt-5\.5/ })).toBeChecked();
      await expect(unlisted.getByRole("checkbox", { name: /acme-video-pro/ })).not.toBeChecked();
      await expect(dialog.getByText("另有 1 个已添加的模型未列出。")).toBeVisible();
      await expect(dialog.getByRole("button", { name: "添加 2 个模型" })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "自定义供应商的模型 Sheet：参数全部展开时正文在 Sheet 里滚动，保存栏始终可见",
    viewports: "both",
    a11y: true,
    path: CUSTOM_PROVIDER_PATH,
    api: CUSTOM_PROVIDER_DETAIL,
    ready: customDetailReady,
    act: async (page) => {
      const sheet = await openModelSheet(page, KLING_ID);
      await expect(sheet.getByText("再乘供应商倍率 0.9，最终为 1.125。")).toBeVisible();
      await sheet.getByRole("button", { name: "修改「按分辨率限定时长」" }).click();
      await sheet.getByRole("button", { name: "修改「模型成片音轨」" }).click();
      await sheet.getByRole("textbox", { name: "模型 ID" }).fill(`${KLING_ID}-relay`);
      const info = sheet.getByRole("heading", { name: "模型信息" });
      await info.scrollIntoViewIfNeeded();
      await expect(info).toBeInViewport();
      const save = sheet.getByRole("button", { name: "保存", exact: true });
      await expect(save).toBeInViewport({ ratio: 1 });
      await expect(save).toBeEnabled();
    },
  },
  {
    name: "自定义视频模型可选择 Gemini Omni 端点，Vertex Omni 不在选项中",
    path: CUSTOM_PROVIDER_PATH,
    api: CUSTOM_PROVIDER_DETAIL,
    ready: customDetailReady,
    act: async (page) => {
      const sheet = await openModelSheet(page, KLING_ID);
      const trigger = sheet.getByRole("combobox", { name: "调用端点" });
      await trigger.click();
      const listbox = page.getByRole("listbox");
      await expect(listbox.getByRole("option", { name: /^Vertex AI 视频 \(Omni\)/ })).toHaveCount(0);
      await listbox.getByRole("option", { name: /^Gemini 视频 \(Omni\) POST/ }).click();
      await expect(trigger).toContainText("Gemini 视频 (Omni)");
    },
  },
  {
    name: "模型 Sheet：「从『供应商』移除」的确认框列出在用的设置与项目",
    path: CUSTOM_PROVIDER_PATH,
    api: {
      ...CUSTOM_PROVIDER_DETAIL,
      [`GET /api/v1/providers/custom-${CUSTOM_PROVIDER_ID}/model-references?model_id=${KLING_ID}`]: {
        status: 200,
        body: {
          settings: ["default_video_backend", "default_video_backend_i2v"],
          projects: [
            { name: "demo", title: "星海列车：一部关于远方与归途的长篇连载动画短片（第一季）" },
            { name: "demo-2", title: null },
          ],
        },
      },
    },
    ready: customDetailReady,
    act: async (page) => {
      const sheet = await openModelSheet(page, KLING_ID);
      const remove = sheet.getByRole("button", { name: /^从「/ });
      await remove.scrollIntoViewIfNeeded();
      await remove.click();
      const dialog = page.getByRole("alertdialog");
      await expect(dialog.getByText("项目：demo-2")).toBeVisible();
      await expect(dialog.getByRole("button", { name: "移除" })).toBeInViewport({ ratio: 1 });
    },
  },
], { spec: "providers.spec.ts" });
