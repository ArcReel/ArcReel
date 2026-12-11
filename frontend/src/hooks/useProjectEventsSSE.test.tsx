import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router, useLocation } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API, type ProjectEventStreamOptions } from "@/api";
import { LeaveGuardProvider, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useProjectEventsSSE } from "./useProjectEventsSSE";
import { useAppStore } from "@/stores/app-store";
import { useItemLocationsStore } from "@/stores/item-locations-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useCostStore } from "@/stores/cost-store";
import { useTasksStore } from "@/stores/tasks-store";
import type { ProjectChange } from "@/types";
import { seedTasks } from "@/test/task-state";
import { makeTask, makeWorkspaceResponse } from "@/test/factories";
import { createDeferred } from "@/test/deferred";
import { FakeSseStream } from "@/test/fakeSseStream";

function mockProjectEventStream() {
  let capturedOptions: ProjectEventStreamOptions | undefined;
  FakeSseStream.reset();
  const openSpy = vi.spyOn(API, "openProjectEventStream").mockImplementation((options) => {
    capturedOptions = options;
    return new FakeSseStream();
  });
  return {
    get options() {
      return capturedOptions;
    },
    get source() {
      return FakeSseStream.instances[FakeSseStream.instances.length - 1];
    },
    get close() {
      return this.source.close;
    },
    openSpy,
  };
}

function HookHarness({ projectName }: { projectName: string }) {
  useProjectEventsSSE(projectName);
  const [location] = useLocation();
  return <div data-testid="location">{location}</div>;
}

function renderHarness(path = "/") {
  const { hook } = memoryLocation({ path });
  return render(
    <Router hook={hook}>
      <HookHarness projectName="demo" />
    </Router>,
  );
}

type GetWorkspaceResult = Awaited<ReturnType<typeof API.getWorkspace>>;

function makeGetWorkspaceResult(title: string): GetWorkspaceResult {
  return makeWorkspaceResponse({
    title,
    content_mode: "narration",
    style: "Anime",
    episodes: [],
    characters: { hero: { description: "勇者" } },
    scenes: { 酒馆: { description: "小镇酒馆" } },
    props: {},
  });
}

describe("useProjectEventsSSE", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    useAppStore.setState(useAppStore.getInitialState(), true);
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    useItemLocationsStore.getState().reset(null);
    vi.restoreAllMocks();
    vi.spyOn(API, "getWorkspace").mockResolvedValue(
      makeWorkspaceResponse({
        title: "Demo",
        content_mode: "narration",
        style: "Anime",
        episodes: [{ episode: 1, title: "第一集", script_file: "scripts/episode_1.json", script_status: "generated" }],
        characters: { hero: { description: "勇者" } },
        scenes: {},
        props: {},
      }),
    );
  });

  it("从工作台外发往本项目的定位请求跨过项目加载保留，发往其他项目或未标项目的请求照旧清掉", () => {
    mockProjectEventStream();
    const focus = (project?: string) =>
      useAppStore.getState().triggerScrollTo({ type: "segment", id: "E1S03", route: "/episodes/1", expires_at: Date.now() + 15_000, project });
    function Harness({ projectName }: { projectName: string | null }) {
      useProjectEventsSSE(projectName);
      return null;
    }
    const { hook } = memoryLocation({ path: "/episodes/1" });
    const tree = (projectName: string | null) => (
      <Router hook={hook}>
        <Harness projectName={projectName} />
      </Router>
    );

    focus("demo");
    const view = render(tree(null));
    view.rerender(tree("demo"));
    expect(useAppStore.getState().scrollTarget).toMatchObject({ type: "segment", id: "E1S03", project: "demo" });

    focus("other");
    view.rerender(tree(null));
    view.rerender(tree("demo"));
    expect(useAppStore.getState().scrollTarget).toBeNull();

    focus();
    view.unmount();
    expect(useAppStore.getState().scrollTarget).toBeNull();
  });

  it("recovers active tasks on reconnect through the shared refresh", async () => {
    const row = makeTask({ project_name: "demo" });
    const snapshot = vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [row], truncated: false });
    vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
    vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: useTasksStore.getInitialState().stats });
    useTasksStore.getState().setRefreshScope({ projectName: "demo" });
    const stream = mockProjectEventStream();
    renderHarness();
    const emit = () => stream.options?.onSnapshot?.({ project_name: "demo", fingerprint: "same" } as never);
    act(emit);
    expect(snapshot).not.toHaveBeenCalled();
    await act(async () => { emit(); });
    expect(useTasksStore.getState().activeTaskIds.has(row.task_id)).toBe(true);
    expect(snapshot).toHaveBeenCalledTimes(1);
    useTasksStore.getState().setRefreshScope(null);
  });

  it("invalidates episode script plan views when a reconnect snapshot shows missed changes", () => {
    useProjectsStore.setState({
      currentProjectData: { ...makeGetWorkspaceResult("Demo").project, episodes: [{ episode: 4, title: "雨夜" }] },
    } as never);
    const stream = mockProjectEventStream();
    renderHarness("/");
    const revision = () => useAppStore.getState().getEntityRevision("script_plan:episode_4");

    act(() => stream.options?.onSnapshot?.({ project_name: "demo", fingerprint: "fp-a" } as never));
    const before = revision();
    act(() => stream.options?.onSnapshot?.({ project_name: "demo", fingerprint: "fp-b" } as never));

    expect(revision()).toBeGreaterThan(before);
  });

  it("updates text progress without refreshing the task list", () => {
    const row = makeTask({ task_id: "text", project_name: "demo", status: "running" });
    seedTasks([row]);
    const refresh = vi.spyOn(useTasksStore.getState(), "refreshTasks");
    const stream = mockProjectEventStream();
    renderHarness();
    const event = { task_id: "text", phase: "waiting" as const, seq: 1, model: "m" };
    act(() => stream.options?.onTaskProgress?.(event));
    expect(useTasksStore.getState().progressById.get("text")).toEqual(event);
    expect(refresh).not.toHaveBeenCalled();
  });

  it("does not navigate or scroll and clears stale focus when refresh fails with a non-null focus target", async () => {
    vi.spyOn(API, "getWorkspace")
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValueOnce(makeGetWorkspaceResult("Recovered"));
    const stream = mockProjectEventStream();

    renderHarness("/");
    act(() => {
      stream.options?.onChanges?.({
        project_name: "demo",
        batch_id: "batch-fail-focus",
        fingerprint: "fp-fail-focus",
        generated_at: "2026-03-01T00:00:00Z",
        source: "filesystem",
        changes: [
          {
            entity_type: "character",
            action: "created",
            entity_id: "hero",
            label: "角色「hero」",
            focus: { pane: "characters", anchor_type: "character", anchor_id: "hero" },
            important: true,
          },
        ],
      });
    });

    await waitFor(() => {
      expect(useAppStore.getState().toast?.tone).toBe("warning");
    });
    expect(useAppStore.getState().toast?.text).toContain("network down");
    expect(screen.getByTestId("location")).toHaveTextContent("/");
    expect(useAppStore.getState().scrollTarget).toBeNull();
    expect(useAppStore.getState().workspaceNotifications).toHaveLength(1);
    expect(useAppStore.getState().workspaceNotifications[0]).toEqual(
      expect.objectContaining({ tone: "warning", target: null }),
    );

    act(() => {
      stream.options?.onSnapshot?.({
        project_name: "demo",
        fingerprint: "fp-recovered",
        generated_at: "2026-03-01T00:00:01Z",
      });
    });

    await waitFor(() => {
      expect(useProjectsStore.getState().currentProjectData?.title).toBe("Recovered");
    });
    expect(API.getWorkspace).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("location")).toHaveTextContent("/");
    expect(useAppStore.getState().scrollTarget).toBeNull();
  });

  it("preserves a newer queued focus target when an earlier in-flight refresh fails", async () => {
    const stream = mockProjectEventStream();
    const d1 = createDeferred<GetWorkspaceResult>();
    const d2 = createDeferred<GetWorkspaceResult>();
    const getProjectSpy = vi
      .spyOn(API, "getWorkspace")
      .mockReturnValueOnce(d1.promise)
      .mockReturnValueOnce(d2.promise);

    renderHarness("/");

    act(() => {
      stream.options?.onChanges?.({
        project_name: "demo",
        batch_id: "batch-fail-1",
        fingerprint: "fp-fail-1",
        generated_at: "2026-03-01T00:00:00Z",
        source: "filesystem",
        changes: [
          {
            entity_type: "character",
            action: "created",
            entity_id: "hero",
            label: "角色「hero」",
            focus: { pane: "characters", anchor_type: "character", anchor_id: "hero" },
            important: true,
          },
        ],
      });
    });
    expect(getProjectSpy).toHaveBeenCalledTimes(1);

    act(() => {
      stream.options?.onChanges?.({
        project_name: "demo",
        batch_id: "batch-ok-2",
        fingerprint: "fp-ok-2",
        generated_at: "2026-03-01T00:00:01Z",
        source: "filesystem",
        changes: [
          {
            entity_type: "scene",
            action: "updated",
            entity_id: "酒馆",
            label: "场景「酒馆」",
            focus: { pane: "scenes", anchor_type: "scene", anchor_id: "酒馆" },
            important: true,
          },
        ],
      });
    });
    expect(getProjectSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      d1.reject(new Error("first batch failed"));
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(useAppStore.getState().toast?.tone).toBe("warning");
    });
    expect(screen.getByTestId("location")).toHaveTextContent("/");
    expect(useAppStore.getState().scrollTarget).toBeNull();

    await act(async () => {
      d2.resolve(makeGetWorkspaceResult("R2"));
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.getByTestId("location")).toHaveTextContent("/scenes");
    });
    expect(useAppStore.getState().scrollTarget).toEqual(
      expect.objectContaining({
        type: "scene",
        id: "酒馆",
        route: "/scenes",
      }),
    );
    expect(getProjectSpy).toHaveBeenCalledTimes(2);
  });

  it.each([
    {
      action: "grid_ready" as const,
      entityType: "grid" as const,
      entityId: "G01",
      label: "多宫格分镜「G01」",
      expectedText: "多宫格分镜「G01」已生成",
    },
    {
      action: "reference_video_ready" as const,
      entityType: "reference_unit" as const,
      entityId: "U01",
      label: "视频单元「U01」",
      expectedText: "视频单元「U01」已生成",
    },
    {
      action: "tts_ready" as const,
      entityType: "segment" as const,
      entityId: "E1S01",
      label: "旁白「E1S01」",
      expectedText: "旁白「E1S01」已生成",
    },
  ])(
    "shows a generation-completed toast and refreshes cost for $action, without navigation",
    async ({ action, entityType, entityId, label, expectedText }) => {
      const stream = mockProjectEventStream();
      const debouncedFetchSpy = vi.spyOn(useCostStore.getState(), "debouncedFetch");

      renderHarness("/episodes/1");

      act(() => {
        stream.options?.onChanges?.(
          {
            project_name: "demo",
            batch_id: "batch-completion",
            fingerprint: "fp-completion",
            generated_at: "2026-03-01T00:00:00Z",
            source: "worker",
            changes: [
              {
                entity_type: entityType,
                action,
                entity_id: entityId,
                label,
                episode: 1,
                focus: null,
                important: true,
              },
            ],
          },
        );
      });

      await waitFor(() => {
        expect(API.getWorkspace).toHaveBeenCalledWith("demo", { signal: expect.any(AbortSignal) });
        expect(useAppStore.getState().toast?.text).toBe(expectedText);
      });
      expect(useAppStore.getState().toast?.tone).toBe("success");
      expect(screen.getByTestId("location")).toHaveTextContent("/episodes/1");
      expect(useAppStore.getState().scrollTarget).toBeNull();
      expect(debouncedFetchSpy).toHaveBeenCalledWith("demo");
    },
  );

  it("干净的兄弟 LeaveGuardProvider 不会掩盖当前作用域内的未保存修改", async () => {
    const stream = mockProjectEventStream();
    const saveNothing = async () => true;
    function DirtyUnit() {
      useLeaveGuard({ dirty: true, save: saveNothing });
      return null;
    }
    const { hook } = memoryLocation({ path: "/episodes/1" });
    render(
      <Router hook={hook}>
        <LeaveGuardProvider>
          <DirtyUnit />
          <HookHarness projectName="demo" />
        </LeaveGuardProvider>
        <LeaveGuardProvider>
          <div data-testid="clean-sibling" />
        </LeaveGuardProvider>
      </Router>,
    );

    act(() => {
      stream.options?.onChanges?.({
        project_name: "demo",
        batch_id: "batch-dirty-scoped",
        fingerprint: "fp-dirty-scoped",
        generated_at: "2026-03-01T00:00:00Z",
        source: "filesystem",
        changes: [
          {
            entity_type: "scene",
            action: "updated",
            entity_id: "酒馆",
            label: "场景「酒馆」",
            focus: { pane: "scenes", anchor_type: "scene", anchor_id: "酒馆" },
            important: true,
          },
        ],
      });
    });

    await waitFor(() => {
      expect(useAppStore.getState().workspaceNotifications[0]?.target?.id).toBe("酒馆");
    });
    expect(screen.getByTestId("location")).toHaveTextContent("/episodes/1");
    expect(useAppStore.getState().scrollTarget).toBeNull();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("一次不带聚焦目标的刷新（如 onSnapshot）落定时，不应抢先消费更晚一批 onChanges 排队的目标", async () => {
    const stream = mockProjectEventStream();

    const d1 = createDeferred<GetWorkspaceResult>();
    const d2 = createDeferred<GetWorkspaceResult>();
    const getProjectSpy = vi
      .spyOn(API, "getWorkspace")
      .mockReturnValueOnce(d1.promise)
      .mockReturnValueOnce(d2.promise);

    renderHarness("/");

    act(() => {
      stream.options?.onSnapshot?.(
        { project_name: "demo", fingerprint: "fp-a", generated_at: "2026-03-01T00:00:00Z" },
      );
    });
    expect(getProjectSpy).not.toHaveBeenCalled();

    act(() => {
      stream.options?.onSnapshot?.(
        { project_name: "demo", fingerprint: "fp-b", generated_at: "2026-03-01T00:00:01Z" },
      );
    });
    expect(getProjectSpy).toHaveBeenCalledTimes(1);

    act(() => {
      stream.options?.onChanges?.(
        {
          project_name: "demo",
          batch_id: "batch-race",
          fingerprint: "fp-race",
          generated_at: "2026-03-01T00:00:00Z",
          source: "filesystem",
          changes: [
            {
              entity_type: "character",
              action: "created",
              entity_id: "hero",
              label: "角色「hero」",
              focus: { pane: "characters", anchor_type: "character", anchor_id: "hero" },
              important: true,
            },
          ],
        },
      );
    });
    expect(getProjectSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      d1.resolve(makeGetWorkspaceResult("R1"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId("location")).toHaveTextContent("/");

    await act(async () => {
      d2.resolve(makeGetWorkspaceResult("R2"));
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.getByTestId("location")).toHaveTextContent("/characters");
    });
    expect(getProjectSpy).toHaveBeenCalledTimes(2);
  });

  it("does not navigate to a stale focus target once a later SSE batch has queued a newer one", async () => {
    const stream = mockProjectEventStream();

    const d1 = createDeferred<GetWorkspaceResult>();
    const d2 = createDeferred<GetWorkspaceResult>();
    const getProjectSpy = vi
      .spyOn(API, "getWorkspace")
      .mockReturnValueOnce(d1.promise)
      .mockReturnValueOnce(d2.promise);

    renderHarness("/");

    act(() => {
      stream.options?.onChanges?.(
        {
          project_name: "demo",
          batch_id: "batch-stale",
          fingerprint: "fp-stale-1",
          generated_at: "2026-03-01T00:00:00Z",
          source: "filesystem",
          changes: [
            {
              entity_type: "character",
              action: "created",
              entity_id: "hero",
              label: "角色「hero」",
              focus: { pane: "characters", anchor_type: "character", anchor_id: "hero" },
              important: true,
            },
          ],
        },
      );
    });
    expect(getProjectSpy).toHaveBeenCalledTimes(1);

    act(() => {
      stream.options?.onChanges?.(
        {
          project_name: "demo",
          batch_id: "batch-stale-2",
          fingerprint: "fp-stale-2",
          generated_at: "2026-03-01T00:00:00Z",
          source: "filesystem",
          changes: [
            {
              entity_type: "scene",
              action: "updated",
              entity_id: "酒馆",
              label: "场景「酒馆」",
              focus: { pane: "scenes", anchor_type: "scene", anchor_id: "酒馆" },
              important: true,
            },
          ],
        },
      );
    });
    expect(getProjectSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      d1.resolve(makeGetWorkspaceResult("R1"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId("location")).toHaveTextContent("/");

    await act(async () => {
      d2.resolve(makeGetWorkspaceResult("R2"));
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.getByTestId("location")).toHaveTextContent("/scenes");
    });
    expect(getProjectSpy).toHaveBeenCalledTimes(2);
  });

  it("closes the stream handle after the project_deleted termination event", () => {
    const stream = mockProjectEventStream();

    renderHarness("/");
    expect(stream.openSpy).toHaveBeenCalledTimes(1);

    act(() => {
      stream.options?.onProjectDeleted?.({ project_name: "demo" });
    });

    expect(stream.close).toHaveBeenCalledTimes(1);
    expect(stream.source.closed).toBe(true);
    expect(stream.openSpy).toHaveBeenCalledTimes(1);
  });

  it("closes the stream handle on unmount", () => {
    const stream = mockProjectEventStream();

    const view = renderHarness("/");
    expect(stream.openSpy).toHaveBeenCalledTimes(1);
    expect(stream.close).not.toHaveBeenCalled();

    view.unmount();

    expect(stream.close).toHaveBeenCalledTimes(1);
  });

  describe("任务终态事件", () => {
    function taskChange(overrides: Partial<ProjectChange> = {}): ProjectChange {
      return {
        entity_type: "task",
        action: "task_succeeded",
        entity_id: "task-1",
        label: "task-1",
        focus: null,
        important: false,
        ...overrides,
      };
    }

    function emit(
      stream: ReturnType<typeof mockProjectEventStream>,
      changes: ProjectChange[],
    ) {
      act(() => {
        stream.options?.onChanges?.(
          {
            project_name: "demo",
            batch_id: "batch-task",
            fingerprint: "fp-task",
            generated_at: "2026-03-01T00:00:00Z",
            source: "worker",
            changes,
          },
        );
      });
    }

    it("脚本规划任务成功在先读到 none 后重拉分集工作台并更新 script_status", async () => {
      const baseProject = makeGetWorkspaceResult("Demo").project;
      const noneWorkspace = makeWorkspaceResponse({
        ...baseProject,
        episodes: [{ episode: 1, title: "第一集（提前读）", script_file: "", script_status: "none" }],
      });
      const segmentedWorkspace = makeWorkspaceResponse({
        ...baseProject,
        episodes: [{ episode: 1, title: "第一集", script_file: "", script_status: "segmented" }],
      });
      useProjectsStore.getState().setCurrentProject("demo", {
        ...noneWorkspace.project,
        episodes: [{ episode: 1, title: "第一集（初始）", script_file: "", script_status: "none" }],
      } as never);
      const stream = mockProjectEventStream();
      const activeTasksSpy = vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
      vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
      vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: useTasksStore.getInitialState().stats });
      useTasksStore.setState(useTasksStore.getInitialState(), true);
      useTasksStore.getState().setRefreshScope({ projectName: "demo" });
      const getWorkspaceSpy = vi
        .spyOn(API, "getWorkspace")
        .mockResolvedValueOnce(noneWorkspace)
        .mockResolvedValueOnce(segmentedWorkspace);

      try {
        renderHarness("/episodes/1");
        const beforeRevision = useAppStore.getState().getEntityRevision("script_plan:episode_1");

        emit(stream, [
          {
            entity_type: "episode",
            action: "updated",
            entity_id: "1",
            label: "第 1 集",
            episode: 1,
            focus: null,
            important: false,
          },
        ]);

        await waitFor(() => {
          expect(useProjectsStore.getState().currentProjectData?.episodes[0]).toMatchObject({
            title: "第一集（提前读）",
            script_status: "none",
          });
        });
        expect(getWorkspaceSpy).toHaveBeenCalledTimes(1);

        emit(stream, [
          taskChange({ action: "task_succeeded", task_type: "text_reference_script_plan", episode: 1 }),
        ]);

        await waitFor(() => {
          expect(useProjectsStore.getState().currentProjectData?.episodes[0].script_status).toBe("segmented");
          expect(useTasksStore.getState().connected).toBe(true);
        });
        expect(getWorkspaceSpy).toHaveBeenCalledTimes(2);
        expect(getWorkspaceSpy).toHaveBeenLastCalledWith("demo", {
          signal: expect.any(AbortSignal),
          episodes: [1],
        });
        expect(activeTasksSpy).toHaveBeenCalledTimes(1);
        expect(useAppStore.getState().getEntityRevision("script_plan:episode_1")).toBeGreaterThan(beforeRevision);
      } finally {
        useTasksStore.getState().setRefreshScope(null);
      }
    });

    it("标签页隐藏期间收到脚本规划任务成功，恢复可见后补拉分集状态", async () => {
      const segmentedWorkspace = makeWorkspaceResponse({
        ...makeGetWorkspaceResult("Demo").project,
        episodes: [{ episode: 1, title: "第一集", script_file: "", script_status: "segmented" }],
      });
      useProjectsStore.getState().setCurrentProject("demo", {
        ...segmentedWorkspace.project,
        episodes: [{ episode: 1, title: "第一集", script_file: "", script_status: "none" }],
      } as never);
      const stream = mockProjectEventStream();
      const activeTasksSpy = vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
      vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
      vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: useTasksStore.getInitialState().stats });
      useTasksStore.setState(useTasksStore.getInitialState(), true);
      useTasksStore.getState().setRefreshScope({ projectName: "demo" });
      const getWorkspaceSpy = vi.spyOn(API, "getWorkspace").mockResolvedValue(segmentedWorkspace);

      const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
      try {
        renderHarness("/episodes/1");
        emit(stream, [
          taskChange({ action: "task_succeeded", task_type: "text_reference_script_plan", episode: 1 }),
        ]);
        expect(getWorkspaceSpy).not.toHaveBeenCalled();
        expect(activeTasksSpy).not.toHaveBeenCalled();

        visibility.mockReturnValue("visible");
        act(() => {
          document.dispatchEvent(new Event("visibilitychange"));
        });

        await waitFor(() => {
          expect(useProjectsStore.getState().currentProjectData?.episodes[0].script_status).toBe("segmented");
          expect(useTasksStore.getState().connected).toBe(true);
        });
        expect(activeTasksSpy).toHaveBeenCalledTimes(1);
      } finally {
        visibility.mockRestore();
        useTasksStore.getState().setRefreshScope(null);
      }
    });

    it.each(["task_failed" as const, "task_cancelled" as const])(
      "voice_sample 任务落 %s 终态时仍刷新成本（合成成功后计费，校验/取消发生在计费之后）",
      async (action) => {
        const stream = mockProjectEventStream();
        vi.spyOn(useTasksStore.getState(), "refreshTasks").mockResolvedValue(undefined);
        const debouncedFetchSpy = vi.spyOn(useCostStore.getState(), "debouncedFetch");

        renderHarness("/");
        emit(stream, [taskChange({ action, task_type: "voice_sample" })]);

        expect(debouncedFetchSpy).toHaveBeenCalledWith("demo");
      },
    );
  });

  describe("记账结算事件", () => {
    function usageRecordChange(overrides: Partial<ProjectChange> = {}): ProjectChange {
      return {
        entity_type: "usage_record",
        action: "recorded",
        entity_id: "1",
        label: "1",
        focus: null,
        important: false,
        status: "success",
        ...overrides,
      };
    }

    function emitUsage(
      stream: ReturnType<typeof mockProjectEventStream>,
      changes: ProjectChange[],
    ) {
      act(() => {
        stream.options?.onChanges?.(
          {
            project_name: "demo",
            batch_id: "batch-usage",
            fingerprint: "fp-usage",
            generated_at: "2026-03-01T00:00:00Z",
            source: "worker",
            changes,
          },
        );
      });
    }

    it("仅含结算事件的批次也刷新成本（无任务的调用只有这一个费用变动信号）", () => {
      const stream = mockProjectEventStream();
      const debouncedFetchSpy = vi.spyOn(useCostStore.getState(), "debouncedFetch");

      renderHarness("/");
      emitUsage(stream, [usageRecordChange({ status: "failed" })]);

      expect(debouncedFetchSpy).toHaveBeenCalledWith("demo");
    });
  });

  describe("按集刷新、位置事实与前后台收口", () => {

    it("隐藏期间立即失效位置，前台恢复失败后下次可见时补取", async () => {
      const originalVisibility = Object.getOwnPropertyDescriptor(document, "visibilityState");
      let visibility: DocumentVisibilityState = "visible";
      Object.defineProperty(document, "visibilityState", {
        configurable: true,
        get: () => visibility,
      });
      try {
        const stream = mockProjectEventStream();
        useProjectsStore.getState().setCurrentProject("demo", {
          ...makeGetWorkspaceResult("Demo").project,
          episodes: [1, 2].map((episode) => ({ episode, title: String(episode), script_file: `scripts/episode_${episode}.json` })),
        });
        renderHarness("/");

        const locate = vi.spyOn(API, "locateItems").mockResolvedValue({
          items: [{ episode: 1, item_id: "E1S01", position: 1, status: "found" }],
        });
        const locations = useItemLocationsStore.getState();
        const release = locations.registerVisible("demo", ["E1S01"]);
        await waitFor(() => expect(locations.getLocation("demo", "E1S01")?.position).toBe(1));
        const firstRefresh = createDeferred<GetWorkspaceResult>();
        vi.mocked(API.getWorkspace).mockReturnValueOnce(firstRefresh.promise).mockRejectedValueOnce(new Error("503"));
        visibility = "hidden";

        const changeEpisode = (episode: number) => act(() => {
          stream.options?.onChanges?.({
            project_name: "demo",
            batch_id: `batch-bg-${episode}`,
            fingerprint: `fp-bg-${episode}`,
            generated_at: "2026-03-01T00:00:00Z",
            source: "filesystem",
            changes: [
              {
                entity_type: "episode",
                episode,
                action: "updated",
                entity_id: String(episode),
                label: `第 ${episode} 集`,
                focus: null,
                important: false,
              },
            ],
          });
        });

        changeEpisode(1);
        await Promise.resolve();
        expect(locations.getLocation("demo", "E1S01")).toBeUndefined();
        expect(locate).toHaveBeenCalledTimes(1);
        expect(API.getWorkspace).not.toHaveBeenCalled();

        visibility = "visible";
        act(() => {
          document.dispatchEvent(new Event("visibilitychange"));
        });

        await waitFor(() => {
          expect(API.getWorkspace).toHaveBeenCalledTimes(1);
        });
        expect(locate).toHaveBeenCalledTimes(2);
        visibility = "hidden";
        document.dispatchEvent(new Event("visibilitychange"));
        changeEpisode(2);
        await act(async () => { firstRefresh.reject(new Error("503")); });
        expect(API.getWorkspace).toHaveBeenCalledTimes(1);
        visibility = "visible";
        document.dispatchEvent(new Event("visibilitychange"));
        await waitFor(() => expect(API.getWorkspace).toHaveBeenCalledTimes(2));
        expect(API.getWorkspace).toHaveBeenLastCalledWith("demo", {
          episodes: expect.arrayContaining([1, 2]), signal: expect.any(AbortSignal),
        });
        act(() => {
          stream.options?.onSnapshot?.({
            project_name: "demo", fingerprint: "fp-bg-2", generated_at: "2026-03-01T00:01:00Z",
          });
        });
        await waitFor(() => expect(API.getWorkspace).toHaveBeenCalledTimes(3));
        expect(API.getWorkspace).toHaveBeenLastCalledWith("demo", {
          episodes: expect.arrayContaining([1, 2]), signal: expect.any(AbortSignal),
        });
        release();
      } finally {
        if (originalVisibility) {
          Object.defineProperty(document, "visibilityState", originalVisibility);
        } else {
          delete (document as { visibilityState?: DocumentVisibilityState }).visibilityState;
        }
      }
    });

    it("SSE snapshot 到来后唤醒 item-locations 中处于 unloaded 的条目重查", async () => {
      const stream = mockProjectEventStream();
      const locateSpy = vi
        .spyOn(API, "locateItems")
        .mockResolvedValueOnce({
          items: [{ episode: 2, item_id: "E2S01", position: null, status: "unloaded" }],
        })
        .mockResolvedValueOnce({
          items: [{ episode: 2, item_id: "E2S01", position: 1, status: "found" }],
        });

      renderHarness("/");
      const release = useItemLocationsStore.getState().registerVisible("demo", ["E2S01"]);
      await waitFor(() => expect(locateSpy).toHaveBeenCalledTimes(1));
      expect(useItemLocationsStore.getState().getLocation("demo", "E2S01")?.status).toBe("unloaded");

      act(() => {
        stream.options?.onSnapshot?.({
          project_name: "demo",
          fingerprint: "fp-snap-1",
          generated_at: "2026-03-01T00:00:00Z",
        });
      });

      await waitFor(() => {
        expect(locateSpy).toHaveBeenCalledTimes(2);
        expect(useItemLocationsStore.getState().getLocation("demo", "E2S01")).toEqual({
          episode: 2,
          item_id: "E2S01",
          position: 1,
          status: "found",
        });
      });
      release();
    });
  });
});
