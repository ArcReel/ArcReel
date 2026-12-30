import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import type { EditTimelineReadout } from "@/types/edit-timeline";
import { StudioContext, type StudioContextValue } from "../../studio-context";
import { useStudioStore } from "../../studio-store";
import { shotsViewKey, type ShotsView } from "../../shots/episode-shots";
import { ExportGaps } from "./ExportGaps";

vi.mock("../TrackClipVideo", () => ({
  useThumbnails: () => new Map(),
}));

afterEach(() => {
  vi.restoreAllMocks();
  useStudioStore.setState(useStudioStore.getInitialState(), true);
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

it("时间线包含视频样片时显示非阻断黄色提醒并支持一键跳转分镜筛选", async () => {
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: { title: "Demo", style: "", characters: {}, episodes: [], content_mode: "drama" },
  });
  vi.spyOn(API, "getEpisodeShotStatus").mockResolvedValue({
    episode: 1,
    shots: {
      E1S01: {
        storyboard_status: "current",
        video_status: "current",
        storyboard_version_count: 1,
        video_version_count: 1,
        kept_from_older_prompt: false,
        storyboard_stale_diff: null,
        current_video_role: "draft",
        current_video_draft_status: "expired",
      },
      E1S02: {
        storyboard_status: "current",
        video_status: "current",
        storyboard_version_count: 1,
        video_version_count: 1,
        kept_from_older_prompt: false,
        storyboard_stale_diff: null,
        current_video_role: "final",
      },
    },
  });
  const go = vi.fn();
  const close = vi.fn();
  const context = {
    location: { project: "demo", episode: 1, view: "workbench", stage: "edit", selection: null },
    go,
    openNotification: vi.fn(),
  } as unknown as StudioContextValue;
  const view = {
    timeline: { id: "tl-1", episode: 1, name: "主剪辑", updated_at: "2026-01-01T00:00:00Z" },
    revision: 1,
    clips: [
      { id: "c1", unit_id: "E1S01", status: "ready" },
      { id: "c1-copy", unit_id: "E1S01", status: "ready" },
      { id: "c2", unit_id: "E1S02", status: "ready" },
    ],
    issues: [],
  } as unknown as EditTimelineReadout;

  render(
    <StudioContext.Provider value={context}>
      <ExportGaps view={view} withNarration={false} close={close} disabled={false} checkSelection={async () => true} />
    </StudioContext.Provider>,
  );

  const banner = await screen.findByTestId("export-draft-video-warning");
  expect(banner).toHaveTextContent("1 个镜头使用低清样片");
  fireEvent.click(screen.getByRole("button", { name: "前往分镜转正片" }));

  expect(close).toHaveBeenCalledTimes(1);
  expect(go).toHaveBeenCalledWith(
    expect.objectContaining({
      stage: "shots",
      episode: 1,
      selection: { kind: "shot", shot_id: "E1S01" },
    }),
  );
  const storedView = useStudioStore.getState().viewState[shotsViewKey(1)] as ShotsView;
  expect(storedView.filter).toBe("draft_video");
  expect(storedView.grid).toBe(true);
});
