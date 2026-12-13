import type { EditClip, TimelineOperation } from "@/types/edit-timeline";

/** 截取后至少保留的画面时长，与服务端 MIN_TRIM_MICROSECONDS 一致。 */
export const MIN_PICTURE = 0.1;

export function roundMs(seconds: number): number {
  return Math.round(seconds * 1000) / 1000;
}

/** 片段可以在 at 处分割：可播放、有确定区间，且两侧都留得下最短画面。 */
export function canSplit(clip: EditClip, at: number): boolean {
  if (!clip.trim || clip.status !== "ready") return false;
  const offset = at - clip.start;
  return offset >= MIN_PICTURE && offset <= clip.trim.source_out - clip.trim.source_in - MIN_PICTURE;
}

/**
 * 在 at 处把片段一分为二，作为一批原子操作提交：前半段截到切点，后半段以同一镜头插在它之后，
 * 接过原有的定格、出点、音量与到下一片段的转场，总时长不变。
 */
export function splitOperations(clip: EditClip, at: number): TimelineOperation[] {
  const trim = clip.trim;
  if (!trim || !canSplit(clip, at)) return [];
  const cut = roundMs(trim.source_in + (at - clip.start));
  return [
    { op: "set_trim", clip: clip.id, trim: { source_in: trim.source_in, source_out: cut } },
    ...(clip.hold > 0 ? [{ op: "set_hold" as const, clip: clip.id, hold: 0 }] : []),
    ...(clip.transition_to_next ? [{ op: "set_transition" as const, clip: clip.id, transition: null }] : []),
    {
      op: "insert",
      unit_id: clip.unit_id,
      after: clip.id,
      source_volume: clip.source_volume,
      trim: { source_in: cut, source_out: trim.source_out },
      hold: clip.hold,
      transition_to_next: clip.transition_to_next,
    },
  ];
}

/** 片段在当前素材上可用的出点上限：素材实际长度；视频过短时拖动出点即收回到这里。 */
export function sourceLimit(clip: EditClip): number | null {
  if (!clip.trim) return null;
  return clip.source_duration ?? clip.trim.source_out;
}
