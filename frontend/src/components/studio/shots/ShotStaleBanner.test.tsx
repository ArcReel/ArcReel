import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { shotFacts } from "./episode-shots";
import { ShotStaleBanner } from "./ShotStaleBanner";

const context = { location: { project: "demo", episode: 1 } } as StudioContextValue;
const shot = shotFacts({ segment_id: "E1S01", generated_assets: { storyboard_image: "storyboards/a.png" } }, "segments");

afterEach(() => vi.restoreAllMocks());

it("keeps the prompt diff open for a retry with the same token after a failed keep", async () => {
  const keep = vi.spyOn(API, "keepStoryboardImage")
    .mockRejectedValueOnce(new Error("Network error"))
    .mockResolvedValue({ unit_id: shot.id });
  const refresh = vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  render(
    <StudioContext.Provider value={context}>
      <ShotStaleBanner shot={{ ...shot, status: {
        storyboard_status: "stale", video_status: "missing", storyboard_version_count: 1, video_version_count: 0,
        kept_from_older_prompt: false, storyboard_stale_diff: {
          previous_text: "港口，雨夜", current_text: "港口，日出", reasons: ["prompt_changed"],
          snapshot: "old.png", keep_token: "seen",
        },
      } }} disabled={false} dirty={false} onKeepingChange={vi.fn()} />
    </StudioContext.Provider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "查看改动" }));
  expect(screen.getByRole("deletion")).toHaveTextContent("雨夜");
  expect(screen.getByRole("insertion")).toHaveTextContent("日出");
  const keepButton = screen.getByRole("button", { name: "沿用旧图" });
  fireEvent.click(keepButton);
  await waitFor(() => expect(refresh).toHaveBeenCalled());
  await waitFor(() => expect(keepButton).toBeEnabled());
  expect(screen.getByRole("insertion")).toBeVisible();
  fireEvent.click(keepButton);
  await waitFor(() => expect(screen.queryByRole("insertion")).not.toBeInTheDocument());
  expect(keep).toHaveBeenCalledTimes(2);
  expect(keep).toHaveBeenLastCalledWith("demo", { unit_id: shot.id, episode_id: 1, keep_token: "seen" });
});

it("keeps a storyboard after a style change without opening a dialog", async () => {
  const keep = vi.spyOn(API, "keepStoryboardImage").mockResolvedValue({ unit_id: shot.id });
  const refresh = vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  render(
    <StudioContext.Provider value={context}>
      <ShotStaleBanner shot={{ ...shot, status: {
        storyboard_status: "stale", video_status: "missing", storyboard_version_count: 1, video_version_count: 0,
        kept_from_older_prompt: false, storyboard_stale_diff: {
          previous_text: "港口", current_text: "港口", reasons: ["style_changed"],
          snapshot: "old.png", keep_token: "style",
        },
      } }} disabled={false} dirty={false} onKeepingChange={vi.fn()} />
    </StudioContext.Provider>,
  );
  expect(screen.getByText("画风已改")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "沿用旧图" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  await waitFor(() => expect(refresh).toHaveBeenCalled());
  expect(keep).toHaveBeenCalledExactlyOnceWith("demo", { unit_id: shot.id, episode_id: 1, keep_token: "style" });
});
