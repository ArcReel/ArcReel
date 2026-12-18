import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import type { EditTimelineSummary } from "@/types/edit-timeline";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { EditInspector } from "./EditInspector";
import { EditTracks } from "./EditTracks";
import { EditSessionProvider, useEditSession } from "./edit-session";
import { usePreviewPlayer } from "./usePreviewPlayer";

afterEach(() => vi.restoreAllMocks());

function Tracks() {
  const { view } = useEditSession();
  const player = usePreviewPlayer(view?.media ?? null, () => null, [], () => null);
  return view && <EditTracks view={view} player={player} />;
}

async function renderTracks(duration = 2) {
  const timeline = { id: "tl-1", name: "初剪", episode: 1 };
  const location = { project: "demo", episode: 1, stage: "edit", selection: { kind: "clip", timeline_id: timeline.id, clip_id: "c1" } };
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ ...timeline, revision: 1 } as EditTimelineSummary] });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue({
    timeline, revision: 1, latest_revision: 1, duration, bgm: [], issues: [],
    clips: [{
      id: "c1", unit_id: "E1S01", status: "video_missing", start: 0, duration,
      video_version: null, source_duration: null, trim: null, source_volume: 1, hold: 0,
      carries_narration: false, narration: null, reason: null, transition_to_next: null,
    }],
  });
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue({
    timeline_id: timeline.id, revision: 1, narration: "without_narration",
    schedule: { duration_us: duration * 1e6, clips: [], narrations: [], subtitles: [], bgm: [] },
  });
  render(
    <StudioContext.Provider value={{ location } as StudioContextValue}>
      <EditSessionProvider episode={1}><Tracks /><EditInspector /></EditSessionProvider>
    </StudioContext.Provider>,
  );
  return screen.findByRole("button", { name: /^片段 E1S01/ });
}

it.each([2, 30])("自动缩放为 %i 秒的时间线预留一秒，画布不超出标签列后的可见宽度", async (duration) => {
  vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(1601);
  vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockReturnValue(90);
  const clip = await renderTracks(duration);
  const canvas = clip.closest<HTMLElement>("[style*='--tracks-w']")!;
  expect(screen.getByTestId("edit-zoom")).toHaveValue(duration === 2 ? "4" : "2");
  expect(parseFloat(canvas.style.getPropertyValue("--tracks-w"))).toBeLessThanOrEqual(1511);
});

it("点击片段不提示未提交，横向拖动达到 4px 才进入试排", async () => {
  const clip = await renderTracks();
  clip.setPointerCapture = vi.fn();
  const warning = () => screen.queryByText("剪辑改动尚未提交");

  fireEvent.pointerDown(clip, { pointerId: 1, button: 0, clientX: 100 });
  expect(warning()).toBeNull();
  fireEvent.pointerMove(clip, { pointerId: 1, clientX: 103 });
  expect(warning()).toBeNull();
  fireEvent.pointerUp(clip, { pointerId: 1, clientX: 103 });
  expect(warning()).toBeNull();

  fireEvent.pointerDown(clip, { pointerId: 2, button: 0, clientX: 100 });
  fireEvent.pointerMove(clip, { pointerId: 2, clientX: 96 });
  expect(warning()).toBeVisible();
  fireEvent.pointerUp(clip, { pointerId: 2, clientX: 96 });
  expect(warning()).toBeNull();
});
