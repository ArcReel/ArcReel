import { Landmark, Package, ShoppingBag, User, type LucideIcon } from "lucide-react";
import type { AssetType } from "@/types/assets/asset";
import type { AssetSheetType } from "@/types/assets/asset-sheet";

export const ASSET_TYPES: readonly AssetType[] = ["character", "scene", "prop"];

export const ASSET_TYPE_ICON: Record<AssetType, LucideIcon> = {
  character: User,
  scene: Landmark,
  prop: Package,
};

export const ASSET_SHEET_TYPE_ICON: Record<AssetSheetType, LucideIcon> = {
  ...ASSET_TYPE_ICON,
  product: ShoppingBag,
};

export const assetAspect = {
  character: "3 / 4", scene: "16 / 9", prop: "1 / 1", product: "1 / 1",
} satisfies Record<AssetSheetType, string>;

export function sheetPreviewStyle(type: AssetSheetType) {
  const aspectRatio = assetAspect[type];
  return { aspectRatio, width: `min(100%, calc(300px * ${aspectRatio}))` };
}

export const assetGrid = {
  character: "grid max-md:grid-cols-2 max-md:gap-3 grid-cols-[repeat(auto-fill,minmax(min(100%,12rem),1fr))] gap-4",
  scene: "grid max-md:grid-cols-2 max-md:gap-3 grid-cols-[repeat(auto-fill,minmax(min(100%,16rem),1fr))] gap-4 *:w-full *:max-w-[24rem]",
  prop: "grid max-md:grid-cols-2 max-md:gap-3 grid-cols-[repeat(auto-fill,minmax(min(100%,13rem),1fr))] gap-4",
  product: "grid max-md:grid-cols-2 max-md:gap-3 grid-cols-[repeat(auto-fill,minmax(min(100%,13rem),1fr))] gap-4",
} satisfies Record<AssetSheetType, string>;
