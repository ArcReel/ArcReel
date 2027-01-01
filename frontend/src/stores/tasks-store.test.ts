import { makeTask } from "@/test/factories";
import { seedTaskState } from "@/test/task-state";
import { beforeEach, describe, it, expect, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { API } from "@/api";
import { createDeferred } from "@/test/deferred";
import {
  defaultTaskStats,
  isActiveStatus,
  isResourceBusy,
  selectLatestTaskByResource,
  selectNeedsFastPolling,
  selectRecentTasks,
  taskResourceKind,
  useTaskRowsByIds,
  useTasksStore,
} from "./tasks-store";
import type { TaskItem, TaskStatus } from "@/types";

describe("isActiveStatus", () => {
  it("counts queued and running as active", () => {
    expect(isActiveStatus("queued")).toBe(true);
    expect(isActiveStatus("running")).toBe(true);
  });

  it("counts every other status as inactive", () => {
    const inactive: TaskStatus[] = ["succeeded", "failed", "cancelled"];
    for (const status of inactive) expect(isActiveStatus(status)).toBe(false);
  });
});

describe("taskResourceKind", () => {
  it("returns task_type for non-edit tasks", () => {
    expect(taskResourceKind(makeTask({ task_id: "a", task_type: "storyboard" }))).toBe("storyboard");
    expect(taskResourceKind(makeTask({ task_id: "b", task_type: "character" }))).toBe("character");
  });

  it("returns resource_type for image_edit tasks so edits land in the target resource slot", () => {
    expect(
      taskResourceKind(makeTask({ task_id: "a", task_type: "image_edit", resource_type: "character" })),
    ).toBe("character");
    expect(
      taskResourceKind(makeTask({ task_id: "b", task_type: "image_edit", resource_type: "storyboard" })),
    ).toBe("storyboard");
  });

  it("falls back to empty string when an image_edit task has no resource_type", () => {
    expect(taskResourceKind(makeTask({ task_id: "a", task_type: "image_edit", resource_type: null }))).toBe("");
  });
});

describe("selectLatestTaskByResource", () => {
  it("keeps the row with the newest updated_at per resource, ignoring array order", () => {
    const tasks = [
      makeTask({ task_id: "old", resource_id: "unit-1", status: "failed", updated_at: "2026-07-16T00:00:00Z" }),
      makeTask({ task_id: "new", resource_id: "unit-1", status: "running", updated_at: "2026-07-16T01:00:00Z" }),
    ];
    const latest = selectLatestTaskByResource(tasks);
    expect(latest.get("unit-1")?.task_id).toBe("new");
    expect(latest.get("unit-1")?.status).toBe("running");
  });

  it("does not let a stale later-in-array row overwrite a newer one", () => {
    const tasks = [
      makeTask({ task_id: "new", resource_id: "unit-1", updated_at: "2026-07-16T02:00:00Z" }),
      makeTask({ task_id: "old", resource_id: "unit-1", updated_at: "2026-07-16T00:00:00Z" }),
    ];
    expect(selectLatestTaskByResource(tasks).get("unit-1")?.task_id).toBe("new");
  });

  it("filters by projectName and taskType", () => {
    const tasks = [
      makeTask({ task_id: "a", resource_id: "u1", project_name: "p1", task_type: "video" }),
      makeTask({ task_id: "b", resource_id: "u2", project_name: "p2", task_type: "video" }),
      makeTask({ task_id: "c", resource_id: "u3", project_name: "p1", task_type: "storyboard" }),
    ];
    const latest = selectLatestTaskByResource(tasks, { projectName: "p1", taskType: "video" });
    expect([...latest.keys()]).toEqual(["u1"]);
  });

  it("groups distinct resources independently", () => {
    const tasks = [
      makeTask({ task_id: "a", resource_id: "u1" }),
      makeTask({ task_id: "b", resource_id: "u2" }),
    ];
    expect(selectLatestTaskByResource(tasks).size).toBe(2);
  });
});

describe("refreshTasks（多入口共享刷新的在途合并）", () => {
  beforeEach(() => {
    useTasksStore.setState(useTasksStore.getInitialState(), true);
    vi.restoreAllMocks();
    vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
  });

  function mockFetch(items: TaskItem[] = []) {
    const listSpy = vi.spyOn(API, "listTasks").mockResolvedValue({
      items,
      total: items.length,
      page: 1,
      page_size: 200,
    });
    vi.spyOn(API, "getTaskStats").mockResolvedValue({
      stats: { ...defaultTaskStats },
    });
    return listSpy;
  }

  it("作用域未启用时不发请求", async () => {
    const listSpy = mockFetch();

    await useTasksStore.getState().refreshTasks();

    expect(listSpy).not.toHaveBeenCalled();
  });

  it("按作用域拉取并写回 store", async () => {
    const listSpy = mockFetch([makeTask({ task_id: "t1" })]);
    useTasksStore.getState().setRefreshScope({ projectName: "proj" });

    await useTasksStore.getState().refreshTasks();

    expect(listSpy).toHaveBeenCalledWith({ projectName: "proj", pageSize: 200 }, { signal: expect.any(AbortSignal) });
    expect(selectRecentTasks(useTasksStore.getState())).toHaveLength(1);
    expect(useTasksStore.getState().connected).toBe(true);
  });

  it("projectName 为 null 时拉全局任务（不按项目过滤）", async () => {
    const listSpy = mockFetch();
    useTasksStore.getState().setRefreshScope({ projectName: null });

    await useTasksStore.getState().refreshTasks();

    expect(listSpy).toHaveBeenCalledWith({ projectName: undefined, pageSize: 200 }, { signal: expect.any(AbortSignal) });
  });

  it("在途期间到达的多次调用合并为结束后再跑一轮", async () => {
    const releases: Array<() => void> = [];
    const listSpy = vi.spyOn(API, "listTasks").mockImplementation(
      () =>
        new Promise((resolve) => {
          releases.push(() => resolve({ items: [], total: 0, page: 1, page_size: 200 }));
        }),
    );
    vi.spyOn(API, "getTaskStats").mockResolvedValue({
      stats: { ...defaultTaskStats },
    });
    useTasksStore.getState().setRefreshScope({ projectName: "proj" });

    const first = useTasksStore.getState().refreshTasks();
    const second = useTasksStore.getState().refreshTasks();
    const third = useTasksStore.getState().refreshTasks();

    expect(listSpy).toHaveBeenCalledTimes(1);

    releases[0]();
    await vi.waitFor(() => expect(releases).toHaveLength(2));
    releases[1]();
    await Promise.all([first, second, third]);

    expect(listSpy).toHaveBeenCalledTimes(2);
  });

  it("落定时作用域已切换的迟到响应不写回", async () => {
    const releases: Array<(items: TaskItem[]) => void> = [];
    vi.spyOn(API, "listTasks").mockImplementation(
      () =>
        new Promise((resolve) => {
          releases.push((items) => resolve({ items, total: items.length, page: 1, page_size: 200 }));
        }),
    );
    vi.spyOn(API, "getTaskStats").mockResolvedValue({
      stats: { ...defaultTaskStats },
    });
    useTasksStore.getState().setRefreshScope({ projectName: "old-project" });

    const pending = useTasksStore.getState().refreshTasks();
    await Promise.resolve();
    useTasksStore.getState().setRefreshScope({ projectName: "new-project" });
    releases[0]([makeTask({ task_id: "stale" })]);
    await pending;

    expect(selectRecentTasks(useTasksStore.getState())).toEqual([]);
  });

  it("请求失败时置 connected=false 并留旧数据", async () => {
    mockFetch([makeTask({ task_id: "t1" })]);
    useTasksStore.getState().setRefreshScope({ projectName: "proj" });
    await useTasksStore.getState().refreshTasks();

    vi.spyOn(API, "listTasks").mockRejectedValue(new Error("network"));
    await useTasksStore.getState().refreshTasks();

    expect(useTasksStore.getState().connected).toBe(false);
    expect(selectRecentTasks(useTasksStore.getState())).toHaveLength(1);
  });

});

describe("active snapshot reconciliation", () => {
  const state = useTasksStore.getState;
  const active = (items: TaskItem[], truncated = false) => ({ items, truncated });
  const page = (items: TaskItem[]) => ({ items, page: 1, page_size: 200, total: items.length });
  const row = makeTask({ task_id: "B", status: "running" });
  const busy = () => isResourceBusy("reference_video", "proj", row.resource_id);

  beforeEach(() => {
    state().setRefreshScope(null);
    state().setRefreshScope({ projectName: "proj" });
    vi.spyOn(API, "getActiveTasks").mockResolvedValue(active([]));
    vi.spyOn(API, "listTasks").mockResolvedValue(page([]));
    vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: defaultTaskStats });
  });

  it("releases a stalled snapshot refresh and lets the next refresh reconnect", async () => {
    await state().refreshTasks();
    expect(state().connected).toBe(true);
    vi.mocked(API.getActiveTasks).mockImplementationOnce((_project, options) =>
      new Promise((_resolve, reject) => options?.signal?.addEventListener("abort", () => reject(options.signal?.reason))),
    );

    vi.useFakeTimers();
    try {
      const pending = state().refreshTasks();
      await vi.runOnlyPendingTimersAsync();
      expect(state().connected).toBe(false);
      await pending;
      vi.mocked(API.getActiveTasks).mockResolvedValueOnce(active([row]));
      await state().refreshTasks();
      expect(state().connected).toBe(true);
      expect(busy()).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(["listTasks", "getTaskStats"] as const)("settles retained tasks when %s fails", async (request) => {
    const release = state().retainTask("proj", row.task_id);
    vi.mocked(API[request]).mockRejectedValueOnce(new Error("unavailable"));
    vi.spyOn(API, "lookupTasks").mockResolvedValue({
      items: [{ ...row, status: "succeeded" }],
      missing_ids: [],
    });

    await state().refreshTasks();

    expect(state().connected).toBe(false);
    expect(state().tracked.get(row.task_id)?.status).toBe("resolved");
    expect(state().rowsById.get(row.task_id)?.status).toBe("succeeded");
    release();
  });

  it("stops fast polling once a retained global download is terminal", async () => {
    state().setRefreshScope({ projectName: null });
    const release = state().retainTask(null, row.task_id);
    const globalTask = makeTask({ ...row, scope_kind: "global", project_name: null, status: "failed" });
    const lookup = vi.spyOn(API, "lookupTasks").mockResolvedValue({ items: [globalTask], missing_ids: [] });
    await state().refreshTasks();
    expect(lookup).toHaveBeenCalledOnce();
    expect(selectNeedsFastPolling(state())).toBe(false);
    release();
  });

  it("accepts a retry within the same millisecond and ignores the older failure in recent history", async () => {
    const failed = { ...row, status: "failed" as const, updated_at: "2026-07-16T08:00:00.100001+08:00" };
    vi.mocked(API.listTasks).mockResolvedValue(page([failed]));
    await state().refreshTasks();
    expect(busy()).toBe(false);
    vi.mocked(API.getActiveTasks).mockResolvedValue(active([{ ...row, updated_at: "2026-07-16T00:00:00.100002Z" }]));
    await state().refreshTasks();
    expect(selectRecentTasks(state())[0].status).toBe("running");
    expect(busy()).toBe(true);
  });

  it("keeps an off-page voice sample released when its old active row arrives after lookup", async () => {
    const voice = { ...row, task_type: "voice_sample", media_type: "audio" as const };
    const release = state().retainTask("proj", voice.task_id);
    state().beginOptimisticActive("proj", "voice_sample", voice.resource_id).settle([voice.task_id]);
    vi.spyOn(API, "lookupTasks").mockResolvedValue({
      items: [{ ...voice, status: "succeeded", updated_at: "2026-07-17T00:00:00Z" }], missing_ids: [],
    });
    await state().refreshTasks();
    expect(state().tracked.get(voice.task_id)?.status).toBe("resolved");
    vi.mocked(API.getActiveTasks).mockResolvedValueOnce(active([voice]));
    await state().refreshTasks();
    expect(isResourceBusy("voice_sample", "proj", voice.resource_id)).toBe(false);
    release();
  });

  it("retains known occupancy across truncated snapshots and releases it on a complete snapshot", async () => {
    vi.mocked(API.getActiveTasks).mockResolvedValueOnce(active([row], true)).mockResolvedValueOnce(active([], true));
    await state().refreshTasks();
    expect(busy()).toBe(true);
    expect(isResourceBusy("reference_video", "proj", "other")).toBe(false);
    await state().refreshTasks();
    expect(busy()).toBe(true);
    await state().refreshTasks();
    expect(busy()).toBe(false);
  });

  it("hands a resource mark to a missing member and a live member, retaining the latter to completion", async () => {
    const grid = { ...row, task_type: "grid" };
    const leaseA = state().retainTask("proj", "A");
    const release = state().retainTask("proj", "B");
    const releaseSecond = state().retainTask("proj", "B");
    state().beginOptimisticActive("proj", "grid", grid.resource_id).settle(["A", "B"]);
    expect(isResourceBusy("grid", "proj", grid.resource_id)).toBe(true);
    const lookup = vi.spyOn(API, "lookupTasks").mockRejectedValueOnce(new Error("unavailable"))
      .mockResolvedValueOnce({ items: [grid], missing_ids: ["A"] })
      .mockResolvedValueOnce({ items: [{ ...grid, status: "succeeded" }], missing_ids: [] });
    await state().refreshTasks();
    expect(state().tracked.get("A")?.status).toBe("pending");
    expect(isResourceBusy("grid", "proj", grid.resource_id)).toBe(true);
    await state().refreshTasks();
    expect(isResourceBusy("grid", "proj", grid.resource_id)).toBe(true);
    expect(state().tracked.get("A")?.status).toBe("missing");
    releaseSecond();
    expect(state().tracked.get("B")?.retainCount).toBe(1);
    await state().refreshTasks();
    expect(lookup.mock.calls.at(-1)?.[0]).toEqual(["B"]);
    expect(state().tracked.get("B")?.status).toBe("resolved");
    expect(isResourceBusy("grid", "proj", grid.resource_id)).toBe(false);
    release();
    leaseA();
  });

  it("retries timed-out members on the next refresh", async () => {
    const started = createDeferred<void>();
    vi.spyOn(API, "lookupTasks").mockImplementationOnce((_ids, _project, signal) => {
      started.resolve();
      return new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(signal.reason)));
    }).mockResolvedValueOnce({ items: [], missing_ids: ["B"] });
    state().retainTask("proj", "B");
    vi.useFakeTimers();
    try {
      const pending = state().refreshTasks();
      await started.promise;
      await vi.runOnlyPendingTimersAsync();
      await pending;
      expect(state().tracked.get("B")?.status).toBe("pending");
      await state().refreshTasks();
      expect(state().tracked.get("B")?.status).toBe("missing");
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps another generation occupying the same resource after an edit finishes", async () => {
    const generation = { ...row, task_type: "character" };
    const edit = { ...row, task_id: "edit", task_type: "image_edit", resource_type: "character" };
    vi.mocked(API.getActiveTasks).mockResolvedValueOnce(active([generation, edit])).mockResolvedValueOnce(active([generation]));
    await state().refreshTasks();
    vi.mocked(API.listTasks).mockResolvedValue(page([{ ...edit, status: "succeeded" }]));
    await state().refreshTasks();
    expect(isResourceBusy("character", "proj", row.resource_id)).toBe(true);
    expect(isResourceBusy("character", "other", row.resource_id)).toBe(false);
  });

  it("keeps an already handed-off task when an earlier snapshot arrives", async () => {
    vi.mocked(API.getActiveTasks).mockResolvedValueOnce(active([row]));
    await state().refreshTasks();
    const response = createDeferred<ReturnType<typeof active>>();
    vi.mocked(API.getActiveTasks).mockReturnValueOnce(response.promise);
    const pending = state().refreshTasks();
    state().beginOptimisticActive("proj", "reference_video", row.resource_id).settle(["B"]);
    response.resolve(active([]));
    await pending;
    expect(busy()).toBe(true);
    await state().refreshTasks();
    expect(busy()).toBe(false);
  });

  it("releases only its own empty submission, and batches outstanding IDs by 200", async () => {
    const mark = () => state().beginOptimisticActive("proj", "reference_video", row.resource_id);
    const first = mark();
    mark().settle([]);
    expect(busy()).toBe(true);
    first.rollback();
    expect(busy()).toBe(false);
    const ids = Array.from({length: 201}, (_, index) => String(index));
    mark().settle(ids);
    const lookup = vi.spyOn(API, "lookupTasks").mockImplementation(async (chunk) => ({ items: [], missing_ids: chunk }));
    await state().refreshTasks();
    expect(lookup.mock.calls.map(([chunk]) => chunk.length)).toEqual([200, 1]);
    expect(busy()).toBe(false);
  });

  it("discards late lookup results across A to B to A and deactivation", async () => {
    const started = createDeferred<void>();
    const result = createDeferred<Awaited<ReturnType<typeof API.lookupTasks>>>();
    vi.spyOn(API, "lookupTasks").mockImplementationOnce(() => { started.resolve(); return result.promise; });
    state().retainTask("proj", "B");
    const old = state().refreshTasks();
    await started.promise;
    state().setRefreshScope({ projectName: "other" });
    state().setRefreshScope({ projectName: "proj" });
    result.resolve({ items: [row], missing_ids: [] });
    await old;
    expect(busy()).toBe(false);
    expect(state().tracked.size).toBe(0);
    state().beginOptimisticActive("proj", "reference_video", row.resource_id);
    state().setRefreshScope(null);
    expect(busy()).toBe(false);
  });

  it("merges the cancelled and skipped rows even when a stale active response follows", async () => {
    const other = { ...row, task_id: "C", status: "queued" as const };
    vi.mocked(API.listTasks).mockResolvedValue(page([other, row]));
    vi.mocked(API.getActiveTasks).mockResolvedValue(active([other, row]));
    await state().refreshTasks();
    const response = createDeferred<ReturnType<typeof active>>();
    vi.mocked(API.getActiveTasks).mockReturnValueOnce(response.promise);
    const pending = state().refreshTasks();
    vi.spyOn(API, "cancelTask").mockResolvedValue({
      cancelled: [{ ...other, status: "cancelled" }], skipped_terminal: [{ ...row, status: "succeeded" }],
    });
    await state().cancelTask("C");
    response.resolve(active([other, row]));
    await pending;
    expect(selectRecentTasks(state()).map((t) => t.status)).toEqual(["cancelled", "succeeded"]);
    expect(busy()).toBe(false);
  });
});

describe("useTaskRowsByIds", () => {
  beforeEach(() => {
    useTasksStore.setState(useTasksStore.getInitialState(), true);
  });

  it("任务字段变化时向订阅方推送新读数", () => {
    const ids = ["t-1"];
    const { result } = renderHook(() => useTaskRowsByIds(ids));

    act(() => {
      seedTaskState({ tasks: [makeTask({ task_id: "t-1", status: "running" })] });
    });
    expect(result.current.get("t-1")?.status).toBe("running");

    act(() => {
      seedTaskState({ tasks: [makeTask({ task_id: "t-1", status: "succeeded" })] });
    });
    expect(result.current.get("t-1")?.status).toBe("succeeded");
  });

  it("无关任务变化时不产生新的读数对象", () => {
    const watched = makeTask({ task_id: "t-1" });
    seedTaskState({ tasks: [watched, makeTask({ task_id: "t-2" })] });
    const ids = ["t-1"];
    const { result } = renderHook(() => useTaskRowsByIds(ids));
    const first = result.current;

    act(() => {
      seedTaskState({
        tasks: [watched, makeTask({ task_id: "t-2", status: "succeeded" })],
      });
    });
    expect(result.current).toBe(first);
  });

  it("相同轮询快照保留全部任务对象与集合引用，不触发任何订阅通知", async () => {
    const t1 = makeTask({
      task_id: "t-1",
      status: "running",
      resource_ref: { episode_title: "E1", episode_position: 1, item_id: "S01", item_position: 1, item_excerpt: "a", item_thumbnail: null },
    });
    const t2 = makeTask({ task_id: "t-2", status: "succeeded", result: { output: "x.png" } });
    const stats = { ...defaultTaskStats, running: 1, succeeded: 1, total: 2 };
    vi.spyOn(API, "getActiveTasks").mockImplementation(async () => ({ items: [{ ...t1, resource_ref: { ...t1.resource_ref! } }], truncated: false }));
    vi.spyOn(API, "listTasks").mockImplementation(async () => ({
      items: [{ ...t1, resource_ref: { ...t1.resource_ref! } }, { ...t2, result: { ...t2.result! } }],
      total: 2,
      page: 1,
      page_size: 200,
    }));
    vi.spyOn(API, "getTaskStats").mockImplementation(async () => ({ stats: { ...stats } }));

    useTasksStore.getState().setRefreshScope({ projectName: "proj" });
    await useTasksStore.getState().refreshTasks();

    const before = useTasksStore.getState();
    const firstT1 = before.rowsById.get("t-1");
    const firstT2 = before.rowsById.get("t-2");
    const listener = vi.fn();
    const unsub = useTasksStore.subscribe(listener);

    try {
      await useTasksStore.getState().refreshTasks();
      await useTasksStore.getState().refreshTasks();
      expect(listener).not.toHaveBeenCalled();

      const after = useTasksStore.getState();
      expect(after.rowsById).toBe(before.rowsById);
      expect(after.recentTaskIds).toBe(before.recentTaskIds);
      expect(after.activeTaskIds).toBe(before.activeTaskIds);
      expect(after.stats).toBe(before.stats);
      expect(after.rowsById.get("t-1")).toBe(firstT1);
      expect(after.rowsById.get("t-2")).toBe(firstT2);

      // Mutate a nested field on t-1 -> notifies once, updates t-1 ref, keeps t-2 ref stable
      vi.mocked(API.getActiveTasks).mockResolvedValueOnce({ items: [], truncated: false });
      vi.mocked(API.listTasks).mockResolvedValueOnce({
        items: [
          { ...t1, status: "succeeded", updated_at: "2026-07-16T00:05:00Z", resource_ref: { ...t1.resource_ref!, item_position: 3 } },
          { ...t2, result: { ...t2.result! } },
        ],
        total: 2,
        page: 1,
        page_size: 200,
      });
      vi.mocked(API.getTaskStats).mockResolvedValueOnce({ stats: { ...defaultTaskStats, succeeded: 2, total: 2 } });

      await useTasksStore.getState().refreshTasks();
      expect(listener).toHaveBeenCalledTimes(1);
      const updated = useTasksStore.getState();
      expect(updated.rowsById.get("t-1")).not.toBe(firstT1);
      expect(updated.rowsById.get("t-1")?.status).toBe("succeeded");
      expect(updated.rowsById.get("t-1")?.resource_ref?.item_position).toBe(3);
      expect(updated.rowsById.get("t-2")).toBe(firstT2);
    } finally {
      unsub();
    }
  });
});
