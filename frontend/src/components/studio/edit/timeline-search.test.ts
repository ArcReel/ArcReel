import { describe, expect, it } from "vitest";
import { buildSubtitleIndex, findActiveSubtitle, findClipIndex, type ScheduleSubtitle } from "./timeline-search";

function sub(
  clipId: string,
  sentence: number,
  startSec: number,
  durationSec: number,
  text = `${clipId}-${sentence}`,
): ScheduleSubtitle {
  return {
    clip_id: clipId,
    sentence,
    start_us: Math.round(startSec * 1e6),
    duration_us: Math.round(durationSec * 1e6),
    text,
  };
}

function linearFind(subtitles: readonly ScheduleSubtitle[], at: number): ScheduleSubtitle | null {
  return subtitles.find((item) => at >= item.start_us / 1e6 && at < (item.start_us + item.duration_us) / 1e6) ?? null;
}

describe("findClipIndex", () => {
  const clips = [
    { start: 0, end: 3 },
    { start: 3, end: 6 },
    { start: 8, end: 10 }, // gap in [6, 8)
    { start: 10, end: 10 }, // zero-duration clip
    { start: 10, end: 15 },
  ];

  it("handles empty list, half-open boundaries, gaps, and zero-duration clips", () => {
    expect(findClipIndex([], 0)).toBe(-1);
    expect(findClipIndex(clips, -0.01)).toBe(-1);
    expect(findClipIndex(clips, 0)).toBe(0);
    expect(findClipIndex(clips, 2.999)).toBe(0);
    expect(findClipIndex(clips, 3)).toBe(1);
    expect(findClipIndex(clips, 6)).toBe(-1);
    expect(findClipIndex(clips, 7.5)).toBe(-1);
    expect(findClipIndex(clips, 8)).toBe(2);
    expect(findClipIndex(clips, 10)).toBe(4);
    expect(findClipIndex(clips, 15)).toBe(-1);
  });

  it("returns exact results regardless of hint hit, next-clip hit, or random jump", () => {
    expect(findClipIndex(clips, 1.5, 0)).toBe(0);
    expect(findClipIndex(clips, 3.5, 0)).toBe(1);
    expect(findClipIndex(clips, 12, 0)).toBe(4);
    expect(findClipIndex(clips, 0.5, 4)).toBe(0);
    expect(findClipIndex(clips, 7, 1)).toBe(-1);
  });
});

describe("buildSubtitleIndex + findActiveSubtitle", () => {
  it("matches exact boundaries for adjacent, gap, and zero-duration subtitles", () => {
    const subs = [
      sub("c1", 0, 0, 1, "first"),
      sub("c1", 1, 1, 1, "second"),
      sub("c2", 0, 3, 0, "zero"),
      sub("c2", 1, 3, 2, "after-gap"),
    ];
    const index = buildSubtitleIndex(subs);

    for (const at of [-0.5, 0, 0.5, 0.999999, 1, 1.5, 2, 2.5, 3, 4.999, 5, 10]) {
      expect(findActiveSubtitle(index, at), `at=${at}`).toBe(linearFind(subs, at));
    }
  });

  it("matches linear find first-hit semantics for overlapping and same-start subtitles", () => {
    const subs = [
      sub("c1", 0, 0, 5, "outer"),
      sub("c1", 1, 1, 1, "same-start-short"),
      sub("c1", 2, 1, 3, "same-start-long"),
      sub("c2", 0, 2, 2, "inner-short"),
      sub("c2", 1, 3, 4, "tail-overlap"),
    ];
    const index = buildSubtitleIndex(subs);

    for (const at of [-1, 0, 0.5, 1, 1.5, 2, 2.5, 3, 4.5, 5, 6.5, 7, 8]) {
      expect(findActiveSubtitle(index, at), `at=${at}`).toBe(linearFind(subs, at));
    }
    expect(findActiveSubtitle(index, 4.5)?.text).toBe("outer");
    expect(findActiveSubtitle(index, 5.5)?.text).toBe("tail-overlap");
  });

  it("handles same-start overlapping subtitles when no outer wrapper covers them", () => {
    const subs = [
      sub("c1", 0, 1, 1, "short"),
      sub("c1", 1, 1, 3, "long"),
    ];
    const index = buildSubtitleIndex(subs);

    expect(findActiveSubtitle(index, 1.5)?.text).toBe("short");
    expect(findActiveSubtitle(index, 2.5)?.text).toBe("long");
    expect(findActiveSubtitle(index, 4)).toBeNull();
  });

  it("sorts unsorted subtitle schedules and matches 400-subtitle timeline across sampled timestamps", () => {
    const unsorted = [
      sub("c2", 0, 5, 2, "later"),
      sub("c1", 0, 1, 2, "earlier"),
    ];
    const unsortedIndex = buildSubtitleIndex(unsorted);
    expect(findActiveSubtitle(unsortedIndex, 1.5)?.text).toBe("earlier");
    expect(findActiveSubtitle(unsortedIndex, 5.5)?.text).toBe("later");

    const large: ScheduleSubtitle[] = [];
    for (let i = 0; i < 400; i++) {
      large.push(sub(`c${Math.floor(i / 2) + 1}`, i % 2, i * 1.5, 1.2, `line-${i}`));
    }
    const largeIndex = buildSubtitleIndex(large);
    for (let i = 0; i <= 100; i++) {
      const at = i * 6.05;
      expect(findActiveSubtitle(largeIndex, at), `at=${at}`).toBe(linearFind(large, at));
    }
  });
});
