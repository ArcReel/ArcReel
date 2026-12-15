import { memo, useCallback, useId } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import type { AssetSheetStatusRow } from "@/types";
import { assetColor } from "@/utils/asset-colors";
import { CrossfadeImage } from "../shared/CrossfadeImage";
import { GalleryStatusMarker } from "./GalleryStatusMarker";
import { ASSET_SHEET_TYPE_ICON, assetAspect } from "./model/asset-type-icons";
import { GALLERY_THUMB_WIDTH, markerOf, type GalleryAsset } from "./model/gallery-model";

export const AssetCard = memo(function AssetCard({ asset, project, row, generating, selected, episode, onSelect }: {
  asset: GalleryAsset; project: string; row?: AssetSheetStatusRow; generating: boolean;
  selected: boolean; episode: number | null; onSelect: (type: GalleryAsset["type"], name: string) => void;
}) {
  const { t } = useTranslation("assets");
  const details = useId();
  const { type, name, sheetPath } = asset;
  const Icon = ASSET_SHEET_TYPE_ICON[type];
  const image = row?.status !== "missing" && sheetPath;
  const fp = useProjectsStore(s => image ? s.getAssetFingerprint(image) : null);
  const reveal = useCallback((node: HTMLButtonElement | null) => node?.scrollIntoView({ block: "nearest" }), []);
  const appearances = row?.appearances;
  const outside = episode !== null && appearances && !appearances.some(item => item.episode_id === episode);
  return (
    <button type="button" ref={selected ? reveal : undefined} data-asset={`${type}/${name}`}
      aria-pressed={selected} aria-label={name} aria-describedby={details} title={name} onClick={() => onSelect(type, name)}
      className="flex size-full flex-col overflow-hidden rounded-2xl border bg-card text-left outline-none transition-colors hover:border-primary/60 focus-visible:ring-3 focus-visible:ring-ring aria-pressed:border-primary aria-pressed:ring-1 aria-pressed:ring-primary">
      <span role="img" aria-label={t("asset_image_alt", { name })} style={{ aspectRatio: assetAspect[type] }} className="surface-media relative grid w-full place-items-center overflow-hidden bg-muted">
        <CrossfadeImage src={image ? API.getFileUrl(project, image, fp, { width: GALLERY_THUMB_WIDTH }) : null}
          className="object-cover" alt="" loading="lazy"
          fallback={<Icon aria-hidden className={cn("size-10 opacity-70", assetColor(type).textClass)} />} />
        {row && <GalleryStatusMarker marker={markerOf(asset, row, generating)} className="absolute top-2 left-2" />}
        {outside && <span className="absolute bottom-2 left-2 rounded-md bg-background px-2 py-1 text-xs text-foreground">{t("outside_episode")}</span>}
      </span>
      <span className="flex w-full flex-col gap-1 px-3 py-2.5">
        <span className="truncate text-sm font-semibold">{name}</span>
        <span id={details} className="text-xs text-muted-foreground tabular-nums">
          {appearances ? t("appearance_counts", { episodes: new Set(appearances.map(a => a.episode_id)).size, shots: appearances.length })
            : row ? t("usage_unknown") : <span className="block h-4 w-20 rounded bg-muted" />}
        </span>
        {asset.description && <span className="line-clamp-2 text-xs leading-relaxed text-muted-foreground wrap-anywhere">{asset.description}</span>}
      </span>
    </button>
  );
});
