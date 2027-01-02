import { Profiler, type ProfilerOnRenderCallback } from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { projectsApi } from "@/api/projects";
import * as SortableMod from "@/components/shared/sortable/SortableList";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import { makeNarrationSegment, makeWorkspaceResponse } from "@/test/factories";
import { FakeSseStream } from "@/test/fakeSseStream";
import { StudioWorkbench } from "../StudioWorkbench";
import { useStudioStore } from "../studio-store";
import { shotsViewKey, type ShotsView } from "./episode-shots";

describe("Storyboard stage render isolation and windowing (400 shots)", () => {
  beforeEach(() => {
    Object.defineProperty(document.documentElement, "clientWidth", { value: 1440, configurable: true });
    Object.defineProperty(window, "innerWidth", { value: 1440, writable: true, configurable: true });
    useStudioStore.setState(useStudioStore.getInitialState(), true);
    useAppStore.setState(useAppStore.getInitialState(), true);
    useTasksStore.setState(useTasksStore.getInitialState(), true);
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);

    const segments = Array.from({ length: 400 }, (_, idx) =>
      makeNarrationSegment({
        segment_id: `E1S${String(idx + 1).padStart(3, "0")}`,
        novel_text: `镜头 ${idx + 1} 旁白`,
      }),
    );

    vi.spyOn(projectsApi, "getPendingItems").mockResolvedValue({ pending_items: [] });
    vi.spyOn(API, "openProjectEventStream").mockImplementation(() => new FakeSseStream());
    vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [] });
    vi.spyOn(API, "listAssistantSkills").mockResolvedValue({ skills: [] });
    vi.spyOn(API, "batchesForTasks").mockResolvedValue([]);
    vi.spyOn(API, "listGrids").mockResolvedValue([]);
    vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
    vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
    vi.spyOn(API, "getTaskStats").mockResolvedValue({
      stats: { queued: 0, running: 0, succeeded: 0, failed: 0, cancelled: 0, total: 0 },
    });
    vi.spyOn(API, "estimateGeneration").mockResolvedValue({
      targets: [],
      skipped: [],
      estimated_cost: null,
      unpriced_count: 0,
    });
    vi.spyOn(API, "getWorkspace").mockResolvedValue(
      makeWorkspaceResponse({
        title: "Mega",
        content_mode: "narration",
        style: "",
        characters: {},
        episodes: [
          {
            episode: 1,
            title: "第1集",
            script_file: "scripts/episode_1.json",
            script_status: "generated",
            status: "in_production",
            item_count: 400,
            duration_seconds: 1600,
            storyboards: { total: 400, available: 400 },
            videos: { total: 400, available: 0 },
          },
        ],
      }),
    );
    vi.spyOn(API, "getScript").mockResolvedValue({
      script: {
        episode: 1,
        title: "第1集",
        content_mode: "narration",
        novel: { title: "n", chapter: "c" },
        segments,
      },
      revision: 1,
    });
    vi.spyOn(API, "getEpisodeShotStatus").mockResolvedValue({ episode: 1, shots: {} });
    vi.spyOn(API, "locateItems").mockResolvedValue({ items: [] });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    FakeSseStream.reset();
  });

  it("windows filmstrip & grid tiles, pauses hidden filmstrip behind ShotGrid, and isolates 1-shot & 1-checkbox updates", async () => {
    const sortableSpy = vi.spyOn(SortableMod, "SortableItem");
    let commits = 0;
    const onRender: ProfilerOnRenderCallback = () => {
      commits += 1;
    };

    const router = memoryLocation({ path: "/app/studio/mega/episodes/1/shots", record: true });
    await act(async () => {
      render(
        <Profiler id="shots-stage" onRender={onRender}>
          <Router hook={router.hook} searchHook={router.searchHook}>
            <StudioWorkbench />
          </Router>
        </Profiler>,
      );
    });

    await screen.findByRole("button", { name: "E1S001" }, { timeout: 10000 });
    // Let initial mount status/evaluation fetches settle before measuring steady-state interactions.
    await act(async () => {
      await Promise.resolve();
    });

    // 1) Filmstrip is windowed (does not mount all 400 tiles at once)
    const mountedStripTiles = document.querySelectorAll('[data-testid="shot-strip-scroll"] [data-shot-id]');
    expect(mountedStripTiles.length).toBeGreaterThan(5);
    expect(mountedStripTiles.length).toBeLessThan(60);

    // 2) Selecting 1 filmstrip shot ONLY re-renders the 2 affected tiles (previous + new selection)
    commits = 0;
    sortableSpy.mockClear();
    const shot5 = document.querySelector('[data-testid="shot-strip-scroll"] [data-shot-id="E1S005"]') as HTMLButtonElement;
    expect(shot5).toBeTruthy();
    await act(async () => {
      fireEvent.click(shot5);
    });
    expect(shot5).toHaveAttribute("aria-pressed", "true");
    expect(commits).toBeGreaterThanOrEqual(1);
    expect(sortableSpy.mock.calls.length).toBeLessThanOrEqual(2);

    // 3) Opening ShotGrid pauses filmstrip (0 mounted strip tiles behind the grid) and windows grid cards
    const viewKey = shotsViewKey(1);
    const gridView: ShotsView = {
      query: "",
      filter: "all",
      grid: true,
      selecting: true,
      picked: [],
      preview: "image",
      viewing: false,
    };
    await act(async () => {
      useStudioStore.getState().setViewState(viewKey, gridView);
    });
    await screen.findByTestId("shot-grid", {}, { timeout: 10000 });

    expect(document.querySelectorAll('[data-testid="shot-strip-scroll"] [data-shot-id]').length).toBe(0);
    const mountedGridTiles = document.querySelectorAll('[data-testid="shot-grid"] [data-shot-id]');
    expect(mountedGridTiles.length).toBeGreaterThan(10);
    expect(mountedGridTiles.length).toBeLessThan(120);

    // 4) Toggling 1 checkbox in ShotGrid ONLY re-renders that 1 tile (NOT 400 or 800!)
    commits = 0;
    sortableSpy.mockClear();
    const gridShot3 = document.querySelector('[data-testid="shot-grid"] [data-shot-id="E1S003"]') as HTMLButtonElement;
    expect(gridShot3).toBeTruthy();
    await act(async () => {
      fireEvent.click(gridShot3);
    });
    expect(gridShot3).toHaveAttribute("aria-checked", "true");
    expect(commits).toBeGreaterThanOrEqual(1);
    expect(sortableSpy).toHaveBeenCalledTimes(1);
  });

  it("locates target shots and consumes pendingShotHref on notification jump A -> B (in-window and offscreen) on an already-mounted filmstrip", async () => {
    const scrollIntoViewSpy = vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(() => {});
    const router = memoryLocation({ path: "/app/studio/mega/episodes/1/shots?shot=E1S001", record: true });

    await act(async () => {
      render(
        <Router hook={router.hook} searchHook={router.searchHook}>
          <StudioWorkbench />
        </Router>,
      );
    });

    await screen.findByRole("button", { name: "E1S001" }, { timeout: 10000 });
    await act(async () => {
      await Promise.resolve();
    });

    const openNotificationForShot = async (shotId: string) => {
      act(() => {
        useAppStore.getState().clearWorkspaceNotifications();
        useAppStore.getState().pushNotification(`镜头 ${shotId} 已完成`, "info", {
          target: { kind: "shot", episode_id: 1, shot_id: shotId },
        });
      });
      const topBar = within(screen.getByTestId("studio-topbar"));
      fireEvent.click(topBar.getByRole("button", { name: /工作区通知/ }));
      return screen.findByRole("button", { name: "查看" });
    };

    // 1) In-window notification jump: E1S001 -> E1S008 on already-mounted filmstrip
    scrollIntoViewSpy.mockClear();
    const viewBtnInWindow = await openNotificationForShot("E1S008");
    await act(async () => {
      fireEvent.click(viewBtnInWindow);
    });
    const shot8 = document.querySelector('[data-testid="shot-strip-scroll"] [data-shot-id="E1S008"]') as HTMLButtonElement;
    expect(shot8).toBeTruthy();
    expect(shot8).toHaveAttribute("aria-pressed", "true");
    expect(scrollIntoViewSpy.mock.contexts).toContain(shot8);
    expect(useStudioStore.getState().pendingShotHref).toBeNull();

    // 2) Offscreen notification jump: E1S008 -> E1S250 in a 400-shot windowed filmstrip
    scrollIntoViewSpy.mockClear();
    const viewBtnOffscreen = await openNotificationForShot("E1S250");
    await act(async () => {
      fireEvent.click(viewBtnOffscreen);
    });
    const shot250 = document.querySelector('[data-testid="shot-strip-scroll"] [data-shot-id="E1S250"]') as HTMLButtonElement;
    expect(shot250).toBeTruthy();
    expect(shot250).toHaveAttribute("aria-pressed", "true");
    expect(scrollIntoViewSpy.mock.contexts).toContain(shot250);
    expect(useStudioStore.getState().pendingShotHref).toBeNull();

    // Subsequent re-render keeps E1S250 mounted in the filmstrip window (does not snap back to index 0)
    await act(async () => {
      fireEvent.keyDown(window, { key: "ArrowRight" });
    });
    expect(document.querySelector('[data-testid="shot-strip-scroll"] [data-shot-id="E1S251"]')).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});
