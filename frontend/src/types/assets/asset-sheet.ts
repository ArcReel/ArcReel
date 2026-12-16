export type AssetSheetType = "character" | "scene" | "prop" | "product";

export type AssetSheetStatus = "current" | "stale" | "missing" | "blocked";

export interface AssetSheetRef {
  unit_id: string;
  asset_type: AssetSheetType;
  name: string;
  derivative: string | null;
}

export interface AssetSheetStatusRow extends AssetSheetRef {
  status: AssetSheetStatus;
  description_missing: boolean;
  image_to_image: boolean;
  appearances?: { episode_id: number; shot_id: string; storyboard: string | null }[] | null;
  referenced?: boolean | null;
  keep_token?: string;
  description?: string;
  snapshot?: string;
}

export interface AssetRegenerationImpact {
  stale: boolean;
  storyboards: number;
  videos: number;
  derivatives: number;
}
