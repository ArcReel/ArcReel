// FROZEN (B-line retirement): bound to legacy workbench layout/DOM (@workbench-frozen).
// Keep passing until B-line replaces this surface; do not add new coverage here.
import type { Page } from "@playwright/test";
import { waitForEntrance } from "../support/region-helpers.ts";
import { recorded } from "../support/recorded.ts";
import { defineRegionScenarios } from "../support/scenarios.ts";
import { expect, type ApiOverrides } from "../support/test.ts";
import { recordedDemoEpisode, recordedDemoWorkspace, workspaceOverride } from "../support/workspace-override.ts";

const OVERVIEW_PATH = "/app/projects/demo";

interface RecordedWorkflowStatus {
  next_action: Record<string, unknown>;
}

const recordedWorkspace = recordedDemoWorkspace();
const workflowStatus = recorded<RecordedWorkflowStatus>("project-demo-workflow-status.json");
const firstEpisode = recordedDemoEpisode();

const EVENT_STREAM: ApiOverrides = {
  "GET /api/v1/projects/demo/events/stream": { status: 404, body: { detail: "页面级套件不回放事件流" } },
};

function action(type: string, args: Record<string, unknown> = {}) {
  return { type, args, requested_ids: [], requires_confirmation: false, reason: "" };
}

function projectWith(status: Record<string, unknown>, episodes: Record<string, unknown>[]): ApiOverrides {
  return workspaceOverride({ episodes }, { status });
}

const EPISODE_COUNT = 30;
const EPISODE_TITLE = (i: number) => `第 ${i} 集：夜色压低了城墙的轮廓，巡夜人提着灯从箭楼下走过`;
const STATUSES = ["completed", "in_production", "scripted", "draft"];

const EPISODE_NEXT_STEPS = Array.from({ length: EPISODE_COUNT }, (_, i) => ({
  episode: i + 1,
  plan_stale: i % 7 === 3,
  episode_complete: i % 4 === 0,
  next_action: i % 4 === 0 ? null : action("generate_videos", { episode_id: i + 1 }),
}));

const MANY_EPISODES: ApiOverrides = {
  ...EVENT_STREAM,
  ...projectWith(
    { episodes_summary: { total: EPISODE_COUNT, scripted: 20, in_production: 6, completed: 8 } },
    Array.from({ length: EPISODE_COUNT }, (_, i) => ({
      ...firstEpisode,
      episode: i + 1,
      title: EPISODE_TITLE(i + 1),
      status: STATUSES[i % STATUSES.length],
      script_file: `scripts/episode_${i + 1}.json`,
      ...(i % 5 === 1 ? { needs_replan: 2 } : {}),
    })),
  ),
  "GET /api/v1/projects/demo/workflow-status": {
    status: 200,
    body: { ...workflowStatus, next_action: action("generate_videos", { episode_id: 2 }) },
  },
};

const PLAN_EPISODES: ApiOverrides = {
  ...EVENT_STREAM,
  ...projectWith({ episodes_summary: { total: 0, scripted: 0, in_production: 0, completed: 0 } }, []),
  "GET /api/v1/projects/demo/workflow-status": {
    status: 200,
    body: { ...workflowStatus, next_action: action("plan_episodes"), next_alternatives: [action("create_episode")] },
  },
};

const LONG_REASON =
  "迁移步骤 0014_split_episode_scripts 读取 projects/demo/scripts/episode_4_with_an_unusually_long_file_name_for_testing.json 时失败：JSON 第 812 行第 17 列缺少逗号，文件可能在上次保存时被截断。";

const MIGRATION_FAILED: ApiOverrides = {
  ...EVENT_STREAM,
  ...projectWith({ needs_repair: true, repair_reason: LONG_REASON }, recordedWorkspace.project.episodes),
  "POST /api/v1/projects/demo/migration/retry": {
    status: 422,
    body: { detail: "数据升级仍未完成", diagnostic: { reason: LONG_REASON, details: [] } },
  },
};

const popover = (page: Page) => page.locator('[data-slot="popover-content"]');

async function headerReady(page: Page) {
  await page.getByRole("button", { name: /^切换项目/ }).waitFor();
}

defineRegionScenarios("顶栏状态条", [
  {
    name: "30 集长标题时打开集进度，逐集清单在弹层里滚动",
    viewports: "both",
    a11y: true,
    path: OVERVIEW_PATH,
    api: MANY_EPISODES,
    ready: async (page) => {
      await headerReady(page);
      await page.getByRole("button", { name: /继续第 2 集/ }).waitFor();
    },
    act: async (page) => {
      await page.route("**/api/v1/projects/demo/workflow-status/episodes*", async (route) => {
        const url = new URL(route.request().url());
        const requested = url.searchParams.getAll("episodes")
          .map((value) => Number(value))
          .filter((value) => Number.isFinite(value) && value > 0);
        const episodes =
          requested.length > 0
            ? EPISODE_NEXT_STEPS.filter((item) => requested.includes(item.episode))
            : EPISODE_NEXT_STEPS;
        await route.fulfill({ status: 200, json: { next_cursor: null, episodes } });
      });
      await page.getByRole("button", { name: /8\/30 集/ }).click();
      const rows = popover(page).getByRole("listitem");
      await expect(rows).toHaveCount(EPISODE_COUNT);
      const last = rows.last().getByRole("button");
      await last.scrollIntoViewIfNeeded();
      await expect(last).toBeInViewport({ ratio: 1 });
      await waitForEntrance(popover(page));
    },
  },
  {
    name: "打开 AI 分集规划的下一步，附加要求输入框与备选都在弹层里",
    path: OVERVIEW_PATH,
    api: PLAN_EPISODES,
    ready: async (page) => {
      await headerReady(page);
      await page.getByRole("button", { name: /AI 分集规划/ }).waitFor();
    },
    act: async (page) => {
      await page.getByRole("button", { name: /AI 分集规划/ }).click();
      await popover(page).getByRole("textbox").fill("每集 90 秒，结尾留悬念");
      await expect(popover(page).getByRole("button", { name: "新建一集" })).toBeInViewport({ ratio: 1 });
      await waitForEntrance(popover(page));
    },
  },
  {
    name: "数据升级重试失败后，弹层展开很长的失败原因",
    path: OVERVIEW_PATH,
    api: MIGRATION_FAILED,
    ready: async (page) => {
      await headerReady(page);
      await page.getByRole("button", { name: "重试" }).waitFor();
    },
    act: async (page) => {
      await page.getByRole("button", { name: "重试" }).click();
      await expect(popover(page).getByRole("button", { name: "交给 Agent 排查" })).toBeInViewport({ ratio: 1 });
      await waitForEntrance(popover(page));
    },
  },
], { spec: "project-status-bar.spec.ts" });
