import type { EditTimelinePreviewMedia } from "@/types/edit-timeline";

export type ScheduleSubtitle = EditTimelinePreviewMedia["schedule"]["subtitles"][number];

/**
 * 在按 start 单调排列的片段列表中查找覆盖时刻 at（start <= at < end）的片段索引。
 * 顺序播放时优先命中 hint 或 hint + 1（O(1)），跳转或拖动时回落到二分查找（O(log N)）。
 */
export function findClipIndex<T extends { start: number; end: number }>(
  clips: readonly T[],
  at: number,
  hint = -1,
): number {
  const len = clips.length;
  if (len === 0) return -1;
  if (hint >= 0 && hint < len) {
    const hinted = clips[hint];
    if (at >= hinted.start && at < hinted.end) return hint;
    const next = clips[hint + 1];
    if (next && at >= next.start && at < next.end) return hint + 1;
  }
  let lo = 0;
  let hi = len - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    const clip = clips[mid];
    if (at < clip.start) {
      hi = mid - 1;
    } else if (at >= clip.end) {
      lo = mid + 1;
    } else {
      return mid;
    }
  }
  return -1;
}

export interface SubtitleIndex {
  items: readonly ScheduleSubtitle[];
  starts: Float64Array;
  prefixMaxEnds: Float64Array;
}

/**
 * 为字幕排程构建前缀最大结束时间索引。
 * 建表 O(N)（单次排程变化时执行），查询 O(log N) 且在字幕重叠、相邻、空隙、零时长场景下
 * 与顺序扫描 `find` 返回完全一致的首条命中字幕。
 */
export function buildSubtitleIndex(subtitles: readonly ScheduleSubtitle[]): SubtitleIndex {
  const len = subtitles.length;
  if (len === 0) {
    return { items: subtitles, starts: new Float64Array(0), prefixMaxEnds: new Float64Array(0) };
  }
  let sorted = true;
  for (let i = 1; i < len; i++) {
    if (subtitles[i].start_us < subtitles[i - 1].start_us) {
      sorted = false;
      break;
    }
  }
  const items = sorted
    ? subtitles
    : [...subtitles].sort((a, b) => a.start_us - b.start_us);
  const starts = new Float64Array(len);
  const prefixMaxEnds = new Float64Array(len);
  let maxEnd = -Infinity;
  for (let i = 0; i < len; i++) {
    const item = items[i];
    starts[i] = item.start_us / 1e6;
    const end = (item.start_us + item.duration_us) / 1e6;
    if (end > maxEnd) maxEnd = end;
    prefixMaxEnds[i] = maxEnd;
  }
  return { items, starts, prefixMaxEnds };
}

/** O(log N) 查找时刻 at 对应的首条活动字幕（start <= at < end）。 */
export function findActiveSubtitle(index: SubtitleIndex, at: number): ScheduleSubtitle | null {
  const { items, starts, prefixMaxEnds } = index;
  const len = items.length;
  if (len === 0) return null;

  // 第一遍二分：找最后一个满足 starts[i] <= at 的位置 upper。
  let lo = 0;
  let hi = len - 1;
  let upper = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    if (starts[mid] <= at) {
      upper = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  if (upper < 0 || prefixMaxEnds[upper] <= at) return null;

  // 第二遍二分：prefixMaxEnds 单调非降，找 [0, upper] 中首个满足 prefixMaxEnds[i] > at 的位置。
  // 该位置必有 end[i] > at（否则前缀最大值不会跃升），且之前所有条目的 end 均 <= at。
  lo = 0;
  hi = upper;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (prefixMaxEnds[mid] > at) {
      hi = mid;
    } else {
      lo = mid + 1;
    }
  }
  return items[lo] ?? null;
}
