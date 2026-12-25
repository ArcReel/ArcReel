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
    invalidatePrefix(prefix: string) {
      for (const key of pages.keys()) {
        if (key.startsWith(prefix)) pages.delete(key);
      }
    },
    clear: () => pages.clear(),
  };
}

export const galleryCache = pageCache<{ items: LibraryItem[]; total: number; pages: number }>(24);
export const assetPagesCache = pageCache<AssetListPage & { query: { type?: AssetType; q: string }; nextOffset: number }>(16);
export function invalidateGalleryCache(sessionVersion: number, project?: string) {
  galleryCache.invalidatePrefix(`${sessionVersion}\0${project ?? ""}\0`);
}
export const clearGalleryCache = galleryCache.clear;
export const clearAssetPagesCache = assetPagesCache.clear;
