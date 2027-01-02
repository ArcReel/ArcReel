import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { History, ImagePlus, Loader2, MoreHorizontal, PenLine, Sparkles, Trash2, Upload } from "lucide-react";
import { API } from "@/api";
import { enqueueAssetViews } from "@/actions/generation";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { AlertDialog, AlertDialogAction, AlertDialogBody, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import { VIEW_SLOTS, type AssetSheetStatusRow, type AssetViews, type ViewOwner, type ViewSlot } from "@/types/assets/asset-sheet";
import { errMsg } from "@/utils/async";
import { formatCurrencyAmount } from "@/utils/providers/cost-format";
import { useVersions } from "../shared/versions";
import { AssetVersions } from "./AssetVersions";
import { AssetImageDialog } from "./dialogs/AssetImageDialog";
import { ImageEditDialog } from "./dialogs/ImageEditDialog";
import { useAssetDialog } from "./dialogs/useAssetDialog";
import { useTrackWrite } from "./model/useAssetWrites";
import { isAssetBusy } from "./model/assetBusyGuard";

type Props = ViewOwner & {
  hasPrimary: boolean;
  busy: boolean;
  views?: AssetViews;
  statuses?: AssetSheetStatusRow["views"];
};

export function AssetViewsStrip({ projectName, name, derivative, hasPrimary, busy, views, statuses }: Props) {
  const { t } = useTranslation(["assets", "common"]);
  const owner = useMemo(() => ({ projectName, name, derivative }), [projectName, name, derivative]);
  const prefix = `${name}/${derivative ? "look-" + derivative : "base"}/`;
  const packs = useActiveResourceIds("character_view_pack", projectName);
  const active = useActiveResourceIds("character_view", projectName);
  const [pending, setPending] = useState<ViewSlot | "pack">();
  const [selected, setSelected] = useState<ViewSlot>("closeup");
  const [historySlot, setHistorySlot] = useState<ViewSlot>();
  const { dialog, showDialog, control } = useAssetDialog<"edit" | "delete" | "image">();
  const upload = useRef<HTMLInputElement>(null);
  const track = useTrackWrite();
  const generating = pending === "pack" || [...packs].some(id => id.startsWith(prefix));
  const locked = busy || !!pending || generating || [...active].some(id => id.startsWith(prefix));
  const paths = useMemo(() => Object.fromEntries(VIEW_SLOTS.map(slot => [slot,
    statuses?.[slot]?.status === "missing" ? null : statuses?.[slot]?.path ?? views?.[slot],
  ])), [statuses, views]);
  const missing = useMemo(() => VIEW_SLOTS.filter(slot => !paths[slot]), [paths]);
  const slots = useMemo(() => missing.length ? missing : [...VIEW_SLOTS], [missing]);
  const history = useVersions(projectName, "character_views", historySlot ? prefix + historySlot : null);
  const fingerprints = useProjectsStore(s => s.assetFingerprints);
  const [price, setPrice] = useState<{ key: string; text: string }>();
  const revision = useProjectsStore(s => s.projectSnapshotRevisions[projectName]);
  const key = JSON.stringify([owner, slots, revision]);

  useEffect(() => {
    if (!hasPrimary || locked) return;
    const controller = new AbortController();
    void API.previewAssetViews(owner, slots, controller.signal).then(result => {
      if (!controller.signal.aborted && result?.estimated_cost && !result.unpriced_count) {
        const text = Object.entries(result.estimated_cost).map(([currency, amount]) =>
          formatCurrencyAmount(currency, amount, { maximumFractionDigits: 6 })).join(" + ");
        setPrice({ key, text });
      }
    }).catch(() => { /* A missing quote does not block generation. */ });
    return () => controller.abort();
  }, [owner, key, hasPrimary, locked, revision, slots]);

  const run = async (slot: ViewSlot | "pack", work: () => Promise<unknown>) => {
    if (locked) return;
    setPending(slot);
    try {
      await track(work());
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setPending(undefined);
    }
  };
  const path = paths[selected];
  const label = t(`views_${selected}`);
  const title = t("views_title");
  const enabled = hasPrimary && !locked;
  const currentPrice = price?.key === key ? price.text : "";
  return (
    <section data-testid="asset-views-section" aria-label={title} className="mt-1 min-w-0 space-y-2 border-t border-border pt-3">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <h3 className="text-sm font-medium">{title}</h3>
        <Button data-testid="asset-views-generate-pack" variant="outline" size="xs" disabled={!enabled}
          onClick={() => void run("pack", () => enqueueAssetViews(owner, slots, prefix + slots[0]))}>
          {generating ? <Loader2 aria-hidden className="animate-spin" /> : <Sparkles aria-hidden />}
          {t(missing.length ? "views_generate" : "views_regenerate")}
          {currentPrice && <span className="text-muted-foreground tabular-nums">{currentPrice}</span>}
        </Button>
      </div>
      {!hasPrimary && <p className="text-xs text-muted-foreground">{t("views_need_primary")}</p>}
      <div className="grid grid-cols-3 gap-2">
        {VIEW_SLOTS.map(slot => {
          const src = paths[slot];
          const caption = t(`views_${slot}`);
          const working = active.has(prefix + slot) || pending === slot || (generating && slots.includes(slot));
          const generate = () => void run(slot, () => enqueueAssetViews(owner, [slot], prefix + slot, slot));
          return (
            <div key={slot} data-testid={`asset-view-slot-${slot}`} className="min-w-0 overflow-hidden rounded-lg border border-border bg-muted/30">
              <button type="button" className="focus-ring relative flex aspect-[3/4] w-full items-center justify-center bg-muted/50 disabled:cursor-default"
                disabled={!src && !enabled} aria-label={src ? t("view_image", { name: caption }) : t("views_create_slot", { name: caption })}
                onClick={src ? () => { setSelected(slot); showDialog("image"); } : generate}>
                {src ? <img className="size-full object-contain" alt={caption}
                  src={API.getFileUrl(projectName, src, fingerprints[src] ?? null, { width: 320 })} />
                  : <ImagePlus aria-hidden className="size-5 text-muted-foreground" />}
                {working ? <span className="absolute inset-0 grid place-items-center bg-background/60">
                  <Loader2 className="size-4 animate-spin" aria-label={t("gallery_generating")} /></span>
                  : statuses?.[slot]?.status === "stale" && <span className="absolute top-1 left-1 rounded bg-background/95 px-1 text-xs text-warn">{t("sheet_filter_stale")}</span>}
              </button>
              <div className="flex items-center justify-between gap-0.5 py-0.5 pr-0.5 pl-1.5">
                <span className="truncate text-xs" title={caption}>{caption}</span>
                <DropdownMenu>
                  <DropdownMenuTrigger render={<Button variant="ghost" size="icon-xs" className="shrink-0" />}
                    aria-label={t("derivative_menu_label", { name: caption })}><MoreHorizontal aria-hidden /></DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className="min-w-40">
                    <DropdownMenuItem disabled={!enabled} onClick={generate}><Sparkles />{t(src ? "derivative_regenerate" : "views_generate_slot")}</DropdownMenuItem>
                    <DropdownMenuItem disabled={locked || !src} onClick={() => { setSelected(slot); showDialog("edit"); }}><PenLine />{t("sheet_edit_action")}</DropdownMenuItem>
                    <DropdownMenuItem disabled={locked} onClick={() => { setSelected(slot); upload.current?.click(); }}><Upload />{t("sheet_upload_action")}</DropdownMenuItem>
                    <DropdownMenuItem onClick={() => setHistorySlot(historySlot === slot ? undefined : slot)}><History />{t("gallery_menu_versions")}</DropdownMenuItem>
                    <DropdownMenuItem variant="destructive" disabled={locked || !src} onClick={() => { setSelected(slot); showDialog("delete"); }}><Trash2 />{t("delete")}</DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            </div>
          );
        })}
      </div>
      <input hidden ref={upload} type="file" accept=".jpg,.jpeg,.png,.webp" onChange={event => {
        const file = event.target.files?.[0];
        event.target.value = "";
        if (file) void run(selected, async () => {
          await API.uploadAssetView(owner, selected, file);
          await refreshAfterWrite(projectName, t);
        });
      }} />
      {historySlot && <div className="space-y-1">
        <button type="button" className="focus-ring text-xs text-muted-foreground" onClick={() => setHistorySlot(undefined)}>
          {t(`views_${historySlot}`)} · {t("gallery_menu_versions")} ×
        </button>
        {history.list?.length === 0 && <p className="text-xs text-muted-foreground">{t("views_empty_history")}</p>}
        <AssetVersions key={historySlot} assetType="character" projectName={projectName} resourceType="character_views"
          resourceId={prefix + historySlot} history={history} busy={locked} checkBusy={() => isAssetBusy("image", "character", projectName, name)} />
      </div>}
      <AssetImageDialog src={dialog === "image" && control.open && path ? API.getFileUrl(projectName, path, fingerprints[path] ?? null) : null}
        title={label} alt={label} onClose={() => control.onOpenChange(false)} />
      {dialog === "edit" && <ImageEditDialog {...control} projectName={projectName} resourceType="character_view"
        resourceId={prefix + selected} hasImage={!!path} busy={locked} />}
      {dialog === "delete" && <AlertDialog {...control}>
        <AlertDialogContent>
          <AlertDialogHeader><AlertDialogTitle>{t("views_delete", { name: label })}</AlertDialogTitle></AlertDialogHeader>
          <AlertDialogBody><AlertDialogDescription>{t("views_delete_hint")}</AlertDialogDescription></AlertDialogBody>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" disabled={locked} onClick={() => void run(selected, async () => {
              await API.deleteAssetView(owner, selected);
              await refreshAfterWrite(projectName, t);
            })}>{t("delete")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>}
    </section>
  );
}
