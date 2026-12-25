import type { AssetListPage, AssetType } from "@/types/assets/asset";
import type { LibraryItem } from "@/types/materials";

function pageCache<T>(limit: number) {
  const pages = new Map<string, T>();
  return {
    get: (key: string) => pages.get(key),
    set(key: string, value: T) {
      pages.delete(key);
      pages.set(key, value);
      if (pages.size > limit) pages.delete(pages.keys().next().value!);
    },
    invalidateSiblings(sessionVersion: number, current: string) {
      for (const key of pages.keys()) {
        if (key !== current && key.startsWith(`${sessionVersion}\0`)) pages.delete(key);
      }
    },
    clear: () => pages.clear(),
  };
}

export const galleryCache = pageCache<{ items: LibraryItem[]; total: number; pages: number }>(24);
export const assetPagesCache = pageCache<AssetListPage & { query: { type?: AssetType; q: string }; nextOffset: number }>(16);
export const clearGalleryCache = galleryCache.clear;
export const clearAssetPagesCache = assetPagesCache.clear;
