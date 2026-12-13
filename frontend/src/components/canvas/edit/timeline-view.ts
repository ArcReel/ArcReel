
import type { TFunction } from "i18next";

import { parseIsoTimestamp } from "@/utils/date-format";
import { itemPositionLabel } from "@/utils/episode-display";
import { episodeItemKind } from "@/utils/episode-item";
import type { EditTimelineReadout, EditTimelineSummary } from "@/types/edit-timeline";

export { formatClock, formatSeconds, rulerStep, unitHue } from "@/components/studio/edit/timeline-format";

export function pickDefaultTimeline(timelines: readonly EditTimelineSummary[]): string | null {
  let best: EditTimelineSummary | null = null;
  let bestTime = -Infinity;
  for (const timeline of timelines) {
    const time = parseIsoTimestamp(timeline.updated_at).getTime();
    const comparable = Number.isNaN(time) ? -Infinity : time;
    if (best === null || comparable >= bestTime) {
      best = timeline;
      bestTime = comparable;
    }
  }
  return best?.id ?? null;
}

export function unusedUnitIds(readout: EditTimelineReadout): string[] {
  return readout.issues
    .filter((issue) => issue.code === "unit_unused" && issue.unit_id)
    .map((issue) => issue.unit_id as string);
}

type UnitAssets = { video_thumbnail?: string | null; storyboard_image?: string | null };

function itemsOf(script: unknown): { id: string; assets: UnitAssets | undefined }[] {
  if (!script || typeof script !== "object") return [];
  const shapes: [string, string][] = [
    ["video_units", "unit_id"],
    ["segments", "segment_id"],
    ["scenes", "scene_id"],
    ["shots", "shot_id"],
  ];
  for (const [field, idField] of shapes) {
    const items = (script as Record<string, unknown>)[field];
    if (!Array.isArray(items)) continue;
    return items.flatMap((item: Record<string, unknown>) =>
      typeof item?.[idField] === "string"
        ? [{ id: item[idField], assets: item.generated_assets as UnitAssets | undefined }]
        : [],
    );
  }
  return [];
}

export function unitPositions(script: unknown): Map<string, number> {
  return new Map(itemsOf(script).map(({ id }, index) => [id, index + 1]));
}

export function unitPositionLabel(positions: ReadonlyMap<string, number>, unitId: string, t: TFunction): string {
  return itemPositionLabel(episodeItemKind(unitId), positions.get(unitId) ?? null, t);
}

export function unitThumbnails(script: unknown): Map<string, string> {
  const thumbnails = new Map<string, string>();
  for (const { id, assets } of itemsOf(script)) {
    const path = assets?.video_thumbnail || assets?.storyboard_image;
    if (path) thumbnails.set(id, path);
  }
  return thumbnails;
}

export function isReferenceVideoScript(script: unknown): boolean {
  return Boolean(script && typeof script === "object" && "video_units" in script);
}

export function unitVideoPath(referenceVideo: boolean, unitId: string): string {
  return referenceVideo ? `reference_videos/${unitId}.mp4` : `videos/scene_${unitId}.mp4`;
}
