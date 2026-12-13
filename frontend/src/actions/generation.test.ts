import { seedTaskState, seedTasks } from "@/test/task-state";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import {
  defaultTaskStats,
  selectActiveResourceIds,
  selectHasActiveTaskForScriptFile,
  useTasksStore,
  type ResourceKind,
} from "@/stores/tasks-store";
import {
  enqueueAssetSheetBatch,
  enqueueCharacter,
  enqueueCharacterVoiceSample,
  enqueueEpisodeNarration,
  enqueueGrid,
  enqueueGridRegenerate,
  enqueueNarration,
  enqueueProduct,
  enqueuePromptAuthoring,
  enqueueProp,
  enqueueReferenceVideoBatch,
  enqueueScene,
  enqueueStoryboard,
  enqueueStoryboardBatch,
  enqueueVideo,
} from "@/actions/generation";
import { makeTask } from "@/test/factories";

const SINGLE_OK = { success: true, task_id: "t1", deduped: false, message: "ok" };

function occupied(projectName: string, resourceKind: ResourceKind, resourceId: string): boolean {
  const state = useTasksStore.getState();
  return selectActiveResourceIds(state, resourceKind, projectName).has(resourceId);
}

function scriptFileOccupied(projectName: string, taskType: string, scriptFile: string): boolean {
  const state = useTasksStore.getState();
  return selectHasActiveTaskForScriptFile(
    state,
    taskType,
    scriptFile,
    projectName,
  );
}

function markCounts(): { resource: number; scriptFile: number } {
  const s = useTasksStore.getState();
  const marks = [...s.optimisticMarks.values()];
  return {
    resource: marks.filter((mark) => mark.target.kind === "resource").length,
    scriptFile: marks.filter((mark) => mark.target.kind === "script").length,
  };
}

beforeEach(() => {
  seedTaskState({
    tasks: [],
    optimisticMarks: new Map(),
  });
  useAppStore.setState({ toast: null });
});

describe("enqueueStoryboard", () => {

  it("请求发出前就完成打标，往返窗口内资源即被判为占用", async () => {
    let release: (v: typeof SINGLE_OK) => void = () => {};
    vi.spyOn(API, "generateStoryboard").mockReturnValue(
      new Promise<typeof SINGLE_OK>((resolve) => {
        release = resolve;
      }),
    );

    const pending = enqueueStoryboard("demo", "seg-1", "p", "episode_1.json");
    expect(occupied("demo", "storyboard", "seg-1")).toBe(true);

    release(SINGLE_OK);
    await pending;
    expect(occupied("demo", "storyboard", "seg-1")).toBe(true);
  });

  it("不同输入冲突时提示未提交，只等原任务结束再释放占用", async () => {
    const message = "已有其他任务，本次未提交。请等任务结束后再试。";
    const generate = vi.spyOn(API, "generateStoryboard").mockResolvedValue({
      success: false, task_id: null, deduped: false, receipt: "conflict", message,
      generation_batch: { members: [{
        receipt: "conflict",
        problem: {
          code: "generation_active_task_conflict", action: "wait_for_task",
          detail: message, params: { task_id: "original" },
        },
      }] },
    });

    await expect(enqueueStoryboard("demo", "seg-1", "新稿", "episode_1.json")).rejects.toThrow(message);

    expect(useAppStore.getState().toast).toBeNull();
    expect(occupied("demo", "storyboard", "seg-1")).toBe(true);
    seedTasks([makeTask({
      task_id: "original", project_name: "demo", task_type: "storyboard", resource_id: "seg-1", status: "succeeded",
    })]);
    expect(occupied("demo", "storyboard", "seg-1")).toBe(false);
    expect(generate).toHaveBeenCalledTimes(1);
  });

  it("API 失败时向上抛并回滚乐观标记，不弹 toast", async () => {
    vi.spyOn(API, "generateStoryboard").mockRejectedValue(new Error("boom"));

    await expect(enqueueStoryboard("demo", "seg-1", "p", "episode_1.json")).rejects.toThrow("boom");

    expect(occupied("demo", "storyboard", "seg-1")).toBe(false);
    expect(markCounts().resource).toBe(0);
    expect(useAppStore.getState().toast).toBeNull();
  });

  it("响应体形状意外时同样回滚，不留下永不清除的在途标记", async () => {
    vi.spyOn(API, "generateStoryboard").mockResolvedValue(
      undefined as unknown as Awaited<ReturnType<typeof API.generateStoryboard>>,
    );

    await expect(enqueueStoryboard("demo", "seg-1", "p", "episode_1.json")).rejects.toThrow();

    expect(occupied("demo", "storyboard", "seg-1")).toBe(false);
    expect(markCounts().resource).toBe(0);
  });
});

describe("单资源入队动作的乐观标记 kind / taskType", () => {
  it("video 只把提示词、剧本与时长交给 API", async () => {
    const generate = vi.spyOn(API, "generateVideo").mockResolvedValue(SINGLE_OK);

    await enqueueVideo("demo", "seg-1", "p", "episode_1.json", 8);

    expect(generate).toHaveBeenCalledWith("demo", "seg-1", "p", "episode_1.json", 8);
  });

  it.each([
    {
      label: "video",
      run: () => enqueueVideo("demo", "seg-1", "p", "episode_1.json", 4),
      method: "generateVideo" as const,
      kind: "video" as const,
      resourceId: "seg-1",
    },
    {
      label: "tts",
      run: () => enqueueNarration("demo", "seg-1", "episode_1.json"),
      method: "generateNarrationAudio" as const,
      kind: "tts" as const,
      resourceId: "seg-1",
    },
    {
      label: "character",
      run: () => enqueueCharacter("demo", "Hero"),
      method: "generateCharacter" as const,
      kind: "character" as const,
      resourceId: "Hero",
    },
    {
      label: "voice sample",
      run: () => enqueueCharacterVoiceSample("demo", "Hero", "试听", "Cherry"),
      method: "generateCharacterVoiceSample" as const,
      kind: "voice_sample" as const,
      resourceId: "Hero",
    },
    {
      label: "scene",
      run: () => enqueueScene("demo", "Temple"),
      method: "generateProjectScene" as const,
      kind: "scene" as const,
      resourceId: "Temple",
    },
    {
      label: "prop",
      run: () => enqueueProp("demo", "Sword"),
      method: "generateProjectProp" as const,
      kind: "prop" as const,
      resourceId: "Sword",
    },
    {
      label: "product",
      run: () => enqueueProduct("demo", "Phone"),
      method: "generateProjectProduct" as const,
      kind: "product" as const,
      resourceId: "Phone",
    },
  ])("$label：成功后按资源类型打标并归一化 task_id", async ({ run, method, kind, resourceId }) => {
    vi.spyOn(API, method).mockResolvedValue(SINGLE_OK);

    const res = await run();

    expect(occupied("demo", kind, resourceId)).toBe(true);
    expect(markCounts().resource).toBe(1);
    expect(res).toEqual({ taskIds: ["t1"], deduped: false });
  });

  it.each([
    { label: "video", run: () => enqueueVideo("demo", "seg-1", "p", "episode_1.json", 4), method: "generateVideo" as const },
    { label: "character", run: () => enqueueCharacter("demo", "Hero"), method: "generateCharacter" as const },
  ])("$label：请求失败时回滚，不留下占用", async ({ run, method }) => {
    vi.spyOn(API, method).mockRejectedValue(new Error("boom"));

    await expect(run()).rejects.toThrow("boom");

    expect(markCounts()).toEqual({ resource: 0, scriptFile: 0 });
  });
});

describe("enqueueEpisodeNarration", () => {

  it("每段的标记只等自己的任务行", async () => {
    vi.spyOn(API, "generateEpisodeNarrationAudio").mockResolvedValue({
      success: true,
      task_ids: ["t1", "t2"],
      task_ids_by_segment: { E1S01: "t1", E1S02: "t2" },
      deduped: false,
      message: "ok",
    });

    await enqueueEpisodeNarration("demo", "episode_1.json");

    seedTasks([makeTask({
      task_id: "t1",
      project_name: "demo",
      task_type: "tts",
      resource_id: "E1S01",
      status: "succeeded",
    })]);

    expect(occupied("demo", "tts", "E1S01")).toBe(false);
    expect(occupied("demo", "tts", "E1S02")).toBe(true);
  });
});

describe("enqueueGrid", () => {

  it("每张宫格的标记只等自己的任务行", async () => {
    vi.spyOn(API, "generateGrid").mockResolvedValue({
      success: true,
      grid_ids: ["g1", "g2"],
      task_ids: ["t1", "t2"],
      task_ids_by_grid: { g1: "t1", g2: "t2" },
      unsplit_grid_ids: [],
      deduped: false,
      message: "已入队 2 个多宫格分镜",
    });

    await enqueueGrid("demo", 1, "episode_1.json");

    seedTasks([makeTask({
      task_id: "t1",
      project_name: "demo",
      task_type: "grid",
      resource_id: "g1",
      status: "succeeded",
    })]);

    expect(occupied("demo", "grid", "g1")).toBe(false);
    expect(occupied("demo", "grid", "g2")).toBe(true);
  });

  it("task_ids 为空时回滚标记（无任务落库，标记会永久残留）", async () => {
    vi.spyOn(API, "generateGrid").mockResolvedValue({
      success: true,
      grid_ids: [],
      task_ids: [],
      task_ids_by_grid: {},
      unsplit_grid_ids: [],
      deduped: false,
      message: "无匹配分组",
    });

    await enqueueGrid("demo", 1, "episode_1.json", ["S9"]);

    expect(markCounts()).toEqual({ resource: 0, scriptFile: 0 });
    expect(scriptFileOccupied("demo", "grid", "episode_1.json")).toBe(false);
  });
});

describe("enqueueGridRegenerate", () => {

  it("未建任务时按成员原因报错，立即释放宫格和脚本占用", async () => {
    vi.spyOn(API, "regenerateGrid").mockResolvedValue({
      success: false, task_id: null, deduped: false, receipt: "failed",
      generation_batch: { members: [{
        receipt: "failed",
        problem: { code: "generation_enqueue_failed", action: "retry", detail: "无法入队", params: {} },
      }] },
    });

    await expect(enqueueGridRegenerate("demo", "grid-1", "episode_1.json")).rejects.toMatchObject({
      message: expect.stringMatching(/没能入队.*稍后重试/),
      detail: expect.objectContaining({ detail: "无法入队" }),
    });
    expect(markCounts()).toEqual({ resource: 0, scriptFile: 0 });
    expect(useAppStore.getState().toast).toBeNull();
  });

  it("请求失败时两个粒度的标记一起回滚", async () => {
    vi.spyOn(API, "regenerateGrid").mockRejectedValue(new Error("boom"));

    await expect(enqueueGridRegenerate("demo", "grid-1", "episode_1.json")).rejects.toThrow("boom");

    expect(markCounts()).toEqual({ resource: 0, scriptFile: 0 });
  });
});

describe("enqueuePromptAuthoring", () => {
  beforeEach(() => {
    useTasksStore.setState({ refreshScope: { projectName: "demo" } });
  });



  it("有成员结果不可用时继续等待其他成员，收尾后释放全部跟踪", async () => {
    const missingId = "t-missing";
    const noopId = "t-noop";
    vi.spyOn(API, "authorPrompts").mockResolvedValue({
      batch: {
        batch_id: "b1",
        members: [{ unit_id: "part-1", task_id: missingId }, { unit_id: "part-2", task_id: noopId }],
      },
    });
    vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
    vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
    vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: defaultTaskStats });
    vi.spyOn(API, "lookupTasks")
      .mockResolvedValueOnce({
        items: [makeTask({ task_id: noopId, project_name: "demo", status: "running" })],
        missing_ids: [missingId],
      })
      .mockResolvedValueOnce({
        items: [makeTask({
          task_id: noopId, project_name: "demo", status: "succeeded", result: { no_pending_authoring: true },
        })],
        missing_ids: [],
      });

    await enqueuePromptAuthoring("demo", 1, { entry_ids: null, rewrite: false });
    await useTasksStore.getState().refreshTasks();

    expect(useAppStore.getState().toast?.text).toBe(i18n.t("dashboard:prompt_authoring_queued"));
    expect(useTasksStore.getState().tracked.has(missingId)).toBe(false);
    expect(useTasksStore.getState().tracked.get(noopId)?.status).toBe("pending");

    await useTasksStore.getState().refreshTasks();

    expect(useAppStore.getState().toast?.text).toBe(i18n.t("dashboard:prompt_authoring_nothing_pending"));
    expect(useTasksStore.getState().tracked.has(noopId)).toBe(false);
  });
});

describe("enqueueReferenceVideoBatch", () => {
  const ADMISSION = {
    operation: "generate_reference_videos_batch",
    selection: "explicit",
    units: [],
    confirmation: null,
    skipped_unit_ids: [],
    enqueue_failures: [],
    deduped: false,
  };

  it("admitted 时每个单元的标记只等自己的任务行", async () => {
    vi.spyOn(API, "generateReferenceVideoBatch").mockResolvedValue({
      ...ADMISSION,
      decision: "admitted",
      task_ids: ["t1", "t2"],
      task_ids_by_unit: { E1U1: "t1", E1U2: "t2" },
    } as never);

    await enqueueReferenceVideoBatch("demo", 1, {
      unit_ids: ["E1U1", "E1U2"],
    });

    seedTasks([makeTask({
      task_id: "t1",
      project_name: "demo",
      task_type: "reference_video",
      resource_id: "E1U1",
      status: "succeeded",
    })]);

    expect(occupied("demo", "reference_video", "E1U1")).toBe(false);
    expect(occupied("demo", "reference_video", "E1U2")).toBe(true);
  });

  it("入队中断时只保留已建任务的占用标记并提示未创建的单元", async () => {
    vi.spyOn(API, "generateReferenceVideoBatch").mockResolvedValue({
      ...ADMISSION,
      decision: "admitted",
      task_ids: ["t1"],
      task_ids_by_unit: { E1U1: "t1" },
      enqueue_failures: [
        {
          unit_id: "E1U2",
          problem: { code: "generation_enqueue_interrupted", action: "retry", detail: "queue down" },
        },
      ],
    } as never);

    const res = await enqueueReferenceVideoBatch("demo", 1, {
      unit_ids: ["E1U1", "E1U2"],
    });

    expect(res.enqueue_failures).toHaveLength(1);
    expect(occupied("demo", "reference_video", "E1U1")).toBe(true);
    expect(occupied("demo", "reference_video", "E1U2")).toBe(false);
    expect(useAppStore.getState().toast?.text).toBe(
      i18n.t("dashboard:reference_batch_enqueue_interrupted", { count: 1 }),
    );
  });

  it.each(["confirmation_required", "blocked"] as const)(
    "%s 时回滚占用标记且不弹入队提示",
    async (decision) => {
      vi.spyOn(API, "generateReferenceVideoBatch").mockResolvedValue({
        ...ADMISSION,
        decision,
        task_ids: [],
      } as never);

      const res = await enqueueReferenceVideoBatch("demo", 1, {
          unit_ids: ["E1U1"],
      });

      expect(res.decision).toBe(decision);
      expect(occupied("demo", "reference_video", "E1U1")).toBe(false);
      expect(useAppStore.getState().toast).toBeNull();
    },
  );
});

describe("enqueueStoryboardBatch", () => {

  it("分镜视频整批准入未通过时不打标、不提示", async () => {
    vi.spyOn(API, "submitStoryboardBatch").mockResolvedValue({
      batch_id: null,
      task_ids_by_unit: {},
      skipped: [],
      enqueue_failures: [],
      admission: { decision: "blocked", operation: "generate_videos", selection: "missing_only", units: [] },
    });

    const res = await enqueueStoryboardBatch("demo", 1, "videos");

    expect(res.admission?.decision).toBe("blocked");
    expect(markCounts().resource).toBe(0);
    expect(useAppStore.getState().toast).toBeNull();
  });
});

describe("enqueueAssetSheetBatch", () => {
  const member = (unit_id: string, asset_type: "character" | "scene", name: string, derivative: string | null, task_id: string | null, deduped = false) => ({
    unit_id, asset_type, name, derivative, task_id, deduped, status: task_id ? "queued" : "failed",
  });

  it("按成员逐项打占用标记（衍生占复合槽、未建任务的不打标），并弹提交提示", async () => {
    vi.spyOn(API, "submitAssetSheetBatch").mockResolvedValue({
      batch_id: "b1",
      members: [
        member("character/Alice", "character", "Alice", null, "t1"),
        member("character/Alice/战损", "character", "Alice", "战损", "t2"),
        member("scene/庭院", "scene", "庭院", null, null),
      ],
    });

    await enqueueAssetSheetBatch("demo", { episode_id: 1 });

    expect(occupied("demo", "character", "Alice")).toBe(true);
    expect(occupied("demo", "character_derivative", "Alice/战损")).toBe(true);
    expect(occupied("demo", "scene", "庭院")).toBe(false);
    expect(useAppStore.getState().toast).toMatchObject({
      text: i18n.t("assets:sheet_batch_submitted", { count: 2 }),
      tone: "success",
    });
  });

  it("请求失败时不留标记并原样抛出", async () => {
    vi.spyOn(API, "submitAssetSheetBatch").mockRejectedValue(new Error("boom"));

    await expect(enqueueAssetSheetBatch("demo", { episode_id: 1 })).rejects.toThrow("boom");

    expect(markCounts()).toEqual({ resource: 0, scriptFile: 0 });
  });
});
