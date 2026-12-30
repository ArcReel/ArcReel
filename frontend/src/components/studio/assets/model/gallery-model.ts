import { Camera, Shirt } from "lucide-react";
import { DERIVATIVE_RESOURCE_TYPE } from "@/api";
import type { DerivativeOwnerType, AssetSheetStatusRow, AssetSheetType, ProjectData, Character, Product, Prop, Scene } from "@/types";

export const DERIVATIVE_CONFIG = {
  character: {
    icon: Shirt, prefix: "", task: "character_derivative",
    resource: DERIVATIVE_RESOURCE_TYPE.character,
  },
  scene: {
    icon: Camera, prefix: "scene_", task: "scene_derivative",
    resource: DERIVATIVE_RESOURCE_TYPE.scene,
  },
} as const;

export function supportsDerivatives(type: AssetSheetType): type is DerivativeOwnerType {
  return Object.hasOwn(DERIVATIVE_CONFIG, type);
}

export const GALLERY_THUMB_WIDTH = 640;

export interface GalleryAsset {
  type: AssetSheetType;
  name: string;
  description: string;
  sheetPath: string | null;
  derivativeCount: number;
}

export type GalleryAssetSource = Character | Scene | Prop | Product;

export function sheetPathOf(type: AssetSheetType, asset: GalleryAssetSource): string | undefined {
  switch (type) {
    case "character":
      return (asset as Character).character_sheet;
    case "scene":
      return (asset as Scene).scene_sheet;
    case "prop":
      return (asset as Prop).prop_sheet;
    case "product":
      return (asset as Product).product_sheet;
  }
}

export function toGalleryAsset(type: AssetSheetType, name: string, asset: GalleryAssetSource): GalleryAsset {
  return {
    type,
    name,
    description: asset.description ?? "",
    sheetPath: sheetPathOf(type, asset) || null,
    derivativeCount: "derivatives" in asset ? Object.keys(asset.derivatives ?? {}).length : 0,
  };
}

export type GalleryMarker = "description" | "generating" | "no-description" | "missing" | "stale" | "current" | "blocked";

export function markerOf(asset: GalleryAsset, row: AssetSheetStatusRow | undefined, generating: boolean): GalleryMarker {
  if (generating) return "generating";
  if (row?.reasons?.includes("description_changed") && row.keep_token) return "description";
  if (!asset.description.trim()) return "no-description";
  return row?.status ?? "blocked";
}

export const VERSION_RESOURCE = {
  character: "characters",
  scene: "scenes",
  prop: "props",
  product: "products",
} as const satisfies Record<AssetSheetType, string>;

export function assetProgress(project: ProjectData | null) {
  let ready = 0;
  let total = 0;
  for (const count of Object.values(project?.status?.assets ?? {})) {
    ready += count.available;
    total += count.total;
  }
  return { ready, total, label: `${ready}/${total}` };
}
