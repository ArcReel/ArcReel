
import type { EditTimelinePreviewMedia, EditTimelineReadout } from "@/types/edit-timeline";
import type { AudioPlacement } from "@/components/studio/edit/audio-sync";

export type { AudioPlacement };
export { subtitleLayout } from "@/components/studio/edit/subtitle-layout";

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
