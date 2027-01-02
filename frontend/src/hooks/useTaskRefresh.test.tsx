import * as sse from "@/utils/sse-stream";
import { FakeSseStream } from "@/test/fakeSseStream";
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useTaskRefresh, computeTaskPollDelayMs } from "@/hooks/useTaskRefresh";
import { selectRecentTasks, useTasksStore } from "@/stores/tasks-store";
import { makeTask } from "@/test/factories";

describe("useTaskRefresh", () => {
  beforeEach(() => {
    useTasksStore.setState(useTasksStore.getInitialState(), true);
    vi.spyOn(API, "getActiveTasks").mockResolvedValue({items: [], truncated: false});
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("polls on mount, updates store, and cleans up on unmount", async () => {
    const stats = {
      queued: 1,
      running: 0,
      succeeded: 0,
      failed: 0,
      cancelled: 0,
      total: 1,
    };
    const listSpy = vi.spyOn(API, "listTasks").mockResolvedValue({
      items: [makeTask({ project_name: "demo" })],
      total: 1,
      page: 1,
      page_size: 200,
    });
    const statsSpy = vi.spyOn(API, "getTaskStats").mockResolvedValue(
      { stats } as any,
    );

    const { unmount } = renderHook(() => useTaskRefresh("demo"));

    await act(async () => {});

    expect(listSpy).toHaveBeenCalledTimes(1);
    expect(statsSpy).toHaveBeenCalledTimes(1);
    expect(selectRecentTasks(useTasksStore.getState())).toHaveLength(1);
    expect(useTasksStore.getState().stats).toEqual(stats);
    expect(useTasksStore.getState().connected).toBe(true);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(listSpy).toHaveBeenCalledTimes(2);

    unmount();
    expect(useTasksStore.getState().connected).toBe(false);
  });

  it("sets connected=false on fetch error and retries on next interval", async () => {
    const listSpy = vi.spyOn(API, "listTasks").mockRejectedValueOnce(new Error("network"));
    vi.spyOn(API, "getTaskStats").mockRejectedValueOnce(new Error("network"));

    renderHook(() => useTaskRefresh("demo"));

    await act(async () => {});

    expect(useTasksStore.getState().connected).toBe(false);

    listSpy.mockResolvedValueOnce({ items: [], total: 0, page: 1, page_size: 200 });
    vi.spyOn(API, "getTaskStats").mockResolvedValueOnce({ stats: { queued: 0, running: 0, succeeded: 0, failed: 0, total: 0 } } as any);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });

    expect(useTasksStore.getState().connected).toBe(true);
  });

  it("applies exponential backoff (3s -> 6s -> 12s -> 24s -> 30s) while offline and recovers immediately on online event", async () => {
    expect(computeTaskPollDelayMs(false, true, 1)).toBe(3000);
    expect(computeTaskPollDelayMs(false, true, 2)).toBe(6000);
    expect(computeTaskPollDelayMs(false, true, 3)).toBe(12000);
    expect(computeTaskPollDelayMs(false, true, 4)).toBe(24000);
    expect(computeTaskPollDelayMs(false, true, 5)).toBe(30000);
    expect(computeTaskPollDelayMs(false, true, 10)).toBe(30000);

    const listSpy = vi.spyOn(API, "listTasks").mockRejectedValue(new Error("offline"));
    const statsSpy = vi.spyOn(API, "getTaskStats").mockRejectedValue(new Error("offline"));

    renderHook(() => useTaskRefresh("demo"));

    // t=0s: mount attempt #1 fails (consecutiveFailures = 1 -> next in 3s)
    await act(async () => {});
    expect(listSpy).toHaveBeenCalledTimes(1);
    expect(useTasksStore.getState().connected).toBe(false);
    expect(useTasksStore.getState().consecutiveFailures).toBe(1);

    // Advance 60s total offline: fires at t=3s (#2), t=9s (#3), t=21s (#4), t=45s (#5) -> 5 attempts total (vs 21 without backoff!)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(listSpy).toHaveBeenCalledTimes(5);
    expect(useTasksStore.getState().consecutiveFailures).toBe(5);

    // Network comes back: browser fires `online` -> immediate retry without waiting 30s!
    listSpy.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
    statsSpy.mockResolvedValue({
      stats: { queued: 0, running: 0, succeeded: 0, failed: 0, cancelled: 0, total: 0 },
    } as any);

    await act(async () => {
      window.dispatchEvent(new Event("online"));
    });
    expect(listSpy).toHaveBeenCalledTimes(6);
    expect(useTasksStore.getState().connected).toBe(true);
    expect(useTasksStore.getState().consecutiveFailures).toBe(0);
  });

  it("clears stale tasks/stats when disabled after polling a real project", async () => {
    vi.spyOn(API, "listTasks").mockResolvedValue({
      items: [makeTask({ project_name: "real-project" })],
      total: 1,
      page: 1,
      page_size: 200,
    });
    vi.spyOn(API, "getTaskStats").mockResolvedValue({
      stats: { queued: 1, running: 1, succeeded: 0, failed: 0, total: 1 },
    } as any);

    const { rerender } = renderHook(({ enabled }) => useTaskRefresh("real-project", enabled), {
      initialProps: { enabled: true },
    });
    await act(async () => {});
    expect(selectRecentTasks(useTasksStore.getState())).toHaveLength(1);

    rerender({ enabled: false });

    expect(selectRecentTasks(useTasksStore.getState())).toEqual([]);
    expect(useTasksStore.getState().stats).toEqual({
      queued: 0,
      running: 0,
      succeeded: 0,
      failed: 0,
      cancelled: 0,
      total: 0,
    });
    expect(useTasksStore.getState().connected).toBe(false);
  });
});

it("refreshes global tasks and materials on user events and closes the stream",async()=>{
  const list=vi.spyOn(API,"listTasks").mockResolvedValue({items:[],total:0,page:1,page_size:200});
  vi.spyOn(API,"getActiveTasks").mockResolvedValue({items:[],truncated:false});
  vi.spyOn(API,"getTaskStats").mockResolvedValue({stats:useTasksStore.getInitialState().stats});
  const stream=new FakeSseStream();
  const open=vi.spyOn(sse,"openSseStream").mockReturnValue(stream);
  const changed=vi.fn();
  window.addEventListener("global-materials-change",changed);
  const {unmount}=renderHook(()=>useTaskRefresh(null));
  const options=open.mock.calls[0][0];
  expect(options.url).toBe("/api/v1/events/stream");
  for(const event of ["ready","change"]) {
    list.mockClear();
    await act(async()=>options.onMessage({event,data:"{}"}));
    await waitFor(()=>expect(list).toHaveBeenCalledWith(expect.objectContaining({scope:"global"}),expect.anything()));
  }
  expect(changed).toHaveBeenCalledTimes(2);
  unmount();
  expect(stream.closed).toBe(true);
  window.removeEventListener("global-materials-change",changed);
});
