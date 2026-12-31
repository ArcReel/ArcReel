import { Profiler } from "react";
import userEvent from "@testing-library/user-event";
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { stubMediaElementPlayback } from "@/test/media-element";
import type {
  EditTimelinePreviewMedia,
  EditTimelineReadout,
  EditTimelineSummary,
} from "@/types/edit-timeline";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { EditStageBody } from "./EditStage";
import { EditTracks } from "./EditTracks";
import { EditSessionProvider, useEditSession } from "./edit-session";
import { usePreviewPlayer } from "./usePreviewPlayer";

function setupMediaPlaybackStubs(readyState = 4) {
  const { play, pause } = stubMediaElementPlayback();
  const playingEls = new WeakSet<HTMLMediaElement>();
  play.mockImplementation(async function (this: HTMLMediaElement) {
    playingEls.add(this);
  });
  pause.mockImplementation(function (this: HTMLMediaElement) {
    playingEls.delete(this);
  });
  vi.spyOn(HTMLMediaElement.prototype, "paused", "get").mockImplementation(function (this: HTMLMediaElement) {
    return !playingEls.has(this);
  });
  vi.spyOn(HTMLMediaElement.prototype, "readyState", "get").mockReturnValue(readyState);
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
}

function createManualRaf() {
  const pending = new Map<number, FrameRequestCallback>();
  let nextId = 0;
  let now = 1000;

  vi.spyOn(performance, "now").mockImplementation(() => now);
  const rafSpy = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
    const id = ++nextId;
    pending.set(id, cb);
    return id;
  });
  vi.spyOn(window, "cancelAnimationFrame").mockImplementation((id) => {
    pending.delete(id);
  });

  return {
    rafSpy,
    pendingCount: () => pending.size,
    tick: (ms = 16.67) => {
      now += ms;
      const entries = [...pending.entries()];
      pending.clear();
      for (const [, cb] of entries) {
        act(() => cb(now));
      }
    },
  };
}

function buildTimelineFixture({
  clipCount = 3,
  clipDuration = 3,
  allImages = false,
  missingFirstMedia = false,
  subtitles,
}: {
  clipCount?: number;
  clipDuration?: number;
  allImages?: boolean;
  missingFirstMedia?: boolean;
  subtitles?: EditTimelinePreviewMedia["schedule"]["subtitles"];
} = {}) {
  const timeline = { id: "tl-play", name: "播放测试", episode: 1 };
  const duration = clipCount * clipDuration;
  const clips: EditTimelineReadout["clips"] = [];
  const scheduleClips: EditTimelinePreviewMedia["schedule"]["clips"] = [];
  const narrations: EditTimelinePreviewMedia["schedule"]["narrations"] = [];
  const defaultSubtitles: EditTimelinePreviewMedia["schedule"]["subtitles"] = [];

  for (let i = 0; i < clipCount; i++) {
    const id = `c${i + 1}`;
    const start = i * clipDuration;
    const isImage = allImages;
    const missing = missingFirstMedia && i === 0;
    clips.push({
      id,
      start,
      duration: clipDuration,
      ...(isImage
        ? {
            source_kind: "material" as const,
            unit_id: null,
            material_id: `mat_${i + 1}`,
            media_type: "image" as const,
            name: `Photo ${i + 1}`,
            content_version_id: `v${i + 1}`,
          }
        : {
            source_kind: "shot" as const,
            unit_id: `E1S${String(i + 1).padStart(2, "0")}`,
          }),
      status: missing ? "video_missing" : "ready",
      video_version: 1,
      source_duration: 10,
      trim: missing ? null : { source_in: 0, source_out: clipDuration, basis_version: 1 },
      source_volume: 1,
      hold: 0,
      carries_narration: false,
      narration: null,
      reason: null,
      transition_to_next: null,
    });
    scheduleClips.push({
      clip_id: id,
      unit_id: `E1S${String(i + 1).padStart(2, "0")}`,
      video_path: missing ? "" : isImage ? `images/shot_${i + 1}.png` : `videos/shot_${i + 1}.mp4`,
      video_version: 1,
      content_version_id: `v${i + 1}`,
      is_image: isImage,
      media_duration_us: 10e6,
      missing_us: 0,
      start_us: start * 1e6,
      source_in_us: 0,
      source_duration_us: clipDuration * 1e6,
      volume: 1,
      hold_us: 0,
      fade_in_us: 0,
      fade_out_us: 0,
      transition_to_next: null,
    });
    narrations.push({
      clip_id: id,
      audio_path: `audio/n_${i + 1}.wav`,
      start_us: start * 1e6,
      duration_us: 2e6,
    });
    defaultSubtitles.push({
      clip_id: id,
      sentence: 0,
      text: `字幕-${i + 1}`,
      start_us: start * 1e6,
      duration_us: (clipDuration - 0.5) * 1e6,
    });
  }

  const readout: EditTimelineReadout = {
    timeline,
    schema_version: 3,
    revision: 1,
    latest_revision: 1,
    duration,
    clips,
    audio_clips: [],
    issues: [],
  };
  const media: EditTimelinePreviewMedia = {
    timeline_id: timeline.id,
    revision: 1,
    narration: "with_narration",
    schedule: {
      duration_us: duration * 1e6,
      clips: scheduleClips,
      narrations,
      subtitles: subtitles ?? defaultSubtitles,
      audio_clips: [],
    },
  };
  return { timeline, readout, media };
}

function parsePlayheadX(el: HTMLElement): number {
  const match = /translate3d\(([-\d.]+)px/.exec(el.style.transform);
  return match ? Number(match[1]) : Number.NaN;
}

function mockTimelineApi(fixture: ReturnType<typeof buildTimelineFixture>) {
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({
    timelines: [{ ...fixture.timeline, revision: 1, updated_at: "2026-12-25T00:00:00Z" } as EditTimelineSummary],
  });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue(fixture.readout);
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue(fixture.media);
  vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(1200);
  vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockReturnValue(96);
}

describe("EditStage 60fps playback isolation", () => {
  it("switches preview speed in place during playback and while paused without editing the timeline", async () => {
    setupMediaPlaybackStubs();
    const raf = createManualRaf();
    const user = userEvent.setup();
    const fixture = buildTimelineFixture();
    mockTimelineApi(fixture);
    const editTimeline = vi.spyOn(API, "editTimeline");
    const location = { project: "demo", episode: 1, stage: "edit", review: { time: "1.5" } };
    const context = { location, go: vi.fn() } as unknown as StudioContextValue;
    const { unmount } = render(
      <StudioContext.Provider value={context}>
        <EditSessionProvider episode={1}><EditStageBody /></EditSessionProvider>
      </StudioContext.Provider>,
    );
    const preview = await screen.findByTestId("edit-preview");
    const speed = screen.getByRole("combobox", { name: "播放速度" });
    const clock = screen.getByTestId("edit-playback-clock");
    expect(speed).toHaveTextContent("1x");
    expect(clock).toHaveTextContent("00:01.5");
    fireEvent.keyDown(speed, { key: "ArrowDown" });
    expect((await screen.findAllByRole("option")).map(option => option.textContent)).toEqual([
      "0.5x", "0.75x", "1x", "1.25x", "1.5x", "2x",
    ]);
    await user.click(screen.getByRole("option", { name: "2x" }));
    expect(speed).toHaveTextContent("2x");
    raf.tick(500);
    expect(clock).toHaveTextContent("00:01.5");
    fireEvent.click(screen.getByRole("button", { name: "播放" }));
    raf.tick(500);
    expect(clock).toHaveTextContent("00:02.5");
    const video = preview.querySelector<HTMLVideoElement>('video[src*="shot_1"]')!;
    expect(video.paused).toBe(false);
    fireEvent.keyDown(speed, { key: "ArrowDown" });
    await user.click(await screen.findByRole("option", { name: "0.5x" }));
    expect(video.paused).toBe(false);
    expect(video.playbackRate).toBe(0.5);
    expect(clock).toHaveTextContent("00:02.5");
    raf.tick(2000);
    expect(clock).toHaveTextContent("00:03.5");
    expect(screen.getByTestId("edit-player-subtitle")).toHaveTextContent("字幕-2");
    raf.tick();
    expect(preview.querySelector<HTMLVideoElement>('video[src*="shot_2"]')!.playbackRate).toBe(0.5);
    fireEvent.click(screen.getByRole("button", { name: "暂停" }));
    fireEvent.click(screen.getByRole("button", { name: "下一片段" }));
    expect(clock).toHaveTextContent("00:06.0");
    expect(preview.querySelector<HTMLVideoElement>('video[src*="shot_3"]')!.playbackRate).toBe(0.5);
    fireEvent.click(screen.getByRole("button", { name: "上一片段" }));
    expect(clock).toHaveTextContent("00:03.0");
    expect(editTimeline).not.toHaveBeenCalled();
    expect(screen.queryByTestId("edit-draft")).not.toBeInTheDocument();
    unmount();
  });

  it("moves playhead and clock accurately across playback, pause/resume, scrubbing, and zoom", async () => {
    setupMediaPlaybackStubs();
    const raf = createManualRaf();
    const fixture = buildTimelineFixture({ clipCount: 3, clipDuration: 3 });
    mockTimelineApi(fixture);

    const location = {
      project: "demo",
      episode: 1,
      stage: "edit" as const,
      selection: { kind: "clip" as const, timeline_id: fixture.timeline.id, clip_id: "c1" },
    };
    render(
      <StudioContext.Provider value={{ location, go: vi.fn() } as unknown as StudioContextValue}>
        <EditSessionProvider episode={1}>
          <EditStageBody />
        </EditSessionProvider>
      </StudioContext.Provider>,
    );

    await screen.findByTestId("edit-tracks");
    const playhead = screen.getByTestId("edit-playhead");
    const clock = screen.getByTestId("edit-playback-clock");
    const zoomInput = screen.getByTestId("edit-zoom");

    // Set manual zoom=2 => pps = 12 * 2^2 = 48 px/s
    act(() => {
      fireEvent.change(zoomInput, { target: { value: "2" } });
    });
    expect(parsePlayheadX(playhead)).toBeCloseTo(0);
    expect(clock).toHaveTextContent("00:00.0");

    // Play for 10 ticks of 100ms => 1.0s => 48px
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^(播放|Play)$/i }));
    });
    for (let i = 0; i < 10; i++) raf.tick(100);
    expect(parsePlayheadX(playhead)).toBeCloseTo(48, 1);
    expect(clock).toHaveTextContent("00:01.0");

    // Pause freezes playhead
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^(暂停|Pause)$/i }));
    });
    expect(raf.pendingCount()).toBe(0);
    raf.tick(500);
    expect(parsePlayheadX(playhead)).toBeCloseTo(48, 1);

    // Resume continues from 1.0s
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^(播放|Play)$/i }));
    });
    raf.tick(500);
    expect(parsePlayheadX(playhead)).toBeCloseTo(72, 1);
    expect(clock).toHaveTextContent("00:01.5");

    // Zoom to level 3 => pps = 96 px/s => 1.5s * 96 = 144px immediately
    act(() => {
      fireEvent.change(zoomInput, { target: { value: "3" } });
    });
    expect(parsePlayheadX(playhead)).toBeCloseTo(144, 1);

    const user = userEvent.setup();
    fireEvent.keyDown(screen.getByRole("combobox", { name: "播放速度" }), { key: "ArrowDown" });
    await user.click(await screen.findByRole("option", { name: "1.5x" }));

    // Scrub via ruler to x = 288px => 288 / 96 = 3.0s
    const ruler = screen.getByTestId("edit-ruler");
    const canvas = ruler.closest<HTMLElement>("[style*='--tracks-w']")!;
    canvas.setPointerCapture = vi.fn();
    vi.spyOn(canvas, "getBoundingClientRect").mockReturnValue({
      left: 0, top: 0, right: 1200, bottom: 300, width: 1200, height: 300, x: 0, y: 0, toJSON: () => {},
    });
    act(() => {
      fireEvent.pointerDown(ruler, { pointerId: 1, button: 0, clientX: 288 });
      fireEvent.pointerMove(canvas, { pointerId: 1, clientX: 384 });
      fireEvent.lostPointerCapture(canvas, { pointerId: 1 });
    });
    expect(parsePlayheadX(playhead)).toBeCloseTo(384, 1);
    expect(clock).toHaveTextContent("00:04.0");
  });

  it.each([false, true])("waits for the active mobile frame before showing subtitles (image=%s)", async (allImages) => {
    localStorage.setItem("arcreel.edit.playbackRate", "1.5");
    setupMediaPlaybackStubs(0);
    createManualRaf();
    const fixture = buildTimelineFixture({ clipCount: 2, allImages });
    mockTimelineApi(fixture);
    const location = { project: "demo", episode: 1, stage: "edit" };
    const context = { location, go: vi.fn(), layout: { mode: "mobile" } } as unknown as StudioContextValue;
    render(
      <StudioContext.Provider value={context}>
        <EditSessionProvider episode={1}><EditStageBody /></EditSessionProvider>
      </StudioContext.Provider>,
    );
    const preview = await screen.findByTestId("edit-preview");
    expect(screen.getByRole("combobox", { name: "播放速度" })).toHaveTextContent("1.5x");
    expect(screen.queryByTestId("edit-player-subtitle")).not.toBeInTheDocument();
    const load = (id: number) => {
      const media = preview.querySelector(`[src*="shot_${id}."]`)!;
      if (allImages) {
        Object.defineProperty(media, "naturalWidth", { value: 320 });
        fireEvent.load(media);
      } else {
        fireEvent.loadedData(media);
      }
    };
    load(1);
    expect(screen.getByTestId("edit-player-subtitle")).toHaveTextContent("字幕-1");
    fireEvent.click(screen.getByRole("button", { name: /^(下一片段|Next clip)$/i }));
    expect(screen.queryByTestId("edit-player-subtitle")).not.toBeInTheDocument();
    load(2);
    expect(screen.getByTestId("edit-player-subtitle")).toHaveTextContent("字幕-2");
  });

  it("updates subtitle overlay accurately across overlapping, adjacent, and gap boundaries", async () => {
    setupMediaPlaybackStubs();
    createManualRaf();
    const fixture = buildTimelineFixture({
      clipCount: 2,
      clipDuration: 5,
      subtitles: [
        { clip_id: "c1", sentence: 0, start_us: 0, duration_us: 2e6, text: "相邻一" },
        { clip_id: "c1", sentence: 1, start_us: 2e6, duration_us: 2e6, text: "相邻二" },
        // gap [4, 5)
        { clip_id: "c2", sentence: 0, start_us: 5e6, duration_us: 3e6, text: "重叠外层" },
        { clip_id: "c2", sentence: 1, start_us: 6e6, duration_us: 3e6, text: "重叠后段" },
      ],
    });
    mockTimelineApi(fixture);

    const location = {
      project: "demo",
      episode: 1,
      stage: "edit" as const,
      selection: { kind: "clip" as const, timeline_id: fixture.timeline.id, clip_id: "c1" },
    };
    render(
      <StudioContext.Provider value={{ location, go: vi.fn() } as unknown as StudioContextValue}>
        <EditSessionProvider episode={1}>
          <EditStageBody />
        </EditSessionProvider>
      </StudioContext.Provider>,
    );

    await screen.findByTestId("edit-tracks");
    const zoomInput = screen.getByTestId("edit-zoom");
    act(() => {
      fireEvent.change(zoomInput, { target: { value: "2" } }); // 48 px/s
    });
    const ruler = screen.getByTestId("edit-ruler");
    const canvas = ruler.closest<HTMLElement>("[style*='--tracks-w']")!;
    canvas.setPointerCapture = vi.fn();
    vi.spyOn(canvas, "getBoundingClientRect").mockReturnValue({
      left: 0, top: 0, right: 1200, bottom: 300, width: 1200, height: 300, x: 0, y: 0, toJSON: () => {},
    });

    const scrubTo = (sec: number) => {
      act(() => {
        fireEvent.pointerDown(ruler, { pointerId: 1, button: 0, clientX: sec * 48 });
        fireEvent.lostPointerCapture(canvas, { pointerId: 1 });
      });
    };

    expect(screen.getByTestId("edit-player-subtitle")).toHaveTextContent("相邻一");
    scrubTo(2);
    expect(screen.getByTestId("edit-player-subtitle")).toHaveTextContent("相邻二");
    scrubTo(4.5);
    expect(screen.queryByTestId("edit-player-subtitle")).not.toBeInTheDocument();
    scrubTo(6.5);
    expect(screen.getByTestId("edit-player-subtitle")).toHaveTextContent("重叠外层");
    scrubTo(8.5);
    expect(screen.getByTestId("edit-player-subtitle")).toHaveTextContent("重叠后段");
    scrubTo(9.5);
    expect(screen.queryByTestId("edit-player-subtitle")).not.toBeInTheDocument();
  });

  it("enables and disables the split button accurately when crossing clip boundaries", async () => {
    setupMediaPlaybackStubs();
    const raf = createManualRaf();
    const fixture = buildTimelineFixture({ clipCount: 2, clipDuration: 2 });
    mockTimelineApi(fixture);
    const editSpy = vi.spyOn(API, "editTimeline").mockResolvedValue({
      ...fixture.readout,
      revision: 2,
      base_revision: 1,
      message: "ok",
      deleted_clip_ids: [],
    });

    const location = {
      project: "demo",
      episode: 1,
      stage: "edit" as const,
      selection: { kind: "clip" as const, timeline_id: fixture.timeline.id, clip_id: "c1" },
    };
    render(
      <StudioContext.Provider value={{ location, go: vi.fn() } as unknown as StudioContextValue}>
        <EditSessionProvider episode={1}>
          <EditStageBody />
        </EditSessionProvider>
      </StudioContext.Provider>,
    );

    await screen.findByTestId("edit-tracks");
    const splitBtn = screen.getByRole("button", { name: /\(S\)$/ });

    // At t=0, offset < MIN_PICTURE (0.1s) => disabled
    expect(splitBtn).toBeDisabled();

    // Play past 0.1s into c1 => enabled
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^(播放|Play)$/i }));
    });
    raf.tick(50); // t = 0.05s => still disabled
    expect(splitBtn).toBeDisabled();
    raf.tick(100); // t = 0.15s => enabled
    expect(splitBtn).toBeEnabled();

    // Play past 1.9s (duration - MIN_PICTURE) => disabled again
    raf.tick(1800); // t = 1.95s
    expect(splitBtn).toBeDisabled();

    // Cross into c2 (t = 2.5s) while c1 is still selected => stays disabled
    raf.tick(550);
    expect(splitBtn).toBeDisabled();

    // Scrub back to middle of c1 (1.0s) and click split
    const zoomInput = screen.getByTestId("edit-zoom");
    act(() => {
      fireEvent.change(zoomInput, { target: { value: "2" } }); // 48 px/s
    });
    const ruler = screen.getByTestId("edit-ruler");
    const canvas = ruler.closest<HTMLElement>("[style*='--tracks-w']")!;
    canvas.setPointerCapture = vi.fn();
    vi.spyOn(canvas, "getBoundingClientRect").mockReturnValue({
      left: 0, top: 0, right: 1200, bottom: 300, width: 1200, height: 300, x: 0, y: 0, toJSON: () => {},
    });
    act(() => {
      fireEvent.pointerDown(ruler, { pointerId: 1, button: 0, clientX: 48 });
      fireEvent.lostPointerCapture(canvas, { pointerId: 1 });
    });
    expect(splitBtn).toBeEnabled();
    act(() => {
      fireEvent.click(splitBtn);
    });
    expect(editSpy).toHaveBeenCalledWith(
      "demo",
      fixture.timeline.id,
      expect.objectContaining({
        operations: [{ op: "split", clip: "c1", source_at: 1 }],
      }),
    );
  });

  it("keeps EditTracks commit count at 0 across 60 playback ticks on a 50-clip timeline", async () => {
    setupMediaPlaybackStubs();
    const raf = createManualRaf();
    const fixture = buildTimelineFixture({ clipCount: 50, clipDuration: 2 });
    mockTimelineApi(fixture);

    let tracksCommits = 0;
    let playerRef: ReturnType<typeof usePreviewPlayer> | null = null;

    function TracksHarness() {
      const { view } = useEditSession();
      const player = usePreviewPlayer(view?.media ?? null, (c) => c.video_path, [], () => null);
      playerRef = player;
      if (!view) return null;
      return (
        <Profiler id="edit-tracks" onRender={() => { tracksCommits++; }}>
          <EditTracks view={view} player={player} />
        </Profiler>
      );
    }

    const location = {
      project: "demo",
      episode: 1,
      stage: "edit" as const,
      selection: { kind: "clip" as const, timeline_id: fixture.timeline.id, clip_id: "c1" },
    };
    render(
      <StudioContext.Provider value={{ location, go: vi.fn() } as unknown as StudioContextValue}>
        <EditSessionProvider episode={1}>
          <TracksHarness />
        </EditSessionProvider>
      </StudioContext.Provider>,
    );

    await screen.findByTestId("edit-tracks");
    act(() => {
      playerRef!.seek(0.2);
      playerRef!.play();
    });

    // 1) 60 frames at 60fps within clip => 0 commits on entire EditTracks subtree
    tracksCommits = 0;
    for (let i = 0; i < 60; i++) {
      raf.tick(16.67); // 0.2s -> ~1.2s
    }
    expect(tracksCommits).toBe(0);
    expect(playerRef!.getTime()).toBeCloseTo(1.2, 1);
    expect(parsePlayheadX(screen.getByTestId("edit-playhead"))).toBeGreaterThan(0);

    // 2) Continue across clip c1 -> c2 -> c3 boundaries (60 more ticks of 50ms = +3s)
    // Only SplitButton flips once when leaving c1's splittable region (1.9s); EditTracks & 50 ClipBlocks stay isolated.
    tracksCommits = 0;
    for (let i = 0; i < 60; i++) {
      raf.tick(50);
    }
    expect(tracksCommits).toBe(1);
    expect(playerRef!.getTime()).toBeCloseTo(4.2, 1);
  });

  it.each([
    [2, 4],
    [0.5, 1],
  ] as const)("advances at %sx through video, missing tails, holds and gaps, stopping at the original end", (rate, elapsed) => {
    setupMediaPlaybackStubs();
    const raf = createManualRaf();
    const { media } = buildTimelineFixture({ clipCount: 1, clipDuration: 12 });
    Object.assign(media.schedule.clips[0], { source_duration_us: 6e6, missing_us: 2e6, hold_us: 2e6 });
    const { result } = renderHook(() => usePreviewPlayer(media, (c) => c.video_path, [], () => null));
    const stage = document.createElement("div");
    result.current.attachStage(stage);
    act(() => {
      result.current.setPlaybackRate(rate);
      result.current.seek(0);
      result.current.play();
    });
    raf.tick(2000);
    expect(result.current.t).toBeCloseTo(elapsed);
    expect(stage.querySelector("video")!.playbackRate).toBe(rate);
    for (const at of [4, 6, 8]) {
      act(() => result.current.seek(at));
      raf.tick(500);
      expect(result.current.t).toBeCloseTo(at + elapsed / 4);
    }
    raf.tick(10000);
    expect(result.current.t).toBe(12);
    expect(result.current.playing).toBe(false);
  });

  it.each(["load", "error"])("holds a 200ms image after a seek until %s", (event) => {
    const raf = createManualRaf();
    const { media } = buildTimelineFixture({ clipCount: 10, clipDuration: 0.2, allImages: true });
    const { result } = renderHook(() => usePreviewPlayer(media, (c) => c.video_path, [], () => null));
    const stage = document.createElement("div");
    result.current.attachStage(stage);
    act(() => {
      result.current.setPlaybackRate(2);
      result.current.seek(1);
      result.current.play();
    });

    raf.tick(500);
    expect(result.current.buffering).toBe(true);
    expect(result.current.t).toBe(1);
    const image = stage.querySelector<HTMLImageElement>('[src="images/shot_6.png"]')!;
    image.dispatchEvent(new Event(event));
    raf.tick(50);
    expect(result.current.buffering).toBe(false);
    expect(result.current.t).toBeCloseTo(1.1);
  });

  it("bounds async image preloads and cancels stale requests on seek", async () => {
    setupMediaPlaybackStubs();
    createManualRaf();
    const fixture = buildTimelineFixture({ clipCount: 30, clipDuration: 2, allImages: true });
    mockTimelineApi(fixture);

    const OriginalImage = globalThis.Image;
    const allocated: HTMLImageElement[] = [];
    const decode = vi.fn(async () => {});
    let syncDecodes = 0;
    const TrackedImage = function (this: HTMLImageElement, w?: number, h?: number) {
      const img = new OriginalImage(w, h);
      img.decode = decode;
      allocated.push(img);
      let decodingVal: HTMLImageElement["decoding"] = img.decoding;
      Object.defineProperty(img, "decoding", {
        configurable: true,
        get: () => decodingVal,
        set: (v: HTMLImageElement["decoding"]) => {
          decodingVal = v;
          if (v === "sync") syncDecodes++;
        },
      });
      return img;
    } as unknown as typeof Image;
    globalThis.Image = TrackedImage;

    try {
      const location = {
        project: "demo",
        episode: 1,
        stage: "edit" as const,
        selection: { kind: "clip" as const, timeline_id: fixture.timeline.id, clip_id: "c1" },
      };
      render(
        <StudioContext.Provider value={{ location, go: vi.fn() } as unknown as StudioContextValue}>
          <EditSessionProvider episode={1}>
            <EditStageBody />
          </EditSessionProvider>
        </StudioContext.Provider>,
      );

      await screen.findByTestId("edit-tracks");
      // The active image and its lookahead should stay bounded on long timelines.
      expect(allocated.length).toBeLessThanOrEqual(6);
      expect(syncDecodes).toBe(0);

      const pending = allocated.filter((img) => !img.isConnected && !img.complete && img.src);
      expect(pending.length).toBeGreaterThan(0);
      const target = document.querySelector<HTMLElement>('[data-clip-id="c12"]')!;
      target.setPointerCapture = vi.fn();
      fireEvent.pointerDown(target, { pointerId: 1, button: 0, clientX: 480 });
      fireEvent.load(pending[0]);
      expect(decode).not.toHaveBeenCalled();
      expect(pending.every((img) => !img.getAttribute("src"))).toBe(true);
      const activeImage = allocated.find((img) => img.src.includes("shot_12.png"));
      expect(activeImage?.fetchPriority).toBe("high");
      fireEvent.load(activeImage!);
      expect(decode).toHaveBeenCalledTimes(1);
    } finally {
      globalThis.Image = OriginalImage;
    }
  });

  it("handles missing media, stalled video buffering, and rapid seek/pause/unmount with zero leaked rAFs", async () => {
    setupMediaPlaybackStubs(2); // stalled video (readyState < 3)
    const raf = createManualRaf();
    const fixture = buildTimelineFixture({ clipCount: 2, clipDuration: 2, missingFirstMedia: true });
    mockTimelineApi(fixture);

    const location = {
      project: "demo",
      episode: 1,
      stage: "edit" as const,
      selection: { kind: "clip" as const, timeline_id: fixture.timeline.id, clip_id: "c1" },
    };
    const { unmount } = render(
      <StudioContext.Provider value={{ location, go: vi.fn() } as unknown as StudioContextValue}>
        <EditSessionProvider episode={1}>
          <EditStageBody />
        </EditSessionProvider>
      </StudioContext.Provider>,
    );

    await screen.findByTestId("edit-tracks");
    // Clip 1 has missing media -> displays stage gap overlay without crashing
    expect(screen.getByTestId("edit-preview")).toHaveTextContent(/空缺|gap|缺/i);

    // Start playback through missing clip 1 into stalled clip 2
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^(播放|Play)$/i }));
    });
    raf.tick(1000);
    raf.tick(1100); // t = 2.1s (enters c2 which has readyState=2)
    raf.tick(50); // buffering triggers on c2
    expect(screen.getByRole("status")).toBeInTheDocument();

    // Rapid pause / resume / unmount must cancel all pending rAFs cleanly
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^(暂停|Pause)$/i }));
    });
    expect(raf.pendingCount()).toBe(0);
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^(播放|Play)$/i }));
    });
    expect(raf.pendingCount()).toBe(1);
    unmount();
    expect(raf.pendingCount()).toBe(0);
  });

  it("does not auto-page scrollLeft when starting ruler scrub near the right edge during playback", async () => {
    setupMediaPlaybackStubs();
    const raf = createManualRaf();
    const fixture = buildTimelineFixture({ clipCount: 2, clipDuration: 15 });
    mockTimelineApi(fixture);

    const location = {
      project: "demo",
      episode: 1,
      stage: "edit" as const,
      selection: { kind: "clip" as const, timeline_id: fixture.timeline.id, clip_id: "c1" },
    };
    render(
      <StudioContext.Provider value={{ location, go: vi.fn() } as unknown as StudioContextValue}>
        <EditSessionProvider episode={1}>
          <EditStageBody />
        </EditSessionProvider>
      </StudioContext.Provider>,
    );

    const scroller = await screen.findByTestId("edit-tracks");
    const zoomInput = screen.getByTestId("edit-zoom");
    // zoom=4 => pps = 192 px/s; visible = 1200 - 96 = 1104px
    act(() => {
      fireEvent.change(zoomInput, { target: { value: "4" } });
    });
    scroller.scrollLeft = 0;

    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^(播放|Play)$/i }));
    });
    raf.tick(100);

    const ruler = screen.getByTestId("edit-ruler");
    const canvas = ruler.closest<HTMLElement>("[style*='--tracks-w']")!;
    canvas.setPointerCapture = vi.fn();
    vi.spyOn(canvas, "getBoundingClientRect").mockReturnValue({
      left: 0, top: 0, right: 5760, bottom: 300, width: 5760, height: 300, x: 0, y: 0, toJSON: () => {},
    });

    // Click inside rightmost 10px edge (x = 1100 > visible - 10 = 1094) while playing
    act(() => {
      fireEvent.pointerDown(ruler, { pointerId: 3, button: 0, clientX: 1100 });
    });
    expect(scroller.scrollLeft).toBe(0);
    expect(parsePlayheadX(screen.getByTestId("edit-playhead"))).toBeCloseTo(1100, 1);

    act(() => {
      fireEvent.lostPointerCapture(canvas, { pointerId: 3 });
    });
  });

  it("does not auto-page scrollLeft when pressing an already-selected clip whose start is off-screen left during playback", async () => {
    setupMediaPlaybackStubs();
    const raf = createManualRaf();
    const fixture = buildTimelineFixture({ clipCount: 2, clipDuration: 15 });
    mockTimelineApi(fixture);

    const location = {
      project: "demo",
      episode: 1,
      stage: "edit" as const,
      selection: { kind: "clip" as const, timeline_id: fixture.timeline.id, clip_id: "c1" },
    };
    const { container } = render(
      <StudioContext.Provider value={{ location, go: vi.fn() } as unknown as StudioContextValue}>
        <EditSessionProvider episode={1}>
          <EditStageBody />
        </EditSessionProvider>
      </StudioContext.Provider>,
    );

    const scroller = await screen.findByTestId("edit-tracks");
    const zoomInput = screen.getByTestId("edit-zoom");
    // zoom=4 => pps = 192 px/s; c1 covers [0, 2880px]
    act(() => {
      fireEvent.change(zoomInput, { target: { value: "4" } });
    });

    // Start playing and advance to t = 5s (x = 960px), with scrollLeft = 500 so c1.start (0px) is off-screen left
    const ruler = screen.getByTestId("edit-ruler");
    const canvas = ruler.closest<HTMLElement>("[style*='--tracks-w']")!;
    canvas.setPointerCapture = vi.fn();
    vi.spyOn(canvas, "getBoundingClientRect").mockReturnValue({
      left: 0, top: 0, right: 5760, bottom: 300, width: 5760, height: 300, x: 0, y: 0, toJSON: () => {},
    });
    act(() => {
      fireEvent.pointerDown(ruler, { pointerId: 1, button: 0, clientX: 960 });
      fireEvent.lostPointerCapture(canvas, { pointerId: 1 });
    });
    scroller.scrollLeft = 500;
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^(播放|Play)$/i }));
    });
    raf.tick(16.67);
    expect(scroller.scrollLeft).toBe(500);

    // Press already-selected c1 while playing: activate() seeks to c1.start (0s), must not auto-scroll back to 0
    const clip1 = container.querySelector<HTMLElement>('[data-clip-id="c1"]')!;
    clip1.setPointerCapture = vi.fn();
    act(() => {
      fireEvent.pointerDown(clip1, { pointerId: 7, button: 0, clientX: 460 });
    });
    expect(scroller.scrollLeft).toBe(500);
    expect(parsePlayheadX(screen.getByTestId("edit-playhead"))).toBeCloseTo(0, 1);

    act(() => {
      fireEvent.pointerUp(clip1, { pointerId: 7, clientX: 460 });
    });
  });
});
