import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { materialsApi } from "@/api/materials";
import { ShotVersionPopover } from "./ShotVersionPopover";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { shotFacts, shotsViewKey } from "./episode-shots";
import { clampPan, ShotViewer, zoomAtPoint } from "./ShotViewer";

afterEach(() => vi.restoreAllMocks());

it("anchors zoom to a point measured from the viewport center and caps the scale", () => {
  const start = { x: 20, y: -15, scale: 2 };
  expect(zoomAtPoint(start, 4, 80, -40)).toEqual({ x: -40, y: 10, scale: 4 });
  expect(zoomAtPoint(start, 12, 0, 0).scale).toBe(8);
  expect(zoomAtPoint(start, 0.2, 0, 0).scale).toBe(0.5);
});

it("keeps a narrow portrait on screen after a large drag and recenters at fit", () => {
  const drag = { x: 5000, y: -5000, scale: 2 };
  expect(clampPan(drag, 1000, 600, 300, 600)).toEqual({ x: 620, y: -720, scale: 2 });
  expect(clampPan({ ...drag, scale: 1 }, 1000, 600, 300, 600)).toEqual({ x: 0, y: 0, scale: 1 });
});

it("opens comparison directly, moves the on-image divider without navigating and restores B", async () => {
  const id = "E1S01";
  const go = vi.fn();
  const context = { location: { project: "probe", episode: 1, selection: { kind: "shot", shot_id: id } }, go } as unknown as StudioContextValue;
  const shot = shotFacts({ segment_id: id, generated_assets: { storyboard_image: "storyboards/a.png" } }, "segments");
  useStudioStore.getState().setViewState(shotsViewKey(1), {
    viewing: true, viewerMode: "image", compareVersions: true, preview: "image", filter: "all", query: "",
  });
  vi.spyOn(API, "getVersions").mockResolvedValue({
    current_version: 2, resource_type: "storyboards", resource_id: id,
    versions: [1, 2].map((version) => ({ version, filename: "a", file: version + ".png", file_size: 1,
      created_at: "2026-08-01", is_current: version === 2 })),
  });
  const restore = vi.spyOn(API, "restoreVersion").mockResolvedValue({ success: true });
  const refresh = vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  render(<StudioContext.Provider value={context}>
    <ShotViewer read={{ shots: [shot], kind: "segments", file: "episode_1.json", revision: 1, status: "ready" }}
      previewRef={{ current: null }} onClose={vi.fn()} />
  </StudioContext.Provider>);
  fireEvent.click(await screen.findByRole("button", { name: "卷帘" }));
  const slider = screen.getByRole("slider", { name: "对比分隔位置" });
  expect(slider.tagName).toBe("DIV");
  fireEvent.keyDown(slider, { key: "ArrowRight" });
  expect(slider).toHaveAttribute("aria-valuenow", "51");
  expect(go).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /将此版设为当前/ }));
  await waitFor(() => expect(refresh).toHaveBeenCalled());
  expect(restore).toHaveBeenCalledWith("probe", "storyboards", id, 1);
});

it("compares video versions when opened from the video pane of a side-by-side stage", async () => {
  const id = "E1S08";
  const go: StudioContextValue["go"] = vi.fn();
  const context = { go, location: { project: "probe", episode: 1, selection: { kind: "shot", shot_id: id } } } as StudioContextValue;
  const shot = shotFacts({ segment_id: id, generated_assets: { storyboard_image: "image.png", video_clip: "clip.mp4" } }, "segments");
  useStudioStore.getState().setViewState(shotsViewKey(1), {
    viewing: true, viewerMode: "video", preview: "compare", filter: "all", query: "",
  });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.spyOn(API, "getVersions").mockResolvedValue({
    current_version: 3, resource_type: "videos", resource_id: id,
    versions: [1, 2, 3].map((version) => ({ version, filename: "a", file: version + ".mp4", file_size: 1,
      created_at: "2026-08-01", is_current: version === 3, candidate_group_id: "group",
      evaluation: { auto_selected: version === 3, score: version * 30, confidence: 1 },
    })),
  });
  const { unmount } = render(<StudioContext.Provider value={context}>
    <ShotViewer read={{ shots: [shot, { ...shot, id: "E1S09" }], kind: "segments", file: "episode_1.json", revision: 1, status: "ready" }}
      previewRef={{ current: null }} onClose={vi.fn()} />
  </StudioContext.Provider>);
  fireEvent.click(await screen.findByRole("button", { name: "对比" }));
  expect(screen.getByRole("dialog").querySelectorAll("video")).toHaveLength(2);
  expect(screen.getByText("90分")).toBeVisible();
  expect(screen.getByText("60分")).toBeVisible();
  expect(screen.getByText("自动优选")).toBeVisible();
  const dialog = screen.getByRole("dialog");
  fireEvent.keyDown(dialog, { key: "+" });
  const stage = dialog.querySelector("[data-viewer-shot]")!;
  const finger = { pointerType: "touch", pointerId: 1, isPrimary: true, clientY: 120 };
  fireEvent.pointerDown(stage, { ...finger, clientX: 240 });
  fireEvent.pointerUp(stage, { ...finger, clientX: 60 });
  expect(go).toHaveBeenCalledWith(expect.objectContaining({ selection: { kind: "shot", shot_id: "E1S09" } }));
  unmount();
});

it("opens the historical group from the popover and saves a specific successful candidate", async () => {
  const id = "E1S02";
  const context = { location: { project: "probe", episode: 1, selection: { kind: "shot", shot_id: id } }, go: vi.fn() } as unknown as StudioContextValue;
  const list = [3, 2, 1].map(version => ({ version, filename: "a", file_url: "/" + version, file_size: 1,
    created_at: "2026-02-01", is_current: version === 3, candidate_group_id: version < 3 ? "g" : null,
    candidate_index: version - 1, candidate_failed_count: version < 3 ? 2 : 0 }));
  const save = vi.spyOn(materialsApi, "saveFromTarget").mockResolvedValue({} as Awaited<ReturnType<typeof materialsApi.saveFromTarget>>);
  const compare = vi.fn();
  const { unmount } = render(<StudioContext.Provider value={context}>
    <ShotVersionPopover id={id} resource="storyboards" history={{ list, retry: undefined, refresh: vi.fn() }} disabled={false} compare={compare} />
  </StudioContext.Provider>);
  fireEvent.click(screen.getByRole("button", { name: "历史版本" }));
  expect(await screen.findByText(/2 个失败或取消/)).toBeVisible();
  const direct = vi.spyOn(materialsApi, "saveToGlobal").mockResolvedValue({} as Awaited<ReturnType<typeof materialsApi.saveToGlobal>>);
  fireEvent.click(screen.getByRole("button", { name: "保存到全局素材库 · v1" }));
  expect(direct).toHaveBeenCalledWith("probe", {
    resource_type: "storyboards", resource_id: id, version: 1, operation_id: expect.any(String),
  });
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "保存到项目素材库 · v1" }));
  expect(save).toHaveBeenCalledWith("probe", { resource_type: "storyboards", resource_id: id, version: 1 });
  fireEvent.click(screen.getByRole("button", { name: "比较同组" }));
  expect(compare).toHaveBeenCalledWith("g");
  unmount();
  useStudioStore.getState().setViewState(shotsViewKey(1), {
    viewing: true, viewerMode: "image", compareVersions: true, candidateGroup: "g", preview: "image", filter: "all", query: "",
  });
  vi.spyOn(API, "getVersions").mockResolvedValue({ current_version: 3, resource_type: "storyboards", resource_id: id, versions: list });
  const shot = shotFacts({ segment_id: id, generated_assets: { storyboard_image: "a.png" } }, "segments");
  render(<StudioContext.Provider value={context}>
    <ShotViewer read={{ shots: [shot], kind: "segments", file: "ep.json", revision: 1, status: "ready" }}
      previewRef={{ current: null }} onClose={vi.fn()} />
  </StudioContext.Provider>);
  expect(await screen.findByText("A · v1")).toBeVisible();
  expect(screen.getByText("B · v2")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "保存到全局素材库 · v2" }));
  expect(direct).toHaveBeenLastCalledWith("probe", {
    resource_type: "storyboards", resource_id: id, version: 2, operation_id: expect.any(String),
  });
  expect(screen.queryByRole("button", { name: "保存到项目素材库 · v3" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "全部版本" }));
  expect(screen.getByRole("button", { name: "保存到项目素材库 · v3" })).toBeVisible();
});

it("pinches around the moving midpoint, then pans without switching shots until fit", async () => {
  const go = vi.fn();
  const context = { location: { project: "probe", episode: 1, selection: { kind: "shot", shot_id: "A" } }, go } as unknown as StudioContextValue;
  const shots = ["A", "B"].map(segment_id => shotFacts({ segment_id, generated_assets: { storyboard_image: "a.png" } }, "segments"));
  useStudioStore.getState().setViewState(shotsViewKey(1), { viewing: true, viewerMode: "image", preview: "image", query: "", filter: "all" });
  vi.spyOn(API, "getVersions").mockResolvedValue({ current_version: 0, resource_type: "storyboards", resource_id: "A", versions: [] });
  const viewer = (open: boolean, id: string) => <StudioContext.Provider value={{
    ...context, location: { ...context.location, selection: { kind: "shot", shot_id: id } },
  }}>
    <ShotViewer open={open} read={{ shots, kind: "segments", file: "episode_1.json", revision: 1, status: "ready" }}
      previewRef={{ current: null }} onClose={vi.fn()} />
  </StudioContext.Provider>;
  const view = render(viewer(true, "A"));
  const pane = (await screen.findByRole("dialog")).querySelector<HTMLElement>("[data-pan]")!;
  pane.setPointerCapture = vi.fn();
  pane.getBoundingClientRect = () => new DOMRect(0, 0, 400, 400);
  const finger = (pointerId: number, clientX: number) => ({ pointerType: "touch", pointerId, clientX, clientY: 200, button: 0, isPrimary: pointerId === 1 });
  fireEvent.pointerDown(pane, finger(1, 100));
  fireEvent.pointerDown(pane, finger(2, 200));
  fireEvent.pointerMove(pane, finger(2, 300));
  expect(screen.getByText("200%")).toBeVisible();
  expect(pane.style.getPropertyValue("--pan-x")).toBe("100px");
  fireEvent.pointerUp(pane, finger(2, 300));
  fireEvent.pointerUp(pane, finger(1, 20));
  const swipe = () => {
    fireEvent.pointerDown(pane, finger(1, 280));
    fireEvent.pointerMove(pane, finger(1, 105));
    fireEvent.pointerUp(pane, finger(1, 105));
  };
  swipe();
  expect(go).not.toHaveBeenCalled();
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "0" });
  swipe();
  expect(go).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ selection: { kind: "shot", shot_id: "B" } }));
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "+" });
  expect(screen.getByText("125%")).toBeVisible();
  view.rerender(viewer(false, "A"));
  view.rerender(viewer(true, "B"));
  expect(await screen.findByText("100%")).toBeVisible();
});

it("uses 160px thumbnails in ShotVersionPopover and avoids eager video decoders in the trigger", async () => {
  const id = "E1S05";
  const context = { location: { project: "probe", episode: 1, selection: { kind: "shot", shot_id: id } }, go: vi.fn() } as unknown as StudioContextValue;
  const storyboardVersions = [3, 2, 1].map((version) => ({
    version,
    filename: `v${version}.png`,
    file: `versions/storyboards/${id}_v${version}.png`,
    file_url: `/api/v1/files/probe/versions/storyboards/${id}_v${version}.png`,
    file_size: 1000,
    created_at: "2026-08-01",
    is_current: version === 3,
  }));
  const first = render(
    <StudioContext.Provider value={context}>
      <ShotVersionPopover
        id={id}
        resource="storyboards"
        history={{ list: storyboardVersions, retry: undefined, refresh: vi.fn() }}
        disabled={false}
        compare={vi.fn()}
      />
    </StudioContext.Provider>,
  );
  const triggerImgs = Array.from(first.container.querySelectorAll("button img"));
  expect(triggerImgs).toHaveLength(3);
  for (const img of triggerImgs) {
    expect(img).toHaveAttribute("src", expect.stringContaining("w=160"));
  }
  fireEvent.click(screen.getByRole("button", { name: "历史版本" }));
  const dialog = await screen.findByRole("dialog");
  const rowImgs = Array.from(dialog.querySelectorAll("img"));
  expect(rowImgs).toHaveLength(3);
  for (const img of rowImgs) {
    expect(img).toHaveAttribute("src", expect.stringContaining("w=160"));
  }
  first.unmount();

  const videoVersions = [2, 1].map((version) => ({
    version,
    filename: `v${version}.mp4`,
    file: `versions/videos/${id}_v${version}.mp4`,
    file_url: `/api/v1/files/probe/versions/videos/${id}_v${version}.mp4`,
    file_size: 4000,
    created_at: "2026-08-01",
    is_current: version === 2,
  }));
  const second = render(
    <StudioContext.Provider value={context}>
      <ShotVersionPopover
        id={id}
        resource="videos"
        currentPoster="/api/v1/files/probe/videos/thumbs/E1S05.jpg?w=160"
        history={{ list: videoVersions, retry: undefined, refresh: vi.fn() }}
        disabled={false}
        compare={vi.fn()}
      />
    </StudioContext.Provider>,
  );
  expect(second.container.querySelectorAll("video")).toHaveLength(0);
  const posterImgs = Array.from(second.container.querySelectorAll("button img"));
  expect(posterImgs).toHaveLength(1);
  expect(posterImgs[0]).toHaveAttribute("src", "/api/v1/files/probe/videos/thumbs/E1S05.jpg?w=160");
  fireEvent.click(screen.getByRole("button", { name: "历史版本" }));
  const videoDialog = await screen.findByRole("dialog");
  expect(videoDialog.querySelectorAll("img")).toHaveLength(1);
  expect(videoDialog.querySelectorAll("video")).toHaveLength(1);
  expect(videoDialog.querySelector("video")?.getAttribute("src")).not.toContain("w=");
  second.unmount();
});
