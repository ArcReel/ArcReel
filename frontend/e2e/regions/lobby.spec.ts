import type { Page } from "@playwright/test";
import type { DeletedProjectListing } from "../../src/types/file-view.ts";
import { FIXED_NOW, recorded } from "../support/recorded.ts";
import { defineRegionScenarios, defineViewportContracts } from "../support/scenarios.ts";
import { expect, type ApiOverrides } from "../support/test.ts";


const LOBBY_PATH = "/app/projects";
const DAY_MS = 24 * 60 * 60 * 1000;

const LONG_TITLE = "雾港来信：一个关于灯塔守夜人、失踪的邮差与三十年后才寄到的那封信的长篇悬疑故事";
const LONG_REASON =
  "项目结构升级到第 7 版时失败：scripts/episode_12.json 的 segments[48].clues_in_segment 引用了已删除的线索「旧邮戳」，补录分镜图时找不到对应的资产文件 assets/props/old-postmark-v3.png";

interface ProjectOptions {
  episodes?: { total: number; completed?: number; inProduction?: number };
  needsRepair?: boolean;
  daysAgo?: number;
}

function project(index: number, title: string, options: ProjectOptions = {}) {
  const { total = 0, completed = 0, inProduction = 0 } = options.episodes ?? { total: 0 };
  return {
    name: `project-${index}`,
    title,
    style: "",
    style_template_id: null,
    style_image: null,
    thumbnail: null,
    status: {
      schema_version: 2,
      needs_repair: options.needsRepair ?? false,
      repair_reason: options.needsRepair ? LONG_REASON : null,
      assets: {
        character: { total: 0, available: 0, stale: 0 },
        scene: { total: 0, available: 0, stale: 0 },
        prop: { total: 0, available: 0, stale: 0 },
        product: { total: 0, available: 0, stale: 0 },
      },
      episodes_summary: { total, scripted: total, in_production: inProduction, completed },
      source_remaining: false,
    },
    last_activity_at: new Date(Date.parse(FIXED_NOW) - (options.daysAgo ?? index) * DAY_MS).toISOString(),
  };
}

const PROJECTS = Array.from({ length: 24 }, (_, index) => {
  const variant = index % 4;
  if (variant === 0) return project(index, `${LONG_TITLE} 第 ${index + 1} 部`, { episodes: { total: 40, completed: 12, inProduction: 6 } });
  if (variant === 1) return project(index, `短片 ${index + 1}`, { episodes: { total: 6, completed: 6 } });
  if (variant === 2) return project(index, `${LONG_TITLE} ${index + 1}`, { episodes: { total: 3 }, needsRepair: true });
  return project(index, `新项目 ${index + 1}`);
});

const MANY: ApiOverrides = { "GET /api/v1/projects": { status: 200, body: { projects: PROJECTS } } };
const EMPTY: ApiOverrides = { "GET /api/v1/projects": { status: 200, body: { projects: [] } } };

const deletedProjects = recorded<DeletedProjectListing>("deleted-projects.json");
const DELETED: ApiOverrides = {
  "GET /api/v1/deleted-projects": {
    status: 200,
    body: {
      ...deletedProjects,
      projects: Array.from({ length: 12 }, (_, index) => {
        const deletedAt = new Date(Date.parse(FIXED_NOW) - (index + 1) * DAY_MS);
        return {
          ...deletedProjects.projects[0],
          id: `project-${index}#deleted-20261020T08000${index % 10}Z`,
          name: `project-${index}`,
          title: `${LONG_TITLE} ${index + 1}`,
          deleted_at: deletedAt.toISOString(),
          expires_at: new Date(deletedAt.getTime() + 30 * DAY_MS).toISOString(),
        };
      }),
    },
  },
};

const projectList = (page: Page) => page.getByRole("list", { name: "项目" });
const firstCardActions = (page: Page) => page.getByRole("button", { name: `「${LONG_TITLE} 第 1 部」的更多操作` });

async function lobbyReady(page: Page) {
  await projectList(page).getByRole("listitem").first().waitFor();
}

async function manyReady(page: Page) {
  await expect(projectList(page).getByRole("listitem")).toHaveCount(PROJECTS.length);
}

defineRegionScenarios("项目大厅", [
  {
    name: "打开大厅：页头、筛选工具栏与项目卡",
    path: LOBBY_PATH,
    a11y: true,
    ready: async (page) => {
      await lobbyReady(page);
      await page.getByRole("heading", { level: 1 }).waitFor();
    },
  },
  {
    name: "项目多、标题与待修复原因长：首行海报、标题与进度行在首屏内",
    path: LOBBY_PATH,
    api: MANY,
    viewports: "both",
    ready: manyReady,
    act: async (page) => {
      const first = projectList(page).getByRole("listitem").first();
      await expect(first.getByRole("heading", { level: 3 })).toBeInViewport({ ratio: 1 });
      await expect(first.getByText("制作中", { exact: true })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "滚到网格底部时，筛选工具栏吸顶留在视口内",
    path: LOBBY_PATH,
    api: MANY,
    ready: manyReady,
    act: async (page) => {
      await projectList(page).getByRole("listitem").last().scrollIntoViewIfNeeded();
      await expect(page.getByRole("group", { name: "按进度筛选" })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "没有项目：空状态给出新建与导入两个入口",
    path: LOBBY_PATH,
    api: EMPTY,
    ready: async (page) => {
      await page.getByText("还没有项目").waitFor();
    },
  },
  {
    name: "搜索没有匹配的项目",
    path: LOBBY_PATH,
    api: MANY,
    ready: manyReady,
    act: async (page) => {
      await page.getByRole("searchbox", { name: "搜索项目" }).fill("没有这样的项目");
      await page.getByText("没有匹配的项目").waitFor();
    },
  },
  {
    name: "顶栏直接给出导入 ZIP 与新建项目两个按钮",
    path: LOBBY_PATH,
    api: MANY,
    viewports: "both",
    ready: manyReady,
    act: async (page) => {
      await expect(page.getByRole("button", { name: "导入 ZIP…" })).toBeInViewport({ ratio: 1 });
      await expect(page.getByRole("button", { name: "新建项目" })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "待修复卡片：首层给出可读说明与重试入口，展开的长技术原文换行不溢出卡片",
    path: LOBBY_PATH,
    api: MANY,
    viewports: "both",
    ready: manyReady,
    act: async (page) => {
      const card = projectList(page).getByRole("listitem").nth(2);
      await expect(card.getByText(/项目数据升级没有完成/)).toBeVisible();
      await expect(card.getByRole("button", { name: "重试升级" })).toBeVisible();
      await card.getByRole("button", { name: "技术详情" }).click();
      const raw = card.getByText(LONG_REASON);
      await expect(raw).toBeVisible();
      const [cardBox, rawBox] = await Promise.all([card.boundingBox(), raw.boundingBox()]);
      expect(rawBox!.x + rawBox!.width).toBeLessThanOrEqual(cardBox!.x + cardBox!.width + 0.5);
    },
  },
  {
    name: "打开项目卡的更多操作菜单",
    path: LOBBY_PATH,
    api: MANY,
    ready: manyReady,
    act: async (page) => {
      await firstCardActions(page).click();
      await expect(page.getByRole("menuitem", { name: "删除" })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "重命名项目的对话框说明项目 ID 不变",
    path: LOBBY_PATH,
    api: MANY,
    a11y: true,
    ready: manyReady,
    act: async (page) => {
      await firstCardActions(page).click();
      await page.getByRole("menuitem", { name: "重命名" }).click();
      const dialog = page.getByRole("dialog", { name: "重命名项目" });
      await expect(dialog.getByRole("textbox", { name: "项目标题" })).toHaveValue(`${LONG_TITLE} 第 1 部`);
      await expect(dialog.getByRole("button", { name: "保存" })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "删除项目的确认，按钮留在视口内",
    path: LOBBY_PATH,
    api: MANY,
    ready: manyReady,
    act: async (page) => {
      await firstCardActions(page).click();
      await page.getByRole("menuitem", { name: "删除" }).click();
      const confirm = page.getByRole("alertdialog");
      await expect(confirm.getByRole("button", { name: "删除项目" })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "已删除项目：标题很长时恢复与彻底删除按钮留在视口内",
    path: LOBBY_PATH,
    api: DELETED,
    ready: lobbyReady,
    act: async (page) => {
      await page.getByRole("button", { name: "已删除项目" }).click();
      const dialog = page.getByRole("dialog", { name: "已删除项目" });
      await expect(dialog.getByRole("button", { name: `恢复「${LONG_TITLE} 1」` })).toBeInViewport({ ratio: 1 });
      await expect(dialog.getByRole("button", { name: `彻底删除「${LONG_TITLE} 1」` })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "从项目卡导出：导出范围对话框的操作按钮留在视口内",
    path: LOBBY_PATH,
    api: MANY,
    ready: manyReady,
    act: async (page) => {
      await firstCardActions(page).click();
      await page.getByRole("menuitem", { name: "导出" }).click();
      const dialog = page.getByRole("dialog", { name: "选择导出范围" });
      await expect(dialog.getByRole("button", { name: "导出" })).toBeInViewport({ ratio: 1 });
    },
  },
  {
    name: "删除失败原因很长：正文可聚焦并用键盘滚动，取消仍可达",
    path: LOBBY_PATH,
    api: { ...MANY, "DELETE /api/v1/projects/project-0": {
      status: 500, body: { detail: "无法删除项目，存储系统返回诊断：".repeat(120) },
    } },
    viewports: "both",
    a11y: true,
    ready: manyReady,
    act: async (page) => {
      await firstCardActions(page).click();
      await page.getByRole("menuitem", { name: "删除" }).click();
      const dialog = page.getByRole("alertdialog");
      await dialog.getByRole("button", { name: "删除项目" }).click();
      await expect(dialog.getByRole("alert")).toContainText("无法删除项目");
      const body = dialog.getByRole("region");
      await body.focus();
      await body.press("End");
      await expect.poll(() => body.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
      await expect(dialog.getByRole("button", { name: "取消" })).toBeInViewport({ ratio: 1 });
    },
  },
], { spec: "lobby.spec.ts" });

defineViewportContracts("项目大厅", [
  {
    name: "手机窄屏下大厅搜索、筛选与主要操作可达",
    viewport: { width: 320, height: 720 },
    path: LOBBY_PATH,
    api: MANY,
    ready: manyReady,
    act: async (page) => {
      const search = page.getByRole("searchbox", { name: "搜索项目" });
      await expect(search).toBeInViewport({ ratio: 1 });
      await expect(page.getByRole("button", { name: "导入 ZIP…" })).toBeInViewport({ ratio: 1 });
      await expect(page.getByRole("button", { name: "新建项目" })).toBeInViewport({ ratio: 1 });
      await search.fill("短片 6");
      await expect(projectList(page).getByRole("listitem")).toHaveCount(1);
      await search.clear();
      await manyReady(page);
      const filters = page.getByRole("group", { name: "按进度筛选" });
      await expect(filters).toBeInViewport({ ratio: 1 });
      await filters.getByRole("button", { name: /制作中/ }).click();
      await expect(projectList(page).getByRole("listitem")).toHaveCount(6);
    },
  },
  {
    name: "宽屏下项目卡网格排成八列",
    viewport: { width: 2560, height: 1440 },
    path: LOBBY_PATH,
    api: MANY,
    ready: manyReady,
    act: async (page) => {
      const lefts = await projectList(page)
        .getByRole("listitem")
        .evaluateAll((items) => new Set(items.map((item) => Math.round(item.getBoundingClientRect().left))).size);
      expect(lefts).toBe(8);
    },
  },
], { spec: "lobby.spec.ts" });
