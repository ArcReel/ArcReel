// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { stubMediaElementPlayback } from "@/test/media-element";
import type { EditTimelinePreviewMedia } from "@/types/edit-timeline";
import { usePreviewPlayer } from "./usePreviewPlayer";

import {
  AUDIO_LOOKAHEAD,
  AUDIO_PRELOAD_AHEAD,
  DRIFT_RESEEK,
  MAX_RATE_NUDGE,
  STALL_GRACE_MS,
  audioPlacements,
  audioPreload,
  mediaWaiting,
  placementGain,
  syncAudio,
  trackStall,
  type AudioPlacement,
} from "./audio-sync";


const NARRATION: AudioPlacement = {
  id: "narration-c2",
  kind: "narration",
  sourceId: "E1U2",
  start: 4,
  end: 9,
  sourceIn: 0,
  volume: 1,
  fadeIn: 0,
  fadeOut: 0,
};

const BGM: AudioPlacement = {
  id: "audio-b1",
  kind: "audio",
  sourceId: "audio-0001",
  start: 2,
  end: 12,
  sourceIn: 10,
  volume: 0.25,
  fadeIn: 1,
  fadeOut: 1,
};

function playingAt(currentTime: number) {
  return { currentTime, paused: false, seeking: false, ended: false };
}

function pausedAt(currentTime: number) {
  return { currentTime, paused: true, seeking: false, ended: false };
}

describe("placementGain", () => {
  it("is silent outside the placement", () => {
    expect(placementGain(BGM, 1.99)).toBe(0);
    expect(placementGain(BGM, 12)).toBe(0);
  });

  it("ramps linearly through the fade-in and fade-out", () => {
    expect(placementGain(BGM, 2)).toBe(0);
    expect(placementGain(BGM, 2.5)).toBeCloseTo(0.125);
    expect(placementGain(BGM, 6)).toBe(0.25);
    expect(placementGain(BGM, 11.5)).toBeCloseTo(0.125);
  });

  it("keeps the full volume without fades", () => {
    expect(placementGain(NARRATION, 4)).toBe(1);
    expect(placementGain(NARRATION, 8.99)).toBe(1);
  });
});

describe("syncAudio", () => {
  it("starts a paused element at the position the global clock implies", () => {
    expect(syncAudio(NARRATION, 5.5, true, pausedAt(0))).toEqual({
      play: true,
      seekTo: 1.5,
      rateNudge: 0,
      volume: 1,
    });
  });

  it("starts without seeking when the element already waits at the right spot", () => {
    expect(syncAudio(NARRATION, 4.01, true, pausedAt(0))).toMatchObject({ play: true, seekTo: null });
  });

  it("leaves an in-sync element alone", () => {
    expect(syncAudio(BGM, 6, true, playingAt(14.02))).toEqual({
      play: true,
      seekTo: null,
      rateNudge: 0,
      volume: 0.25,
    });
  });

  it("slows down an element that runs ahead and speeds up one that lags", () => {
    const ahead = syncAudio(NARRATION, 6, true, playingAt(2.05));
    const behind = syncAudio(NARRATION, 6, true, playingAt(1.95));

    expect(ahead.seekTo).toBeNull();
    expect(ahead.rateNudge).toBeCloseTo(-0.05);
    expect(behind.rateNudge).toBeCloseTo(0.05);
  });

  it("uses wall-clock drift for the deadband, relative nudge and reseek threshold", () => {
    const atDoubleSpeed = (time: number) => syncAudio(BGM, 6, true, playingAt(time), false, 2);
    expect(atDoubleSpeed(14.05)).toMatchObject({ rateNudge: 0, seekTo: null });
    expect(atDoubleSpeed(14.1).rateNudge).toBeCloseTo(-0.05);
    expect(atDoubleSpeed(13.6)).toMatchObject({ rateNudge: MAX_RATE_NUDGE, seekTo: null });
    expect(atDoubleSpeed(14.51)).toMatchObject({ rateNudge: 0, seekTo: 14 });
    expect(syncAudio(BGM, 6, true, playingAt(14.13), false, 0.5)).toMatchObject({ rateNudge: 0, seekTo: 14 });
  });

  it("caps the speed nudge", () => {
    const directive = syncAudio(NARRATION, 6, true, playingAt(2 + DRIFT_RESEEK - 0.01));

    expect(directive.rateNudge).toBeCloseTo(-MAX_RATE_NUDGE);
  });

  it("jumps when the drift is too large to catch up smoothly", () => {
    expect(syncAudio(NARRATION, 6, true, playingAt(2.5))).toEqual({
      play: true,
      seekTo: 2,
      rateNudge: 0,
      volume: 1,
    });
  });

  it("does not stack jumps while one is in flight", () => {
    expect(syncAudio(NARRATION, 6, true, { currentTime: 0, paused: false, seeking: true, ended: false })).toMatchObject({
      play: true,
      seekTo: null,
    });
  });

  it("pauses with the clock and keeps the position lined up for resuming", () => {
    expect(syncAudio(NARRATION, 6, false, playingAt(2))).toEqual({
      play: false,
      seekTo: null,
      rateNudge: 0,
      volume: 0,
    });
    expect(syncAudio(NARRATION, 6, false, pausedAt(1.2))).toMatchObject({ play: false, seekTo: 2 });
  });

  it("stays silent outside the placement and cues the in point shortly before it starts", () => {
    expect(syncAudio(NARRATION, 9, true, playingAt(5))).toEqual({
      play: false,
      seekTo: null,
      rateNudge: 0,
      volume: 0,
    });
    expect(syncAudio(NARRATION, 4 - AUDIO_LOOKAHEAD - 0.1, true, pausedAt(3)).seekTo).toBeNull();
    expect(syncAudio(NARRATION, 4 - AUDIO_LOOKAHEAD + 0.1, true, pausedAt(3)).seekTo).toBe(0);
    expect(syncAudio(BGM, 1, true, pausedAt(10)).seekTo).toBeNull();
  });

  it("holds audio that ran out before its placement ends instead of replaying it from the start", () => {
    const ended = { currentTime: 4.98, paused: true, seeking: false, ended: true };

    expect(syncAudio(NARRATION, 8.99, true, ended)).toEqual({ play: false, seekTo: null, rateNudge: 0, volume: 0 });
    expect(syncAudio(NARRATION, 6, true, ended)).toMatchObject({ play: true, seekTo: 2 });
  });

  it("corrects drift that accumulates over a long placement", () => {
    const longBgm = { ...BGM, start: 0, end: 120, fadeIn: 0, fadeOut: 0 };

    const directive = syncAudio(longBgm, 60, true, playingAt(10 + 60 - 0.2));

    expect(directive.seekTo).toBeNull();
    expect(directive.rateNudge).toBeCloseTo(MAX_RATE_NUDGE);
  });
});

describe("audioPreload", () => {
  it("buffers from shortly before the start until the end and leaves distant audio unloaded", () => {
    const start = NARRATION.start + AUDIO_PRELOAD_AHEAD;
    const placement = { ...NARRATION, start, end: start + 5 };
    expect(audioPreload(placement, NARRATION.start - 0.1)).toBe("none");
    expect(audioPreload(placement, NARRATION.start)).toBe("auto");
    expect(audioPreload(placement, start + 4.9)).toBe("auto");
    expect(audioPreload(placement, start + 5)).toBe("none");
  });
});

describe("mediaWaiting", () => {
  it("waits while seeking or without enough data to keep playing", () => {
    expect(mediaWaiting({ readyState: 4, seeking: false, errored: false, ended: false })).toBe(false);
    expect(mediaWaiting({ readyState: 3, seeking: false, errored: false, ended: false })).toBe(false);
    expect(mediaWaiting({ readyState: 2, seeking: false, errored: false, ended: false })).toBe(true);
    expect(mediaWaiting({ readyState: 4, seeking: true, errored: false, ended: false })).toBe(true);
  });

  it("does not wait on media that failed to load or already reached its end", () => {
    expect(mediaWaiting({ readyState: 0, seeking: false, errored: true, ended: false })).toBe(false);
    expect(mediaWaiting({ readyState: 2, seeking: false, errored: false, ended: true })).toBe(false);
  });
});

describe("trackStall", () => {
  it("reports a stall only after waiting outlasts the grace period", () => {
    const first = trackStall(null, true, 1000);
    const during = trackStall(first.since, true, 1000 + STALL_GRACE_MS - 1);
    const after = trackStall(during.since, true, 1000 + STALL_GRACE_MS);

    expect(first).toEqual({ since: 1000, stalled: false });
    expect(during).toEqual({ since: 1000, stalled: false });
    expect(after).toEqual({ since: 1000, stalled: true });
  });

  it("clears as soon as the media has data again", () => {
    expect(trackStall(1000, false, 5000)).toEqual({ since: null, stalled: false });
    expect(trackStall(null, true, 6000)).toEqual({ since: 6000, stalled: false });
  });
});

describe("preview player", () => {
  it("切点恰好落在定格尾端时显示下一片段", () => {
    const source = {
      unit_id: "U1", video_path: "a.mp4", video_version: 1, content_version_id: null, is_image: false,
      media_duration_us: 1e6, missing_us: 0, source_duration_us: 100000, volume: 1, source_in_us: 0,
      fade_in_us: 0, fade_out_us: 0, transition_to_next: null,
    };
    const preview = renderPreview([], [
      { ...source, clip_id: "c1", start_us: 0, hold_us: 200000 },
      { ...source, clip_id: "c2", start_us: 300000, hold_us: 0 },
    ]);
    preview.seek(0.3);
    expect(preview.result.current.active?.clipId).toBe("c2");
  });

  function voice(clip: number, start: number, source = clip) {
    return {
      clip_id: `c${clip}`, audio_path: `versions/audio/U${source}_v1_orig.wav`,
      start_us: start * 1e6, duration_us: 4e6,
    };
  }

  function renderPreview(narrations: ReturnType<typeof voice>[], clips: EditTimelinePreviewMedia["schedule"]["clips"] = [], audio_clips: EditTimelinePreviewMedia["schedule"]["audio_clips"] = []) {
    const { play, pause } = stubMediaElementPlayback();
    const playing = new WeakSet<HTMLMediaElement>();
    play.mockImplementation(async function (this: HTMLMediaElement) { playing.add(this); });
    pause.mockImplementation(function (this: HTMLMediaElement) { playing.delete(this); });
    vi.spyOn(HTMLMediaElement.prototype, "paused", "get").mockImplementation(function (this: HTMLMediaElement) {
      return !playing.has(this);
    });
    const audio = vi.spyOn(globalThis, "Audio");
    const url = (item: AudioPlacement) => item.sourceId;
    const media: EditTimelinePreviewMedia = {
      timeline_id: "tl-00000001", revision: 1, narration: "with_narration",
      schedule: { duration_us: 120e6, clips, narrations, subtitles: [], audio_clips },
    };
    const videoUrl = (clip: typeof clips[number]) => clip.video_path;
    const props = (view: EditTimelinePreviewMedia) => ({ view, placements: audioPlacements(view) });
    const { result, rerender, unmount } = renderHook(
      ({ view, placements }) => usePreviewPlayer(view, videoUrl, placements, url),
      { initialProps: props(media) },
    );
    return {
      result,
      elements: audio.mock.instances,
      seek: (at: number) => act(() => result.current.seek(at)),
      revise: (items: typeof narrations) => rerender(props({ ...media, revision: 2, schedule: { ...media.schedule, narrations: items } })),
      unmount,
    };
  }

  function transitionPreview(type = "dissolve", incoming = "U2.mp4") {
    const source = {
      unit_id: "U1", video_path: "U1.mp4", video_version: 1, content_version_id: null,
      is_image: false, media_duration_us: 10e6, missing_us: 0, source_duration_us: 4e6, volume: 1, hold_us: 0,
    };
    const preview = renderPreview([], [
      { ...source, clip_id: "c1", start_us: 0, source_in_us: 2e6, fade_in_us: 0, fade_out_us: 256000,
        transition_to_next: { type, duration_us: 512000 } },
      { ...source, clip_id: "c2", video_path: incoming, is_image: incoming.endsWith(".png"), start_us: 4e6,
        source_in_us: 1e6, fade_in_us: 256000, fade_out_us: 0, transition_to_next: null },
    ]);
    const stage = document.createElement("div");
    document.body.append(stage);
    preview.result.current.attachStage(stage);
    preview.seek(3);
    return { ...preview, stage, unmount: () => { preview.unmount(); stage.remove(); } };
  }

  it("seeks both sides of a dissolve even when the same footage is reused, without playing the other side's audio", () => {
    const preview = transitionPreview("dissolve", "U1.mp4");
    preview.seek(4);
    const videos = [...preview.stage.querySelectorAll("video")];
    expect(videos.map((video) => video.currentTime).sort()).toEqual([1, 6]);
    expect(videos.every((video) => video.muted)).toBe(true);
    preview.unmount();
  });

  function dissolvePreview() {
    const preview = transitionPreview();
    const outgoing = preview.stage.querySelector<HTMLVideoElement>('[src="U1.mp4"]')!;
    const incoming = preview.stage.querySelector<HTMLVideoElement>('[src="U2.mp4"]')!;
    const ready = (video: HTMLVideoElement, value: number) => Object.defineProperty(video, "readyState", { configurable: true, value });
    ready(outgoing, 4);
    ready(incoming, 4);
    const expectMix = (weight: number) => {
      expect(incoming).not.toHaveClass("invisible");
      expect(Number(incoming.style.opacity)).toBeCloseTo(weight);
      if (weight < 1) {
        expect(outgoing).not.toHaveClass("invisible");
        expect(outgoing).toHaveStyle({ opacity: "1" });
        expect(Number(incoming.style.zIndex)).toBeGreaterThan(Number(outgoing.style.zIndex));
      }
    };
    return { ...preview, outgoing, incoming, ready, expectMix };
  }

  it("keeps the decoded pictures blended in both scrub directions while seeks lower readyState", () => {
    const { seek, incoming, outgoing, ready, expectMix, unmount } = dissolvePreview();
    seek(3.744);
    expectMix(0);
    for (const [at, weight, seeking] of [
      [3.872, 0.25, outgoing], [4, 0.5, incoming], [4.128, 0.75, incoming], [4.256, 1, outgoing],
      [4.128, 0.75, outgoing], [4, 0.5, outgoing], [3.872, 0.25, incoming], [3.744, 0, incoming],
    ] as const) {
      ready(seeking, 1);
      seek(at);
      expectMix(weight);
      ready(seeking, 4);
      seeking.dispatchEvent(new Event("seeked"));
      expectMix(weight);
    }
    unmount();
  });

  it("plays through both halves of a dissolve without dropping the preloaded frame during a seek", () => {
    vi.useFakeTimers();
    const { seek, result, outgoing, incoming, ready, expectMix, unmount } = dissolvePreview();
    act(() => result.current.setPlaybackRate(2));
    expect(incoming.playbackRate).toBe(2);
    seek(3.744);
    act(() => result.current.play());
    act(() => vi.advanceTimersByTime(16));
    expectMix(0);
    expect(outgoing.playbackRate).toBe(2);
    expect(incoming.playbackRate).toBe(2);
    ready(incoming, 1);
    act(() => vi.advanceTimersByTime(64));
    expectMix(0.25);
    ready(incoming, 4);
    for (const weight of [0.5, 0.75, 1]) {
      act(() => vi.advanceTimersByTime(64));
      expectMix(weight);
      expect(incoming.playbackRate).toBe(2);
    }
    unmount();
  });

  it("freezes the outgoing video while the incoming image buffers during a dissolve", () => {
    vi.useFakeTimers();
    const { stage, result, seek, unmount } = transitionPreview("dissolve", "U2.png");
    const video = stage.querySelector("video")!;
    seek(4);
    act(() => result.current.play());
    act(() => vi.advanceTimersByTime(64));
    expect(result.current.buffering).toBe(true);
    expect(video.paused).toBe(true);

    stage.querySelector("img")!.dispatchEvent(new Event("load"));
    act(() => vi.advanceTimersByTime(16));
    expect(video.paused).toBe(false);
    expect(result.current.t).toBeGreaterThan(4);
    unmount();
  });

  it("keeps a paused selected storyboard clean at the cut even after the previous video finishes seeking", () => {
    const { stage, result, seek, unmount } = transitionPreview("dissolve", "U2.png");
    const video = stage.querySelector("video")!;
    const image = stage.querySelector("img")!;
    Object.defineProperty(image, "naturalWidth", { value: 120 });
    seek(3.9);
    act(() => result.current.seek(4, "clip"));
    expect(result.current.t).toBe(4);
    expect(image).toHaveStyle({ opacity: "1" });
    Object.defineProperty(video, "readyState", { value: 4 });
    video.dispatchEvent(new Event("seeked"));
    expect(image).toHaveStyle({ opacity: "1" });
    expect(video).toHaveClass("invisible");
    seek(4);
    expect(image).toHaveStyle({ opacity: "0.5" });
    unmount();
  });

  it("shows flash white at the scrubbed cut but not when inspecting that clip", () => {
    const { result, seek, unmount } = transitionPreview("flash_white");
    act(() => result.current.seek(4, "clip"));
    expect(result.current.flash).toBeNull();
    seek(4);
    expect(result.current.flash).toEqual({ white: true, opacity: 1 });
    unmount();
  });

  it("mixes four roles sharing a file and stops only the short effect at its out point", () => {
    vi.useFakeTimers();
    const { result, elements, seek, unmount } = renderPreview([], [{
      clip_id: "c1", unit_id: null, material_id: "picture", video_path: "photo.png", video_version: null,
      content_version_id: "v1", is_image: true, media_duration_us: 0, missing_us: 0, start_us: 0, source_in_us: 0,
      source_duration_us: 3e6, volume: 0, hold_us: 0, transition_to_next: null, fade_in_us: 0, fade_out_us: 0,
    }], (["music", "sfx", "ambience", "voiceover"] as const).map((role, i) => ({
      clip_id: "a" + (i + 1), material_id: "tone", audio_path: "tone.wav", role, start_us: 0,
      duration_us: i === 1 ? 200000 : 3e6, volume: i ? 1 : 0.25, source_in_us: i * 1e6, fade_in_us: 0, fade_out_us: 0,
    })));
    const stage = document.createElement("div");
    result.current.attachStage(stage);
    seek(0);
    stage.querySelector("img")!.dispatchEvent(new Event("load"));
    act(() => result.current.play());
    act(() => result.current.setPlaybackRate(1.25));
    seek(0.1);
    expect(elements.map(el => el.playbackRate)).toEqual([1.25, 1.25, 1.25, 1.25]);
    expect(elements.filter(el => !el.paused)).toHaveLength(4);
    expect(elements.map(el => el.currentTime)).toEqual([0.1, 1.1, 2.1, 3.1]);
    seek(0.2);
    expect(elements.filter(el => !el.paused)).toHaveLength(3);
    expect(elements[1].muted).toBe(true);
    expect(result.current.active?.isImage).toBe(true);
    unmount();
  });

  function playingPreview() {
    vi.useFakeTimers();
    const preview = renderPreview([voice(1, 0)], [{
      clip_id: "c1", unit_id: "U1", video_path: "U1.mp4", video_version: 1, content_version_id: null,
      is_image: false, media_duration_us: 6e6, missing_us: 0, start_us: 0, source_in_us: 2e6,
      source_duration_us: 4e6, volume: 1, hold_us: 0, transition_to_next: null, fade_in_us: 0, fade_out_us: 0,
    }]);
    const stage = document.createElement("div");
    preview.result.current.attachStage(stage);
    preview.seek(1);
    const video = stage.querySelector("video")!;
    Object.defineProperty(video, "readyState", { configurable: true, value: 4 });
    act(() => preview.result.current.play());
    act(() => vi.advanceTimersByTime(16));
    return { ...preview, video, audio: preview.elements[0] };
  }

  it("restores the selected speed on the first frame of a new preview", () => {
    const first = playingPreview();
    act(() => first.result.current.setPlaybackRate(1.5));
    first.unmount();

    const { result, audio, video, unmount } = playingPreview();
    expect(result.current.playbackRate).toBe(1.5);
    expect(result.current.t).toBeCloseTo(1.024, 4);
    expect(video.playbackRate).toBe(1.5);
    expect(audio.playbackRate).toBe(1.5);
    unmount();
  });

  it.each(["4", "1.5x", "invalid"])("ignores unsupported stored speed %s", (value) => {
    localStorage.setItem("arcreel.edit.playbackRate", value);
    const { result, video, unmount } = playingPreview();
    expect(result.current.playbackRate).toBe(1);
    expect(video.playbackRate).toBe(1);
    unmount();
  });

  it("can still change speed when storage reads and writes fail", () => {
    const fail = () => { throw new DOMException("Denied", "SecurityError"); };
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(fail);
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(fail);
    const { result, video, audio, unmount } = playingPreview();
    expect(result.current.playbackRate).toBe(1);
    act(() => result.current.setPlaybackRate(0.75));
    act(() => vi.advanceTimersByTime(16));
    expect(result.current.t).toBeCloseTo(1.028, 4);
    expect(video.playbackRate).toBe(0.75);
    expect(audio.playbackRate).toBe(0.75);
    unmount();
  });

  it("nudges narration relative to 2x and returns to the selected rate without seeking", () => {
    const { result, video, audio, unmount } = playingPreview();
    act(() => result.current.setPlaybackRate(2));
    expect(video.playbackRate).toBe(2);
    expect(audio.playbackRate).toBe(2);
    const ahead = result.current.t + 0.1;
    audio.currentTime = ahead;
    act(() => vi.advanceTimersByTime(16));
    expect(audio.playbackRate).toBeCloseTo(1.9);
    expect(audio.currentTime).toBe(ahead);
    audio.currentTime = result.current.t;
    act(() => vi.advanceTimersByTime(16));
    expect(audio.playbackRate).toBe(2);
    unmount();
  });

  it("reapplies selected speed and scales video drift reseek threshold at 2x", () => {
    const { result, video, unmount } = playingPreview();
    act(() => result.current.setPlaybackRate(2));
    video.playbackRate = 1;
    const withinWallClockTolerance = 2 + result.current.t + 0.4;
    video.currentTime = withinWallClockTolerance;
    act(() => vi.advanceTimersByTime(16));
    expect(video.playbackRate).toBe(2);
    expect(video.defaultPlaybackRate).toBe(2);
    expect(video.currentTime).toBe(withinWallClockTolerance);
    unmount();
  });

  it("silences narration while video is buffering and resumes at the frozen playhead", () => {
    const { result, video, audio, unmount } = playingPreview();
    expect(audio.paused).toBe(false);
    act(() => result.current.setPlaybackRate(2));
    const frozen = result.current.t;
    Object.defineProperty(video, "readyState", { value: 2 });
    act(() => vi.advanceTimersByTime(500));
    expect(result.current.buffering).toBe(true);
    expect(result.current.t).toBe(frozen);
    expect(audio.paused).toBe(true);
    expect(audio.muted).toBe(true);

    Object.defineProperty(video, "readyState", { value: 4 });
    act(() => vi.advanceTimersByTime(16));
    expect(result.current.buffering).toBe(false);
    expect(result.current.t).toBeCloseTo(frozen + 0.032, 4);
    expect(audio.playbackRate).toBe(2);
    expect(audio.paused).toBe(false);
    expect(audio.muted).toBe(false);
    expect(Math.abs(audio.currentTime - frozen)).toBeLessThan(1 / 30);
    unmount();
  });

  it("applies small seeks to video and narration even during playback or a previous seek", () => {
    const { result, video, audio, seek, unmount } = playingPreview();
    act(() => result.current.setPlaybackRate(0.5));
    seek(1.2);
    expect.soft(video.currentTime).toBeCloseTo(3.2);
    expect.soft(audio.currentTime).toBeCloseTo(1.2);

    Object.defineProperty(audio, "seeking", { value: true });
    seek(1.19);
    expect(video.currentTime).toBeCloseTo(3.19);
    expect(audio.currentTime).toBeCloseTo(1.19);
    expect(audio.playbackRate).toBe(0.5);
    expect(video.playbackRate).toBe(0.5);
    unmount();
  });

  it("reuses a snapshot across revisions and keeps independent playheads for overlapping voices", () => {
    const { elements, seek, revise, unmount } = renderPreview([voice(1, 0), voice(2, 20, 1)]);
    expect(elements).toHaveLength(1);
    revise(Array.from({ length: 6 }, (_, i) => voice(i + 3, i / 2, 1)));
    expect(elements).toHaveLength(1);
    seek(3);
    expect(elements.map((element) => element.currentTime).sort()).toEqual([0.5, 1, 1.5, 2, 2.5, 3]);
    seek(10);
    expect(elements.filter((element) => element.hasAttribute("src")).length).toBeLessThanOrEqual(4);
    unmount();
    expect(elements.every((element) => !element.hasAttribute("src"))).toBe(true);
  });

  it("evicts the least recently used buffer before loading a fifth distant source", () => {
    const { elements, seek, unmount } = renderPreview(Array.from({ length: 5 }, (_, i) => voice(i + 1, i * 20)));
    for (const at of [20, 40, 60, 0, 80]) seek(at);
    expect(elements[0]).toHaveAttribute("src", "versions/audio/U1_v1_orig.wav");
    expect(elements[1]).not.toHaveAttribute("src");
    expect(elements.filter((element) => element.hasAttribute("src"))).toHaveLength(4);
    unmount();
  });
});
