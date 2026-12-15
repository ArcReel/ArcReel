import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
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
  fireEvent.click(await screen.findByRole("button", { name: "擦除" }));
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
  const context = { location: { project: "probe", episode: 1, selection: { kind: "shot", shot_id: id } } } as StudioContextValue;
  const shot = shotFacts({ segment_id: id, generated_assets: { storyboard_image: "image.png", video_clip: "clip.mp4" } }, "segments");
  useStudioStore.getState().setViewState(shotsViewKey(1), {
    viewing: true, viewerMode: "video", preview: "compare", filter: "all", query: "",
  });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.spyOn(API, "getVersions").mockResolvedValue({
    current_version: 2, resource_type: "videos", resource_id: id,
    versions: [1, 2].map((version) => ({ version, filename: "a", file: version + ".mp4", file_size: 1,
      created_at: "2026-08-01", is_current: version === 2 })),
  });
  const { unmount } = render(<StudioContext.Provider value={context}>
    <ShotViewer read={{ shots: [shot], kind: "segments", file: "episode_1.json", revision: 1, status: "ready" }}
      previewRef={{ current: null }} onClose={vi.fn()} />
  </StudioContext.Provider>);
  fireEvent.click(await screen.findByRole("button", { name: "对比" }));
  expect(screen.getByRole("dialog").querySelectorAll("video")).toHaveLength(2);
  unmount();
});
