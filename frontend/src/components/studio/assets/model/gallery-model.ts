import type { AssetSheetStatusRow, AssetSheetType, Character, Product, Prop, Scene } from "@/types";

export const GALLERY_THUMB_WIDTH = 640;

export interface GalleryAsset {
  type: AssetSheetType;
  name: string;
  description: string;
  sheetPath: string | null;
  derivativeCount: number;
}

export type GalleryAssetSource = Character | Scene | Prop | Product;

function sheetPathOf(type: AssetSheetType, asset: GalleryAssetSource): string | undefined {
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
    derivativeCount: type === "character" ? Object.keys((asset as Character).derivatives ?? {}).length : 0,
  };
}

export type GalleryMarker = "description" | "generating" | "no-description" | "missing" | "stale" | "current" | "blocked";

export function markerOf(asset: GalleryAsset, row: AssetSheetStatusRow | undefined, generating: boolean): GalleryMarker {
  if (generating) return "generating";
  if (row?.keep_token) return "description";
  if (!asset.description.trim()) return "no-description";
  return row?.status ?? "blocked";
}

export const VERSION_RESOURCE = {
  character: "characters",
  scene: "scenes",
  prop: "props",
  product: "products",
} as const satisfies Record<AssetSheetType, string>;
