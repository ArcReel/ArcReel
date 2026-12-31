
import type { EditTimelinePreviewMedia } from "@/types/edit-timeline";
import type { PlaybackRate } from "./playback-rate";

/** 预览里一段要出声的音频：旁白或 音频，时间为秒，按服务端时间安排换算。 */
export interface AudioPlacement {
  id: string;
  kind: "narration" | "audio";
  sourceId: string;
  start: number;
  end: number;
  sourceIn: number;
  volume: number;
  fadeIn: number;
  fadeOut: number;
  name?: string | null;
}

export const DRIFT_DEADBAND = 0.03;
export const DRIFT_RESEEK = 0.25;
export const MAX_RATE_NUDGE = 0.1;
const NUDGE_GAIN = 1;
export const AUDIO_LOOKAHEAD = 2;
export const AUDIO_PRELOAD_AHEAD = 10;
export const STALL_GRACE_MS = 150;

const HAVE_FUTURE_DATA = 3;

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

export function placementGain(placement: AudioPlacement, t: number): number {
  if (t < placement.start || t >= placement.end) return 0;
  let envelope = 1;
  if (placement.fadeIn > 0) envelope = Math.min(envelope, (t - placement.start) / placement.fadeIn);
  if (placement.fadeOut > 0) envelope = Math.min(envelope, (placement.end - t) / placement.fadeOut);
  return Math.max(0, placement.volume * envelope);
}

export function audioPreload(placement: AudioPlacement, t: number): "auto" | "none" {
  return t >= placement.start - AUDIO_PRELOAD_AHEAD && t < placement.end ? "auto" : "none";
}

export interface AudioElementState {
  currentTime: number;
  paused: boolean;
  seeking: boolean;
  ended: boolean;
}

export interface AudioDirective {
  play: boolean;
  seekTo: number | null;
  rateNudge: number;
  volume: number;
}

export function syncAudio(
  placement: AudioPlacement,
  t: number,
  running: boolean,
  element: AudioElementState,
  explicitSeek = false,
  playbackRate: PlaybackRate = 1,
): AudioDirective {
  const active = t >= placement.start && t < placement.end;
  if (!active) {
    const upcoming = t < placement.start && placement.start - t <= AUDIO_LOOKAHEAD;
    const misplaced = Math.abs(element.currentTime - placement.sourceIn) > DRIFT_DEADBAND * playbackRate;
    return {
      play: false,
      seekTo: upcoming && misplaced && !element.seeking ? placement.sourceIn : null,
      rateNudge: 0,
      volume: 0,
    };
  }
  const expected = placement.sourceIn + (t - placement.start);
  const driftSeconds = (element.currentTime - expected) / playbackRate;
  const volume = running ? placementGain(placement, t) : 0;
  // 拖动时以最新落点为准，允许覆盖尚未完成的寻址。普通帧只校正漂移。
  const tolerance = explicitSeek ? 0 : DRIFT_DEADBAND;
  const outOfSync = Math.abs(driftSeconds) > tolerance;
  if (element.seeking && !explicitSeek) return { play: running, seekTo: null, rateNudge: 0, volume };
  if (element.ended && driftSeconds <= tolerance) {
    return { play: false, seekTo: null, rateNudge: 0, volume: 0 };
  }
  if (explicitSeek || !running || element.paused) {
    return { play: running, seekTo: outOfSync ? expected : null, rateNudge: 0, volume };
  }
  if (Math.abs(driftSeconds) > DRIFT_RESEEK) return { play: true, seekTo: expected, rateNudge: 0, volume };
  const rateNudge = outOfSync ? -clamp(driftSeconds * NUDGE_GAIN, -MAX_RATE_NUDGE, MAX_RATE_NUDGE) : 0;
  return { play: true, seekTo: null, rateNudge, volume };
}

export interface MediaReadiness {
  readyState: number;
  seeking: boolean;
  errored: boolean;
  ended: boolean;
}

export function mediaWaiting(media: MediaReadiness): boolean {
  return !media.errored && !media.ended && (media.seeking || media.readyState < HAVE_FUTURE_DATA);
}

export interface StallState {
  since: number | null;
  stalled: boolean;
}

export function trackStall(since: number | null, waiting: boolean, now: number): StallState {
  if (!waiting) return { since: null, stalled: false };
  const start = since ?? now;
  return { since: start, stalled: now - start >= STALL_GRACE_MS };
}

/** 服务端时间安排里的旁白与 音频，换算成按秒同步的出声段。 */
export function audioPlacements(
  media: EditTimelinePreviewMedia | null,
  audioNames?: ReadonlyMap<string, string | null>,
): AudioPlacement[] {
  if (!media) return [];
  return [
    ...media.schedule.narrations.map((item) => ({
      id: `narration-${item.clip_id}`, kind: "narration" as const, sourceId: item.audio_path,
      start: item.start_us / 1e6, end: (item.start_us + item.duration_us) / 1e6,
      sourceIn: 0, volume: 1, fadeIn: 0, fadeOut: 0,
    })),
    ...media.schedule.audio_clips.map((item) => ({
      id: `audio-${item.clip_id}`, kind: "audio" as const, sourceId: item.audio_path, name: audioNames?.get(item.clip_id),
      start: item.start_us / 1e6, end: (item.start_us + item.duration_us) / 1e6,
      sourceIn: item.source_in_us / 1e6, volume: item.volume,
      fadeIn: item.fade_in_us / 1e6, fadeOut: item.fade_out_us / 1e6,
    })),
  ];
}
