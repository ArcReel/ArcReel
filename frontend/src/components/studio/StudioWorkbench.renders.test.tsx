import { Profiler } from "react";
import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { projectsApi } from "@/api/projects";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { defaultTaskStats, useTasksStore } from "@/stores/tasks-store";
import { makeNarrationSegment, makeTask, makeWorkspaceResponse } from "@/test/factories";
import { FakeSseStream } from "@/test/fakeSseStream";
import type { TaskItem } from "@/types";
import { useStudioStore } from "./studio-store";
import { StudioWorkbench } from "./StudioWorkbench";

function buildTasks(count: number): TaskItem[] {
  return Array.from({ length: count }, (_, idx) =>
    makeTask({
      task_id: `t-${idx}`,
      project_name: "mega",
      task_type: "storyboard",
      media_type: "image",
      resource_id: `E${(idx % 50) + 1}S${String((idx % 20) + 1).padStart(2, "0")}`,
      status: idx < 5 ? "running" : "succeeded",
      updated_at: `2026-08-01T00:00:${String(idx % 60).padStart(2, "0")}Z`,
    }),
  );
}

describe("StudioWorkbench root re-render isolation", () => {
  beforeEach(() => {
    useStudioStore.setState(useStudioStore.getInitialState(), true);
    useAppStore.setState(useAppStore.getInitialState(), true);
    useTasksStore.setState(useTasksStore.getInitialState(), true);
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);

    const episodes = Array.from({ length: 50 }, (_, idx) => ({
      episode: idx + 1,
      title: `第${idx + 1}集`,
      script_file: `scripts/episode_${idx + 1}.json`,
      script_status: "generated" as const,
      status: "in_production" as const,
      item_count: 20,
      duration_seconds: 120,
      storyboards: { total: 20, available: 10 },
      videos: { total: 20, available: 0 },
    }));

    const segments = Array.from({ length: 20 }, (_, idx) =>
      makeNarrationSegment({
        segment_id: `E1S${String(idx + 1).padStart(2, "0")}`,
        novel_text: `镜头 ${idx + 1}`,
      }),
    );

    vi.spyOn(projectsApi, "getPendingItems").mockResolvedValue({ pending_items: [] });
    vi.spyOn(API, "openProjectEventStream").mockImplementation(() => new FakeSseStream());
    vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [] });
    vi.spyOn(API, "getWorkspace").mockResolvedValue(
      makeWorkspaceResponse({
        title: "Mega",
        content_mode: "narration",
        style: "",
        characters: {},
        episodes,
      }),
    );
    vi.spyOn(API, "getScript").mockResolvedValue({
      episode: 1,
      title: "第1集",
      content_mode: "narration",
      novel: { title: "n", chapter: "c" },
      segments,
    } as never);
    vi.spyOn(API, "locateItems").mockResolvedValue({ items: [] });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    FakeSseStream.reset();
  });

  it("0 root StudioWorkbench commits on identical 3s task polls, fingerprint updates, and shot-search typing, while failure notifications still fire", async () => {
    const initialTasks = buildTasks(200);
    const activeTasks = initialTasks.filter((t) => t.status === "running");
    const stats = { ...defaultTaskStats, running: activeTasks.length, succeeded: 195, total: 200 };

    vi.spyOn(API, "listTasks").mockImplementation(async () => ({
      items: initialTasks.map((t) => ({ ...t })),
      total: initialTasks.length,
      page: 1,
      page_size: 200,
    }));
    vi.spyOn(API, "getActiveTasks").mockImplementation(async () => ({
      items: activeTasks.map((t) => ({ ...t })),
      truncated: false,
    }));
    vi.spyOn(API, "getTaskStats").mockImplementation(async () => ({ stats: { ...stats } }));

    const commits: Array<{ phase: string; actualDuration: number }> = [];
    const onRender = (_id: string, phase: string, actualDuration: number) => {
      commits.push({ phase, actualDuration });
    };

    const router = memoryLocation({ path: "/app/studio/mega/episodes/1/shots", record: true });
    await act(async () => {
      render(
        <Router hook={router.hook} searchHook={router.searchHook}>
          <Profiler id="studio-workbench-root" onRender={onRender}>
            <StudioWorkbench />
          </Profiler>
        </Router>,
      );
    });
    // Wait for initial async workspace + task bootstrap to settle
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    // 1) 3 identical 3s task polls -> 0 root commits
    commits.length = 0;
    for (let i = 0; i < 3; i++) {
      await act(async () => {
        await useTasksStore.getState().refreshTasks();
      });
    }
    expect(commits).toHaveLength(0);

    // 2) 3 unrelated updateAssetFingerprints calls -> 0 root commits
    commits.length = 0;
    for (let i = 0; i < 3; i++) {
      act(() => {
        useProjectsStore.getState().updateAssetFingerprints({ [`storyboards/E1S0${i + 1}.png`]: 1_000_000 + i });
      });
    }
    expect(commits).toHaveLength(0);

    // 3) 3 shot-search setViewState keystrokes -> 0 root commits
    commits.length = 0;
    for (const query of ["a", "ab", "abc"]) {
      act(() => {
        useStudioStore.getState().setViewState("shots:1", { search: query });
      });
    }
    expect(commits).toHaveLength(0);

    // 4) A task transitions from running -> failed -> failure notification still fires reliably
    const failedTask: TaskItem = {
      ...initialTasks[0],
      status: "failed",
      error_message: "generation timeout",
      updated_at: "2026-08-01T00:10:00Z",
    };
    const nextList = [failedTask, ...initialTasks.slice(1)];
    const nextActive = nextList.filter((t) => t.status === "running");
    vi.mocked(API.listTasks).mockResolvedValueOnce({
      items: nextList,
      total: nextList.length,
      page: 1,
      page_size: 200,
    });
    vi.mocked(API.getActiveTasks).mockResolvedValueOnce({ items: nextActive, truncated: false });
    vi.mocked(API.getTaskStats).mockResolvedValueOnce({
      stats: { ...defaultTaskStats, running: nextActive.length, succeeded: 195, failed: 1, total: 200 },
    });

    await act(async () => {
      await useTasksStore.getState().refreshTasks();
    });
    expect(useAppStore.getState().workspaceNotifications).toHaveLength(1);
    expect(useAppStore.getState().workspaceNotifications[0].tone).toBe("error");

    // 5) Subsequent identical poll after failure -> 0 commits again
    commits.length = 0;
    vi.mocked(API.listTasks).mockResolvedValueOnce({
      items: nextList.map((t) => ({ ...t })),
      total: nextList.length,
      page: 1,
      page_size: 200,
    });
    vi.mocked(API.getActiveTasks).mockResolvedValueOnce({
      items: nextActive.map((t) => ({ ...t })),
      truncated: false,
    });
    vi.mocked(API.getTaskStats).mockResolvedValueOnce({
      stats: { ...defaultTaskStats, running: nextActive.length, succeeded: 195, failed: 1, total: 200 },
    });
    await act(async () => {
      await useTasksStore.getState().refreshTasks();
    });
    expect(commits).toHaveLength(0);
  });
});
