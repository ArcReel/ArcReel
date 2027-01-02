import type { AssetViews, ReferenceViews, ShotViewChoice } from "@/types/assets/asset-sheet";
import { useMemo } from "react";
import { VIEW_SLOTS } from "@/types/assets/asset-sheet";
import type { ProjectData } from "@/types";
import { useAssetSheetStatus } from "../assets/model/useAssetSheetStatus";
import { characterReferenceForms, normalizeAssetName } from "@/utils/reference-mentions";

export type ViewSource = { imagePath?: string | null; views?: AssetViews };

export function useViewSources(project: string, characters: ProjectData["characters"] | undefined) {
  const forms = useMemo(() => characterReferenceForms(characters), [characters]);
  const { rows, loaded } = useAssetSheetStatus(project, forms.some(({ asset }) => !!asset.views));
  return useMemo(() => {
    const statuses = new Map(rows.map((row) => [normalizeAssetName(row.unit_id), row]));
    const sources = new Map<string, ViewSource>();
    for (const { name, asset } of forms) {
      const key = normalizeAssetName(name);
      const row = loaded ? statuses.get(`character/${key}`) : undefined;
      const views = { ...asset.views };
      for (const slot of VIEW_SLOTS) {
        const status = row?.views?.[slot]?.status;
        if (status === "blocked" || status === "missing") delete views[slot];
      }
      const missing = row?.status === "blocked" || row?.status === "missing";
      sources.set(key, { imagePath: missing ? null : asset.character_sheet, views });
    }
    return sources;
  }, [forms, rows, loaded]);
}

export function viewPath(source: ViewSource, slot: ShotViewChoice) {
  if (!source.imagePath) return null;
  return slot === "front" ? source.imagePath : source.views?.[slot] || null;
}

export function selectedViews(name: string, source: ViewSource, selection?: ReferenceViews | null) {
  const key = normalizeAssetName(name);
  const requested = selection && Object.hasOwn(selection, key) ? selection[key] : undefined;
  const images = new Map<string | null, ShotViewChoice>();
  for (const slot of requested ?? ["front"] as const) {
    const actual = viewPath(source, slot) ? slot : "front";
    const path = viewPath(source, actual);
    if (!images.has(path)) images.set(path, actual);
  }
  return Array.from(images, ([path, slot]) => ({ path, slot }));
}

export function setViews(selection: ReferenceViews | null | undefined, name: string, slots: ShotViewChoice[]) {
  const key = normalizeAssetName(name);
  const next = { ...selection, [key]: slots };
  if (slots.length === 1 && slots[0] === "front") delete next[key];
  return Object.keys(next).length ? next : null;
}
