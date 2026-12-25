import { act, renderHook } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { enqueueGeneration } from "@/actions/generation";
import { API } from "@/api";
import { useProjectEventsSSE } from "@/hooks/useProjectEventsSSE";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import { createDeferred } from "@/test/deferred";
import { makeTask, makeWorkspaceResponse } from "@/test/factories";
import { FakeSseStream } from "@/test/fakeSseStream";
import { seedTasks, seedTaskState } from "@/test/task-state";
import type { BatchProgress, TaskItem } from "@/types";
import { clientWindowId } from "@/utils/projects/change-source";
import { parseStudioLocation } from "./studio-location";
import { useOpenNotification } from "./useOpenNotification";
import { useBatchNotifications } from "./useBatchNotifications";

const grid = makeTask({ task_type: "grid", media_type: "image", batch_id: "first", resource_id: "grid_1", script_file: "ep.json" });
const notifications = () => useAppStore.getState().workspaceNotifications;

function batch(task: TaskItem, batch_id: string, ...units: string[]): BatchProgress {
  const counts = { total: units.length, queued: 0, running: 0, succeeded: 0, cancelled: 0, failed: 0, blocked: 0 };
  counts[task.status] = units.length;
  return {
    batch_id, submission_state: "submitted", done: true, counts,
    members: units.map((unit_id) => ({
      task, status: task.status, unit_id, failed_units: [], written_count: 0, target_deleted: false,
    })),
  };
}

beforeEach(() => {
  useAppStore.getState().clearWorkspaceNotifications();
  useProjectsStore.getState().setCurrentProject("proj", {
    title: "Demo", content_mode: "drama", style: "", characters: {},
    episodes: [{ episode: 2, title: "第二集", script_file: "scripts/ep.json" }],
  });
  useTasksStore.getState().setRefreshScope(null);
  useTasksStore.getState().setRefreshScope({ projectName: "proj" });
});

it("任务行保持不变时，退出活动列表仍会通知批次完成", async () => {
  seedTasks([{ ...grid, status: "running" }]);
  vi.spyOn(API, "batchesForTasks").mockResolvedValue([batch({ ...grid, status: "succeeded" }, "first", "E1S1")]);
  renderHook(() => useBatchNotifications("proj", vi.fn(), vi.fn()));
  await act(async () => seedTaskState({ activeTaskIds: new Set() }));
  expect(notifications()).toMatchObject([{ target: { shot_id: "E1S1" } }]);
});

it("首个快照只补发本次提交和挂载时已在运行的任务，复用同一任务的两批分别通知", async () => {
  const active = makeTask({ task_id: "a", task_type: "scene", media_type: "image", resource_id: "车站", status: "running" });
  const failed = { ...active, status: "failed" as const };
  const cancelled = { ...grid, status: "cancelled" as const };
  const history = makeTask({ task_id: "old", batch_id: "old", status: "succeeded" });
  const unseen = { ...history, task_id: "older", batch_id: "older" };
  seedTasks([active, history]);
  const batches = [batch(failed, "station", "scene/车站"), batch(cancelled, "first", "E1S1"), batch(cancelled, "second", "E1S2")];
  vi.spyOn(API, "batchesForTasks").mockImplementation(async (_, ids) =>
    [...batches, batch(history, "old", "E1U1"), batch(unseen, "older", "E1U2")].filter((b) => ids.includes(b.members[0].task.task_id)));
  vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    batch_id: "first", project: "proj", done: false, skipped: [],
    members: [{ ...grid, unit_id: "E1S1", task: grid, receipt: "submitted", deduped: false }],
  } });
  vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
  const recent = { items: [failed, cancelled, unseen], page: 1, page_size: 200, total: 3 };
  vi.spyOn(API, "listTasks").mockResolvedValueOnce(recent)
    .mockResolvedValue({ ...recent, items: [...recent.items, history], total: 4 });
  vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: useTasksStore.getState().stats });
  const open = vi.fn();
  const mark = vi.fn();
  const { result } = renderHook(() => useBatchNotifications("proj", open, mark));
  await act(async () => {
    await enqueueGeneration("proj", { scope: "batch", action: "storyboard", storyboard_method: "grid", episode_id: 2, unit_ids: ["E1S1"] });
  });
  expect(notifications().map((n) => n.target)).toEqual(expect.arrayContaining([
    { kind: "asset", asset_type: "scene", asset_id: "车站" },
    { kind: "shot", episode_id: 2, shot_id: "E1S1" },
    { kind: "shot", episode_id: 2, shot_id: "E1S2" },
  ]));
  await act(async () => {
    result.current(["a", grid.task_id]);
    await useTasksStore.getState().refreshTasks();
  });
  expect(notifications().map((n) => n.tone)).toEqual(["warning", "warning", "warning"]);
  expect(open).not.toHaveBeenCalled();
  expect(mark).not.toHaveBeenCalled();
});

it("快照补到本窗和另一窗的联合图成功时，两批均通知，只标记另一窗的镜头", async () => {
  const own = { ...grid, status: "succeeded" as const, origin_window_id: clientWindowId };
  const other = { ...own, task_id: "other", resource_id: "grid_2", origin_window_id: "another" };
  vi.spyOn(API, "batchesForTasks").mockResolvedValue([batch(own, "own", "E1S1"), batch(other, "other", "E1S2")]);
  const mark = vi.fn();
  seedTasks([{ ...own, status: "running" }, { ...other, status: "running" }]);
  renderHook(() => useBatchNotifications("proj", vi.fn(), mark));
  await act(async () => seedTasks([own, other]));
  expect(notifications().map((n) => n.target)).toMatchObject([{ shot_id: "E1S2" }, { shot_id: "E1S1" }]);
  expect(mark.mock.calls.flat(2).map((c) => c.target.shot_id)).toEqual(["E1S2"]);
});

it.each([
  { mode: "按镜", units: ["E1S1", "E1S2"], initial: ["E1S1", "E1S2"], final: ["E1S1", "E1S2"] },
  { mode: "整图", units: [grid.resource_id], initial: ["episode"], final: ["episode", "E1S1", "E1S2"] },
])("另一批按镜复用联合图时，只补标新增目标，两批各自通知（首批 $mode ）", async ({ units, initial, final }) => {
  const task = { ...grid, status: "succeeded" as const };
  const first = batch(task, "first", ...units);
  const second = batch(task, "second", "E1S1", "E1S2");
  const submitting: BatchProgress = { ...second, submission_state: "submitting", done: false };
  vi.spyOn(API, "batchesForTasks")
    .mockResolvedValueOnce([first, submitting])
    .mockResolvedValueOnce([first, submitting])
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue([first, second]);
  const mark = vi.fn();
  const marked = () => mark.mock.calls.flat(2).map((c) => c.target.shot_id ?? c.target.kind);
  seedTaskState({ connected: true, tasks: [grid] });
  renderHook(() => useBatchNotifications("proj", vi.fn(), mark));
  const snapshot = () => act(async () => seedTasks([task]));
  await snapshot();
  expect(marked()).toEqual(initial);
  await snapshot(); // 仍未封批
  expect(marked()).toEqual(initial);
  await snapshot(); // 查询失败
  expect(notifications()).toHaveLength(1);
  await snapshot(); // 重试时已封批
  expect(notifications()).toHaveLength(2);
  expect(marked()).toEqual(final);
});

it.each(["终态事件", "最近快照"])("旁观窗从%s得知短任务成功时，补齐联合图就绪时尚未关联的批次", async (source) => {
  const task = { ...grid, status: "succeeded" as const };
  const first = batch(task, "first", grid.resource_id);
  const read = createDeferred<BatchProgress[]>();
  vi.spyOn(API, "batchesForTasks").mockReturnValueOnce(read.promise)
    .mockResolvedValue([first, batch(task, "second", "E1S1", "E1S2")]);
  const mark = vi.fn();
  seedTaskState({ connected: true, tasks: [] });
  const { result } = renderHook(() => useBatchNotifications("proj", vi.fn(), mark));
  await act(async () => seedTasks([]));
  await act(async () => result.current([task.task_id], [{
    entity_type: "grid", entity_id: grid.resource_id, action: "grid_ready", label: "联合图", important: true,
  }]));
  if (source === "终态事件") await act(async () => result.current([task.task_id]));
  await act(async () => read.resolve([first]));
  if (source === "最近快照") await act(async () => seedTasks([task]));
  expect(notifications()).toHaveLength(2);
  expect(mark.mock.calls.flat(2).map((c) => c.target.shot_id ?? c.target.kind)).toEqual(["episode", "E1S1", "E1S2"]);
});

it.each(["查询中", "查询后", "查询后仍在运行"])("首批%s收到复用回执，补报新批次和新增镜头", async (order) => {
  const task = { ...grid, status: "succeeded" as const };
  const first = batch(task, "first", grid.resource_id);
  const reused = order === "查询后仍在运行" ? { ...task, status: "running" as const } : task;
  const read = createDeferred<BatchProgress[]>();
  vi.spyOn(API, "batchesForTasks").mockReturnValueOnce(read.promise)
    .mockResolvedValue([first, batch(task, "second", "E1S1")]);
  vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    batch_id: "second", project: "proj", done: reused.status === "succeeded", skipped: [],
    members: [{ ...reused, unit_id: "E1S1", task: reused, receipt: "existing", deduped: true }],
  } });
  vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
  vi.spyOn(API, "listTasks").mockResolvedValue({ items: [task], page: 1, page_size: 200, total: 1 });
  vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: useTasksStore.getState().stats });
  const mark = vi.fn();
  seedTaskState({ connected: true, tasks: [reused] });
  const { result } = renderHook(() => useBatchNotifications("proj", vi.fn(), mark));
  await act(async () => result.current([task.task_id]));
  if (order !== "查询中") await act(async () => read.resolve([first]));
  await act(async () => {
    await enqueueGeneration("proj", { scope: "batch", action: "storyboard", storyboard_method: "grid", episode_id: 2, unit_ids: ["E1S1"] });
  });
  if (order === "查询中") await act(async () => read.resolve([first]));
  expect(notifications()).toHaveLength(2);
  expect(mark.mock.calls.flat(2).map((c) => c.target.kind)).toEqual(["episode", "shot"]);
});

it("HTTP 同号重画按集提示，按镜提交的联合图只标记真实成员", async () => {
  const task = { ...grid, status: "succeeded" as const };
  const second = { ...task, task_id: "redraw", batch_id: "redraw" };
  const again = { ...task, task_id: "again", batch_id: "again" };
  vi.spyOn(API, "batchesForTasks")
    .mockResolvedValueOnce([batch(task, "shots", "E1S1", "E1S2")])
    .mockResolvedValueOnce([batch(second, "redraw", grid.resource_id)])
    .mockResolvedValueOnce([batch(again, "again", grid.resource_id)])
    .mockResolvedValue([]);
  const stream = vi.spyOn(API, "openProjectEventStream").mockImplementation(() => new FakeSseStream());
  vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse(useProjectsStore.getState().currentProjectData!));
  const mark = vi.fn();
  const open = vi.fn();
  const location = parseStudioLocation("/app/studio/proj/assets", "")!;
  const { result } = renderHook(() => {
    const terminal = useBatchNotifications("proj", useOpenNotification(location, open), mark);
    useProjectEventsSSE("proj", mark, terminal);
    return terminal;
  });
  // 前三张图只有 grid_ready。旧版直接入队的任务先完成查询，随后才收到项目变更。
  for (const { task_id } of [task, second, again, { task_id: "legacy" }]) {
    if (task_id === "legacy") await act(async () => result.current([task_id]));
    await act(async () => stream.mock.calls[0][0].onChanges?.({
      project_name: "proj", batch_id: task_id, fingerprint: task_id, generated_at: task.updated_at,
      source: "worker", origin: { kind: "worker", task_id },
      changes: [{ entity_type: "grid", entity_id: grid.resource_id, episode: 2, action: "grid_ready",
        target: { kind: "episode", episode_id: 2 }, label: "联合图", important: true }],
    }));
  }
  expect(notifications().map((n) => n.target)).toMatchObject([
    { kind: "episode", episode_id: 2 }, { kind: "episode", episode_id: 2 },
    { kind: "shot", episode_id: 2, shot_id: "E1S1" },
  ]);
  expect(mark.mock.calls.flat(2).map((c) => c.target)).toMatchObject([
    { kind: "shot", episode_id: 2, shot_id: "E1S1" }, { kind: "shot", episode_id: 2, shot_id: "E1S2" },
    { kind: "episode", episode_id: 2 }, { kind: "episode", episode_id: 2 },
    // 旧版直接入队，没有批次可供细化，保留原事件的集级提示。
    { kind: "episode", episode_id: 2 },
  ]);
  expect(open).not.toHaveBeenCalled();
  useAppStore.getState().toast?.action?.onClick();
  expect(open).toHaveBeenCalledWith(expect.objectContaining({ kind: "episode", episode_id: 2 }), "shots");
});

it("从大厅反复进入项目时只通知首个快照之后完成的批次", async () => {
  const history = { ...grid, status: "succeeded" as const };
  const fresh = { ...history, task_id: "fresh", batch_id: "new" };
  vi.spyOn(API, "batchesForTasks").mockImplementation(async (_, ids) =>
    [history, fresh].filter(task => ids.includes(task.task_id)).map(task => batch(task, task.batch_id!, "E1S1")));
  for (let visit = 0; visit < 2; visit++) {
    seedTaskState({ refreshScope: { projectName: null }, tasks: [], connected: true });
    const view = renderHook(() => useBatchNotifications("proj", vi.fn(), vi.fn()));
    useTasksStore.getState().setRefreshScope({ projectName: "proj" });
    await act(async () => seedTaskState({ connected: true, tasks: [history] }));
    expect(notifications()).toHaveLength(0);
    await act(async () => seedTasks([fresh, history]));
    expect(notifications()).toHaveLength(1);
    view.unmount();
    useAppStore.getState().clearWorkspaceNotifications();
  }
});
