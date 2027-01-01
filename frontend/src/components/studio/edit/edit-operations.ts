import type { EditClip, TimelineOperation } from "@/types/edit-timeline";

/** 截取后至少保留的画面时长，与服务端 MIN_TRIM_MICROSECONDS 一致。 */
export const MIN_PICTURE = 0.1;

export function roundMs(seconds: number): number {
  return Math.round(seconds * 1000) / 1000;
}

/** 和服务端一致，先把实际提交的切点取到毫秒，再按原始微秒边界检查两侧时长。 */
function splitPoint(clip: EditClip, at: number): number | null {
  if (!clip.trim || clip.status !== "ready") return null;
  const { source_in, source_out } = clip.trim;
  const cut = roundMs(source_in + (at - clip.start));
  const cutUs = Math.round(cut * 1e6);
  const minUs = MIN_PICTURE * 1e6;
  return cutUs - Math.round(source_in * 1e6) >= minUs && Math.round(source_out * 1e6) - cutUs >= minUs ? cut : null;
}

export function canSplit(clip: EditClip, at: number): boolean {
  return splitPoint(clip, at) !== null;
}

export function splitOperations(clip: EditClip, at: number): TimelineOperation[] {
  const point = splitPoint(clip, at);
  return point === null ? [] : [{ op: "split", clip: clip.id, source_at: point }];
}
