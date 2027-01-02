import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router, useLocation } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API, type ProjectEventStreamOptions } from "@/api";
import { withAuth } from "@/api/transport";
import { useProjectEventsSSE } from "./useProjectEventsSSE";
import { useAppStore } from "@/stores/app-store";
import { useItemLocationsStore } from "@/stores/item-locations-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import type { ProjectChange } from "@/types";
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

const changes = vi.fn();

function HookHarness({ projectName }: { projectName: string }) {
  useProjectEventsSSE(projectName, changes);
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
    changes.mockClear();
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

  it("avoids the reconnect reload storm when Last-Event-ID resumes cleanly", async () => {
    const activeTasksSpy = vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
    const listTasksSpy = vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
    const statsSpy = vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: useTasksStore.getInitialState().stats });
    const materialsListener = vi.fn();
    window.addEventListener("project-materials-change", materialsListener);
    useTasksStore.getState().setRefreshScope({ projectName: "demo" });
    try {
      const stream = mockProjectEventStream();
      renderHarness();
      act(() => {
        stream.options?.onSnapshot?.({
          project_name: "demo",
          fingerprint: "fp-1",
          generated_at: "2026-03-01T00:00:00Z",
        });
      });

      const trashRevBefore = useAppStore.getState().trashRevision;
      const gridRevBefore = useAppStore.getState().gridsRevision;

      // 5 clean Last-Event-ID flaps emit `resumed` instead of full `snapshot` -> zero extra HTTP calls.
      for (let flap = 0; flap < 5; flap++) {
        await act(async () => {
          stream.options?.onResumed?.({
            project_name: "demo",
            fingerprint: "fp-1",
            replayed: 0,
            generated_at: "2026-03-01T00:00:01Z",
          });
        });
      }

      expect(API.getWorkspace).not.toHaveBeenCalled();
      expect(activeTasksSpy).not.toHaveBeenCalled();
      expect(listTasksSpy).not.toHaveBeenCalled();
      expect(statsSpy).not.toHaveBeenCalled();
      expect(materialsListener).not.toHaveBeenCalled();
      expect(useAppStore.getState().trashRevision).toBe(trashRevBefore);
      expect(useAppStore.getState().gridsRevision).toBe(gridRevBefore);
    } finally {
      window.removeEventListener("project-materials-change", materialsListener);
      useTasksStore.getState().setRefreshScope(null);
    }
  });

  it("coalesces 50-shot completion bursts into leading + trailing task and workspace refreshes", async () => {
    vi.useFakeTimers();
    const activeTasksSpy = vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
    vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
    vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: useTasksStore.getInitialState().stats });
    useTasksStore.getState().setRefreshScope({ projectName: "demo" });
    useProjectsStore.getState().setCurrentProject("demo", {
      ...makeGetWorkspaceResult("Demo").project,
      episodes: [{ episode: 1, title: "EP1", script_file: "scripts/episode_1.json" }],
    });
    try {
      const stream = mockProjectEventStream();
      renderHarness("/episodes/1");

      for (let i = 1; i <= 50; i++) {
        await act(async () => {
          stream.options?.onChanges?.({
            project_name: "demo",
            batch_id: `burst-${i}`,
            fingerprint: `fp-${i}`,
            generated_at: "2026-03-01T00:00:00Z",
            source: "worker",
            origin: { kind: "worker", task_id: `t-${i}` },
            changes: [
              {
                entity_type: "task",
                action: "task_succeeded",
                entity_id: `t-${i}`,
                label: `t-${i}`,
                important: false,
                task_type: "storyboard",
              },
              {
                entity_type: "shot",
                action: "storyboard_ready",
                entity_id: `E1S${String(i).padStart(2, "0")}`,
                episode: 1,
                label: `镜头 ${i}`,
                important: true,
              },
            ],
          });
        });
      }

      // Leading edge fired once immediately; remaining 49 burst events coalesced pending trailing flush.
      expect(activeTasksSpy).toHaveBeenCalledTimes(1);
      expect(API.getWorkspace).toHaveBeenCalledTimes(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(350);
      });

      // Trailing edge flushed once -> 2 rounds total instead of 50!
      expect(activeTasksSpy).toHaveBeenCalledTimes(2);
      expect(API.getWorkspace).toHaveBeenCalledTimes(2);
      expect(changes).toHaveBeenCalledTimes(50);
    } finally {
      vi.useRealTimers();
      useTasksStore.getState().setRefreshScope(null);
    }
  });

  it("reports the failure without navigating when refresh fails with a non-null focus target", async () => {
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
    expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);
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
    expect(screen.getByTestId("location")).toHaveTextContent(/^\/$/);
  });

  it.each(["self", "other", "agent", "worker"] as const)(
    "刷新受影响的集，保留当前视图，仅为外来写入提示变更 (%s)",
    async (writer) => {
      const windowId = new Headers(withAuth({ method: "POST" }).headers)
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
      const changed = expect.objectContaining({ target });
      expect(changes.mock.calls).toEqual(writer === "self" ? [] : [[[changed]]]);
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

    it.each([
      ["重连", true, false],
      ["素材生成", false, true],
      ["重连并收到素材生成", true, true],
    ] as const)("隐藏期间%s，恢复可见后只刷新一次项目素材", (_, reconnect, generated) => {
      const stream = mockProjectEventStream();
      const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
      const materials = vi.fn();
      window.addEventListener("project-materials-change", materials);
      try {
        renderHarness();
        const snapshot = { project_name: "demo", fingerprint: "same", generated_at: "2026-03-01T00:00:00Z" };
        act(() => {
          stream.options?.onSnapshot?.(snapshot);
          if (reconnect) stream.options?.onSnapshot?.(snapshot);
        });
        if (generated) emit(stream, [taskChange({ task_type: "free_image" })]);
        expect(materials).not.toHaveBeenCalled();
        visibility.mockReturnValue("visible");
        act(() => { document.dispatchEvent(new Event("visibilitychange")); });
        expect(materials).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ detail: "demo" }));
      } finally {
        visibility.mockRestore();
        window.removeEventListener("project-materials-change", materials);
      }
    });

    it("标签页隐藏期间收到参考视频任务成功，恢复可见后补拉任务", async () => {
      const stream = mockProjectEventStream();
      const activeTasksSpy = vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
      vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
      vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: useTasksStore.getInitialState().stats });
      useTasksStore.setState(useTasksStore.getInitialState(), true);
      useTasksStore.getState().setRefreshScope({ projectName: "demo" });

      const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
      try {
        renderHarness("/episodes/1");
        emit(stream, [
          taskChange({ action: "task_succeeded", task_type: "reference_video", episode: 1 }),
        ]);
        expect(activeTasksSpy).not.toHaveBeenCalled();

        visibility.mockReturnValue("visible");
        act(() => {
          document.dispatchEvent(new Event("visibilitychange"));
        });

        await waitFor(() => {
          expect(useTasksStore.getState().connected).toBe(true);
        });
        expect(activeTasksSpy).toHaveBeenCalledTimes(1);
      } finally {
        visibility.mockRestore();
        useTasksStore.getState().setRefreshScope(null);
      }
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
