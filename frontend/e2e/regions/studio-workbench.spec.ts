import type { Locator, Page } from "@playwright/test";
import { recordedDemoEpisode, recordedDemoScript, workspaceOverride } from "../support/workspace-override.ts";
import { FIXED_NOW, RECORDED_ACCESS_TOKEN } from "../support/recorded.ts";
import { regionContractTag, regionSpecTier } from "../support/region-triage.ts";
import { box, viewport, waitForEntrance } from "../support/region-helpers.ts";
import { expect, expectReachableLayout, test, type ApiOverrides } from "../support/test.ts";
import { VIEWPORT_CONTRACT_TAG } from "../support/viewports.ts";

// 新工作台（Studio Glass）壳层：布局矩阵、让位顺序与两个断点、切集只加载本集投影。
const TAGS = [VIEWPORT_CONTRACT_TAG, regionContractTag(regionSpecTier("studio-workbench.spec.ts"))];
const LONG_TITLE = "雨夜里的旧城茶馆与修表匠的约定，巡夜人提着灯从箭楼下走过";
const EPISODE_COUNT = 24;

function episodeScript(episode: number) {
  const base = recordedDemoScript().script;
  return {
    ...base,
    episode,
    title: `第 ${episode} 集`,
    segments: Array.from({ length: 6 }, (_, i) => ({
      segment_id: `E${episode}S0${i + 1}`,
      novel_text: `第 ${episode} 集第 ${i + 1} 镜：茶馆的伙计把最后一张条凳搬进门里，听见远处传来三声更鼓。`,
    })),
  };
}

const firstEpisode = recordedDemoEpisode();
const SESSIONS = [
  { id: "s-run", title: "补齐第 1 集分镜图并检查人物造型是否一致", status: "running" },
  { id: "s-err", title: "拆分第 2 集", status: "error" },
  { id: "s-done", title: "查看袖口细节", status: "completed" },
].map((session) => ({ ...session, project_name: "demo", created_at: FIXED_NOW, updated_at: FIXED_NOW }));

const SESSIONS_PATH = "/api/v1/projects/demo/assistant/sessions";

/** 会话正文：用户请求、一版计划、一个子 Agent（过程与结论），最后一条助手回复。 */
function runEntries() {
  const at = (seq: number) => new Date(Date.parse(FIXED_NOW) + seq * 30_000).toISOString();
  const raw: Record<string, unknown>[] = [
    { type: "user", content: [{ type: "text", text: "补齐第 1 集分镜图，再检查人物造型是否一致。" }] },
    { type: "assistant", message_id: "m-plan", content: [{ type: "tool_use", id: "plan-1", name: "TodoWrite", input: { todos: [
      { content: "核对人物造型", activeForm: "正在核对人物造型", status: "in_progress" },
      { content: "补齐缺失的分镜图", activeForm: "正在补齐缺失的分镜图", status: "pending" },
    ] } }] },
    { type: "tool_result", tool_use_id: "plan-1", content: "Todos have been modified successfully." },
    { type: "assistant", message_id: "m-agent", content: [{ type: "tool_use", id: "agent-1", name: "Agent", input: { description: "核对第 1 集人物造型", prompt: "逐镜比对设定图" } }] },
    { type: "assistant", message_id: "m-sub", parent_tool_use_id: "agent-1", content: [{ type: "text", text: "E1S03 的袖口颜色与设定图不一致。" }] },
    { type: "tool_result", tool_use_id: "agent-1", content: "造型核对完成：E1S03 需要重新生成。" },
    { type: "assistant", message_id: "m-reply", content: [{ type: "text", text: "造型核对完成，接下来生成 E1S03 的分镜图。" }] },
  ];
  return raw.map((entry, seq) => ({ seq, uuid: `run-${seq}`, timestamp: at(seq), ...entry }));
}

/** 运行中的会话直连常驻流（逐条回放正文再给开场帧），其余会话先冷读正文再从末条续读；approval 带一张父会话发起的生成审批。 */
function sessionApi(id: string, entries: { seq: number }[], approval?: Record<string, unknown>): ApiOverrides {
  const after = entries.length > 0 ? entries[entries.length - 1].seq : -1;
  const frame = (event: string, data: unknown) => [`event: ${event}`, `data: ${JSON.stringify(data)}`, ""];
  const tail = [
    ...frame("draft", { session_id: id, draft: null, rev: 0 }),
    ...frame("queue", { session_id: id, messages: [] }),
    ...(approval ? frame("approval", { session_id: id, ...approval }) : []),
    ...frame("status", { session_id: id, status: approval ? "running" : "idle" }),
    "",
  ];
  const replay = entries.flatMap((entry) => [`id: ${entry.seq}`, ...frame("entry", entry)]);
  return {
    [`GET ${SESSIONS_PATH}/${id}`]: { status: 200, body: { session: SESSIONS.find((session) => session.id === id) } },
    [`GET ${SESSIONS_PATH}/${id}/entries`]: {
      status: 200,
      body: { session_id: id, status: "idle", entries, draft: null, draft_rev: 0 },
    },
    [`GET ${SESSIONS_PATH}/${id}/entries/stream`]: { status: 200, body: ["retry: 30000", "", ...replay, ...tail].join("\n") },
    [`GET ${SESSIONS_PATH}/${id}/entries/stream?after=${after}`]: { status: 200, body: ["retry: 30000", "", ...tail].join("\n") },
  };
}

const APPROVAL = {
  approval_id: "a1",
  tool_name: "mcp__arcreel__generate_storyboards",
  category: "generate",
  tool_input: { script: "episode_1.json", segment_ids: ["E1S03", "E1S09"] },
  estimate_request: { scope: "batch", action: "storyboard", episode_id: 1, unit_ids: ["E1S03", "E1S09"], force: true },
};

/** 选中镜头后检查器的付费按钮与批量清单共用的估算：E1S01 可新生成，E1S02 正在生成而跳过。 */
const SHOT_ESTIMATE = {
  targets: [{ unit_id: "E1S01", kind: "new" }],
  calls: [{ unit_ids: ["E1S01"] }],
  skipped: [{ unit_id: "E1S02", reason: "generating" }],
  estimated_cost: { CNY: 0.2 },
  unpriced_count: 0,
};

const API: ApiOverrides = {
  "POST /api/v1/projects/demo/generation/estimate": { status: 200, body: SHOT_ESTIMATE },
  "POST /api/v1/projects/demo/script-timing": { status: 200, body: {} },
  "GET /api/v1/projects/demo/video-capabilities?uses_reference_images=false": {
    status: 422,
    body: { detail: "无法解析项目 'demo' 的视频模型能力，请检查供应商配置" },
  },
  "GET /api/v1/projects/demo/pending-items": { status: 200, body: { pending_items: [
    { stage: "script", shot_number: null, reason: "missing_script", action: "write_script", target: { kind: "episode", episode_id: 2 } },
    { stage: "shots", shot_number: "05", reason: "missing_video", action: "add_video", target: { kind: "shot", episode_id: 1, shot_id: "E1S05" } },
  ] } },
  "GET /api/v1/projects/demo/events/stream": { status: 404, body: { detail: "页面级套件不回放事件流" } },
  "GET /api/v1/projects/demo/assistant/sessions": { status: 200, body: { sessions: SESSIONS } },
  ...sessionApi("s-run", runEntries()),
  ...sessionApi("s-err", []),
  ...sessionApi("s-done", []),
  ...workspaceOverride(
    {
      episodes: Array.from({ length: EPISODE_COUNT }, (_, i) => ({
        ...firstEpisode,
        episode: i + 1,
        title: `${LONG_TITLE}（${i + 1}）`,
        script_file: `scripts/episode_${i + 1}.json`,
      })),
    },
    {
      scripts: Object.fromEntries(
        Array.from({ length: EPISODE_COUNT }, (_, i) => [`scripts/episode_${i + 1}.json`, episodeScript(i + 1)]),
      ),
    },
  ),
};

const shell = (page: Page) => page.getByTestId("studio-shell");
const stage = (page: Page) => page.getByTestId("studio-stage");

async function open(
  page: Page,
  api: { override(entries: ApiOverrides): void },
  path: string,
  scheme: "light" | "dark",
  extra: ApiOverrides = {},
) {
  api.override({ ...API, ...extra });
  await page.emulateMedia({ colorScheme: scheme });
  await page.addInitScript((token) => localStorage.setItem("arcreel_auth_token", token), RECORDED_ACCESS_TOKEN);
  await page.goto(path);
  await expect(page.getByTestId("studio-stage")).toBeVisible();
  await waitForEntrance(page.locator("body"));
}

/** 文本被挤成一字一行（竖排断字）：同一文本节点占两行以上，且每行宽度不到两个半字。 */
function findVerticalText() {
  const broken: string[] = [];
  const root = document.querySelector('[data-testid="studio-shell"]');
  if (!root) return ["<no shell>"];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const text = (node.textContent ?? "").trim();
    const parent = node.parentElement;
    if ([...text].length < 2 || !parent || parent.closest(".sr-only") || !parent.checkVisibility()) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const rects = Array.from(range.getClientRects()).filter((rect) => rect.width > 0);
    if (rects.length === 0) continue;
    const fontSize = parseFloat(getComputedStyle(parent).fontSize);
    const lines = new Set(rects.map((rect) => Math.round(rect.top))).size;
    if (lines >= 2 && Math.max(...rects.map((rect) => rect.width)) < fontSize * 2.5) broken.push(text.slice(0, 24));
  }
  return broken;
}

/** 关键按钮的中心点必须能被真实点中（没有被其他层盖住）。 */
async function expectHittable(page: Page, locator: Locator) {
  await locator.scrollIntoViewIfNeeded();
  const rect = await box(locator);
  const point = { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
  const hit = await locator.evaluate((el, { x, y }) => el.contains(document.elementFromPoint(x, y)), point);
  expect(hit, `中心点被遮挡：${await locator.evaluate((el) => el.outerHTML.slice(0, 120))}`).toBe(true);
  return point;
}

async function expectShellInvariants(page: Page) {
  await expectReachableLayout(page);
  const stageMin = Number(await shell(page).getAttribute("data-stage-min"));
  expect((await box(stage(page))).width).toBeGreaterThanOrEqual(stageMin);
  expect(await page.evaluate(findVerticalText)).toEqual([]);
  const keys = [
    page.getByRole("button", { name: /^(收起侧栏|展开侧栏)$/ }),
    page.getByTestId("studio-episode-list").getByRole("button", { name: /^第 1 集/ }),
    page.getByRole("button", { name: "任务" }),
    page.getByRole("button", { name: /^工作区通知/ }),
    page.getByRole("button", { name: "项目设置" }),
    page.getByTestId("studio-account"),
    page.getByRole("navigation", { name: "阶段" }).getByRole("button", { name: "脚本" }),
    page.getByRole("navigation", { name: "阶段" }).getByRole("button", { name: "剪辑" }),
  ];
  for (const key of keys) await expectHittable(page, key);
}

type Yield = { sidebar: string; agent: string; inspector: string; bin?: string; steps: string };

// 分镜（9:16）与剪辑，Agent 打开。期望值即 Spec 的让位顺序：侧栏 → 检查器 → Agent → 素材库 → <1280 检查器抽屉。
const SHOTS_YIELD: Record<number, Yield> = {
  2560: { sidebar: "full", agent: "pref", inspector: "pref", steps: "" },
  1920: { sidebar: "full", agent: "pref", inspector: "pref", steps: "" },
  1440: { sidebar: "full", agent: "pref", inspector: "pref", steps: "" },
  1280: { sidebar: "rail", agent: "pref", inspector: "pref", steps: "sidebar-rail" },
  1180: { sidebar: "rail", agent: "min", inspector: "min", steps: "sidebar-rail inspector-min agent-min" },
};
const EDIT_YIELD: Record<number, Yield> = {
  2560: { sidebar: "full", agent: "pref", inspector: "pref", bin: "full", steps: "" },
  1920: { sidebar: "full", agent: "pref", inspector: "pref", bin: "full", steps: "" },
  1440: { sidebar: "rail", agent: "pref", inspector: "min", bin: "full", steps: "sidebar-rail inspector-min" },
  1280: { sidebar: "rail", agent: "min", inspector: "min", bin: "narrow", steps: "sidebar-rail inspector-min agent-min bin-narrow" },
  1180: {
    sidebar: "rail",
    agent: "min",
    inspector: "drawer",
    bin: "narrow",
    steps: "sidebar-rail inspector-min agent-min bin-narrow inspector-drawer",
  },
};

async function expectYield(page: Page, expected: Yield) {
  await expect(shell(page)).toHaveAttribute("data-sidebar", expected.sidebar);
  await expect(shell(page)).toHaveAttribute("data-agent", expected.agent);
  await expect(shell(page)).toHaveAttribute("data-inspector", expected.inspector);
  if (expected.bin) await expect(shell(page)).toHaveAttribute("data-bin", expected.bin);
  await expect(shell(page)).toHaveAttribute("data-steps", expected.steps);
}

test.describe("新工作台布局矩阵", () => {
  for (const width of [1180, 1280, 1440, 1920, 2560]) {
    for (const scheme of ["light", "dark"] as const) {
      test.describe(`${width}x900 ${scheme}`, () => {
        test.use({ viewport: { width, height: 900 } });

        test("分镜 + Agent：让位顺序、舞台下限、无竖排断字、关键按钮可点中", { tag: TAGS }, async ({ page, api }) => {
          await open(page, api, "/app/studio/demo/episodes/1/shots?shot=E1S02&session=s-run", scheme);
          await expectYield(page, SHOTS_YIELD[width]);
          await expect(page.getByTestId("studio-agent")).toBeVisible();
          await expectShellInvariants(page);
          await expectHittable(page, page.getByRole("button", { name: "关闭 Agent 面板" }));
          // 检查器标题完整显示镜号，时长、模型与生成按钮固定在底部可点中
          const id = page.getByTestId("shot-inspector-id");
          await expect(id).toHaveText("E1S02");
          expect(await id.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
          await expect(page.getByTestId("shot-inspector-footer")).toBeInViewport({ ratio: 1 });
          await expectHittable(page, page.getByTestId("shot-inspector-footer").getByRole("button", { name: /生成分镜图/ }));

          // 真实鼠标切到资产阶段：资产未选中时没有检查器，舞台变宽
          const assetsTab = page.getByRole("navigation", { name: "阶段" }).getByRole("button", { name: "资产" });
          const point = await expectHittable(page, assetsTab);
          await page.mouse.click(point.x, point.y);
          await expect(page).toHaveURL(/\/episodes\/1\/assets\?session=s-run$/);
          await expect(shell(page)).toHaveAttribute("data-inspector", "off");
        });

        test("剪辑 + Agent：素材库让位与 1280 断点下的推开式抽屉", { tag: TAGS }, async ({ page, api }) => {
          await open(page, api, "/app/studio/demo/episodes/1/edit?session=s-run", scheme);
          const expected = EDIT_YIELD[width];
          await expectYield(page, expected);
          await expectShellInvariants(page);
          if (expected.inspector !== "drawer") {
            await expect(page.getByRole("button", { name: "打开检查器" })).toHaveCount(0);
            return;
          }
          // 推开式抽屉：打开后检查器占列，侧栏、Agent 让到收窄形态，素材库暂收，舞台仍不低于下限
          const toggle = page.getByRole("button", { name: "打开检查器" });
          const point = await expectHittable(page, toggle);
          await page.mouse.click(point.x, point.y);
          await expect(shell(page)).toHaveAttribute("data-inspector-docked", "true");
          await expect(shell(page)).toHaveAttribute("data-bin", "hidden");
          await expect(page.getByTestId("studio-inspector")).toBeVisible();
          await expectShellInvariants(page);
          await expectHittable(page, page.getByRole("button", { name: "关闭检查器" }));
          await page.keyboard.press("Escape");
          await expect(shell(page)).toHaveAttribute("data-inspector-docked", "false");
          await expect(page.getByTestId("studio-inspector")).toHaveCount(0);
        });
      });
    }
  }
});

test.describe("新工作台 1180 断点", () => {
  test.use({ viewport: { width: 1179, height: 800 } });

  test("小于 1180 时检查器与 Agent 都改为抽屉，覆盖舞台而不占列", { tag: TAGS }, async ({ page, api }) => {
    await open(page, api, "/app/studio/demo/episodes/1/shots?session=s-run", "dark");
    await expect(shell(page)).toHaveAttribute("data-layout-mode", "drawers");
    await expect(shell(page)).toHaveAttribute("data-agent", "drawer");
    await expect(shell(page)).toHaveAttribute("data-inspector", "drawer");
    await expect(page.getByTestId("studio-agent")).toHaveAttribute("data-overlay", "true");
    // Agent 与检查器都不占列：舞台 = 视口 − 侧栏 − 三个间隔
    const stageWidth = (await box(stage(page))).width;
    const sidebarWidth = (await box(page.getByTestId("studio-sidebar"))).width;
    expect(Math.abs(stageWidth - (viewport(page).width - sidebarWidth - 3 * 8))).toBeLessThanOrEqual(1);

    await page.getByRole("button", { name: "关闭 Agent 面板" }).click();
    await expect(page).toHaveURL(/\/episodes\/1\/shots$/);
    await expect(page.getByRole("button", { name: /^补齐第 1 集分镜图/ })).toBeFocused();

    const toggle = page.getByRole("button", { name: "打开检查器" });
    const point = await expectHittable(page, toggle);
    await page.mouse.click(point.x, point.y);
    const inspector = page.getByTestId("studio-inspector");
    await expect(inspector).toHaveAttribute("data-overlay", "true");
    await expectHittable(page, page.getByRole("button", { name: "关闭检查器" }));
    expect((await box(stage(page))).width).toBe(stageWidth);
    await expectReachableLayout(page);
  });
});

test.describe("新工作台切集", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("项目设置深链可返回工作台，切换会话不沿用上个会话的审批", { tag: TAGS }, async ({ page, api }) => {
    await open(page, api, "/app/studio/demo/settings?tab=style", "light");
    await page.getByRole("button", { name: "返回工作台" }).click();
    await expect(page).toHaveURL(/\/episodes\/1\/script$/);
    await page.goto("/app/studio/demo/episodes/14/shots?session=s-run&approval=a1");
    await page.getByRole("button", { name: /^拆分第 2 集/ }).click();
    await expect(page).toHaveURL(/\/episodes\/14\/shots\?session=s-err$/);
    await page.setViewportSize({ width: 1180, height: 480 });
    await expect(page.getByRole("button", { name: /^第 14 集/ })).toBeInViewport({ ratio: 1 });
  });

  test("冷开与切集都只加载本集投影，不读取其他集脚本或全项目详情", { tag: TAGS }, async ({ page, api }) => {
    const requests: string[] = [];
    page.on("request", (request) => {
      const url = new URL(request.url());
      if (url.pathname.startsWith("/api/v1/projects/demo")) requests.push(`${url.pathname}${url.search}`);
    });
    await open(page, api, "/app/studio/demo/episodes/3/shots", "light");
    await expect(page.getByRole("button", { name: "E3S01", exact: true })).toBeVisible();
    const scripts = (list: string[]) => list.filter((path) => path.includes("/scripts/"));
    expect(scripts(requests).every((path) => path.endsWith("/scripts/episode_3.json"))).toBe(true);
    expect(requests).not.toContain("/api/v1/projects/demo");
    expect(requests).not.toContain("/api/v1/projects/demo/cost-estimate");

    // 侧栏自动把当前集滚到可见区域
    await expect(page.getByRole("button", { name: /^第 3 集/ })).toBeInViewport();

    requests.length = 0;
    await page.getByRole("button", { name: /^第 12 集/ }).click();
    await expect(page).toHaveURL(/\/episodes\/12\/shots$/);
    await expect(page.getByRole("button", { name: "E12S01", exact: true })).toBeVisible();
    expect(scripts(requests)).toEqual(["/api/v1/projects/demo/scripts/episode_12.json"]);
    expect(requests.filter((path) => !path.startsWith("/api/v1/projects/demo/scripts/"))).toEqual(
      requests.filter((path) => path === "/api/v1/projects/demo/workspace?episodes=12"),
    );
  });

  test("首次进入项目落到首集，再次进入回到最近一集的脚本，后退回到进入前的位置", { tag: TAGS }, async ({ page, api }) => {
    await open(page, api, "/app/studio/demo", "light");
    await expect(page).toHaveURL(/\/app\/studio\/demo\/episodes\/1\/script$/);
    await expect(page.getByTestId("studio-episode-list").getByRole("button", { name: /^第 1 集/ })).toHaveAttribute("aria-current", "true");
    await page.goto("/app/studio/demo/episodes/3/shots");
    await expect(page.getByRole("button", { name: "E3S01", exact: true })).toBeVisible();
    await page.goto("/app/studio/demo");
    await expect(page).toHaveURL(/\/app\/studio\/demo\/episodes\/3\/script$/);
    await expect(page.getByTestId("studio-episode-list").getByRole("button", { name: /^第 3 集/ })).toHaveAttribute("aria-current", "true");
    await page.goBack();
    await expect(page).toHaveURL(/\/app\/studio\/demo\/episodes\/3\/shots$/);
  });
});

test("下一步和剪辑缺口按稳定对象定位，返回恢复分集、选中、筛选和会话", { tag: TAGS }, async ({ page, api }) => {
  const origin = "/app/studio/demo/episodes/1/edit?tl=main&clip=c1&session=s-run";
  await open(page, api, origin, "light");
  const filter = page.getByTestId("studio-gap-filter");
  await filter.fill("05");
  for (const entry of ["next", "canvas"]) {
    if (entry === "next") {
      await page.getByTestId("studio-next-step").click();
      await page.getByRole("button", { name: /编写脚本/ }).click();
      await expect(page).toHaveURL(/episodes\/2\/script\?session=s-run$/);
    } else {
      await stage(page).getByRole("button", { name: /补充视频/ }).click();
      await expect(page).toHaveURL(/episodes\/1\/shots\?shot=E1S05&session=s-run$/);
      await expect(stage(page).getByRole("button", { name: "E1S05", exact: true })).toHaveAttribute("aria-pressed", "true");
    }
    await page.getByRole("button", { name: "返回原处" }).click();
    await expect(page).toHaveURL((url) => url.pathname + url.search === origin);
    await expect(filter).toHaveValue("05");
  }
});

test.describe("分镜浏览与批量交接", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("全集网格点「选择」才多选，批量按估算列出跳过原因，交给 Agent 只写草稿；筛选掉当前镜头时检查器只读", { tag: TAGS }, async ({ page, api }) => {
    const writes: string[] = [];
    page.on("request", (request) => {
      // 估算与时长测算是只读查询；其余非 GET 都算写入或发送。
      if (request.method() !== "GET" && !/\/(generation\/estimate|script-timing)$/.test(request.url())) writes.push(`${request.method()} ${new URL(request.url()).pathname}`);
    });
    await open(page, api, "/app/studio/demo/episodes/1/shots?shot=E1S05", "light");
    const footer = page.getByTestId("shot-inspector-footer");
    await expect(footer.getByRole("button", { name: /生成分镜图/ })).toContainText("0.20");

    await page.keyboard.press("Alt+KeyG");
    const grid = page.getByTestId("shot-grid");
    await expect(grid.getByRole("heading", { name: /全集/ })).toBeFocused();
    // 未进入选择时点格子只是选中并收起网格
    await expect(grid.getByRole("checkbox")).toHaveCount(0);
    await grid.getByRole("button", { name: "选择", exact: true }).click();
    for (const id of ["E1S01", "E1S02"]) {
      const box = grid.getByRole("checkbox", { name: id, exact: true });
      const point = await expectHittable(page, box);
      await page.mouse.click(point.x, point.y);
      await expect(box).toHaveAttribute("aria-checked", "true");
    }
    await expect(footer.getByRole("heading", { name: "仅操作此镜" })).toBeVisible();
    // 普通字符不能清空勾选。
    await page.keyboard.press("g");
    const batch = page.getByTestId("shot-batch");
    await expect(page.getByTestId("shot-batch-summary")).toHaveText("已选 2 · 新生成 1 · 重新生成 0 · 跳过 1");
    await expect(batch.getByRole("button", { name: /生成 1 镜/ })).toContainText("0.20");

    await batch.getByRole("button", { name: "交给 Agent" }).click();
    await expect(page).toHaveURL(/session=new/);
    const input = page.getByTestId("studio-agent").getByRole("combobox", { name: "Agent 输入" });
    await expect(input).toHaveValue(/可执行：E1S01\n以下镜头已跳过：\n- E1S02：生成中\n跳过项仅诊断，未经确认不生成。$/);
    expect(writes).toEqual([]);

    // Esc 先退出选择，再关网格
    await page.keyboard.press("Escape");
    await expect(grid.getByRole("checkbox")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(grid).toHaveCount(0);

    const strip = page.getByRole("region", { name: "胶片条" });
    await expect(strip.getByRole("button", { name: /调整 E1S01 的顺序/ })).toBeVisible();
    await page.getByTestId("shot-filter-query").fill("第 1 镜");
    await expect(page.getByTestId("shot-filtered-out")).toBeVisible();
    await expect(page.getByTestId("studio-inspector").getByRole("textbox").first()).toBeDisabled();
    await expect(strip.getByRole("button", { name: /的顺序/ })).toHaveCount(0);
    await page.getByRole("button", { name: "定位首个结果" }).click();
    await expect(page).toHaveURL(/shot=E1S01/);
    await expect(page.getByTestId("shot-filtered-out")).toHaveCount(0);
  });
});

test.describe("Agent 面板", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("面板关闭时侧栏读出待确认，点会话行展开面板，关闭后焦点回到原行", { tag: TAGS }, async ({ page, api }) => {
    await open(page, api, "/app/studio/demo/episodes/1/shots", "light", {
      [`GET ${SESSIONS_PATH}`]: { status: 200, body: { sessions: SESSIONS.map((s) => (s.id === "s-run" ? { ...s, attention: "approval" } : s)) } },
    });
    const row = page.getByRole("button", { name: /^补齐第 1 集分镜图/ });
    await expect(row).toHaveAttribute("data-session-state", "attention");
    await expect(row).toContainText("等你确认");

    const point = await expectHittable(page, row);
    await page.mouse.click(point.x, point.y);
    await expect(page).toHaveURL(/\/episodes\/1\/shots\?session=s-run$/);
    const panel = page.getByTestId("studio-agent");
    await expect(panel.getByRole("heading", { name: SESSIONS[0].title })).toBeFocused();
    await expect(panel.getByTestId("agent-plan")).toHaveCount(1);

    await page.keyboard.press("Tab");
    await panel.getByRole("button", { name: "关闭 Agent 面板" }).click();
    await expect(page).toHaveURL(/\/episodes\/1\/shots$/);
    await expect(row).toBeFocused();
  });

  test("审批深链定位并聚焦父会话的审批卡，与付费按钮共用估算，删除的对象不能定位", { tag: TAGS }, async ({ page, api }) => {
    const estimates: unknown[] = [];
    page.on("request", (request) => {
      if (request.url().endsWith("/generation/estimate")) estimates.push(request.postDataJSON());
    });
    await open(page, api, "/app/studio/demo/episodes/1/shots?session=s-run&approval=a1", "light", {
      ...sessionApi("s-run", runEntries(), APPROVAL),
      "POST /api/v1/projects/demo/generation/estimate": {
        status: 200,
        body: { targets: [{ unit_id: "E1S03" }], skipped: [{ unit_id: "E1S09", reason: "shot_not_found" }], estimated_cost: null, unpriced_count: 1 },
      },
    });
    const card = page.getByRole("region", { name: "待审批操作" });
    await expect(card).toBeFocused();
    await expect(card).toHaveAttribute("data-located", "true");
    await expect(card.getByTestId("agent-approval-estimate")).toContainText("价格未知");
    expect(estimates).toEqual([APPROVAL.estimate_request]);
    await expect(card.getByRole("button", { name: /E1S09/ })).toHaveCount(0);
    await expect(card.getByText("E1S09")).toBeVisible();

    await card.getByRole("button", { name: "在画布中定位 E1S03" }).click();
    await expect(page).toHaveURL(/\/episodes\/1\/shots\?shot=E1S03&session=s-run/);
    await expect(stage(page).getByRole("button", { name: "E1S03", exact: true })).toHaveAttribute("aria-pressed", "true");
  });

  test("草稿首次输入冻结引用，换选中镜头后提示并可改绑；子会话只读进出不丢草稿", { tag: TAGS }, async ({ page, api }) => {
    await open(page, api, "/app/studio/demo/episodes/1/shots?shot=E1S01&session=s-run", "dark");
    const panel = page.getByTestId("studio-agent");
    const input = panel.getByRole("combobox", { name: "Agent 输入" });
    const ref = panel.getByTestId("studio-agent-draft-ref");
    await expect(ref).toContainText("第 1 集 · 镜头 E1S01");
    await input.click();
    await page.keyboard.type("这一镜改成黄昏");

    await stage(page).getByRole("button", { name: "E1S02", exact: true }).click();
    await expect(page).toHaveURL(/shot=E1S02/);
    await expect(ref).toContainText("仍发给 第 1 集 · 镜头 E1S01");
    await ref.getByRole("button", { name: "改为当前 第 1 集 · 镜头 E1S02" }).click();
    await expect(ref).toHaveText(/第 1 集 · 镜头 E1S02/);
    await expect(ref).not.toContainText("仍发给");

    await panel.getByRole("navigation", { name: "子 Agent" }).getByRole("button", { name: "核对第 1 集人物造型" }).click();
    await expect(panel.getByTestId("studio-agent-subagent")).toContainText("E1S03 的袖口颜色与设定图不一致。");
    await expect(input).toBeHidden();
    await page.keyboard.press("Escape");
    await expect(panel.getByTestId("studio-agent-subagent")).toHaveCount(0);
    await expect(input).toHaveValue("这一镜改成黄昏");
    await expect(page).toHaveURL(/session=s-run/);
  });
});
