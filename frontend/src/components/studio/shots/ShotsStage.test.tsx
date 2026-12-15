import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { shotFacts, ShotReadContext, type EpisodeScriptRead } from "./episode-shots";
import { ShotsStage } from "./ShotsStage";

afterEach(() => {
  vi.restoreAllMocks();
  useStudioStore.setState(useStudioStore.getInitialState(), true);
});

it("compares current media and falls back per shot without losing the comparison preference", () => {
  vi.spyOn(API, "getVersions").mockResolvedValue({ current_version: 0, resource_type: "storyboards", resource_id: "E1S01", versions: [] });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  const read: EpisodeScriptRead = {
    kind: "segments", file: "episode_1.json", revision: 1, status: "ready",
    shots: ["both", "image", "video"].map((id) => shotFacts({ segment_id: id, generated_assets: {
      storyboard_image: id === "video" ? null : "storyboards/a.png",
      video_clip: id === "image" ? null : "videos/a.mp4",
    } }, "segments")),
  };
  function stage(id: string) {
    const context = { layout: { stagePx: 800 }, location: { project: "demo", episode: 1, selection: { kind: "shot", shot_id: id } } } as StudioContextValue;
    return <StudioContext.Provider value={context}>
      <ShotReadContext.Provider value={read}><ShotsStage /></ShotReadContext.Provider>
    </StudioContext.Provider>;
  }
  const { rerender, container } = render(stage("both"));
  const modes = within(screen.getByRole("group", { name: "预览内容" }));
  const compare = modes.getByRole("button", { name: "对照" });
  fireEvent.click(compare);
  expect(screen.getByRole("button", { name: "查看 both" })).toBeVisible();
  expect(container.querySelector("video")).toHaveAttribute("src", expect.stringContaining("videos/a.mp4"));

  rerender(stage("image"));
  expect(compare).toBeDisabled();
  expect(container.querySelector("video")).toBeNull();
  expect(modes.getByRole("button", { pressed: true })).toHaveAccessibleName("分镜图");
  rerender(stage("video"));
  expect(modes.getByRole("button", { pressed: true })).toHaveAccessibleName("视频");
  expect(container.querySelector("video")).toBeVisible();
  rerender(stage("both"));
  expect(compare).toHaveAttribute("aria-pressed", "true");
  rerender(stage("image"));
  fireEvent.keyDown(modes.getByRole("button", { pressed: true }), { key: "ArrowLeft" });
  expect(modes.getByRole("button", { pressed: true })).toHaveAccessibleName("视频");
});
