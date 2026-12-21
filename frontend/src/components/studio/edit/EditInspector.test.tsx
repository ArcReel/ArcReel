import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { API } from "@/api";
import type { EditTimelineSummary } from "@/types/edit-timeline";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { EditInspector, EditInspectorTitle } from "./EditInspector";
import { EditSessionProvider } from "./edit-session";

async function openMusic() {
  const timeline = { id: "tl-1", name: "初剪", episode: 1 };
  const location = { project: "demo", episode: 1, stage: "edit", selection: { kind: "clip", timeline_id: timeline.id, clip_id: "b1" } };
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ ...timeline, revision: 1 } as EditTimelineSummary] });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue({
    timeline, schema_version: 3, revision: 1, latest_revision: 1, duration: 10, clips: [], issues: [],
    audio_clips: [{ id: "b1", role: "music", lane: 0, status: "ready", content_version_id: "v1", material_id: "rain", name: "雨声", start: 2, end: 7, source_duration: 10,
      source_in: 1, source_out: 6, volume: 0.3, fade_in: 0, fade_out: 0 }],
  });
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue({
    timeline_id: timeline.id, revision: 1, narration: "without_narration",
    schedule: { duration_us: 10_000_000, clips: [], narrations: [], subtitles: [], audio_clips: [] },
  });
  const write = vi.spyOn(API, "editTimeline").mockImplementation(() => new Promise(() => {}));
  render(
    <StudioContext.Provider value={{ location } as StudioContextValue}>
      <EditSessionProvider episode={1}><EditInspectorTitle /><EditInspector /></EditSessionProvider>
    </StudioContext.Provider>,
  );
  const slider = await screen.findByRole("slider", { name: "音量" });
  return { slider, write };
}

it("配乐调整音量可取消，松手只写入最后一次调整", async () => {
  const { slider, write } = await openMusic();
  fireEvent.change(slider, { target: { value: "31" } });
  fireEvent.keyDown(slider, { key: "Escape" });
  expect(slider).toHaveValue("30");
  fireEvent.pointerDown(slider, { button: 0 });
  fireEvent.change(slider, { target: { value: "45" } });
  fireEvent.change(slider, { target: { value: "58" } });
  expect(write).not.toHaveBeenCalled();
  fireEvent.pointerUp(slider);
  expect(write).toHaveBeenCalledTimes(1);
  expect(write.mock.calls[0][2].operations).toEqual([{ op: "update_audio", clip: "b1", volume: 0.58 }]);
});

it("配乐静音只改选中项音量，保留入出点和淡入淡出", async () => {
  const { write } = await openMusic();
  expect(screen.getByRole("heading", { name: "雨声" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "静音" }));
  expect(write.mock.calls[0][2].operations).toEqual([{ op: "update_audio", clip: "b1", volume: 0 }]);
});

it("旧版 b 编号可以切换为环境音并保留位置", async () => {
  const { write } = await openMusic();
  fireEvent.change(screen.getByRole("combobox", { name: "音频用途" }), { target: { value: "ambience" } });
  expect(write.mock.calls[0][2].operations).toEqual([{ op: "update_audio", clip: "b1", role: "ambience" }]);
});
