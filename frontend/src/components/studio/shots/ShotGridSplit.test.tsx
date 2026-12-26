import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import type { GridGeneration } from "@/types/generation/grid";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { shotFacts } from "./episode-shots";
import { ShotGridSplit } from "./ShotGridSplit";

const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
const grid: GridGeneration = {
  id: "grid-1", episode: 1, script_file: "episode_1.json", scene_ids: ["E1S01", "E1S02"],
  grid_image_path: "grids/grid-1.png", rows: 2, cols: 2, cell_count: 4, frame_chain: [],
  status: "completed", prompt: null, provider: "p", model: "m", grid_size: "grid_4",
  created_at: "2026-07-16T00:00:00Z", error_message: null, split_at: null, split_scene_ids: [],
};
const [first, second, other] = [...grid.scene_ids, "E1S03"].map((segment_id) => shotFacts({ segment_id }, "segments"));

function inspector(shot = first, shots = [first, second, other]) {
  return (
    <StudioContext.Provider value={context}>
      <ShotGridSplit shot={shot} shots={shots} disabled={false} />
    </StudioContext.Provider>
  );
}

beforeEach(() => {
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:grid");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  useAppStore.setState(useAppStore.getInitialState(), true);
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  vi.spyOn(API, "listGrids").mockResolvedValue([grid]);
  vi.spyOn(API, "getGridPreview").mockResolvedValue({ blob: new Blob(), digest: "a".repeat(64) });
});

async function review() {
  fireEvent.click(await screen.findByRole("button", { name: "查看联合图并切分" }));
  fireEvent.load(await screen.findByRole("img", { name: "联合图待切分" }));
}

it("审阅期间删除成员后只计入仍可写的镜头，全部删除时禁止切分", async () => {
  const view = render(inspector());
  await review();
  view.rerender(inspector(first, [first, other]));
  expect(screen.getByText("E1S02 · 已不在本集")).toBeInTheDocument();
  expect(screen.getByText(/写入下面 1 个镜头/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "切分到这 1 镜" })).toBeEnabled();
  view.rerender(inspector(other, [other]));
  expect(screen.getByRole("button", { name: "切分到这 0 镜" })).toBeDisabled();
});

it.each(["换镜", "离开再返回"])("%s后收到回执就移除待切分入口，刷新失败后仍可审阅同号新图", async (navigation) => {
  const write = createDeferred<Awaited<ReturnType<typeof API.splitGrid>>>();
  const refresh = createDeferred<never>();
  vi.spyOn(API, "splitGrid").mockReturnValue(write.promise);
  vi.spyOn(API, "getWorkspace").mockReturnValue(refresh.promise);
  const view = render(inspector());
  await review();
  fireEvent.click(screen.getByRole("button", { name: "切分到这 2 镜" }));
  if (navigation === "换镜") {
    view.rerender(inspector(second));
  } else {
    view.unmount();
    render(inspector(second));
    await screen.findByRole("button", { name: "查看联合图并切分" });
  }
  vi.mocked(API.listGrids).mockRejectedValueOnce(new Error("503"));
  await act(async () => write.resolve({
    success: true, split_at: "2026-07-17T00:00:00Z", updated_scene_ids: grid.scene_ids,
    missing_scene_ids: [], asset_fingerprints: {},
  }));
  expect(screen.queryByTestId("shot-grid-pending")).not.toBeInTheDocument();
  expect(useAppStore.getState().toast).toBeNull();
  await act(async () => refresh.reject(new Error("503")));
  expect(useAppStore.getState().toast?.tone).toBe("warning");
  expect(screen.queryByTestId("shot-grid-pending")).not.toBeInTheDocument();

  act(() => useAppStore.getState().invalidateGrids());
  await review();
  expect(screen.getByRole("button", { name: "切分到这 2 镜" })).toBeEnabled();
});

it("只提交勾选的在册镜号和预览摘要", async () => {
  const split = vi.spyOn(API, "splitGrid").mockReturnValue(createDeferred<Awaited<ReturnType<typeof API.splitGrid>>>().promise);
  render(inspector());
  await review();
  const checkbox = screen.getByRole("checkbox", { name: "E1S02" });
  expect(checkbox).toBeChecked();
  fireEvent.click(checkbox);
  fireEvent.click(screen.getByRole("button", { name: "切分到这 1 镜" }));
  expect(split).toHaveBeenCalledWith("demo", grid.id, { expectedSha256: "a".repeat(64), sceneIds: ["E1S01"] });
});

it("重新打开时只勾选尚未落格的镜头", async () => {
  vi.mocked(API.listGrids).mockResolvedValue([{ ...grid, split_at: "2026-07-17T00:00:00Z", split_scene_ids: ["E1S01"] }]);
  render(inspector(second));
  await review();
  expect(screen.getByText(/已落格/)).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "E1S01" })).toBeDisabled();
  const remaining = screen.getByRole("checkbox", { name: "E1S02" });
  expect(remaining).toBeChecked();
  fireEvent.click(remaining);
  expect(screen.getByRole("button", { name: "切分到这 0 镜" })).toBeDisabled();
});
