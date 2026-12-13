import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { makeTask } from "@/test/factories";
import { seedTasks } from "@/test/task-state";
import type { GenerationEstimateRequest } from "@/types";
import { useGenerationEstimate } from "./useGenerationEstimate";

it("releases a generating estimate when the task fails without a project refresh", async () => {
  vi.useFakeTimers();
  const task = makeTask({ task_type: "storyboard", media_type: "image", resource_id: "E1S01", status: "running" });
  useProjectsStore.setState({ currentProjectName: task.project_name });
  seedTasks([task]);
  const request: GenerationEstimateRequest = {
    action: "storyboard", scope: "single", episode_id: 1, unit_ids: ["E1S01"], force: true,
  };
  const estimate = vi.spyOn(API, "estimateGeneration")
    .mockResolvedValueOnce({
      targets: [], skipped: [{ unit_id: "E1S01", reason: "generating" }], estimated_cost: null, unpriced_count: 0,
    })
    .mockResolvedValue({
      targets: [{ unit_id: "E1S01", kind: "redo" }], skipped: [], estimated_cost: { CNY: 0.2 }, unpriced_count: 0,
    });
  const { result } = renderHook(() => useGenerationEstimate(request));
  await act(() => vi.runAllTimersAsync());
  expect(result.current).toMatchObject({ status: "ready", estimate: { skipped: [{ reason: "generating" }] } });

  const polled = { ...task, updated_at: "2026-04-20T00:00:01Z" };
  act(() => seedTasks([polled, makeTask({ task_id: "other", project_name: "other" })]));
  await act(() => vi.runAllTimersAsync());
  expect(estimate).toHaveBeenCalledTimes(1);

  act(() => seedTasks([{ ...polled, status: "failed" }]));
  expect(result.current?.status).toBe("loading");
  await act(() => vi.runAllTimersAsync());
  expect(result.current).toMatchObject({ status: "ready", estimate: { targets: [{ unit_id: "E1S01" }], skipped: [] } });
});
