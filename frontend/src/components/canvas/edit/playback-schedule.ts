
import type { EditTimelinePreviewMedia, EditTimelineReadout } from "@/types/edit-timeline";

export interface PlaybackSegment {
  clipId: string;
  unitId: string;
  start: number;
  end: number;
  sourceIn: number;
  sourceOut: number;
  sourceVolume: number;
  videoVersion: number | null;
  videoPath?: string;
  imagePath?: string;
  gapStart?: number;
  hasVideo: boolean;
  fadeIn: number;
  fadeOut: number;
}

export interface PlaybackPlan {
  segments: PlaybackSegment[];
  duration: number;
}

export interface PlaybackLocation {
  index: number;
  sourceTime: number | null;
  holding: boolean;
}

export interface PlayheadState {
  index: number;
  t: number;
}

export interface PlayheadSample {
  videoTime: number | null;
  elapsed: number;
}

const OUT_POINT_TOLERANCE = 0.03;

function round(value: number): number {
  return Math.round(value * 1e6) / 1e6;
}

export function buildPlaybackPlan(readout: EditTimelineReadout, media: EditTimelinePreviewMedia | null): PlaybackPlan {
  const slots = new Map(media?.schedule.clips.map((slot) => [slot.clip_id, slot]));
  const segments = readout.clips.filter((clip) => clip.duration > 0).map((clip) => {
    const slot = slots.get(clip.id);
    const shortened = clip.status === "video_short" && slot && slot.missing_us < slot.source_duration_us;
    const hasVideo = Boolean((clip.status === "ready" || shortened) && (!slot || (slot.video_version === clip.video_version && !slot.is_image)));
    const sourceIn = slot ? slot.source_in_us / 1e6 : clip.trim?.source_in ?? 0;
    return {
      clipId: clip.id, unitId: clip.unit_id,
      start: slot ? slot.start_us / 1e6 : clip.start,
      end: slot ? (slot.start_us + slot.source_duration_us + slot.hold_us) / 1e6 : round(clip.start + clip.duration),
      sourceIn,
      sourceOut: slot ? (slot.source_in_us + slot.source_duration_us - (slot.missing_us ?? 0)) / 1e6 : clip.trim?.source_out ?? (hasVideo ? round(clip.duration - clip.hold) : 0),
      gapStart: shortened ? (slot.start_us + slot.source_duration_us - slot.missing_us) / 1e6 : undefined,
      sourceVolume: slot?.volume ?? clip.source_volume,
      videoVersion: clip.video_version, videoPath: slot?.video_path, imagePath: slot?.is_image ? slot.video_path : undefined,
      hasVideo, fadeIn: (slot?.fade_in_us ?? 0) / 1e6, fadeOut: (slot?.fade_out_us ?? 0) / 1e6,
    };
  });
  return { segments, duration: readout.duration };
}

export function transitionOpacity(segment: PlaybackSegment, t: number): number {
  let opacity = 1;
  if (segment.fadeIn > 0) opacity = Math.min(opacity, (t - segment.start) / segment.fadeIn);
  if (segment.fadeOut > 0) opacity = Math.min(opacity, (segment.end - t) / segment.fadeOut);
  return Math.min(Math.max(opacity, 0), 1);
}

function pictureLength(segment: PlaybackSegment): number {
  return round(segment.sourceOut - segment.sourceIn);
}

function holdingAt(segment: PlaybackSegment, t: number): boolean {
  return segment.hasVideo && round(t - segment.start) >= pictureLength(segment);
}

export function locate(plan: PlaybackPlan, t: number): PlaybackLocation | null {
  const { segments } = plan;
  if (segments.length === 0) return null;
  const clamped = Math.min(Math.max(t, 0), plan.duration);
  let index = segments.findIndex((segment) => clamped >= segment.start && clamped < segment.end);
  if (index === -1) index = clamped < segments[0].start ? 0 : segments.length - 1;
  const segment = segments[index];
  if (!segment.hasVideo) return { index, sourceTime: null, holding: false };
  const offset = round(Math.min(Math.max(clamped - segment.start, 0), segment.end - segment.start));
  const length = pictureLength(segment);
  const holding = holdingAt(segment, clamped) && clamped < segment.end;
  return { index, sourceTime: round(segment.sourceIn + Math.min(offset, length)), holding };
}

export function preloadTarget(
  plan: PlaybackPlan,
  index: number,
): { index: number; sourceTime: number } | null {
  for (let next = index + 1; next < plan.segments.length; next += 1) {
    const segment = plan.segments[next];
    if (segment.hasVideo) return { index: next, sourceTime: segment.sourceIn };
  }
  return null;
}

export function advancePlayhead(
  plan: PlaybackPlan,
  state: PlayheadState,
  sample: PlayheadSample,
): PlayheadState & { ended: boolean; holding: boolean } {
  const segment = plan.segments[state.index];
  if (!segment) return { index: state.index, t: plan.duration, ended: true, holding: false };
  const length = segment.hasVideo ? pictureLength(segment) : 0;
  const inPicture = segment.hasVideo && !holdingAt(segment, state.t);
  let t: number;
  if (inPicture && sample.videoTime !== null) {
    const reachedOut = sample.videoTime >= segment.sourceOut - OUT_POINT_TOLERANCE;
    const offset = reachedOut ? length : Math.max(sample.videoTime - segment.sourceIn, 0);
    t = Math.max(state.t, segment.start + offset);
  } else {
    t = state.t + sample.elapsed;
  }
  t = round(t);
  if (t < segment.end) return { index: state.index, t, ended: false, holding: holdingAt(segment, t) };
  const next = state.index + 1;
  if (next >= plan.segments.length) return { index: state.index, t: plan.duration, ended: true, holding: false };
  const nextSegment = plan.segments[next];
  return { index: next, t: nextSegment.start, ended: false, holding: holdingAt(nextSegment, nextSegment.start) };
}
