import { memo, useCallback, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Sparkles } from "lucide-react";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { GenerateButton } from "./GenerateButton";
import { rejectIfAssetBusy } from "./model/assetBusyGuard";
import { sheetReason, useSheetGeneration } from "./sheet-generation";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import type { AssetSheetStatusRow } from "@/types";
import { assetColor } from "@/utils/asset-colors";
import { CrossfadeImage } from "../shared/CrossfadeImage";
import { CanvasAgentMarker } from "../agent/CanvasAgentMarker";
import type { AgentMarker } from "../agent/useCanvasAgentMarkers";
import { GalleryStatusMarker } from "./GalleryStatusMarker";
import { ASSET_SHEET_TYPE_ICON, assetAspect } from "./model/asset-type-icons";
import { GALLERY_THUMB_WIDTH, markerOf, type GalleryAsset } from "./model/gallery-model";

export const AssetCard = memo(function AssetCard({ asset, project, row, agentStatus, generating, selected, episode, onSelect }: {
  asset: GalleryAsset; project: string; row?: AssetSheetStatusRow; agentStatus?: AgentMarker; generating: boolean;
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
  const marker = markerOf(asset, row, generating);
  const quick = marker === "missing" && !selected;
  return (
    <div className="group/asset relative size-full">
      <button type="button" ref={selected ? reveal : undefined} data-asset={`${type}/${name}`}
        aria-pressed={selected} aria-label={name} aria-describedby={details} title={name} onClick={() => onSelect(type, name)}
        className="flex size-full flex-col overflow-hidden rounded-2xl border bg-card text-left outline-none transition-colors hover:border-primary/60 focus-visible:ring-3 focus-visible:ring-ring aria-pressed:border-primary aria-pressed:ring-1 aria-pressed:ring-primary">
        <span role="img" aria-label={t("asset_image_alt", { name })} style={{ aspectRatio: assetAspect[type] }} className="surface-media relative grid w-full place-items-center overflow-hidden bg-muted">
          <CrossfadeImage src={image ? API.getFileUrl(project, image, fp, { width: GALLERY_THUMB_WIDTH }) : null}
            className="object-cover" alt="" loading="lazy"
            fallback={<Icon aria-hidden className={cn("size-10 opacity-70", assetColor(type).textClass,
              quick && "transition-opacity group-hover/asset:opacity-0 group-focus-within/asset:opacity-0 [@media(hover:none)]:opacity-0 max-md:opacity-0")} />} />
          {agentStatus && <span className="absolute top-2 right-2 flex"><CanvasAgentMarker status={agentStatus} /></span>}
          {row && <GalleryStatusMarker marker={marker} className="absolute top-2 left-2" />}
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
      {quick && <QuickSheet asset={asset} project={project} />}
    </div>
  );
});

const QUICK_SHEET_TRIGGER_CLASS = "pointer-events-auto max-w-[94%] bg-card transition-opacity md:[@media(hover:hover)]:opacity-0 max-md:min-h-10 group-hover/asset:opacity-100 group-focus-within/asset:opacity-100 aria-expanded:opacity-100";

function QuickSheet({ asset, project }: { asset: GalleryAsset; project: string }) {
  const { t } = useTranslation("dashboard");
  const [mounted, setMounted] = useState(false);
  const [open, setOpen] = useState(false);
  const confirmLeave = useConfirmLeave();
  const triggerRef = useRef<HTMLButtonElement>(null);

  if (!mounted) {
    return (
      <div style={{ aspectRatio: assetAspect[asset.type] }} className="pointer-events-none absolute inset-x-0 top-0 grid place-items-center">
        <Button variant="outline" size="sm" className={QUICK_SHEET_TRIGGER_CLASS}
          onClick={() => confirmLeave(() => {
            setMounted(true);
            setOpen(true);
          })}>
          <Sparkles aria-hidden /><span className="truncate">{t("generate_design")}</span>
        </Button>
      </div>
    );
  }

  return (
    <Popover open={open} onOpenChange={next => next ? confirmLeave(() => setOpen(true)) : setOpen(false)}>
      <div style={{ aspectRatio: assetAspect[asset.type] }} className="pointer-events-none absolute inset-x-0 top-0 grid place-items-center">
        <PopoverTrigger render={<Button ref={triggerRef} variant="outline" size="sm" className={QUICK_SHEET_TRIGGER_CLASS} />}>
          <Sparkles aria-hidden /><span className="truncate">{t("generate_design")}</span>
        </PopoverTrigger>
      </div>
      <PopoverContent finalFocus={triggerRef}>
        <PopoverTitle className="truncate">{asset.name}</PopoverTitle>
        <QuickSheetConfirm asset={asset} project={project} close={() => setOpen(false)} />
      </PopoverContent>
    </Popover>
  );
}

function QuickSheetConfirm({ asset, project, close }: { asset: GalleryAsset; project: string; close: () => void }) {
  const { t } = useTranslation("dashboard");
  const [sending, setSending] = useState(false);
  const sheet = useSheetGeneration(project, `${asset.type}/${asset.name}`, false, true);
  if (sheet.skipped) return <p className="text-sm text-muted-foreground">{sheetReason(sheet.skipped)}</p>;
  return <GenerateButton label={`${t("generate_design")} · ${sheet.price}`} disabled={sheet.loading} loading={sending}
    variant="outline" className="h-auto min-h-9 whitespace-normal py-1.5" onClick={() => {
      if (sending || rejectIfAssetBusy("image", asset.type, project, asset.name, t, "assets:gallery_busy_hint")) return;
      setSending(true);
      void sheet.generate().finally(() => { setSending(false); close(); });
    }} />;
}
