// FROZEN (B-line retirement): bound to legacy workbench layout/DOM (@workbench-frozen).
// Keep passing until B-line replaces this surface; do not add new coverage here.
import { waitForEntrance, clearAgentOverlay } from "../support/region-helpers.ts";
import type { Page } from "@playwright/test";
import { defineRegionScenarios } from "../support/scenarios.ts";
import { recorded } from "../support/recorded.ts";
import { expect, type ApiOverrides } from "../support/test.ts";
import { workspaceOverride, recordedDemoEpisode } from "../support/workspace-override.ts";

const EPISODE_PATH = "/app/projects/demo/episodes/1";
const SOURCE_PATH = "GET /api/v1/projects/demo/source/episode_1.txt";

interface RecordedPlan {
  status: {
    content: Record<string, unknown>;
    artifacts: Record<string, unknown>;
    operations: Record<string, unknown>;
  } & Record<string, unknown>;
  steps: ({ id: string } & Record<string, unknown>)[];
}

const recordedEpisode = recordedDemoEpisode();
const plan = recorded<RecordedPlan>("project-demo-workflow-plan.json");

const BASE: ApiOverrides = {
  "GET /api/v1/projects/demo/events/stream": { status: 404, body: { detail: "页面级套件不回放事件流" } },
};

const BEATS = [
  "巡夜人沈砚在城墙下拾到一枚刻着旧年号的铜牌，铜牌背面有一道新鲜的划痕",
  "他把铜牌交给守备，守备却当着众人的面把它扔进了护城河",
  "当夜沈砚潜回河边，在淤泥里摸到的不止一枚铜牌",
  "茶楼说书人讲起十年前的旧案，提到的名字与铜牌上的一模一样",
  "沈砚去旧档房翻找卷宗，发现那一年的册页被整本撕走",
  "档房老吏拦住他，低声说起当年同样追查此事的另一个巡夜人",
  "那个巡夜人如今在城外开一间渡口茶棚，对旧事闭口不谈",
  "沈砚第三次登门时，茶棚已经人去楼空，桌上留着半壶温茶",
  "守备派人传话，要沈砚即日起调往北门，不得再碰旧案",
  "临走前他在铜牌的划痕里看出一个地名",
];
const SOURCE_TEXT = Array.from(
  { length: 18 },
  (_, i) =>
    `第 ${i + 1} 段。夜色压低了城墙的轮廓，巡夜人提着灯从箭楼下走过，风把旗子吹得猎猎作响。沈砚停在拐角，听见护城河那边传来一声闷响，像是什么沉甸甸的东西落了水。他没有回头，只把灯往袖子里收了收，沿着墙根慢慢往河边走去。`,
).join("\n\n");

const NO_PLAN = {
  episode: 1,
  content_mode: "narration",
  fingerprint: null,
  revision: null,
  confirmed_at: null,
  blocking_issues: [],
  soft_violations: [],
  quarantine: null,
  supported_durations: null,
  duration_tiers: null,
  episode_target_duration: null,
  script_overwrite: null,
};

const SCRIPTED_NO_PLAN: ApiOverrides = {
  ...BASE,
  "POST /api/v1/projects/demo/workflow-plan": {
    status: 200,
    body: {
      ...plan,
      status: {
        ...plan.status,
        content: { ...plan.status.content, episode_source: "present" },
        operations: { ...plan.status.operations, prepare_script_plan: { state: "admitted" } },
      },
    },
  },
  "GET /api/v1/projects/demo/episodes/1/script-review": {
    status: 200,
    body: { ...NO_PLAN, status: "no_script_plan", content: null },
  },
};

const REVIEW_STRESS: ApiOverrides = {
  ...BASE,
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
  "GET /api/v1/projects/demo/episodes/1/script-review": {
    status: 200,
    body: {
      ...NO_PLAN,
      status: "pending_review",
      fingerprint: "fp-stress",
      supported_durations: [4, 6, 8],
      episode_target_duration: 120,
      content: {
        segments: Array.from({ length: 24 }, (_, i) => ({
          segment_id: `E1S${String(i + 1).padStart(2, "0")}`,
          novel_text: `${BEATS[i % BEATS.length]}。${SOURCE_TEXT.slice(0, 120)}`,
          duration_seconds: [4, 6, 8][i % 3],
          segment_break: i % 6 === 5,
          characters_in_segment: ["沈砚", "守备"].slice(0, (i % 2) + 1),
          scenes: [],
          props: [],
        })),
      },
    },
  },
};

const planPanel = (page: Page) => page.getByRole("tabpanel", { name: "脚本规划" });
const boardTab = (page: Page) => page.getByRole("tablist", { name: "集视图" }).getByRole("tab", { name: "分镜" });

defineRegionScenarios("脚本规划起步态", [
  {
    name: "分镜 tab 置灰，悬停说明脚本生成后可用",
    path: EPISODE_PATH,
    api: {
      ...BASE,
      ...workspaceOverride({
        episodes: [{ ...recordedEpisode, script_file: "", script_status: "none", status: "draft" }],
      }),
      "GET /api/v1/projects/demo/scripts/episode_1.json": { status: 404, body: { detail: "Script not found" } },
    },
    ready: (page) => boardTab(page).waitFor(),
    act: async (page) => {
      const board = boardTab(page);
      await expect(board).toHaveAttribute("aria-disabled", "true");
      await expect(board).toHaveAccessibleDescription("脚本生成后可用");
      await board.hover({ force: true });
      const tooltip = page.locator("[data-slot=tooltip-content]");
      await expect(tooltip).toHaveText("脚本生成后可用");
      await waitForEntrance(tooltip);
    },
  },
], { spec: "script-plan-start.spec.ts" });

const replanDialog = (page: Page) => page.getByRole("dialog", { name: "AI 规划脚本" });

defineRegionScenarios("重新规划与内容确认", [
  {
    name: "已有正式脚本的集：「AI 规划脚本」打开对话框，说明确认后才替换正式脚本",
    path: `${EPISODE_PATH}?view=plan`,
    api: { ...SCRIPTED_NO_PLAN, [SOURCE_PATH]: { status: 200, body: "本集原文" } },
    ready: async (page) => {
      await planPanel(page).getByText("暂无脚本规划结果").waitFor();
    },
    act: async (page) => {
      await clearAgentOverlay(page);
      await planPanel(page).getByRole("button", { name: "AI 规划脚本" }).click();
      const dialog = replanDialog(page);
      await waitForEntrance(dialog);
      await expect(dialog.getByText(/确认后才会替换/)).toBeVisible();
      await expect(dialog.getByRole("button", { name: "交给 Agent" })).toBeVisible();
      await expect(dialog.getByRole("button", { name: "AI 规划" })).toBeVisible();
    },
  },
  {
    name: "内容确认页：二十四条长原文分镜只在视图内滚动",
    viewports: "both",
    a11y: true,
    path: `${EPISODE_PATH}?view=plan`,
    api: REVIEW_STRESS,
    ready: async (page) => {
      await planPanel(page).getByRole("img", { name: "分镜 24" }).waitFor();
    },
    act: async (page) => {
      await clearAgentOverlay(page);
      await expect(planPanel(page).getByRole("combobox", { name: "分镜 1 时长" })).toBeVisible();
    },
  },
  {
    name: "内容确认页展开分镜时长下拉",
    path: `${EPISODE_PATH}?view=plan`,
    api: REVIEW_STRESS,
    ready: async (page) => {
      await planPanel(page).getByRole("img", { name: "分镜 24" }).waitFor();
    },
    act: async (page) => {
      await clearAgentOverlay(page);
      await planPanel(page).getByRole("combobox", { name: "分镜 1 时长" }).click();
      const listbox = page.getByRole("listbox");
      await expect(listbox.getByRole("option")).toHaveText(["4 秒", "6 秒", "8 秒"]);
      await waitForEntrance(listbox);
    },
  },
], { spec: "script-plan-start.spec.ts" });
