// FROZEN (B-line retirement): bound to legacy workbench layout/DOM (@workbench-frozen).
// Keep passing until B-line replaces this surface; do not add new coverage here.
import type { Page } from "@playwright/test";
import { FROZEN_WORKBENCH_TAG } from "../support/region-triage.ts";
import { defineRegionScenarios } from "../support/scenarios.ts";
import { RECORDED_ACCESS_TOKEN } from "../support/recorded.ts";
import { expect, test, type ApiOverrides } from "../support/test.ts";
import { idleSessionApi } from "../support/assistant-session.ts";
import { recordedDemoScript, workspaceOverride } from "../support/workspace-override.ts";

const EPISODE_PATH = "/app/projects/demo/episodes/1";
const SESSION_ID = "session-work-rows";
const SESSIONS_PATH = "/api/v1/projects/demo/assistant/sessions";
const PANEL_WIDTH_KEY = "arcreel_assistant_panel_width";

const LONG_COMMAND =
  "ffprobe -v error -select_streams v:0 -show_entries stream=width,height,duration,r_frame_rate -of json videos/E1S01_v3.mp4 videos/E1S02_v2.mp4 videos/E1S03_v1.mp4";
const LONG_RESULT = Array.from(
  { length: 40 },
  (_, i) => `E1S${String(i + 1).padStart(2, "0")}  1080x1920  duration=${(4 + (i % 5) * 0.5).toFixed(1)}s  r_frame_rate=24/1  codec=h264  bitrate=8.2Mb/s`,
).join("\n");
const LONG_ERROR = `PermissionError: 文件围栏拒绝读取项目目录之外的路径 /data/projects/other-project/scripts/episode_1.json。${"只能读取当前项目 demo 下的业务文件，越界路径不会被读取。".repeat(6)}`;

interface Entry {
  seq: number;
  type: "user" | "assistant" | "tool_result" | "system";
  uuid: string;
  timestamp: string;
  [key: string]: unknown;
}

function buildEntries(): Entry[] {
  const entries: Entry[] = [];
  const push = (entry: Omit<Entry, "seq" | "uuid" | "timestamp">) => {
    const seq = entries.length;
    entries.push({
      seq,
      uuid: `entry-${seq}`,
      timestamp: new Date(Date.parse("2026-01-01T06:00:00.000Z") + seq * 30_000).toISOString(),
      ...entry,
    } as Entry);
  };
  const toolUse = (id: string, name: string, input: Record<string, unknown>, parent?: string) =>
    push({
      type: "assistant",
      message_id: `m-${id}`,
      content: [{ type: "tool_use", id, name, input }],
      ...(parent ? { parent_tool_use_id: parent } : {}),
    });
  const toolResult = (id: string, content: string, isError = false, parent?: string) =>
    push({
      type: "tool_result",
      tool_use_id: id,
      content,
      is_error: isError,
      ...(parent ? { parent_tool_use_id: parent } : {}),
    });

  push({ type: "user", content: [{ type: "text", text: "生成第 1 集缺的分镜图，再检查一下已有视频的规格。" }] });
  push({
    type: "assistant",
    message_id: "m-think",
    content: [{ type: "thinking", thinking: "先看待处理清单，确认缺哪些分镜图。", signature: "sig" }],
  });
  toolUse("items", "mcp__arcreel__get_pending_items", {});
  toolResult("items", JSON.stringify({ pending_items: segments.map(({ segment_id }) => ({
    stage: "shots", shot_number: segment_id, reason: "missing_storyboard", action: "add_storyboard",
    target: { kind: "shot", episode_id: 1, shot_id: segment_id, shot_number: segment_id },
  })) }));
  toolUse("boards", "mcp__arcreel__generate_storyboards", {
    script: "episode_1.json",
    segment_ids: ["E1S01", "E1S02", "E1S03", "E1S04", "E1S05", "E1S06"],
  });
  toolResult("boards", "{\"generation_batch\": {\"batch_id\": \"batch-7c1e\", \"queued\": 6}}");
  toolUse("probe", "Bash", { command: LONG_COMMAND });
  toolResult("probe", LONG_RESULT);
  toolUse("read-other", "Read", { file_path: "/data/projects/other-project/scripts/episode_1.json" });
  toolResult("read-other", LONG_ERROR, true);
  toolUse("skill", "Skill", { skill: "review-footage", args: "第 1 集全部视频单元" });
  toolResult("skill", "Launching skill: review-footage");

  toolUse("agent", "Agent", { subagent_type: "review-footage", description: "审阅第 1 集的视频单元", prompt: "逐个看联系表" });
  push({
    type: "user",
    parent_tool_use_id: "agent",
    content: [{ type: "text", text: "逐个看第 1 集视频单元的联系表，指出画面问题。" }],
  });
  toolUse("sub-inspect", "mcp__arcreel__inspect_video_units", { unit_ids: ["E1S01", "E1S02", "E1S03", "E1S04"] }, "agent");
  toolResult("sub-inspect", "{\"frames\": 32}", false, "agent");
  toolUse("sub-read", "mcp__arcreel__read_project_file", { path: "scripts/episode_1.json" }, "agent");
  toolResult("sub-read", "{\"segments\": []}", false, "agent");
  push({
    type: "assistant",
    message_id: "m-sub-text",
    parent_tool_use_id: "agent",
    content: [{ type: "text", text: "E1S03 的人物站位与 E1S02 相反，剪在一起会跳轴。" }],
  });
  toolResult(
    "agent",
    "审阅结论：\n\n- E1S03 与 E1S02 人物站位相反，建议重新生成 E1S03。\n- E1S05 的光线偏暖，与雨夜基调不一致。",
  );

  push({ type: "system", subtype: "task_started", task_id: "task-1", description: "批量生成分镜图" });
  push({
    type: "system",
    subtype: "task_notification",
    task_id: "task-1",
    task_status: "failed",
    description: "批量生成分镜图",
    summary: "图片供应商拒绝了 2 个请求，其余 4 张已生成",
  });

  toolUse("timeline", "mcp__arcreel__edit_timeline", {
    timeline: "tl-3f9a0c21",
    base_revision: 3,
    summary: "把 E1S03 换成重新生成的版本，压低开场原声",
    operations: [{ op: "set_volume", clip: "c1", volume: 0.4 }],
  });
  toolResult("timeline", "{\"revision\": 4}");
  push({
    type: "assistant",
    message_id: "m-reply",
    content: [{ type: "text", text: "分镜图已入队，审片发现 E1S03 需要重新生成，剪辑时间线也已经换上新版本。" }],
  });
  toolUse("pending", "mcp__arcreel__submit_video_generation", {
    script: "episode_1.json",
    target: { scope: "selected", ids: ["E1S03"] },
  });
  return entries;
}

const SESSION = {
  id: SESSION_ID,
  project_name: "demo",
  title: "第 1 集分镜与审片",
  status: "idle",
  created_at: "2026-01-01T06:00:00.000Z",
  updated_at: "2026-01-01T07:00:00.000Z",
};

const recordedScript = recordedDemoScript().script;

const segments = Array.from({ length: 6 }, (_, i) => ({
  segment_id: `E1S0${i + 1}`,
  episode: 1,
  duration_seconds: 6,
  segment_break: false,
  novel_text: `第 ${i + 1} 段原文。`,
  characters_in_segment: [],
  image_prompt: null,
  video_prompt: null,
}));

const API: ApiOverrides = {
  "GET /api/v1/projects/demo/events/stream": { status: 404, body: { detail: "页面级套件不回放事件流" } },
  ...workspaceOverride({}, { scripts: { "episode_1.json": { ...recordedScript, segments } } }),
  [`GET ${SESSIONS_PATH}`]: { status: 200, body: { sessions: [SESSION] } },
  [`GET ${SESSIONS_PATH}/${SESSION_ID}`]: { status: 200, body: { session: SESSION } },
  ...idleSessionApi(SESSIONS_PATH, SESSION_ID, buildEntries()),
};

const agentPanel = (page: Page) => page.getByRole("complementary", { name: "Agent 面板" });
const transcript = (page: Page) => page.getByRole("region", { name: "对话记录" });
const row = (page: Page, name: RegExp) => transcript(page).getByRole("button", { name });

async function rowsReady(page: Page) {
  await transcript(page).waitFor();
  await row(page, /生成视频/).waitFor();
  await page.waitForLoadState("networkidle");
}

async function withPanelWidth(page: Page, width: number) {
  await page.evaluate(([key, value]) => localStorage.setItem(key, value), [PANEL_WIDTH_KEY, String(width)]);
  await page.reload();
  await rowsReady(page);
  await expect.poll(async () => (await agentPanel(page).boundingBox())?.width).toBeCloseTo(width, 0);
}

async function expectNoInnerScroll(page: Page, rowName: RegExp) {
  const trigger = row(page, rowName);
  const panelId = await trigger.getAttribute("aria-controls");
  expect(panelId).toBeTruthy();
  const scrollers = await page.locator(`[id="${panelId}"]`).evaluate((panel) =>
    [panel, ...panel.querySelectorAll<HTMLElement>("*")].filter((el) => {
      const { overflowY } = getComputedStyle(el);
      return (overflowY === "auto" || overflowY === "scroll") && el.scrollHeight > el.clientHeight;
    }).length,
  );
  expect(scrollers).toBe(0);
}

defineRegionScenarios("Agent 工序行", [
  {
    name: "工序行默认收起：工具显示本地化名称与摘要，失败与运行中在收起状态即可辨认",
    a11y: true,
    path: EPISODE_PATH,
    api: API,
    ready: rowsReady,
    act: async (page) => {
      await expect(row(page, /读取文件.*失败/)).toHaveAttribute("aria-expanded", "false");
      await expect(row(page, /生成视频.*第一集 · 3.*运行中/)).toBeVisible();
      await expect(row(page, /修改剪辑时间线.*压低开场原声/)).toBeVisible();
      await expect(transcript(page).getByText(/mcp__arcreel__/)).toHaveCount(0);
    },
  },
  {
    name: "展开长结果：只显示前 10 行，「显示全部」后整段展开，不产生内层滚动",
    path: EPISODE_PATH,
    api: API,
    ready: rowsReady,
    act: async (page) => {
      const bash = row(page, /运行命令/);
      await bash.scrollIntoViewIfNeeded();
      await bash.click();
      await expect(transcript(page).getByText(/E1S10 {2}1080x1920/)).toBeVisible();
      await expect(transcript(page).getByText(/E1S40 {2}1080x1920/)).toHaveCount(0);
      await transcript(page).getByRole("button", { name: "显示全部" }).click();
      await expect(transcript(page).getByText(/E1S40 {2}1080x1920/)).toBeVisible();
      await expectNoInnerScroll(page, /运行命令/);

      const failed = row(page, /读取文件.*失败/);
      await failed.click();
      await expect(transcript(page).getByText(/PermissionError/)).toBeVisible();
      await expectNoInnerScroll(page, /读取文件/);
    },
  },
  {
    name: "面板最窄 320px，展开子智能体：子时间线的工序行与子智能体结论",
    path: EPISODE_PATH,
    api: API,
    ready: rowsReady,
    act: async (page) => {
      await withPanelWidth(page, 320);
      const subagent = row(page, /子智能体.*审阅第 1 集的视频单元/);
      await subagent.scrollIntoViewIfNeeded();
      await subagent.click();
      await expect(row(page, /查看视频单元画面.*第一集 · 1、2、3 等 4 个/)).toBeVisible();
      await expect(transcript(page).getByText("子智能体结论")).toBeVisible();
      await expect(transcript(page).getByText(/建议重新生成 E1S03/)).toBeVisible();
    },
  },
], { spec: "agent-work-rows.spec.ts" });

test("概览页旧聊天遇到冷索引，事件流重连后显示当前集内位置", { tag: FROZEN_WORKBENCH_TAG }, async ({ page, api }) => {
  api.override(API);
  await page.addInitScript((token) => localStorage.setItem("arcreel_auth_token", token), RECORDED_ACCESS_TOKEN);
  const scriptReads: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/projects/demo/scripts/")) scriptReads.push(request.url());
  });
  let ready = false;
  let connections = 0;
  let coldLookup = () => {};
  const lookedUp = new Promise<void>((resolve) => { coldLookup = resolve; });
  await page.route("**/projects/demo/item-locations", async (route) => {
    const { item_ids: ids } = route.request().postDataJSON() as { item_ids: string[] };
    const items = ids.map((id) => ({ item_id: id, episode: 1, position: ready ? 9 : null, status: ready ? "found" : "unloaded" }));
    await route.fulfill({ json: { items } });
    if (ids.includes("E1S03")) coldLookup();
  });
  await page.route("**/projects/demo/events/stream", async (route) => {
    connections += 1;
    if (connections > 2) return route.fulfill({ status: 404, json: {} });
    if (connections === 2) {
      await lookedUp;
      ready = true;
    }
    await route.fulfill({ contentType: "text/event-stream", body: 'retry: 100\nevent: snapshot\ndata: {"fingerprint":"same"}\n\n' });
  });
  await page.goto("/app/projects/demo");
  await expect(row(page, /生成视频.*第一集 · 9.*运行中/)).toBeVisible({ timeout: 15000 });
  expect(connections).toBeGreaterThanOrEqual(2);
  expect(scriptReads).toEqual([]);
});
