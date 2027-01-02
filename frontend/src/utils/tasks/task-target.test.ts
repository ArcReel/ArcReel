import { describe, expect, it } from "vitest";
import type { TFunction } from "i18next";
import i18n from "@/i18n";
import type { ProjectData, TaskItem } from "@/types";
import { buildTaskTarget, describeTaskFailure } from "@/utils/tasks/task-target";

function makeTask(overrides: Partial<TaskItem>): TaskItem {
  return {
    task_id: "t1",
    project_name: "demo",
    task_type: "storyboard",
    media_type: "image",
    resource_id: "E1S01",
    resource_type: null,
    script_file: "ep1.json",
    payload: {},
    status: "failed",
    result: null,
    error_message: "boom",
    cancelled_by: null,
    provider_id: null,
    provider_job_id: null,
    source: "webui",
    queued_at: "",
    started_at: null,
    finished_at: null,
    updated_at: "",
    ...overrides,
  };
}

const projectData = {
  episodes: [
    { episode: 1, title: "E1", script_file: "scripts/ep1.json" },
    { episode: 2, title: "E2", script_file: "scripts/ep2.json" },
  ],
} as unknown as ProjectData;

const t = ((key: string, params?: Record<string, string | number | undefined>) =>
  key === "common:episode_unlisted_name" ? "未命名集" : `${key}|${params?.id ?? params?.unitId ?? params?.episode ?? ""}|${params?.reason ?? ""}`) as unknown as TFunction;

const SCRIPTS = {
  "ep1.json": { episode: 1, segments: [{ segment_id: "E1S02" }, { segment_id: "E1S01" }] },
  "ep1_reference.json": { episode: 1, video_units: [{ unit_id: "E1U3" }, { unit_id: "E1U1" }] },
};

const describeFailure = (tf: TFunction, task: TaskItem, data: ProjectData | null = null) =>
  describeTaskFailure(tf, task, data, SCRIPTS);

describe("buildTaskTarget", () => {
  it.each(["scene_derivative", "image_edit"])("opens the scene variant for %s", task_type => {
    const task = makeTask({ task_type, resource_type: "scene_derivative", resource_id: "客厅/夜景" });
    expect(buildTaskTarget(task, null)).toEqual({ kind: "asset", asset_type: "scene", asset_id: "客厅/夜景" });
  });

  it.each(["character", "scene", "prop", "product"])("keeps the %s identity for generation and edits", (type) => {
    for (const task_type of [type, "image_edit"]) {
      const task = makeTask({ task_type, resource_type: type, resource_id: "Hero" });
      expect(buildTaskTarget(task, null)).toEqual({ kind: "asset", asset_type: type, asset_id: "Hero" });
    }
  });

  it("prefers the task's original episode and shot even when the file binding has changed", () => {
    const task = makeTask({ task_type: "reference_video", episode: 3, item_id: "E3U7", position: 2 });
    expect(buildTaskTarget(task, projectData)).toEqual({ kind: "shot", episode_id: 3, shot_id: "E3U7" });
  });

  it("resolves legacy file bindings without guessing a missing episode", () => {
    const task = makeTask({ task_type: "image_edit", resource_type: "storyboard", script_file: "scripts/ep1.json" });
    expect(buildTaskTarget(task, projectData)).toEqual({ kind: "shot", episode_id: 1, shot_id: "E1S01" });
    expect(buildTaskTarget(task, null)).toBeNull();
    expect(buildTaskTarget(makeTask({ task_type: "grid" }), projectData)).toEqual({ kind: "episode", episode_id: 1 });
  });
});

describe("describeTaskFailure", () => {

  it("renders the provider reason after the per-type text with the real i18n bundle", async () => {
    await i18n.loadNamespaces("dashboard");
    const realT = i18n.getFixedT("zh", "dashboard");
    const text = describeFailure(
      realT,
      makeTask({
        task_type: "storyboard",
        resource_id: "E1S01",
        error_message: "上游返回 {{reason}}",
        error_code: "provider_rejected",
        error_params: { provider_reason: "InvalidParameter" },
      }),
    );
    expect(text).toBe('分镜「未命名集 · 2」生成失败：上游返回 {{reason}}（供应商拒因：InvalidParameter）');
  });

  it("says the item is deleted once it has left the script", async () => {
    await i18n.loadNamespaces("dashboard");
    const realT = i18n.getFixedT("zh", "dashboard");
    expect(describeFailure(realT, makeTask({ task_type: "storyboard", resource_id: "E1S09" }))).toBe(
      "分镜「未命名集 · 已删除」生成失败：boom",
    );
  });

  it("truncates on code points so a surrogate pair is never split", () => {
    const text = describeFailure(
      t,
      makeTask({
        task_type: "storyboard",
        resource_id: "E1S01",
        error_code: "provider_rejected",
        error_params: { provider_reason: "\ud83d\ude80".repeat(200) },
      }),
    );
    expect(text).toBe(
      `storyboard_task_failed|未命名集 · 2|boomtask_failed_provider_reason_suffix||${"\ud83d\ude80".repeat(120)}\u2026`,
    );
  });
});
