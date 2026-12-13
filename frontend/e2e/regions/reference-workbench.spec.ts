// FROZEN (B-line retirement): bound to legacy workbench layout/DOM (@workbench-frozen).
// Keep passing until B-line replaces this surface; do not add new coverage here.
import { box, clearAgentOverlay, waitForEntrance } from "../support/region-helpers.ts";
import type { Page } from "@playwright/test";
import { defineRegionScenarios, defineViewportContracts } from "../support/scenarios.ts";
import { expect, type ApiOverrides } from "../support/test.ts";
import { recordedDemoScript, workspaceOverride } from "../support/workspace-override.ts";

const { revision: baseRevision } = recordedDemoScript();
const UNITS_PATH = "/app/projects/demo/episodes/1?view=board";
const UNITS_API = "/api/v1/projects/demo/reference-videos/episodes/1/units";

const unitId = (n: number) => `E1U${n}`;
const LONG_LINE =
  "@[林夕] 推开旧城茶馆二楼临街的雕花木窗，雨后的石板路泛着青光，巡夜人提着那盏蒙着油纸的旧马灯从箭楼下慢慢走过，灯影在湿漉漉的墙面上晃来晃去。";

const LONG_UNIT_LIST = Array.from({ length: 24 }, (_, i) => ({
  unit_id: unitId(i + 1),
  text: [
    `镜头 ${i + 1}：${LONG_LINE}`,
    "林夕：「你来得太晚了，灯芯都快烧完了。」",
    i % 3 === 0 ? `${LONG_LINE}${LONG_LINE}` : "陈默低头看着青铜罗盘，指针一动不动。",
  ].join("\n"),
  duration_seconds: i % 2 === 0 ? 8 : 4,
  note: null,
  ...(i === 0 ? { needs_replan: true } : {}),
}));
const UNITS = LONG_UNIT_LIST.slice(0, 14);

function capability(id: string, overrides: Record<string, unknown> = {}) {
  return {
    unit_id: id,
    declared_capability: "i2v",
    hydrated_capability: "i2v",
    declared_references: [],
    unavailable_references: [],
    unregistered_references: [],
    allowed_durations: [4, 8],
    excluded_durations: {},
    duration_endpoint_fixed: false,
    duration_endpoint_fixed_reason: null,
    problem: null,
    problems: [],
    ...overrides,
  };
}

function unitsResponse(units: typeof UNITS) {
  const unitCapabilities = Object.fromEntries(units.map((unit, i) => [
    unit.unit_id,
    i === 0
      ? capability(unit.unit_id, {
          declared_capability: "r2v",
          declared_references: [{ type: "character", name: "林夕" }],
          unavailable_references: [{ type: "character", name: "林夕" }],
          problems: [
            {
              code: "reference_asset_missing",
              blocking: true,
              unit_id: unit.unit_id,
              locations: [],
              params: { missing: [["character", "林夕"]] },
              action: "repair_reference_assets",
            },
          ],
        })
      : capability(unit.unit_id),
  ]));
  return { status: 200, body: { units, revision: baseRevision, unit_capabilities: unitCapabilities } };
}

function movedUnits(id: string, afterId: string | null) {
  const rest = UNITS.filter((unit) => unit.unit_id !== id);
  const moving = UNITS.find((unit) => unit.unit_id === id)!;
  const at = afterId === null ? 0 : rest.findIndex((unit) => unit.unit_id === afterId) + 1;
  return [...rest.slice(0, at), moving, ...rest.slice(at)];
}

const API: ApiOverrides = {
  "GET /api/v1/projects/demo/events/stream": { status: 404, body: { detail: "页面级套件不回放事件流" } },
  ...workspaceOverride({ generation_mode: "reference_video" }),
  [`GET ${UNITS_API}`]: unitsResponse(UNITS),
  [`POST ${UNITS_API}/E1U2/move`]: {
    status: 200,
    body: { units: movedUnits("E1U2", null), edit_result: { revision: baseRevision + 1 } },
  },
};

const EDITOR_MIN_HEIGHT = 192;

const editor = (page: Page) => page.getByRole("combobox", { name: "视频单元提示词" });
const previewFrame = (page: Page) => page.getByTestId("reference-preview-frame");


async function workbenchReady(page: Page) {
  await page.getByRole("tab", { name: "视频单元" }).waitFor();
  await editor(page).waitFor();
}


async function showPreview(page: Page) {
  const previewTab = page.getByRole("tab", { name: "视频", exact: true });
  if (await previewTab.isVisible()) await previewTab.click();
}

async function expectHeightFloors(page: Page) {
  const viewport = page.viewportSize()!;
  expect((await box(editor(page).locator(".."))).height).toBeGreaterThanOrEqual(EDITOR_MIN_HEIGHT);
  await showPreview(page);
  const frame = await box(previewFrame(page));
  expect(frame.height).toBeGreaterThanOrEqual(EDITOR_MIN_HEIGHT);
  expect(frame.height).toBeLessThanOrEqual(viewport.height * 0.55 + 1);
  expect(frame.width / frame.height).toBeCloseTo(9 / 16, 1);
  const editorTab = page.getByRole("tab", { name: "脚本", exact: true });
  if (await editorTab.isVisible()) await editorTab.click();
}

defineRegionScenarios("参考视频工作台", [
  ...["", "&t=2.5"].map((time) => ({
    name: `直接打开视频单元链接后，目标单元进入列表视口（${time ? "带时间点" : "无时间点"}）`,
    path: `${UNITS_PATH}&unit=E1U24${time}&from=agent`,
    api: { ...API, [`GET ${UNITS_API}`]: unitsResponse(LONG_UNIT_LIST) },
    viewports: "both" as const,
    ready: async (page: Page) => {
      await expect(page).toHaveURL(`${UNITS_PATH}&from=agent`);
    },
    act: async (page: Page) => {
      const selected = page.getByRole("list", { name: "视频单元" }).locator('button[aria-current="true"]');
      await expect(selected).toHaveAttribute("data-reference-unit", "E1U24");
      await expect(selected).toBeInViewport({ ratio: 1 });
    },
  })),
  {
    name: "单元列表、文稿编辑器与竖屏预览，选中单元带重新规划与参考图分裂提示",
    path: UNITS_PATH,
    api: API,
    viewports: "both",
    a11y: true,
    ready: workbenchReady,
    act: async (page) => {
      await expect(page.getByRole("tab", { name: "视频单元" })).toHaveAttribute("aria-selected", "true");
      await expect(page.getByRole("alert").filter({ hasText: "该单元需先重新规划，修复后才能生成。" })).toBeVisible();
      await expect(page.getByTestId("reference-split-alert")).toBeVisible();
      await expect(editor(page)).toHaveValue(UNITS[0].text);
      await expectHeightFloors(page);
      await expect(previewFrame(page)).toHaveAttribute("data-aspect", "9:16");
    },
  },
  {
    name: "改了正文后出现内联提示条，生成按钮改为「保存并生成」",
    path: UNITS_PATH,
    api: API,
    ready: workbenchReady,
    act: async (page) => {
      await editor(page).fill(`${UNITS[1].text}\n补一句旁白。`);
      await expect(page.getByRole("button", { name: "放弃修改" })).toBeVisible();
      await expect(page.getByRole("button", { name: "保存", exact: true })).toBeEnabled();
      await showPreview(page);
      await expect(page.getByRole("button", { name: "保存并生成" })).toBeVisible();
    },
  },
  {
    name: "聚焦把手后用键盘把单元移到最前",
    path: UNITS_PATH,
    api: API,
    viewports: "both",
    ready: workbenchReady,
    act: async (page) => {
      const handle = page.getByRole("button", { name: "调整「视频单元 2」的顺序" });
      if (!(await handle.isVisible())) {
        await clearAgentOverlay(page);
        await page.getByRole("button", { name: "展开列表" }).click();
      }
      const moved = page.waitForRequest(
        (request) => request.method() === "POST" && request.url().endsWith(`${UNITS_API}/E1U2/move`),
      );
      await waitForEntrance(page.locator("body"));
      await handle.focus();
      await expect(handle).toBeFocused();
      await page.keyboard.press("Space");
      await expect(page.getByText("已拿起「视频单元 2」，位于第 2 项，共 14 项。")).toBeAttached();
      await page.keyboard.press("ArrowUp");
      await expect(page.getByText("「视频单元 2」移到第 1 项，共 14 项。")).toBeAttached();
      await page.keyboard.press("Space");
      expect((await moved).postDataJSON()).toEqual({ after_unit_id: null, base_revision: baseRevision });
      const first = page.getByRole("list", { name: "视频单元" }).getByRole("listitem").first();
      await expect(first.getByText("E1U2", { exact: true })).toBeVisible();
      await expect(first.getByRole("img", { name: /^视频单元 \d+$/ })).toHaveCount(0);
      await expect(first).toContainText("镜头 2：");
    },
  },
  {
    name: "视频单元列表显示完整稳定 ID、长 ID 折行不溢出并支持统一搜索",
    path: UNITS_PATH,
    api: {
      ...API,
      [`GET ${UNITS_API}`]: unitsResponse(
        Array.from({ length: 12 }, (_, i) => ({
          unit_id: i === 0 ? "E1U1_split_long_suffix_1234567890" : unitId(i + 1),
          text: i === 1 ? "陈默低头检查青铜罗盘。" : "林夕推开雕花木窗，雨丝斜落石板路。",
          duration_seconds: i % 2 === 0 ? 8 : 4,
          note: null,
        })),
      ),
    },
    viewports: "both",
    ready: workbenchReady,
    act: async (page) => {
      const searchbox = page.getByRole("searchbox", { name: "搜索单元 / 提示词…" });
      if (!(await searchbox.isVisible())) {
        await clearAgentOverlay(page);
        await page.getByRole("button", { name: "展开列表" }).click();
      }
      const list = page.getByRole("list", { name: "视频单元" });
      await expect(list.getByRole("img", { name: /^视频单元 \d+$/ })).toHaveCount(0);

      for (const id of ["E1U1_split_long_suffix_1234567890", "E1U2"]) {
        const label = list.getByText(id, { exact: true });
        await expect(label).toBeVisible();
        expect(await label.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
        const idBounds = await box(label);
        const listBounds = await box(list);
        expect(idBounds.x).toBeGreaterThanOrEqual(listBounds.x);
        expect(idBounds.x + idBounds.width).toBeLessThanOrEqual(listBounds.x + listBounds.width);
      }
      expect(await list.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);

      await searchbox.fill("  e1u12  ");
      await expect(list.getByRole("listitem")).toHaveCount(1);
      await expect(list.getByText("E1U12", { exact: true })).toBeVisible();

      await searchbox.fill("2");
      await expect(list.getByRole("listitem")).toHaveCount(1);
      await expect(list.getByText("E1U2", { exact: true })).toBeVisible();

      await searchbox.fill("青铜罗盘");
      await expect(list.getByRole("listitem")).toHaveCount(1);
      await expect(list.getByText("E1U2", { exact: true })).toBeVisible();

      await searchbox.fill("   ");
      await expect(list.getByRole("listitem")).toHaveCount(12);
    },
  },
  {
    name: "移除单元前的确认弹层",
    path: UNITS_PATH,
    api: API,
    a11y: true,
    ready: workbenchReady,
    act: async (page) => {
      await clearAgentOverlay(page);
      await page.getByRole("button", { name: "移除单元" }).click();
      const dialog = page.getByRole("alertdialog");
      await expect(dialog.getByText("移除视频单元 1？")).toBeVisible();
      await expect(dialog.getByRole("button", { name: "取消" })).toBeFocused();
    },
  },
], { spec: "reference-workbench.spec.ts" });

defineViewportContracts("参考视频工作台", [
  {
    name: "1440×700 下编辑器与预览不低于高度下限",
    viewport: { width: 1440, height: 700 },
    path: UNITS_PATH,
    api: API,
    ready: workbenchReady,
    act: expectHeightFloors,
  },
  {
    name: "1280×720 下编辑器与预览不低于高度下限",
    viewport: { width: 1280, height: 720 },
    path: UNITS_PATH,
    api: API,
    ready: workbenchReady,
    act: expectHeightFloors,
  },
], { spec: "reference-workbench.spec.ts" });
