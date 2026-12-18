import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { projectsApi } from "@/api/projects";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioPendingProvider } from "../StudioPendingItems";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { matchesShot, shotFacts, ShotReadContext, shotsViewKey, type EpisodeScriptRead } from "./episode-shots";
import { ShotsStage } from "./ShotsStage";

afterEach(() => {
  vi.restoreAllMocks();
  useStudioStore.setState(useStudioStore.getInitialState(), true);
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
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

it("selects the first visible shot on entry and keeps image prompts out of the preview", () => {
  const go = vi.fn();
  const read: EpisodeScriptRead = {
    kind: "scenes", file: "episode_1.json", revision: 1, status: "ready",
    shots: ["A", "B"].map(scene_id => shotFacts({ scene_id, image_prompt: "镜头追随人物" }, "scenes")),
  };
  useStudioStore.getState().setViewState(shotsViewKey(1), {
    query: "B", filter: "all", grid: false, selecting: false, picked: [], preview: "image", viewing: false,
  });
  function stage(id?: string) {
    const context = { go, layout: { stagePx: 800 }, location: { project: "demo", episode: 1,
      selection: id ? { kind: "shot", shot_id: id } : undefined } } as unknown as StudioContextValue;
    return <StudioContext.Provider value={context}>
      <ShotReadContext.Provider value={read}><ShotsStage /></ShotReadContext.Provider>
    </StudioContext.Provider>;
  }
  const { rerender } = render(stage());
  const selected = expect.objectContaining({ selection: { kind: "shot", shot_id: "B" } });
  expect(go).toHaveBeenCalledWith(selected, { replace: true });
  go.mockClear();
  rerender(stage("A"));
  expect(go).toHaveBeenCalledWith(selected, { replace: true });
  rerender(stage("B"));
  expect(screen.queryByText("镜头追随人物")).not.toBeInTheDocument();

  go.mockClear();
  useStudioStore.getState().setViewState(shotsViewKey(1), {
    query: "B", filter: "all", grid: false, selecting: false, picked: [], preview: "image", viewing: true,
  });
  rerender(stage("A"));
  expect(go).not.toHaveBeenCalled();

  const narration = shotFacts(
    { segment_id: "E1S01", novel_text: "旁白", utterances: [{ kind: "dialogue", speaker: "角色", text: "你好世界" }] },
    "segments",
  );
  expect(narration.excerpt).toBe("旁白");
  expect(matchesShot(narration, { query: "你好", filter: "all" })).toBe(true);
});

it("shows the missing script once with its action", async () => {
  vi.spyOn(projectsApi, "getPendingItems").mockResolvedValue({ pending_items: [
    { stage: "script", target: { kind: "episode", episode_id: 1 }, reason: "missing_script", action: "write_script", shot_number: null },
  ] });
  useProjectsStore.getState().setCurrentProject("demo", {
    title: "Demo", content_mode: "drama", style: "", episodes: [], characters: {},
  });
  const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
  const read: EpisodeScriptRead = { status: "missing", file: null, revision: null, kind: "scenes", shots: [] };
  render(<StudioContext.Provider value={context}>
    <StudioPendingProvider>
      <ShotReadContext.Provider value={read}><ShotsStage /></ShotReadContext.Provider>
    </StudioPendingProvider>
  </StudioContext.Provider>);
  expect(await screen.findByRole("button", { name: /本集还没有脚本/ })).toBeVisible();
  expect(screen.getAllByText("本集还没有脚本")).toHaveLength(1);
});
