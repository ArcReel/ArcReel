import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router, useLocation } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API, type ProjectEventStreamOptions } from "@/api";
import { withAuth } from "@/api/transport";
import { GridPreviewView } from "@/components/canvas/grid/GridPreviewView";
import { useProjectEventsSSE } from "./useProjectEventsSSE";
import { useAppStore } from "@/stores/app-store";
import { useItemLocationsStore } from "@/stores/item-locations-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useCostStore } from "@/stores/cost-store";
import { useTasksStore } from "@/stores/tasks-store";
import type { ProjectChange } from "@/types";
import { seedTasks } from "@/test/task-state";
import { makeNarrationSegment, makeTask, makeWorkspaceResponse } from "@/test/factories";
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

  it("网格不在项目指纹内，重连时重读已打开的网格列表，隐藏期间合并到恢复可见时", async () => {
    const stream = mockProjectEventStream();
    const list = vi.spyOn(API, "listGrids").mockResolvedValue([]);
    vi.spyOn(API, "getGridCapability").mockResolvedValue({ large_grid_allowed: false, max_cell_count: 9 });
    const snapshot = () => stream.options?.onSnapshot?.({
      project_name: "demo", fingerprint: "same", generated_at: "2026-03-01T00:00:00Z",
    });
    renderHarness();
    render(<GridPreviewView projectName="demo" episode={1} segments={[makeNarrationSegment()]} contentMode="narration" />);
    await act(async () => { snapshot(); });
    expect(list).toHaveBeenCalledTimes(1);
    await act(async () => { snapshot(); });
    expect(list).toHaveBeenCalledTimes(2);

    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    try {
      act(() => { snapshot(); snapshot(); });
      expect(list).toHaveBeenCalledTimes(2);
      visibility.mockReturnValue("visible");
      await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
      expect(list).toHaveBeenCalledTimes(3);
    } finally {
      visibility.mockRestore();
    }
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
        origin: { kind: "unknown" },
        changes: [
          {
            entity_type: "character",
            action: "created",
            entity_id: "hero",
            label: "角色「hero」",
            target: { kind: "asset", asset_type: "character", asset_id: "hero" },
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

  it.each(["self", "other", "agent", "worker"] as const)(
    "刷新受影响的集，保留当前视图和选择，仅为外来写入提供可点击的通知 (%s)",
    async (writer) => {
      const windowId = new Headers(withAuth("/projects/demo/script-edits", { method: "POST" }).headers)
        .get("X-ArcReel-Window-Id");
      expect(windowId).toBeTruthy();
      const origin = writer === "agent" ? { kind: "agent", session_id: "agent-2" } as const
        : writer === "worker" ? { kind: "worker", task_id: "task-2" } as const
        : { kind: "webui", window_id: writer === "self" ? windowId : "another" } as const;
      const stream = mockProjectEventStream();
      useProjectsStore.getState().setCurrentProject("demo", {
        ...makeGetWorkspaceResult("Demo").project,
        episodes: [1, 2].map((episode) => ({ episode, title: String(episode), script_file: `episode_${episode}.json` })),
      });
      renderHarness("/episodes/1");
      useAppStore.getState().triggerScrollTo({ type: "segment", id: "E1S05" });
      const target = { kind: "shot", episode_id: 2, shot_id: "E2U8", shot_number: "03", version: 7 } as const;
      await act(async () => {
        stream.options?.onChanges?.({
          project_name: "demo", batch_id: "b", fingerprint: "fp", generated_at: "2026-03-01T00:00:00Z",
          source: origin.kind === "webui" ? "webui" : "worker", origin,
          changes: [{
            entity_type: "reference_unit", entity_id: "E2U8", episode: 2, target, important: true,
            action: writer === "worker" ? "reference_video_ready" : "updated", label: "镜头",
          }],
        });
      });
      expect(API.getWorkspace).toHaveBeenCalledWith("demo", { episodes: [2], signal: expect.any(AbortSignal) });
      expect(screen.getByTestId("location")).toHaveTextContent("/episodes/1");
      const state = useAppStore.getState();
      expect(state.scrollTarget?.id).toBe("E1S05");
      expect(state.workspaceNotifications.map((n) => n.target)).toEqual(writer === "self" ? [] : [target]);
    },
  );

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
            origin: { kind: "worker" },
            changes: [
              {
                entity_type: entityType,
                action,
                entity_id: entityId,
                label,
                episode: 1,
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
            origin: { kind: "worker" },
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
            origin: { kind: "worker" },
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
            origin: { kind: "unknown" },
            changes: [
              {
                entity_type: "episode",
                episode,
                action: "updated",
                entity_id: String(episode),
                label: `第 ${episode} 集`,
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
