import { createDeferred } from "@/test/deferred";
import { seedTaskState } from "@/test/task-state";
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { useTaskFailureNotifications } from "@/hooks/useTaskFailureNotifications";
import { API } from "@/api";
import { useItemLocationsStore } from "@/stores/item-locations-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import { useAppStore } from "@/stores/app-store";
import type { ProjectData, TaskItem } from "@/types";

function Harness({ project }: { project: string }) {
  useTaskFailureNotifications(project);
  return null;
}

function task(overrides: Partial<TaskItem>): TaskItem {
  return {
    task_id: "t1",
    project_name: "demo",
    task_type: "storyboard",
    media_type: "image",
    resource_id: "E1S01",
    resource_type: null,
    script_file: "ep1.json",
    payload: {},
    status: "running",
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

const PROJECT = {
  episodes: [{ episode: 1, title: "E1", script_file: "scripts/ep1.json" }],
} as unknown as ProjectData;

describe("useTaskFailureNotifications", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    seedTaskState({ tasks: [], connected: true, refreshScope: { projectName: "demo" } });
    useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: PROJECT });
  });

  afterEach(async () => { await i18n.changeLanguage("zh"); });

  it("ignores historical failures on each entry from a connected lobby", () => {
    const history = task({ status: "failed", position: 1 });
    for (const visit of [1, 2]) {
      seedTaskState({ refreshScope: { projectName: null }, tasks: [], connected: true });
      const view = render(<Harness project="demo" />);
      act(() => useTasksStore.getState().setRefreshScope({ projectName: "demo" }));
      act(() => seedTaskState({ connected: true, tasks: [history] }));
      expect(useAppStore.getState().workspaceNotifications).toHaveLength(0);
      act(() => seedTaskState({ tasks: [history, { ...history, task_id: `new-${visit}` }] }));
      expect(useAppStore.getState().workspaceNotifications).toHaveLength(1);
      view.unmount();
      useAppStore.getState().clearWorkspaceNotifications();
    }
  });

  it("does not notify for pre-existing failures on baseline, then notifies once for a new failure", async () => {
    vi.spyOn(API, "locateItems").mockResolvedValue({ items: [] });
    seedTaskState({ tasks: [task({ task_id: "old", status: "failed" })] });
    render(<Harness project="demo" />);
    expect(useAppStore.getState().workspaceNotifications).toHaveLength(0);

    act(() => {
      seedTaskState({
        tasks: [
          task({ task_id: "old", status: "failed" }),
          task({ task_id: "fresh", status: "failed", resource_id: "E1S02" }),
        ],
      });
    });
    await waitFor(() => expect(useAppStore.getState().workspaceNotifications).toHaveLength(1));
    expect(useAppStore.getState().workspaceNotifications[0].target).toMatchObject({ kind: "shot", shot_id: "E1S02", episode_id: 1 });
  });

  it("ignores tasks from other projects", () => {
    seedTaskState({ tasks: [task({ project_name: "other", status: "running" })] });
    render(<Harness project="demo" />);
    act(() => {
      seedTaskState({ tasks: [task({ project_name: "other", status: "failed" })] });
    });
    expect(useAppStore.getState().workspaceNotifications).toHaveLength(0);
  });

  it("updates the same legacy failure after a cold lookup and a snapshot", async () => {
    const store = useItemLocationsStore.getState();
    store.reset("demo");
    useProjectsStore.setState({ currentScripts: {} });
    const locate = vi.spyOn(API, "locateItems")
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce({ items: [{ item_id: "E1S01", episode: null, position: null, status: "unloaded" }] })
      .mockResolvedValue({ items: [{ item_id: "E1S01", episode: 1, position: 7, status: "found" }] });
    seedTaskState({ tasks: [task({})] });
    render(<Harness project="demo" />);
    act(() => seedTaskState({ tasks: [task({ status: "failed" })] }));
    await waitFor(() => expect(useAppStore.getState().workspaceNotifications).toHaveLength(1));
    const { id } = useAppStore.getState().workspaceNotifications[0];
    act(() => store.notifySnapshotReady("demo", false));
    await waitFor(() => expect(store.getLocation("demo", "E1S01")?.status).toBe("unloaded"));
    act(() => store.notifySnapshotReady("demo", false));
    await waitFor(() => expect(useAppStore.getState().workspaceNotifications).toMatchObject([
      { id, text: expect.stringContaining("E1 · 7") },
    ]));
    act(() => store.notifySnapshotReady("demo", false));
    expect(locate).toHaveBeenCalledTimes(3);
  });

  it("keeps the item ID after an episode invalidates an in-flight lookup", async () => {
    const store = useItemLocationsStore.getState();
    store.reset("demo");
    useProjectsStore.setState({
      currentScripts: {
        "ep1.json": { episode: 1, title: "E1", content_mode: "narration", novel: { title: "", chapter: "" }, segments: [] },
      },
    });
    const stale = createDeferred<Awaited<ReturnType<typeof API.locateItems>>>();
    const locate = vi.spyOn(API, "locateItems")
      .mockReturnValueOnce(stale.promise)
      .mockResolvedValue({ items: [{ item_id: "E1S01", episode: 1, position: 7, status: "found" }] });
    seedTaskState({ tasks: [task({})] });
    render(<Harness project="demo" />);
    act(() => seedTaskState({ tasks: [task({ status: "failed" })] }));
    expect(locate).toHaveBeenCalledTimes(1);
    act(() => store.invalidateEpisodes("demo", [1]));
    const { id } = useAppStore.getState().workspaceNotifications[0];
    await act(async () => stale.resolve({ items: [{ item_id: "E1S01", episode: 1, position: 5, status: "found" }] }));
    expect(useAppStore.getState().workspaceNotifications).toMatchObject([
      { id, text: expect.stringContaining("E1 · S01") },
    ]);
    act(() => store.notifySnapshotReady("demo", false));
    await waitFor(() => expect(useAppStore.getState().workspaceNotifications).toMatchObject([
      { id, text: expect.stringContaining("E1 · 7") },
    ]));
    act(() => store.notifySnapshotReady("demo", false));
    expect(locate).toHaveBeenCalledTimes(2);
  });

  it.each(["unmount", "switch project"])("cancels a pending snapshot retry on %s", async (action) => {
    const store = useItemLocationsStore.getState();
    store.reset("demo");
    useProjectsStore.setState({ currentScripts: {} });
    const locate = vi.spyOn(API, "locateItems").mockResolvedValue({
      items: [{ item_id: "E1S01", episode: null, position: null, status: "unloaded" }],
    });
    seedTaskState({ tasks: [task({})] });
    const view = render(<Harness project="demo" />);
    act(() => seedTaskState({ tasks: [task({ status: "failed" })] }));
    await waitFor(() => expect(useAppStore.getState().workspaceNotifications).toHaveLength(1));
    if (action === "unmount") view.unmount();
    else view.rerender(<Harness project="other" />);
    act(() => store.notifySnapshotReady("demo", false));
    expect(locate).toHaveBeenCalledTimes(1);
  });

});
