import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import * as episode from "../shots/episode-shots";
import type { EditTimelineSummary } from "@/types/edit-timeline";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { EditInspector } from "./EditInspector";
import { EditTracks } from "./EditTracks";
import { EditSessionProvider, useEditSession, type EditView } from "./edit-session";
import { usePreviewPlayer } from "./usePreviewPlayer";

afterEach(() => vi.restoreAllMocks());

function Tracks() {
  const { view } = useEditSession();
  return view && <ReadyTracks view={view} />;
}

function ReadyTracks({ view }: { view: EditView }) {
  const player = usePreviewPlayer(view.media, () => null, [], () => null);
  return <EditTracks view={view} player={player} />;
}

async function renderTracks(duration = 2, materials = false) {
  const timeline = { id: "tl-1", name: "初剪", episode: 1 };
  const location = { project: "demo", episode: 1, stage: "edit", selection: { kind: "clip", timeline_id: timeline.id, clip_id: "c1" } };
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ ...timeline, revision: 1 } as EditTimelineSummary] });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue({
    timeline, schema_version: 3, revision: 1, latest_revision: 1, duration, audio_clips: materials ? (["music", "sfx", "ambience", "voiceover"] as const).map((role, lane) => ({
      role, lane, id: "a" + (lane + 1), material_id: "sound", name: "Rain", status: "ready", content_version_id: "v1",
      start: 0, end: 0.2, source_in: 0, source_out: 0.2, volume: 1, fade_in: 0, fade_out: 0, source_duration: 1,
    })) : [], issues: [],
    clips: [{
      id: "c1", start: 0, duration,
      ...(materials ? { source_kind: "material" as const, unit_id: null, status: "ready" as const, name: "E1S01", media_type: "image" as const,
        material_id: "photo", content_version_id: "v1" } : { source_kind: "shot" as const, unit_id: "E1S01", status: "video_missing" as const }),
      video_version: null, source_duration: null, trim: materials ? { source_in: 0, source_out: duration, basis_version: null } : null, source_volume: 1, hold: 0,
      carries_narration: false, narration: null, reason: null, transition_to_next: null,
    }],
  });
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue({
    timeline_id: timeline.id, revision: 1, narration: "without_narration",
    schedule: { duration_us: duration * 1e6, clips: [], narrations: [], subtitles: [], audio_clips: [] },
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

it("同一时刻的四段音频分轨显示，静图只调整时长", async () => {
  await renderTracks(3, true);
  for (const [index, role] of ["配乐", "音效", "环境音", "外部配音"].entries()) {
    expect(screen.getByRole("button", { name: new RegExp(role + " · Rain") })).toHaveAttribute("data-lane", String(index));
  }
  expect(screen.getByLabelText("静图时长")).toBeVisible();
  expect(screen.queryByLabelText("入点")).not.toBeInTheDocument();
});

it("触摸滑过轨道和片段保留原播放位置，拖动标尺和鼠标点击轨道仍可定位", async () => {
  const clip = await renderTracks();
  const ruler = screen.getByTestId("edit-ruler");
  const canvas = clip.closest<HTMLElement>("[style*='--tracks-w']")!;
  canvas.setPointerCapture = vi.fn();
  clip.setPointerCapture = vi.fn();
  const head = screen.getByTestId("edit-playhead");
  const drag = (target: HTMLElement, pointerType: string, clientX: number) => {
    const pointer = { pointerType, pointerId: 1, button: 0, clientX };
    fireEvent.pointerDown(target, pointer);
    fireEvent.pointerMove(target, { ...pointer, clientX: clientX + 10 });
    fireEvent.pointerUp(target, { ...pointer, clientX: clientX + 10 });
    fireEvent.lostPointerCapture(target, pointer);
  };
  const start = head.style.transform;
  drag(ruler, "touch", 25);
  const scrubbed = head.style.transform;
  expect(scrubbed).not.toBe(start);
  drag(canvas, "touch", 50);
  expect(head).toHaveStyle({transform:scrubbed});
  drag(clip, "touch", 15);
  expect(head).toHaveStyle({transform:scrubbed});
  drag(canvas, "mouse", 50);
  expect(head).not.toHaveStyle({transform:scrubbed});
});

it("脚本未变时轨道缩略图跟随同路径的指纹更新", async () => {
  const path = "thumbnails/clip.png";
  const previous = useProjectsStore.getState().assetFingerprints;
  vi.spyOn(episode, "useEpisodeScript").mockReturnValue({
    kind: "segments", file: "episode.json", revision: 1, status: "ready",
    shots: [episode.shotFacts({ segment_id: "E1S01", generated_assets: { video_thumbnail: path } }, "segments")],
  });
  try {
    useProjectsStore.getState().updateAssetFingerprints({ [path]: 1 });
    await renderTracks();
    const tile = () => screen.getByRole("button", { name: /^片段 E1S01/ })
      .querySelector<HTMLElement>(".edit-strip")?.style.getPropertyValue("--tile");
    expect(tile()).toContain("clip.png?v=1");
    await act(async () => { useProjectsStore.getState().updateAssetFingerprints({ [path]: 2 }); });
    await waitFor(() => expect(tile()).toContain("clip.png?v=2"));
  } finally {
    act(() => useProjectsStore.setState({ assetFingerprints: previous }));
  }
});
