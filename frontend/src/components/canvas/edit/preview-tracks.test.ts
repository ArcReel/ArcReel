import { describe, expect, it } from "vitest";

import type { EditClip, EditTimelineReadout } from "@/types/edit-timeline";

import {
  narrationSpans,
  subtitleAt,
  subtitleLayout,
} from "./preview-tracks";

function clip(overrides: Partial<EditClip> & Pick<EditClip, "id" | "unit_id" | "start" | "duration">): EditClip {
  return {
    status: "ready",
    video_version: 1,
    source_duration: 5,
    trim: null,
    source_volume: 1,
    hold: 0,
    carries_narration: false,
    narration: null,
    reason: null,
    transition_to_next: null,
    ...overrides,
  };
}

const READOUT: EditTimelineReadout = {
  timeline: { id: "tl-00000001", name: "初剪", episode: 1 },
  revision: 2,
  latest_revision: 2,
  duration: 13,
  clips: [
    clip({
      id: "c1",
      unit_id: "E1U1",
      start: 0,
      duration: 3,
      trim: { source_in: 1, source_out: 4, basis_version: 1 },
      carries_narration: true,
      narration: { start: 0, end: 5 },
    }),
    clip({ id: "c2", unit_id: "E1U2", start: 3, duration: 4 }),
    clip({
      id: "c3",
      unit_id: "E1U2",
      start: 7,
      duration: 3,
      carries_narration: true,
      trim: { source_in: 1, source_out: 4, basis_version: 1 },
      narration: { start: 7, end: 9 },
    }),
    clip({ id: "c4", unit_id: "E1U9", start: 10, duration: 0, status: "unit_deleted", video_version: null, source_duration: null }),
    clip({ id: "c5", unit_id: "E1U5", start: 10, duration: 3, carries_narration: true, narration: { start: 10, end: null } }),
  ],
  bgm: [
    { id: "b1", bgm_id: "bgm-0001", name: "雨夜", source_duration: 15, start: 0, end: 10, source_in: 5, source_out: 15, volume: 0.25, fade_in: 1, fade_out: 1 },
    { id: "b2", bgm_id: "bgm-0001", name: "雨夜", source_duration: 15, start: 10, end: 13, source_in: 0, source_out: 8, volume: 0.25, fade_in: 1, fade_out: 1 },
  ],
  issues: [],
};

describe("narrationSpans", () => {
  it("shows narration at its actual span, including the part that runs over later clips", () => {
    expect(narrationSpans(READOUT, true)).toEqual([
      { clipId: "c1", unitId: "E1U1", start: 0, end: 5, missingAudio: false, postProduction: false, lane: 0 },
      { clipId: "c3", unitId: "E1U2", start: 7, end: 9, missingAudio: false, postProduction: false, lane: 0 },
      { clipId: "c5", unitId: "E1U5", start: 10, end: 13, missingAudio: true, postProduction: false, lane: 0 },
    ]);
  });

  it("moves overlapping narration to another lane and clips it at the timeline end", () => {
    const overlapping: EditTimelineReadout = {
      ...READOUT,
      clips: [
        clip({ id: "c1", unit_id: "E1U1", start: 0, duration: 3, carries_narration: true, narration: { start: 0, end: 5 } }),
        clip({ id: "c2", unit_id: "E1U2", start: 3, duration: 4, carries_narration: true, narration: { start: 3, end: 15 } }),
      ],
      duration: 7,
    };

    expect(narrationSpans(overlapping, true).map((span) => [span.clipId, span.end, span.lane])).toEqual([
      ["c1", 5, 0],
      ["c2", 7, 1],
    ]);
  });
});

describe("narrationSpans in a post-production project", () => {
  it("never reports missing narration audio and marks every span as post-production", () => {
    const spans = narrationSpans(READOUT, false);

    expect(spans.map((span) => [span.clipId, span.end, span.missingAudio, span.postProduction])).toEqual([
      ["c1", 5, false, true],
      ["c3", 9, false, true],
      ["c5", 13, false, true],
    ]);
  });
});

describe("subtitleAt", () => {
  it("finds the subtitle on screen at a moment", () => {
    const subtitles = [
      { start: 0, end: 2.5, text: "第一句。" },
      { start: 2.5, end: 5, text: "第二句。" },
    ];

    expect(subtitleAt(subtitles, 2.5)?.text).toBe("第二句。");
    expect(subtitleAt(subtitles, 5)).toBeNull();
  });
});

describe("subtitleLayout", () => {
  it("scales the Jianying subtitle style to the preview frame", () => {
    expect(subtitleLayout("9:16")).toEqual({
      fontSizePercentOfShortSide: 5.555556,
      centerFromTopPercent: 87.5,
      maxWidthPercent: 82,
    });
    expect(subtitleLayout("16:9")).toEqual({
      fontSizePercentOfShortSide: 3.703704,
      centerFromTopPercent: 90,
      maxWidthPercent: 60,
    });
  });
});
