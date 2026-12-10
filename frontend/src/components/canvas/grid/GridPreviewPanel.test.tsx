import { seedTaskState } from "@/test/task-state";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import {
  useActiveResourceIds,
} from "@/stores/tasks-store";
import type { GridGeneration } from "@/types/generation/grid";
import type { TaskItem } from "@/types";
import { GridPreviewPanel } from "./GridPreviewPanel";

const mockHolder = vi.hoisted(() => ({
  real: undefined as unknown as typeof import("@/stores/tasks-store").useActiveResourceIds,
}));
vi.mock("@/stores/tasks-store", async () => {
  const actual = await vi.importActual<typeof import("@/stores/tasks-store")>("@/stores/tasks-store");
  mockHolder.real = actual.useActiveResourceIds;
  return { ...actual, useActiveResourceIds: vi.fn(actual.useActiveResourceIds) };
});

beforeEach(() => {
  vi.mocked(useActiveResourceIds).mockImplementation(mockHolder.real);
  seedTaskState({ tasks: [], optimisticMarks: new Map(), });
  useAppStore.setState(useAppStore.getInitialState(), true);
});

function makeGrid(overrides: Partial<GridGeneration> = {}): GridGeneration {
  return {
    id: "grid-1",
    episode: 1,
    script_file: "episode_1.json",
    scene_ids: ["SCN-1"],
    grid_image_path: "grids/grid-1.png",
    rows: 2,
    cols: 2,
    cell_count: 4,
    frame_chain: [],
    status: "completed",
    prompt: null,
    provider: "gemini",
    model: "gemini-image",
    grid_size: "2x2",
    created_at: "2026-07-16T00:00:00Z",
    error_message: null,
    split_at: "2026-07-16T00:10:00Z",
    ...overrides,
  };
}

function makeTask(overrides: Partial<TaskItem> = {}): TaskItem {
  return {
    task_id: "t-grid-1",
    project_name: "demo",
    task_type: "grid",
    media_type: "image",
    resource_id: "grid-1",
    resource_type: null,
    script_file: "episode_1.json",
    payload: {},
    status: "running",
    result: null,
    error_message: null,
    cancelled_by: null,
    provider_id: null,
    provider_job_id: null,
    source: "webui",
    queued_at: "2026-07-24T00:00:00Z",
    started_at: "2026-07-24T00:00:00Z",
    finished_at: null,
    updated_at: "2026-07-24T00:00:01Z",
    ...overrides,
  };
}

describe("GridPreviewPanel regenerate", () => {

  async function regenerateThenSwitch() {
    seedTaskState({ tasks: [], optimisticMarks: new Map() });
    vi.spyOn(API, "getGrid").mockImplementation((_project, id) =>
      Promise.resolve(makeGrid({ id, grid_image_path: `grids/${id}.png` })),
    );
    const settle: { accept?: () => void; reject?: (err: Error) => void } = {};
    vi.spyOn(API, "regenerateGrid").mockImplementation(
      () =>
        new Promise((resolve, reject) => {
          settle.accept = () => resolve({ success: true, task_id: "t-1", deduped: false });
          settle.reject = reject;
        }),
    );

    render(<GridPreviewPanel projectName="demo" gridIds={["grid-1", "grid-2"]} />);
    fireEvent.click(await screen.findByRole("button", { name: "重新生成" }));
    fireEvent.click(screen.getByRole("button", { name: "第 2 张联合图" }));
    await waitFor(() => expect(API.getGrid).toHaveBeenLastCalledWith("demo", "grid-2", expect.anything()));
    expect(await screen.findByText("已完成")).toBeInTheDocument();
    return settle;
  }

  it("切到另一张联合图后，前一张提交成功不把当前这张标为待处理", async () => {
    const settle = await regenerateThenSwitch();

    settle.accept?.();
    expect(await screen.findByRole("button", { name: "重新生成" })).toBeEnabled();
    expect(screen.getByText("已完成")).toBeInTheDocument();
  });
});

describe("GridPreviewPanel occupancy", () => {

  it("响应式信号尚未追上真实 store 时，提交仍被 getState() 新鲜读拦截", async () => {
    vi.spyOn(API, "getGrid").mockResolvedValue(makeGrid());
    const regenerateSpy = vi.spyOn(API, "regenerateGrid");
    const pushToast = vi.spyOn(useAppStore.getState(), "pushToast");
    vi.mocked(useActiveResourceIds).mockReturnValue(new Set());

    render(<GridPreviewPanel projectName="demo" gridIds={["grid-1"]} />);

    const regenBtn = await screen.findByText("重新生成");
    expect(regenBtn).toBeEnabled();

    seedTaskState({ tasks: [makeTask({ status: "running" })] });

    fireEvent.click(regenBtn);

    await waitFor(() => {
      expect(pushToast).toHaveBeenCalledWith("该多宫格分镜正在生成中，请稍后再试", "error");
    });
    expect(regenerateSpy).not.toHaveBeenCalled();
    expect(screen.getByText("重新生成")).toBeInTheDocument();
  });
});

describe("GridPreviewPanel 版本时光机跨宫格切换", () => {
  it("切换宫格清空旧数据卸载版本时光机，上一张在途的版本列表响应不落进新宫格的面板", async () => {
    const version = (v: number) => ({
      version: v,
      filename: `v${v}.png`,
      created_at: "2026-07-16T00:00:00Z",
      file_size: 1,
      is_current: false,
    });
    let resolveStale: (r: { resource_type: string; resource_id: string; current_version: number; versions: ReturnType<typeof version>[] }) => void = () => {};

    vi.spyOn(API, "getGrid").mockImplementation(async (_p, id) => makeGrid({ id }));
    vi.spyOn(API, "getVersions").mockImplementation(async (_p, _t, resourceId) => {
      if (resourceId === "grid-1") {
        return new Promise((resolve) => {
          resolveStale = resolve;
        });
      }
      return { resource_type: "grids", resource_id: resourceId, current_version: 3, versions: [version(3)] };
    });

    render(<GridPreviewPanel projectName="demo" gridIds={["grid-1", "grid-2"]} />);

    fireEvent.click(await screen.findByLabelText("版本"));
    await waitFor(() => expect(API.getVersions).toHaveBeenCalledWith("demo", "grids", "grid-1", { signal: expect.any(AbortSignal) }));
    fireEvent.click(screen.getByRole("button", { name: "第 2 张联合图" }));
    fireEvent.click(await screen.findByLabelText("版本"));
    await waitFor(() => expect(screen.getByText("v3")).toBeInTheDocument());

    resolveStale({ resource_type: "grids", resource_id: "grid-1", current_version: 7, versions: [version(7)] });

    await waitFor(() => expect(screen.getByText("v3")).toBeInTheDocument());
    expect(screen.queryByText("v7")).not.toBeInTheDocument();
  });
});
