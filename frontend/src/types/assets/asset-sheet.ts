import type { StaleBasisDiff } from "../projects/shot-status";

export type AssetSheetType = "character" | "scene" | "prop" | "product";

export type AssetSheetStatus = "current" | "stale" | "missing" | "blocked";

export const VIEW_SLOTS = ["closeup", "side", "back"] as const;
export type ViewSlot = (typeof VIEW_SLOTS)[number];
export type ShotViewChoice = "front" | ViewSlot;
export type ReferenceViews = Record<string, ShotViewChoice[]>;
export type AssetViews = Partial<Record<ViewSlot, string>>;
export type ViewOwner = { projectName: string; name: string; derivative?: string };
export type ViewPreview = {
  calls: number;
  slots: ViewSlot[];
  mode?: "grid_4k" | "per_slot";
  resolution?: string | null;
  estimated_cost: Record<string, number> | null;
  unpriced_count: number;
  prompts: string[];
};

export interface AssetSheetRef {
  unit_id: string;
  asset_type: AssetSheetType;
  name: string;
  derivative: string | null;
}

export interface AssetSheetStatusRow extends AssetSheetRef, Partial<StaleBasisDiff> {
  status: AssetSheetStatus;
  views?: Partial<Record<ViewSlot, { status: AssetSheetStatus; path: string | null }>>;
  description_missing: boolean;
  image_to_image: boolean;
  appearances?: { episode_id: number; shot_id: string; storyboard: string | null }[] | null;
  referenced?: boolean | null;
  description?: string;
}

export interface AssetRegenerationImpact {
  stale: boolean;
  storyboards: number;
  videos: number;
  derivatives: number;
  views?: number;
}
