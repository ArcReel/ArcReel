import userEvent from "@testing-library/user-event";
import { materialsApi } from "@/api/materials";
import { ShotInspectorTitle } from "./ShotInspector";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ShotViewfinder } from "./ShotViewfinder";
import { API } from "@/api";
import { apiTransport } from "@/api/transport";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import type { GridGeneration } from "@/types/generation/grid";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { ShotReadContext, shotFacts } from "./episode-shots";
import { EpisodeGridsProvider, ShotGridSplit } from "./ShotGridSplit";

const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
const grid: GridGeneration = {
  id: "grid-1", episode: 1, script_file: "episode_1.json", scene_ids: ["E1S01", "E1S02"],
  grid_image_path: "grids/grid-1.png", rows: 2, cols: 2, cell_count: 4, frame_chain: [],
  status: "completed", prompt: null, provider: "p", model: "m", grid_size: "grid_4",
  created_at: "2026-07-16T00:00:00Z", error_message: null, split_at: null,
};
const [first, second, other] = [...grid.scene_ids, "E1S03"].map((segment_id) => shotFacts({ segment_id, image_prompt: "月色下的灯塔" }, "segments"));

function inspector(shot = first, shots = [first, second, other]) {
  return (
    <StudioContext.Provider value={context}>
      <EpisodeGridsProvider enabled>
        <ShotGridSplit shot={shot} shots={shots} disabled={false} />
      </EpisodeGridsProvider>
    </StudioContext.Provider>
  );
}

beforeEach(() => {
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:grid");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  useAppStore.setState(useAppStore.getInitialState(), true);
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  vi.spyOn(API, "getVersions").mockResolvedValue({ current_version: 0, resource_type: "grids", resource_id: grid.id, versions: [] });
  vi.spyOn(API, "listGrids").mockResolvedValue([grid]);
  vi.spyOn(API, "getGridPreview").mockResolvedValue({ blob: new Blob(), digest: "a".repeat(64) });
});

async function review() {
  fireEvent.click(await screen.findByRole("button", { name: "查看联合图并切分" }));
  fireEvent.load(await screen.findByRole("img", { name: "联合图待切分" }));
}

it("分镜操作菜单只保存当前镜头可用的媒体，选择后关闭", async () => {
  const save = vi.spyOn(materialsApi, "saveToGlobal").mockResolvedValue({} as Awaited<ReturnType<typeof materialsApi.saveToGlobal>>);
  const shots = [
    shotFacts({ segment_id: first.id, end_frame_image: "end.png",
      generated_assets: { storyboard_image: "board.png", video_clip: "clip.mp4" } }, "segments"),
    second, other,
  ];
  const title = (shot_id: string) => (
    <StudioContext.Provider value={{ ...context, location: { ...context.location, selection: { kind: "shot", shot_id } } }}>
      <ShotReadContext.Provider value={{ shots, kind: "segments", file: grid.script_file, revision: 1, status: "ready" }}>
        <EpisodeGridsProvider enabled><ShotInspectorTitle /></EpisodeGridsProvider>
      </ShotReadContext.Provider>
    </StudioContext.Provider>
  );
  const view = render(title(second.id));
  const menu = screen.getByRole("button", { name: "分镜操作" });
  await userEvent.click(menu);
  const gridSave = await screen.findByRole("button", { name: "保存到全局素材库 · 联合图" });
  expect(screen.getAllByRole("button", { name: /保存到全局素材库/ })).toHaveLength(1);
  await userEvent.click(gridSave);
  expect(save).toHaveBeenCalledWith("demo", expect.objectContaining({ resource_type: "grids", resource_id: grid.id }));
  view.rerender(title(first.id));
  for (const [label, resource_type] of [["分镜图", "storyboards"], ["尾帧", "end_frames"], ["镜头视频", "videos"]]) {
    await userEvent.click(menu);
    expect(await screen.findByRole("link", { name: "下载分镜图" })).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "保存到全局素材库 · " + label }));
    expect(save).toHaveBeenLastCalledWith("demo", { resource_type, resource_id: first.id, operation_id: expect.any(String) });
    expect(menu).toHaveAttribute("aria-expanded", "false");
  }
  view.rerender(title(other.id));
  await userEvent.click(menu);
  expect(await screen.findByRole("button", { name: "复制分镜" })).toBeVisible();
  expect(screen.queryByRole("button", { name: /保存到全局素材库/ })).not.toBeInTheDocument();
});

it("检查器只显示一个入口并打开最新的联合图", async () => {
  vi.mocked(API.listGrids).mockResolvedValue([grid, {
    ...grid, id: "grid-2", grid_image_path: "grids/grid-2.png", created_at: "2026-07-17T00:00:00Z",
    scene_ids: [first.id, second.id, other.id],
  }]);
  render(inspector());
  await review();
  expect(screen.getByRole("button", { name: "切分应用到 3 镜" })).toBeEnabled();
});

it("审阅期间删除成员后只计入仍可写的镜头，全部删除时禁止切分", async () => {
  const view = render(inspector());
  await review();
  expect(screen.queryByRole("list")).not.toBeInTheDocument();
  expect(screen.queryByText("月色下的灯塔")).not.toBeInTheDocument();
  expect(screen.queryByText(/已从脚本移除/)).not.toBeInTheDocument();
  view.rerender(inspector(first, [first, other]));
  expect(screen.getByText(/已从脚本移除/)).toHaveTextContent("E1S02");
  expect(screen.getByRole("button", { name: "切分应用到 1 镜" })).toBeEnabled();
  view.rerender(inspector(other, [other]));
  expect(screen.getByText(/已从脚本移除/)).toHaveTextContent("E1S01、E1S02");
  expect(screen.getByRole("button", { name: "切分应用到 0 镜" })).toBeDisabled();
});

it.each(["换镜", "离开再返回"])("%s后收到回执就移除待切分入口，刷新失败后仍可审阅同号新图", async (navigation) => {
  const write = createDeferred<Awaited<ReturnType<typeof API.splitGrid>>>();
  const refresh = createDeferred<never>();
  vi.spyOn(API, "splitGrid").mockReturnValue(write.promise);
  vi.spyOn(API, "getWorkspace").mockReturnValue(refresh.promise);
  const view = render(inspector());
  await review();
  fireEvent.click(screen.getByRole("button", { name: "切分应用到 2 镜" }));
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
  expect(screen.getByRole("button", { name: "切分应用到 2 镜" })).toBeEnabled();
});

function stage() {
  return render(<StudioContext.Provider value={context}>
    <ShotReadContext.Provider value={{ kind: "segments", file: grid.script_file, revision: 1, status: "ready", shots: [first, second] }}>
      <EpisodeGridsProvider enabled>
        <ShotViewfinder shot={second} file={grid.script_file} video={false} disabled={false} />
      </EpisodeGridsProvider>
    </ShotReadContext.Provider>
  </StudioContext.Provider>);
}

it("舞台标出当前镜号，图片加载后才可按预览摘要切分整组", async () => {
  const split = vi.spyOn(API, "splitGrid").mockReturnValue(createDeferred<Awaited<ReturnType<typeof API.splitGrid>>>().promise);
  stage();
  const image = await screen.findByRole("img", { name: "联合图待切分" });
  expect(screen.queryByText("还没有分镜图")).not.toBeInTheDocument();
  expect(screen.getByText("2 · E1S02")).toBeVisible();
  const apply = screen.getByRole("button", { name: "切分应用到 2 镜" });
  expect(apply).toBeDisabled();
  fireEvent.load(image);
  fireEvent.click(apply);
  expect(split).toHaveBeenCalledWith("demo", grid.id, { expectedSha256: "a".repeat(64) });
});

it.each(["stage", "dialog"])("在 %s 等待图片加载后按预览摘要丢弃联合图，回到空画框", async (surface) => {
  const request = vi.spyOn(apiTransport, "request").mockResolvedValue({ success: true });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  stage();
  if (surface === "dialog") {
    const expand = await screen.findByRole("button", { name: "放大审阅" });
    vi.mocked(API.getGridPreview).mockResolvedValue({ blob: new Blob(), digest: "b".repeat(64) });
    fireEvent.click(expand);
    await screen.findByRole("dialog");
  }
  const image = await screen.findByRole("img", { name: "联合图待切分" });
  const discard = screen.getByRole("button", { name: surface === "stage" ? "不采用" : "不采用此联合图" });
  expect(discard).toBeDisabled();
  fireEvent.load(image);
  vi.mocked(API.listGrids).mockResolvedValue([]);
  fireEvent.click(discard);
  const digest = (surface === "stage" ? "a" : "b").repeat(64);
  expect(request).toHaveBeenCalledWith(`/projects/demo/grids/${grid.id}?expected_sha256=${digest}`, { method: "DELETE" });
  expect(await screen.findByText("还没有分镜图")).toBeVisible();
});

it.each(["请求", "解码"])("预览%s失败后丢弃联合图，仅请求失败时省略摘要", async (failure) => {
  const request = vi.spyOn(apiTransport, "request").mockResolvedValue({ success: true });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  if (failure === "请求") vi.mocked(API.getGridPreview).mockRejectedValue(new Error("404"));
  stage();
  if (failure === "解码") fireEvent.error(await screen.findByRole("img", { name: "联合图待切分" }));
  await screen.findByRole("alert");
  vi.mocked(API.listGrids).mockResolvedValue([]);
  fireEvent.click(screen.getByRole("button", { name: "不采用" }));
  const query = failure === "解码" ? `?expected_sha256=${"a".repeat(64)}` : "";
  expect(request).toHaveBeenCalledWith(`/projects/demo/grids/${grid.id}${query}`, { method: "DELETE" });
  expect(await screen.findByText("还没有分镜图")).toBeVisible();
});

it("在审阅弹窗切换版本后，等新图加载再按新摘要写入已有分镜", async () => {
  vi.mocked(API.getVersions).mockResolvedValue({ current_version: 2, resource_type: "grids", resource_id: grid.id,
    versions: [1, 2].map(version => ({ version, filename: "grid.png", file_size: 10, is_current: version === 2, created_at: grid.created_at })) });
  const restore = vi.spyOn(API, "restoreVersion").mockResolvedValue({ success: true });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const split = vi.spyOn(API, "splitGrid").mockReturnValue(createDeferred<Awaited<ReturnType<typeof API.splitGrid>>>().promise);
  render(inspector(first, [first, { ...second, image: "second.png" }]));
  await review();
  fireEvent.click(await screen.findByRole("button", { name: "历史版本" }));
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:v1");
  vi.mocked(API.getGridPreview).mockResolvedValue({ blob: new Blob(), digest: "b".repeat(64) });
  fireEvent.click(await screen.findByText("v1"));
  expect(restore).toHaveBeenCalledWith("demo", "grids", grid.id, 1);
  await waitFor(() => expect(screen.getByRole("img", { name: "联合图待切分" })).toHaveAttribute("src", "blob:v1"));
  const image = screen.getByRole("img", { name: "联合图待切分" });
  const button = screen.getByRole("button", { name: "切分应用到 2 镜" });
  expect(button).toBeDisabled();
  fireEvent.load(image);
  fireEvent.click(button);
  expect(split).toHaveBeenCalledWith("demo", grid.id, { expectedSha256: "b".repeat(64) });
});
