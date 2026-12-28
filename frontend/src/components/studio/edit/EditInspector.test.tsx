import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as versions from "@/api/versions";
import { useProjectsStore } from "@/stores/projects-store";
import { parseStudioLocation } from "../studio-location";
import { API } from "@/api";
import type { EditClip, EditTimelineSummary } from "@/types/edit-timeline";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { EditInspector, EditInspectorTitle } from "./EditInspector";
import { EditSessionProvider } from "./edit-session";

afterEach(() => vi.restoreAllMocks());

function openInspector(clip?: EditClip) {
  const timeline = { id: "tl-1", name: "初剪", episode: 1 };
  const path = "/app/studio/demo/episodes/1/edit";
  const search = "?tl=tl-1&clip=" + (clip?.id ?? "b1");
  const location = parseStudioLocation(path, search)!;
  const go = vi.fn();
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ ...timeline, revision: 1 } as EditTimelineSummary] });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue({
    timeline, schema_version: 3, revision: 1, latest_revision: 1, duration: 10, clips: clip ? [clip] : [], issues: [],
    audio_clips: [{ id: "b1", role: "music", lane: 0, status: "ready", content_version_id: "v1", material_id: "rain", name: "雨声", start: 2, end: 7, source_duration: 10,
      source_in: 1, source_out: 6, volume: 0.3, fade_in: 0, fade_out: 0 }],
  });
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockImplementation(async (_, __, options) => ({
    timeline_id: timeline.id, revision: options?.revision ?? 1, narration: "without_narration",
    schedule: { duration_us: 10_000_000, clips: [], narrations: [], subtitles: [], audio_clips: [] },
  }));
  const write = vi.spyOn(API, "editTimeline").mockImplementation(() => new Promise(() => {}));
  render(
    <StudioContext.Provider value={{ location, go } as unknown as StudioContextValue}>
      <EditSessionProvider episode={1}><EditInspectorTitle /><EditInspector /></EditSessionProvider>
    </StudioContext.Provider>,
  );
  return { write };
}

async function openMusic() {
  const { write } = openInspector();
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

const shot: EditClip = {
  id: "c1", source_kind: "shot", unit_id: "E1S01", status: "ready", start: 5.1234, duration: 5,
  video_version: 2, video_resource_type: "reference_videos", source_duration: 6,
  trim: { source_in: 1, source_out: 6, basis_version: 2 },
  source_volume: 1, hold: 0, carries_narration: false, narration: null, reason: null, transition_to_next: null,
};

it("选中片段只显示同一视频资源和版本的评分，项目更新后重新匹配", async () => {
  const score = { score: 81, confidence: 1, auto_selected: true, version: 2 };
  vi.spyOn(versions, "shotEvaluations")
    .mockResolvedValueOnce({ E1S01: [{ resource_type: "reference_videos", version: 2, evaluation_state: "pending" }] })
    .mockResolvedValue({ E1S01: [
      { ...score, resource_type: "videos", score: 23 },
      { ...score, resource_type: "reference_videos", version: 3, score: 97 },
      { ...score, resource_type: "reference_videos" },
    ] });
  openInspector(shot);
  expect(await screen.findByText("评估中…")).toBeVisible();
  await act(async () => useProjectsStore.setState(s => ({
    projectSnapshotRevisions: { ...s.projectSnapshotRevisions, demo: (s.projectSnapshotRevisions.demo ?? 0) + 1 },
  })));
  expect(await screen.findByText("81分")).toBeVisible();
  expect(screen.getByText("v2")).toBeVisible();
  expect(screen.getByText("自动优选")).toBeVisible();
  expect(screen.queryByText(/23分|97分|评估中…/)).not.toBeInTheDocument();
});
