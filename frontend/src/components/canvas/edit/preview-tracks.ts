
import type { EditTimelinePreviewMedia, EditTimelineReadout } from "@/types/edit-timeline";
import type { PreviewAspect } from "@/utils/preview-aspect";



export interface AudioPlacement {
  id: string;
  kind: "narration" | "bgm";
  sourceId: string;
  start: number;
  end: number;
  sourceIn: number;
  volume: number;
  fadeIn: number;
  fadeOut: number;
  name?: string | null;
}

export interface NarrationSpan {
  clipId: string;
  unitId: string;
  start: number;
  end: number;
  missingAudio: boolean;
  postProduction: boolean;
  lane: number;
}

export interface PlacedSubtitle {
  start: number;
  end: number;
  text: string;
}

function round(value: number): number {
  return Math.round(value * 1e6) / 1e6;
}

function lanesFor<T extends { start: number; end: number }>(items: readonly T[]): number[] {
  const laneEnds: number[] = [];
  return items.map((item) => {
    let lane = laneEnds.findIndex((end) => end <= item.start);
    if (lane === -1) lane = laneEnds.length;
    laneEnds[lane] = item.end;
    return lane;
  });
}

export function narrationSpans(readout: EditTimelineReadout, ttsNarration: boolean): NarrationSpan[] {
  const spans = readout.clips.flatMap((clip) => {
    if (clip.status === "unit_deleted" || !clip.narration) return [];
    const start = clip.narration.start;
    const end = Math.min(clip.narration.end ?? clip.start + clip.duration, readout.duration);
    if (end <= start) return [];
    return [
      {
        clipId: clip.id,
        unitId: clip.unit_id,
        start,
        end,
        missingAudio: ttsNarration && clip.narration.end === null,
        postProduction: !ttsNarration,
      },
    ];
  });
  spans.sort((a, b) => a.start - b.start);
  const lanes = lanesFor(spans);
  return spans.map((span, index) => ({ ...span, lane: lanes[index] }));
}

export function audioPlacements(readout: EditTimelineReadout, media: EditTimelinePreviewMedia | null): AudioPlacement[] {
  if (!media) return [];
  const names = new Map(readout.bgm.map((item) => [item.id, item.name]));
  return [
    ...media.schedule.narrations.map((item) => ({
      id: `narration-${item.clip_id}`, kind: "narration" as const, sourceId: item.audio_path,
      start: item.start_us / 1e6, end: (item.start_us + item.duration_us) / 1e6,
      sourceIn: 0, volume: 1, fadeIn: 0, fadeOut: 0,
    })),
    ...media.schedule.bgm.map((item) => ({
      id: `bgm-${item.clip_id}`, kind: "bgm" as const, sourceId: item.audio_path, name: names.get(item.clip_id),
      start: item.start_us / 1e6, end: (item.start_us + item.duration_us) / 1e6,
      sourceIn: item.source_in_us / 1e6, volume: item.volume,
      fadeIn: item.fade_in_us / 1e6, fadeOut: item.fade_out_us / 1e6,
    })),
  ];
}

export function subtitleAt(subtitles: readonly PlacedSubtitle[], t: number): PlacedSubtitle | null {
  return subtitles.find((item) => t >= item.start && t < item.end) ?? null;
}

export interface SubtitleLayout {
  fontSizePercentOfShortSide: number;
  centerFromTopPercent: number;
  maxWidthPercent: number;
}

export function subtitleLayout(aspect: PreviewAspect): SubtitleLayout {
  const portrait = aspect === "9:16";
  const size = portrait ? 12 : 8;
  const offset = portrait ? 0.75 : 0.8;
  return {
    fontSizePercentOfShortSide: round(((size * 5) / 1080) * 100),
    centerFromTopPercent: round(50 + offset * 50),
    maxWidthPercent: portrait ? 82 : 60,
  };
}
