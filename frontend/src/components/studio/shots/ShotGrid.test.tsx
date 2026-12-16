import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import { makeTask } from "@/test/factories";
import { seedTasks } from "@/test/task-state";
import type { GenerationSubmission } from "@/types";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { shotFacts } from "./episode-shots";
import { ShotGrid } from "./ShotGrid";

const task = makeTask({ resource_id: "E1U2", status: "running" });
const quote = { estimated_cost: null, unpriced_count: 0 };
const partial = {
  ...quote, targets: [{ unit_id: "E1U3" }, { unit_id: "E1U1" }],
  skipped: [{ unit_id: "E1U2", reason: "generation_active_task_conflict" }],
};
const receipt: GenerationSubmission = {
  generation_batch: {
    project: "proj", batch_id: "batch", done: true, skipped: [{ unit_id: "E1U1" }],
    members: [{
      unit_id: "E1U3", receipt: "failed", status: "failed", task: null, task_id: null, task_type: null, deduped: false,
      problem: { code: "generation_enqueue_failed", detail: "", action: "retry", params: {} },
    }],
  },
};

beforeEach(() => {
  useProjectsStore.setState({ currentProjectName: "proj" });
  useStudioStore.setState(useStudioStore.getInitialState(), true);
  useStudioStore.getState().enterProject("proj");
  useAppStore.getState().clearWorkspaceNotifications();
  seedTasks([task]);
});

afterEach(() => { vi.restoreAllMocks(); });

function selectAll() {
  const shots = ["E1U3", "E1U2", "E1U1"].map((unit_id) => shotFacts({ unit_id }, "video_units"));
  const context = { location: { project: "proj", episode: 1 } } as StudioContextValue;
  render(
    <StudioContext.Provider value={context}>
      <ShotGrid read={{ shots, kind: "video_units", file: "episode_1.json", revision: 1, status: "ready" }} />
    </StudioContext.Provider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "选择" }));
  fireEvent.click(screen.getByRole("button", { name: /全选当前结果/ }));
  return within(screen.getByTestId("shot-batch"));
}

it("占用解除后补确认第二镜的档位，保留第一镜的确认，改选后重新确认", async () => {
  let busy = true;
  vi.spyOn(API, "estimateGeneration").mockImplementation(async (_, request) => {
    const confirmed = request.action === "video" ? request.confirmed_request_durations : undefined;
    const rows = (request.unit_ids ?? []).map((unit_id) => ({
      unit_id, request_duration_seconds: unit_id === "E1U2" ? 8 : 4, reason: "reference_duration_confirmation_required",
    }));
    const ready = (row: typeof rows[number]) => confirmed?.[row.unit_id] === row.request_duration_seconds;
    return { ...quote, targets: rows.filter(ready), skipped: rows.filter((row) => !ready(row)).map((row) =>
      busy && row.unit_id === "E1U2" ? { unit_id: row.unit_id, reason: "generating" } : row) };
  });
  const bar = selectAll();
  fireEvent.click(await bar.findByRole("checkbox"));
  await bar.findByRole("button", { name: /生成 2 镜/ });
  busy = false;
  act(() => seedTasks([{ ...task, status: "failed" }]));
  await bar.findByText("E1U2 · 8 秒");
  fireEvent.click(bar.getByRole("checkbox"));
  expect(await bar.findByRole("button", { name: /生成 3 镜/ })).toBeEnabled();
  fireEvent.click(screen.getByRole("checkbox", { name: "E1U1" }));
  expect(await bar.findByRole("checkbox")).not.toBeChecked();
});

it("仅提交报价放行的镜头，回执计入预检跳过、提交时复用和失败的镜头", async () => {
  seedTasks([]);
  vi.spyOn(API, "estimateGeneration").mockResolvedValueOnce({
    ...quote, targets: [{ unit_id: "E1U1" }],
    skipped: ["E1U3", "E1U2"].map((unit_id) => ({
      unit_id, reason: "reference_duration_confirmation_required", request_duration_seconds: 8,
    })),
  }).mockResolvedValue(partial);
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue(receipt);
  const bar = selectAll();
  fireEvent.click(await bar.findByRole("checkbox"));
  fireEvent.click(await bar.findByRole("button", { name: /生成 2 镜/ }));
  const shown = await bar.findByTestId("shot-batch-receipt");
  expect(submit).toHaveBeenCalledWith("proj", { action: "video", scope: "batch", episode_id: 1,
    unit_ids: ["E1U3", "E1U1"], force: false, confirmed_request_durations: { E1U3: 8 } });
  expect(shown).toHaveTextContent("本次新建 0 个任务，回执 3 镜");
  expect(shown).toHaveTextContent(/E1U3 · 这个镜头没能入队.*E1U2 · 已有其他任务.*E1U1 · 已有结果/);
  expect(useAppStore.getState().workspaceNotifications).toHaveLength(0);
});

it.each(["退出选择", "改选"])("%s后收到的批量回执留在通知中，不覆盖当前选区", async (leave) => {
  vi.spyOn(API, "estimateGeneration").mockResolvedValue(partial);
  const response = createDeferred<GenerationSubmission>();
  vi.spyOn(API, "submitGeneration").mockReturnValue(response.promise);
  const bar = selectAll();
  fireEvent.click(await bar.findByRole("button", { name: /生成 2 镜/ }));
  if (leave === "退出选择") fireEvent.click(screen.getByRole("button", { name: leave }));
  else {
    const shot = screen.getByRole("checkbox", { name: "E1U1" });
    fireEvent.click(shot);
    fireEvent.click(shot); // 重新勾回同一组也不能接收上一次的回执。
  }
  await act(async () => response.resolve(receipt));
  expect(screen.queryByTestId("shot-batch-receipt")).not.toBeInTheDocument();
  expect(useAppStore.getState().workspaceNotifications).toMatchObject([{
    text: expect.stringMatching(/E1U3 · 这个镜头没能入队.*E1U2 · 已有其他任务.*E1U1 · 已有结果/s),
    target: { kind: "shot", episode_id: 1, shot_id: "E1U3" },
  }]);
});
