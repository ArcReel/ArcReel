import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as versions from "@/api/versions";
import type { MediaEvaluation, ShotEvaluation } from "@/types/media-evaluation";
import { useProjectsStore } from "@/stores/projects-store";
import { parseStudioLocation } from "../studio-location";
import { API } from "@/api";
import { ApiRequestError } from "@/api/errors";
import type { EditClip, EditTimelineSummary } from "@/types/edit-timeline";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { EditInspector, EditInspectorTitle } from "./EditInspector";
import { EditSessionProvider } from "./edit-session";
import { TimelineToolbar } from "./TimelineToolbar";
import { usePreviewPlayer } from "./usePreviewPlayer";

afterEach(() => vi.restoreAllMocks());

function Toolbar() {
  const player = usePreviewPlayer(null, () => null, [], () => null);
  return <TimelineToolbar player={player} zoom={1} setZoom={vi.fn()} snap toggleSnap={vi.fn()}
    selectedClip={undefined} editable onSplit={vi.fn()} remove={null} locate={vi.fn()} />;
}

function openInspector(clip?: EditClip, overview?: EditClip[]) {
  const timeline = { id: "tl-1", name: "初剪", episode: 1 };
  const path = "/app/studio/demo/episodes/1/edit";
  const search = "?tl=tl-1" + (overview ? "" : "&clip=" + (clip?.id ?? "b1"));
  const location = parseStudioLocation(path, search)!;
  const go = vi.fn();
  const list = vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ ...timeline, revision: 1 } as EditTimelineSummary] });
  const read = vi.spyOn(API, "getEditTimeline").mockResolvedValue({
    timeline, schema_version: 3, revision: 1, latest_revision: 1, duration: 10, clips: overview ?? (clip ? [clip] : []), issues: [],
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
      <EditSessionProvider episode={1}><Toolbar /><EditInspectorTitle /><EditInspector /></EditSessionProvider>
    </StudioContext.Provider>,
  );
  return { read, write, list, go };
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

it.each(["video_version_conflict", "recommendation_conflict"])("%s 后放弃旧出点并按新视频版本提交", async (code) => {
  const clip: EditClip = {
    id: "c1", source_kind: "shot", unit_id: "E1S01", status: "ready", start: 0, duration: 10,
    video_version: 1, source_duration: 10, trim: { source_in: 0, source_out: 10, basis_version: 1 },
    source_volume: 1, hold: 0, carries_narration: false, narration: null, reason: null, transition_to_next: null,
  };
  const { read, write } = openInspector(clip);
  const out = await screen.findByRole("spinbutton", { name: "出点" });
  const original = await read.mock.results[0].value;
  read.mockResolvedValue({ ...original, clips: [{ ...clip, video_version: 2, trim: { source_in: 0, source_out: 8, basis_version: 2 } }] });
  write.mockRejectedValueOnce(new ApiRequestError("重新读取", { code, action: "reread_timeline" }, 409));
  fireEvent.change(out, { target: { value: "9" } });
  fireEvent.blur(out);
  await waitFor(() => expect(out).toHaveValue(8));
  fireEvent.change(out, { target: { value: "7" } });
  fireEvent.blur(out);
  expect(write.mock.calls[1][2].operations[0]).toMatchObject({ expected_video_version: 2, trim: { source_out: 7 } });
});

const shot: EditClip = {
  id: "c1", source_kind: "shot", unit_id: "E1S01", status: "ready", start: 5.1234, duration: 5,
  video_version: 2, video_resource_type: "reference_videos", source_duration: 6,
  trim: { source_in: 1, source_out: 6, basis_version: 2 },
  source_volume: 1, hold: 0, carries_narration: false, narration: null, reason: null, transition_to_next: null,
};
const warning: ShotEvaluation & MediaEvaluation = {
  resource_type: "reference_videos", version: 2, verdict: "trim_recoverable", tags: ["tail_decay"],
  recommended_out_sec: 3.791, score: 3, confidence: 1, auto_selected: false, dismissed: false,
};

it("按精确切点裁尾后隐藏提示，工具栏撤销后恢复提示", async () => {
  vi.spyOn(versions, "shotEvaluations").mockResolvedValue({ E1S01: [warning] });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const { read, write, list } = openInspector(shot);
  const range = within((await screen.findByRole("heading", { name: "剪辑范围" })).closest("section")!);
  const trim = await range.findByRole("button", { name: "裁至 3.79s" });
  expect(range.getByText("3.79s 起尾段异常")).toBeVisible();
  expect(range.getByRole("button", { name: "忽略" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: /跳至|对比版本/ })).not.toBeInTheDocument();
  const original = await read.mock.results[0].value;
  const { timelines } = await list.mock.results[0].value;
  function revisionResult(revision: number, clip: EditClip) {
    const next = { ...original, revision, latest_revision: revision, clips: [clip] };
    list.mockResolvedValue({ timelines: [{ ...timelines[0], revision }] });
    read.mockResolvedValue(next);
    return { ...next, base_revision: revision - 1, message: "", deleted_clip_ids: [] };
  }
  write.mockImplementationOnce(async () => revisionResult(2, {
    ...shot, duration: 2.791, trim: { source_in: 1, source_out: 3.791, basis_version: 2 },
  }));
  vi.spyOn(API, "restoreEditTimeline").mockImplementation(async () => revisionResult(3, shot));
  fireEvent.click(trim);
  expect(write).toHaveBeenCalledExactlyOnceWith("demo", "tl-1", {
    base_revision: 1, summary: expect.stringContaining("E1S01"),
    operations: [{ op: "set_trim", clip: "c1", expected_video_version: 2, use_recommended_out: true,
      trim: { source_in: 1, source_out: 3.791 } }],
  });
  expect(await screen.findByText("1.0s – 3.79s")).toBeVisible();
  expect(screen.queryByText("3.79s 起尾段异常")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "裁至 3.79s" })).not.toBeInTheDocument();
  const undo = screen.getByRole("button", { name: "撤销" });
  await waitFor(() => expect(undo).toBeEnabled());
  fireEvent.click(undo);
  expect(await range.findByText("3.79s 起尾段异常")).toBeVisible();
  await waitFor(() => expect(range.getByRole("button", { name: "裁至 3.79s" })).toBeEnabled());
});

it.each([3.791, 4])("分割片段入点 %s 已在异常尾段内，显示提示但不能裁尾", async (start) => {
  vi.spyOn(versions, "shotEvaluations").mockResolvedValue({ E1S01: [warning] });
  openInspector({ ...shot, duration: 6 - start, trim: { source_in: start, source_out: 6, basis_version: 2 } });
  expect(await screen.findByText("尾段异常")).toBeVisible();
  expect(screen.getByRole("button", { name: "忽略" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: /跳至|裁至|对比版本/ })).not.toBeInTheDocument();
});

it("总览仅列出仍有问题的同版片段，选中时保留具体的分割片段 ID", async () => {
  vi.spyOn(versions, "shotEvaluations").mockResolvedValue({ E1S01: [warning] });
  const { go } = openInspector(undefined, [
    { ...shot, trim: { source_in: 0, source_out: 3.791, basis_version: 2 } },
    { ...shot, id: "short", trim: { source_in: 1, source_out: 3, basis_version: 2 } },
    { ...shot, id: "c2", video_version: 1 },
    { ...shot, id: "c3", video_resource_type: "videos" },
    { ...shot, id: "c4", trim: { source_in: 3.791, source_out: 6, basis_version: 2 } },
  ]);
  expect(await screen.findByText("质检提示（1）")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /E1S01.*尾段异常/ }));
  expect(go).toHaveBeenCalledWith(expect.objectContaining({
    selection: { kind: "clip", timeline_id: "tl-1", clip_id: "c4" },
  }), { replace: true });
});

it("项目快照更新后刷新待检状态，其他版本的质检不显示在当前片段", async () => {
  vi.spyOn(versions, "shotEvaluations")
    .mockResolvedValueOnce({ E1S01: [{ resource_type: "reference_videos", version: 2, evaluation_state: "pending" }] })
    .mockResolvedValue({ E1S01: [{ ...warning, version: 3 }] });
  openInspector(shot);
  expect(await screen.findByText("质检中…")).toBeVisible();
  await act(async () => useProjectsStore.setState(s => ({
    projectSnapshotRevisions: { ...s.projectSnapshotRevisions, demo: (s.projectSnapshotRevisions.demo ?? 0) + 1 },
  })));
  expect(screen.queryByText("质检中…")).not.toBeInTheDocument();
  expect(screen.queryByText("尾段异常")).not.toBeInTheDocument();
});
