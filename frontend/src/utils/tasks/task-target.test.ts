import { describe, expect, it } from "vitest";
import type { TFunction } from "i18next";
import i18n from "@/i18n";
import type { ProjectData, TaskItem } from "@/types";
import { buildTaskFailureTarget, describeTaskFailure } from "@/utils/tasks/task-target";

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

const t = ((key: string, params?: Record<string, unknown>) =>
  key === "common:episode_unlisted_name" ? "未命名集" : `${key}|${params?.id ?? params?.unitId ?? params?.episode ?? ""}|${params?.reason ?? ""}`) as unknown as TFunction;

const SCRIPTS = {
  "ep1.json": { episode: 1, segments: [{ segment_id: "E1S02" }, { segment_id: "E1S01" }] },
  "ep1_reference.json": { episode: 1, video_units: [{ unit_id: "E1U3" }, { unit_id: "E1U1" }] },
};

const describeFailure = (tf: TFunction, task: TaskItem, data: ProjectData | null = null) =>
  describeTaskFailure(tf, task, data, SCRIPTS);

describe("buildTaskFailureTarget", () => {
  it("maps character/scene/prop to asset routes", () => {
    expect(buildTaskFailureTarget(makeTask({ task_type: "character", resource_id: "Hero" }), null)).toEqual({
      type: "character",
      id: "Hero",
      route: "/characters",
      highlight_style: "flash",
    });
    expect(buildTaskFailureTarget(makeTask({ task_type: "scene", resource_id: "Hall" }), null)?.route).toBe("/scenes");
    expect(buildTaskFailureTarget(makeTask({ task_type: "prop", resource_id: "Sword" }), null)?.route).toBe("/props");
  });

  it("maps storyboard/video to the episode segment via script_file", () => {
    const target = buildTaskFailureTarget(
      makeTask({ task_type: "video", resource_id: "E2S03", script_file: "ep2.json" }),
      projectData,
    );
    expect(target).toEqual({ type: "segment", id: "E2S03", route: "/episodes/2", highlight_style: "flash" });
  });

  it("normalizes scripts/ prefix on either side when matching episode", () => {
    const target = buildTaskFailureTarget(
      makeTask({ task_type: "storyboard", script_file: "scripts/ep1.json" }),
      projectData,
    );
    expect(target?.route).toBe("/episodes/1");
  });

  it("maps grid to the episode (navigate-only, no highlight)", () => {
    const target = buildTaskFailureTarget(
      makeTask({ task_type: "grid", resource_id: "grid-abc", script_file: "ep1.json" }),
      projectData,
    );
    expect(target).toEqual({ type: "grid", id: "grid-abc", route: "/episodes/1" });
  });

  it("maps reference_video to the episode reference unit", () => {
    const target = buildTaskFailureTarget(
      makeTask({ task_type: "reference_video", resource_id: "E1U1", script_file: "ep1.json" }),
      projectData,
    );
    expect(target).toEqual({ type: "reference_unit", id: "E1U1", route: "/episodes/1" });
  });

  it("returns null when the episode cannot be resolved from script_file", () => {
    expect(buildTaskFailureTarget(makeTask({ script_file: "unknown.json" }), projectData)).toBeNull();
    expect(buildTaskFailureTarget(makeTask({ script_file: null }), projectData)).toBeNull();
    expect(buildTaskFailureTarget(makeTask({ task_type: "storyboard" }), null)).toBeNull();
  });

  it("dispatches image_edit to the resource_type's own route", () => {
    expect(
      buildTaskFailureTarget(
        makeTask({ task_type: "image_edit", resource_type: "character", resource_id: "Hero" }),
        null,
      ),
    ).toEqual({ type: "character", id: "Hero", route: "/characters", highlight_style: "flash" });

    const storyboardTarget = buildTaskFailureTarget(
      makeTask({
        task_type: "image_edit",
        resource_type: "storyboard",
        resource_id: "E1S01",
        script_file: "ep1.json",
      }),
      projectData,
    );
    expect(storyboardTarget).toEqual({
      type: "segment",
      id: "E1S01",
      route: "/episodes/1",
      highlight_style: "flash",
    });
  });

  it("routes product tasks and product image edits to the products page", () => {
    const expected = { type: "product", id: "Bag", route: "/products", highlight_style: "flash" };
    expect(buildTaskFailureTarget(makeTask({ task_type: "product", resource_id: "Bag" }), null)).toEqual(
      expected,
    );
    expect(
      buildTaskFailureTarget(
        makeTask({ task_type: "image_edit", resource_type: "product", resource_id: "Bag" }),
        null,
      ),
    ).toEqual(expected);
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
