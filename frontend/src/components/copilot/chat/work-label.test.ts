import { describe, expect, it } from "vitest";
import i18n from "@/i18n";
import type { ContentBlock } from "@/types";
import { extractToolItemIds, segmentWorkBlocks, toolLabel, type EpisodeRefs } from "./work-label";

const t = i18n.t.bind(i18n);

const EPISODES: EpisodeRefs = [
  { episode: 7, title: "", script_file: "scripts/episode_7.json" },
  { episode: 3, title: "雨夜", script_file: "scripts/episode_3.json" },
];

const SCRIPTS = {
  "episode_3.json": {
    episode: 3,
    segments: [{ segment_id: "E3S04" }, { segment_id: "E3S01" }, { segment_id: "E3S02" }, { segment_id: "E3S03" }],
  },
};

const label = (name: string, input?: Record<string, unknown>) => toolLabel(name, input, t, EPISODES, SCRIPTS);

describe("toolLabel", () => {
  it("names ArcReel tools in the UI language and refers to episodes by name, not by id", () => {
    expect(label("mcp__arcreel__generate_script_plan", { episode_id: 7 })).toMatchObject({
      name: "生成脚本规划",
      summary: "第 1 集",
    });
    expect(label("mcp__arcreel__get_episode_script", { script: "episode_3.json" }).summary).toBe("雨夜");
  });

  it("summarizes script plan edits by episode and operation count", () => {
    expect(label("mcp__arcreel__patch_script_plan", {
      episode_id: 3,
      operations: [{ op: "set_title" }, { op: "remove" }],
    })).toMatchObject({ name: "编辑脚本规划", summary: "雨夜 · 2 处修改" });
  });

  it("writes the episode once for item ids of the same episode and lists at most three", () => {
    expect(
      label("mcp__arcreel__generate_storyboards", { script: "episode_3.json", segment_ids: ["E3S01", "E3S02"] }).summary,
    ).toBe("雨夜 · 2、3");
    expect(label("mcp__arcreel__inspect_video_units", { unit_ids: ["E3S01", "E3S02", "E3S03", "E3S04"] }).summary).toBe(
      "雨夜 · 2、3、4 等 4 个",
    );
  });

  it("summarizes inspected images by type, then storyboards by position or assets by name", () => {
    expect(
      label("mcp__arcreel__inspect_images", { resource_type: "storyboard", ids: ["E3S04", "E3S01"], version: 2 }).summary,
    ).toBe("分镜图 · 雨夜 · 1、2 · 第 2 版");
    expect(label("mcp__arcreel__inspect_images", { resource_type: "character", ids: ["阿岚"] })).toMatchObject({
      name: "查看图片",
      summary: "角色 · 阿岚",
    });
  });

  it("says an item is deleted once it is no longer in the script", () => {
    expect(
      label("mcp__arcreel__generate_storyboards", { script: "episode_3.json", segment_ids: ["E3S09"] }).summary,
    ).toBe("雨夜 · 已删除");
  });

  it("keeps opaque ids such as timeline ids out of the summary", () => {
    expect(label("mcp__arcreel__get_timeline", { view: "detail", timeline: "tl-3f9a0c21" }).summary).toBe("详情");
    expect(label("mcp__arcreel__edit_timeline", { timeline: "tl-3f9a0c21", summary: "把推门镜头提前" }).summary).toBe(
      "把推门镜头提前",
    );
    expect(label("mcp__arcreel__retry_task_download", { task_id: "task-opaque-123" }).summary).toBe("");
  });

  it("localizes closed enum summary arguments instead of exposing raw identifiers", () => {
    expect(label("mcp__arcreel__get_model_capabilities", { media_type: "video" }).summary).toBe("视频");
    expect(label("mcp__arcreel__list_project_files", { scope: "source" }).summary).toBe("源文件");
    expect(label("mcp__arcreel__query_provider_assets", { view: "library", account_id: 1 }).summary).toBe("素材列表");
    expect(
      label("mcp__arcreel__manage_timeline", { action: "restore_revision", timeline: "tl-1", revision: 2 }).summary,
    ).toBe("回滚修订 · 修订 2");
  });

  it.each([
    ["pending", "待处理"],
    ["in_progress", "进行中"],
    ["completed", "已完成"],
    ["deleted", "已删除"],
    ["custom", "custom"],
    ["toString", "toString"],
  ])("renders TaskUpdate status %s", (status, expected) => {
    expect(label("TaskUpdate", { status }).summary).toBe(expected);
  });

  it("names built-in tools and falls back to truncated parameters for unknown tools", () => {
    expect(label("Read", { file_path: "/data/projects/demo/scripts/episode_3.json" })).toMatchObject({
      name: "读取文件",
      summary: "scripts/episode_3.json",
    });
    expect(
      label("TaskCreate", {
        subject: "生成第 1 集分镜图",
        description: "为雨夜场景生成 4 张分镜图",
        activeForm: "正在生成第 1 集分镜图",
      }),
    ).toMatchObject({
      name: "创建任务",
      summary: "生成第 1 集分镜图",
    });
    expect(
      label("TaskUpdate", { taskId: "3", subject: "核对角色图", status: "completed" }),
    ).toMatchObject({
      name: "更新任务",
      summary: "核对角色图 · 已完成 · #3",
    });
    expect(label("TaskGet", { taskId: "3" })).toMatchObject({
      name: "查看任务",
      summary: "#3",
    });
    expect(label("TaskList", {})).toMatchObject({
      name: "查看任务列表",
      summary: "",
    });
    const unknown = label("NotebookEdit", { notebook_path: "x".repeat(200) });
    expect(unknown.name).toBe("NotebookEdit");
    expect(unknown.summary.endsWith("…")).toBe(true);
    expect(unknown.summary.length).toBeLessThan(200);
  });

  it("resolves cross-episode and legacy bare item ids via locations without loaded scripts", () => {
    const locations = new Map([
      ["E3S01", { episode: 3, item_id: "E3S01", position: 2, status: "found" as const }],
      ["S01", { episode: 7, item_id: "S01", position: 1, status: "found" as const }],
    ]);
    expect(
      extractToolItemIds("mcp__arcreel__generate_storyboards", { segment_ids: ["E3S01", "S01"] }),
    ).toEqual(["E3S01", "S01"]);
    expect(
      toolLabel("mcp__arcreel__generate_storyboards", { segment_ids: ["E3S01"] }, t, EPISODES, {}, locations).summary,
    ).toBe("雨夜 · 2");
    expect(
      toolLabel("mcp__arcreel__generate_storyboards", { segment_ids: ["S01"] }, t, EPISODES, {}, locations).summary,
    ).toBe("第 1 集 · 1");
  });
});

describe("segmentWorkBlocks", () => {
  it("groups consecutive work blocks and keeps prose as separate segments", () => {
    const blocks: ContentBlock[] = [
      { type: "thinking", thinking: "先读剧本" },
      { type: "tool_use", id: "a", name: "Read" },
      { type: "text", text: "读完了" },
      { type: "tool_use", id: "b", name: "Bash" },
    ];
    expect(segmentWorkBlocks(blocks).map((segment) => [segment.work, segment.items.map((item) => item.index)])).toEqual([
      [true, [0, 1]],
      [false, [2]],
      [true, [3]],
    ]);
  });
});
