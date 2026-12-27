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

/** 将时间线上的播放位置换算为源素材切点，由服务端一次分割并继承字幕、定格和转场。 */
export function splitOperations(clip: EditClip, at: number): TimelineOperation[] {
  if (!clip.trim || !canSplit(clip, at)) return [];
  return [{ op: "split", clip: clip.id, expected_video_version: clip.video_version ?? undefined, source_at: roundMs(clip.trim.source_in + (at - clip.start)) }];
}

/** 片段在当前素材上可用的出点上限：素材实际长度；视频过短时拖动出点即收回到这里。 */
export function sourceLimit(clip: EditClip): number | null {
  if (!clip.trim) return null;
  if (clip.media_type === "image") return 60;
  return clip.source_duration ?? clip.trim.source_out;
}
