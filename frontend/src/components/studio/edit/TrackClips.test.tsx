import userEvent from "@testing-library/user-event";
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { TrackClipAudio } from "./TrackClipAudio";
import { API } from "@/api";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { EditSessionProvider, type EditView } from "./edit-session";
import type { EditTimelineSummary } from "@/types/edit-timeline";
import { EditTracks } from "./EditTracks";
import type { PreviewPlayer } from "./usePreviewPlayer";

it("转场按钮与前后片段相邻的裁剪手柄隔开，点击转场不启动拖动", async () => {
  const location = { project: "demo", stage: "edit", episode: 1, selection: { kind: "timeline", timeline_id: "tl" } };
  const clips = ["c1", "c2"].map((id, index) => ({
    id, unit_id: "s1", status: "ready", start: index * 4, duration: 4, hold: 0, trim: { source_in: 0, source_out: 4 },
  }));
  const view = {
    readout: { timeline: { id: "tl" }, revision: 1, clips, duration: 8, bgm: [] },
    media: { revision: 1, schedule: { clips: [], narrations: [], subtitles: [], bgm: [] } },
  } as unknown as EditView;
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ id: "tl", revision: 1 } as EditTimelineSummary] });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue(view.readout);
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue(view.media);
  const seek = vi.fn();
  const { container } = render(<StudioContext.Provider value={{ location } as StudioContextValue}>
    <EditSessionProvider episode={1}>
      <EditTracks view={view} player={{ t: 0, seek } as unknown as PreviewPlayer} off={{}} toggle={vi.fn()} />
    </EditSessionProvider>
  </StudioContext.Provider>);
  const cut = screen.getByRole("button", { name: /转场 · 硬切/ });
  const bottom = parseFloat(cut.style.getPropertyValue("--h"));
  expect(bottom).toBeGreaterThan(0);
  for (const [id, edge] of [["c1", "out"], ["c2", "in"]]) {
    const block = container.querySelector<HTMLElement>(`[data-clip-id="${id}"]`)!;
    expect(block.querySelector(`[data-handle="${edge}"]`)).toBeInTheDocument();
    expect(parseFloat(block.style.getPropertyValue("--trim-top"))).toBeGreaterThan(bottom);
  }
  await userEvent.click(cut);
  expect(await screen.findByRole("button", { name: "叠化" })).toBeEnabled();
  expect(seek).not.toHaveBeenCalled();
});

it("淡入淡出按实际占时成比例绘制，截短后不越界，零时长不画楔形", () => {
  const { container, rerender } = render(<TrackClipAudio seed="tone" width={300} duration={10} fadeIn={2} fadeOut={3} />);
  const path = (side: string) => container.querySelector(`[data-fade="${side}"]`)?.getAttribute("d");
  expect(path("in")).toBe("M0 0H60L0 20Z");
  expect(path("out")).toBe("M300 0H210L300 20Z");
  rerender(<TrackClipAudio seed="tone" width={300} duration={1} fadeOut={3} />);
  expect(path("in")).toBeUndefined();
  expect(path("out")).toBe("M300 0H0L300 20Z");
});
