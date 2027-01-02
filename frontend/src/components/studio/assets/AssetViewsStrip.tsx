import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Check,
  ChevronDown,
  ChevronRight,
  ImagePlus,
  Loader2,
  MoreHorizontal,
  PenLine,
  Sparkles,
  Trash2,
  Upload,
} from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { enqueueAssetViews } from "@/actions/generation";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogBody,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverHeader, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import {
  VIEW_SLOTS,
  type AssetSheetStatusRow,
  type AssetViews,
  type ViewOwner,
  type ViewPreview,
  type ViewSlot,
} from "@/types/assets/asset-sheet";
import type { EvaluationFlag } from "@/types/media-evaluation";
import { errMsg } from "@/utils/async";
import { formatCurrencyAmount } from "@/utils/providers/cost-format";
import { MediaScoreBadge } from "../shared/MediaScoreBadge";
import { useVersions } from "../shared/versions";
import { AssetViewLightbox, AssetViewVersionPopover } from "./AssetViewVersionPopover";
import { ImageEditDialog } from "./dialogs/ImageEditDialog";
import { useAssetDialog } from "./dialogs/useAssetDialog";
import { useTrackWrite } from "./model/useAssetWrites";
import type { useAssetEvaluations } from "./useAssetEvaluations";

type Props = ViewOwner & {
  hasPrimary: boolean;
  busy: boolean;
  views?: AssetViews;
  statuses?: AssetSheetStatusRow["views"];
  evaluations?: ReturnType<typeof useAssetEvaluations>;
};

function formatPreviewPrice(preview: ViewPreview | undefined): string {
  if (!preview?.estimated_cost || preview.unpriced_count) return "";
  return Object.entries(preview.estimated_cost)
    .map(([currency, amount]) => formatCurrencyAmount(currency, amount, { maximumFractionDigits: 6 }))
    .join(" + ");
}

function useSlotPreview(owner: ViewOwner, slots: ViewSlot[], active: boolean) {
  const revision = useProjectsStore((s) => s.projectSnapshotRevisions[owner.projectName]);
  const singleSlot = slots.length === 1 ? slots[0] : undefined;
  const key = JSON.stringify([owner, slots, singleSlot, revision]);
  const [state, setState] = useState<{ key: string; preview?: ViewPreview; failed?: boolean }>();

  useEffect(() => {
    if (!active || slots.length === 0) return;
    const controller = new AbortController();
    void API.previewAssetViews(owner, slots, controller.signal, singleSlot)
      .then((preview) => {
        if (!controller.signal.aborted) setState({ key, preview });
      })
      .catch(() => {
        if (!controller.signal.aborted) setState({ key, failed: true });
      });
    return () => controller.abort();
  }, [active, key, owner, revision, singleSlot, slots]);

  return {
    loading: active && slots.length > 0 && state?.key !== key,
    preview: state?.key === key ? state.preview : undefined,
  };
}

function AssetViewsGeneratePopover({
  owner,
  paths,
  statuses,
  evaluations,
  prefix,
  missing,
  enabled,
  generating,
  onGenerate,
}: {
  owner: ViewOwner;
  paths: Record<ViewSlot, string | null | undefined>;
  statuses?: AssetSheetStatusRow["views"];
  evaluations?: ReturnType<typeof useAssetEvaluations>;
  prefix: string;
  missing: ViewSlot[];
  enabled: boolean;
  generating: boolean;
  onGenerate: (slots: ViewSlot[]) => void;
}) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<ViewSlot[]>([]);
  const defaultSlots = useMemo<ViewSlot[]>(() => (missing.length ? missing : [...VIEW_SLOTS]), [missing]);
  const selected = useMemo(
    () => VIEW_SLOTS.filter((slot) => picked.includes(slot)),
    [picked],
  );
  const { loading, preview } = useSlotPreview(owner, selected, open && enabled && selected.length > 0);
  const priceText = formatPreviewPrice(preview);

  const toggle = (slot: ViewSlot) => {
    setPicked((prev) => (prev.includes(slot) ? prev.filter((item) => item !== slot) : [...prev, slot]));
  };

  const modeLabel = useMemo(() => {
    if (!preview || selected.length === 0) return "";
    if (preview.mode === "grid_4k") return t("assets:views_mode_grid_4k");
    const resolution = preview.resolution || "2K";
    if (selected.length === 1 || preview.calls === 1) {
      return t("assets:views_mode_single", { resolution });
    }
    return t("assets:views_mode_per_slot", { resolution, calls: preview.calls });
  }, [preview, selected.length, t]);

  const sameAsMissing =
    missing.length > 0 &&
    selected.length === missing.length &&
    missing.every((slot) => selected.includes(slot));

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        if (next) setPicked(defaultSlots);
        setOpen(next);
      }}
    >
      <PopoverTrigger
        render={
          <Button
            data-testid="asset-views-generate-pack"
            variant="outline"
            size="xs"
            disabled={!enabled}
          />
        }
      >
        {generating ? <Loader2 aria-hidden className="animate-spin" /> : <Sparkles aria-hidden />}
        <span>{t(missing.length ? "assets:views_generate" : "assets:views_regenerate")}</span>
        <ChevronDown
          aria-hidden
          className={cn("size-3 transition-transform duration-150 ease-out", open && "rotate-180")}
        />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72 p-3">
        <PopoverHeader className="flex-row items-center justify-between gap-2">
          <PopoverTitle className="text-xs font-medium">{t("assets:views_picker_title")}</PopoverTitle>
          <div className="flex items-center gap-1">
            {missing.length > 0 && missing.length < VIEW_SLOTS.length && !sameAsMissing && (
              <Button variant="ghost" size="xs" className="h-6 px-1.5 text-[11px]" onClick={() => setPicked(missing)}>
                {t("assets:views_select_missing")}
              </Button>
            )}
            {selected.length < VIEW_SLOTS.length && (
              <Button
                variant="ghost"
                size="xs"
                className="h-6 px-1.5 text-[11px]"
                onClick={() => setPicked([...VIEW_SLOTS])}
              >
                {t("assets:views_select_all")}
              </Button>
            )}
          </div>
        </PopoverHeader>
        <div className="space-y-1">
          {VIEW_SLOTS.map((slot) => {
            const checked = selected.includes(slot);
            const hasImage = !!paths[slot];
            const isStale = statuses?.[slot]?.status === "stale";
            const evalFlag = evaluations?.[prefix + slot]?.find((item) => item.resource_type === "character_views");
            const lowScore =
              evalFlag && "score" in evalFlag && evalFlag.score < 55 ? Math.round(evalFlag.score) : null;
            return (
              <button
                key={slot}
                type="button"
                role="checkbox"
                aria-checked={checked}
                data-testid={`asset-views-pick-${slot}`}
                onClick={() => toggle(slot)}
                className={cn(
                  "focus-ring flex w-full items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-left text-xs transition-colors duration-150",
                  checked ? "border-primary/40 bg-primary/6" : "border-border/70 hover:bg-accent/60",
                )}
              >
                <span className="flex min-w-0 items-center gap-2">
                  <span
                    aria-hidden
                    className={cn(
                      "grid size-4 shrink-0 place-items-center rounded border transition-colors duration-150",
                      checked ? "border-primary bg-primary text-primary-foreground" : "border-muted-foreground/40",
                    )}
                  >
                    {checked && <Check className="size-3" />}
                  </span>
                  <span className="truncate font-medium">{t(`assets:views_${slot}`)}</span>
                </span>
                <span
                  className={cn(
                    "shrink-0 text-[11px]",
                    isStale || lowScore !== null ? "text-warn" : "text-muted-foreground",
                  )}
                >
                  {!hasImage
                    ? t("assets:views_slot_pending")
                    : lowScore !== null
                      ? t("assets:views_low_score_hint", { score: lowScore })
                      : isStale
                        ? t("assets:sheet_filter_stale")
                        : t("assets:views_slot_overwrite")}
                </span>
              </button>
            );
          })}
        </div>
        {selected.length > 0 && (
          <div className="flex items-center justify-between gap-2 rounded-md bg-muted/60 px-2.5 py-1.5 text-[11px] text-muted-foreground">
            <span className="truncate">{loading ? "…" : modeLabel || t("assets:views_generate")}</span>
            {priceText && <span className="shrink-0 font-mono text-foreground tabular-nums">{priceText}</span>}
          </div>
        )}
        <Button
          data-testid="asset-views-generate-confirm"
          size="sm"
          className="w-full"
          disabled={!enabled || selected.length === 0}
          onClick={() => {
            setOpen(false);
            onGenerate(selected);
          }}
        >
          <Sparkles aria-hidden />
          <span>
            {t("assets:views_confirm_generate", { count: selected.length })}
            {priceText ? ` · ${priceText}` : ""}
          </span>
        </Button>
      </PopoverContent>
    </Popover>
  );
}

function EmptySlotCardAction({
  owner,
  slot,
  caption,
  enabled,
  locked,
  working,
  onGenerate,
  onUpload,
}: {
  owner: ViewOwner;
  slot: ViewSlot;
  caption: string;
  enabled: boolean;
  locked: boolean;
  working: boolean;
  onGenerate: () => void;
  onUpload: () => void;
}) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const [open, setOpen] = useState(false);
  const single = useMemo<ViewSlot[]>(() => [slot], [slot]);
  const { preview } = useSlotPreview(owner, single, open && enabled);
  const priceText = formatPreviewPrice(preview);

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <button
            type="button"
            disabled={locked}
            aria-label={t("assets:views_create_slot", { name: caption })}
            className="focus-ring relative flex aspect-[3/4] w-full flex-col items-center justify-center gap-1 bg-transparent text-muted-foreground transition-colors duration-150 enabled:hover:bg-muted/40 enabled:hover:text-foreground disabled:cursor-default"
          />
        }
      >
        <ImagePlus aria-hidden className="size-4 opacity-70" />
        {working && (
          <span className="absolute inset-0 grid place-items-center bg-background/70">
            <Loader2 className="size-4 animate-spin" aria-label={t("assets:gallery_generating")} />
          </span>
        )}
      </PopoverTrigger>
      <PopoverContent align="center" className="w-52 gap-1.5 p-2">
        <PopoverTitle className="px-1 text-xs">{caption}</PopoverTitle>
        <Button
          size="xs"
          variant="default"
          className="w-full justify-start"
          disabled={!enabled}
          onClick={() => {
            setOpen(false);
            onGenerate();
          }}
        >
          <Sparkles aria-hidden />
          <span className="truncate">
            {t("assets:views_generate_slot", { name: caption })}
            {priceText ? ` · ${priceText}` : ""}
          </span>
        </Button>
        <Button
          size="xs"
          variant="outline"
          className="w-full justify-start"
          disabled={locked}
          onClick={() => {
            setOpen(false);
            onUpload();
          }}
        >
          <Upload aria-hidden />
          <span>{t("assets:sheet_upload_action")}</span>
        </Button>
      </PopoverContent>
    </Popover>
  );
}

function AssetViewCard({
  owner,
  slot,
  prefix,
  src,
  stale,
  working,
  enabled,
  locked,
  evaluation,
  fingerprint,
  onGenerate,
  onEdit,
  onUpload,
  onDelete,
}: {
  owner: ViewOwner;
  slot: ViewSlot;
  prefix: string;
  src: string | null | undefined;
  stale: boolean;
  working: boolean;
  enabled: boolean;
  locked: boolean;
  evaluation?: EvaluationFlag;
  fingerprint: number | null;
  onGenerate: () => void;
  onEdit: () => void;
  onUpload: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const resourceId = prefix + slot;
  const caption = t(`assets:views_${slot}`);
  const history = useVersions(owner.projectName, "character_views", resourceId);
  const current = history.list?.find((v) => v.is_current);
  const activeEvaluation =
    current?.evaluation ?? (evaluation?.resource_type === "character_views" ? evaluation : undefined);
  const evalPending = !activeEvaluation && current?.evaluation_state === "pending";
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const single = useMemo<ViewSlot[]>(() => [slot], [slot]);
  const { preview } = useSlotPreview(owner, single, menuOpen && enabled);
  const singlePrice = formatPreviewPrice(preview);
  const fullSrc = src ? API.getFileUrl(owner.projectName, src, fingerprint) : null;

  return (
    <div
      data-testid={`asset-view-slot-${slot}`}
      className={cn(
        "min-w-0 overflow-hidden rounded-lg border transition-colors duration-150",
        src ? "border-border bg-muted/30" : "border-dashed border-border/80 bg-transparent",
      )}
    >
      <div className={cn("relative aspect-[3/4] w-full", src ? "bg-muted/50" : "bg-transparent")}>
        {src ? (
          <button
            type="button"
            className="focus-ring flex size-full items-center justify-center"
            aria-label={t("assets:view_image", { name: caption })}
            onClick={() => setLightboxOpen(true)}
          >
            <img
              className="size-full object-contain"
              alt={caption}
              src={API.getFileUrl(owner.projectName, src, fingerprint, { width: 320 })}
            />
          </button>
        ) : (
          <EmptySlotCardAction
            owner={owner}
            slot={slot}
            caption={caption}
            enabled={enabled}
            locked={locked}
            working={working}
            onGenerate={onGenerate}
            onUpload={onUpload}
          />
        )}
        {working && src && (
          <span className="pointer-events-none absolute inset-0 grid place-items-center bg-background/60">
            <Loader2 className="size-4 animate-spin" aria-label={t("assets:gallery_generating")} />
          </span>
        )}
        {!working && src && (
          <span className="pointer-events-none absolute inset-x-1 top-1 flex flex-wrap items-start justify-between gap-1">
            {stale && (
              <span className="rounded bg-background/95 px-1 py-0.5 text-[11px] leading-none text-warn">
                {t("assets:sheet_filter_stale")}
              </span>
            )}
            {(activeEvaluation || evalPending) && (
              <span className="ml-auto rounded-md bg-background/95">
                <MediaScoreBadge evaluation={activeEvaluation} pending={evalPending} />
              </span>
            )}
          </span>
        )}
        {!working && (
          <div className="absolute right-1 bottom-1">
            <AssetViewVersionPopover
              projectName={owner.projectName}
              ownerName={owner.name}
              slot={slot}
              caption={caption}
              resourceId={resourceId}
              history={history}
              busy={locked}
              className="rounded-md border border-border/70 bg-background/90 shadow-xs backdrop-blur-sm hover:bg-background"
            />
          </div>
        )}
      </div>
      <div className="flex items-center justify-between gap-1 py-0.5 pr-0.5 pl-1.5">
        <span className={cn("truncate text-xs", !src && "text-muted-foreground")} title={caption}>
          {caption}
        </span>
        <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
          <DropdownMenuTrigger
            render={<Button variant="ghost" size="icon-xs" className="shrink-0" />}
            aria-label={t("assets:derivative_menu_label", { name: caption })}
          >
            <MoreHorizontal aria-hidden />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="min-w-44">
            <DropdownMenuItem disabled={!enabled} onClick={onGenerate}>
              <Sparkles />
              <span className="flex-1">
                {src ? t("assets:views_regenerate_slot") : t("assets:views_generate_slot", { name: caption })}
              </span>
              {singlePrice && <span className="text-xs text-muted-foreground tabular-nums">{singlePrice}</span>}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={locked || !src} onClick={onEdit}>
              <PenLine />
              {t("assets:sheet_edit_action")}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={locked} onClick={onUpload}>
              <Upload />
              {t("assets:sheet_upload_action")}
            </DropdownMenuItem>
            <DropdownMenuItem variant="destructive" disabled={locked || !src} onClick={onDelete}>
              <Trash2 />
              {t("assets:delete")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      <AssetViewLightbox
        open={lightboxOpen}
        onClose={() => setLightboxOpen(false)}
        projectName={owner.projectName}
        ownerName={owner.name}
        caption={caption}
        resourceId={resourceId}
        fallbackSrc={fullSrc}
        history={history}
        busy={locked}
      />
    </div>
  );
}

export function AssetViewsStrip({ projectName, name, derivative, hasPrimary, busy, views, statuses, evaluations }: Props) {
  const { t } = useTranslation(["assets", "common"]);
  const owner = useMemo(() => ({ projectName, name, derivative }), [projectName, name, derivative]);
  const prefix = `${name}/${derivative ? "look-" + derivative : "base"}/`;
  const packs = useActiveResourceIds("character_view_pack", projectName);
  const active = useActiveResourceIds("character_view", projectName);
  const [pending, setPending] = useState<ViewSlot | "pack">();
  const [pendingSlots, setPendingSlots] = useState<ViewSlot[]>([]);
  const [selected, setSelected] = useState<ViewSlot>("closeup");
  const { dialog, showDialog, control } = useAssetDialog<"edit" | "delete">();
  const upload = useRef<HTMLInputElement>(null);
  const track = useTrackWrite();
  const generating = pending === "pack" || [...packs].some((id) => id.startsWith(prefix));
  const hasActiveSlot = [...active].some((id) => id.startsWith(prefix));
  const locked = busy || !!pending || generating || hasActiveSlot;
  const paths = useMemo(
    () =>
      Object.fromEntries(
        VIEW_SLOTS.map((slot) => [
          slot,
          statuses?.[slot]?.status === "missing" ? null : (statuses?.[slot]?.path ?? views?.[slot]),
        ]),
      ) as Record<ViewSlot, string | null | undefined>,
    [statuses, views],
  );
  const missing = useMemo(() => VIEW_SLOTS.filter((slot) => !paths[slot]), [paths]);
  const readyCount = VIEW_SLOTS.length - missing.length;
  const hasStale = VIEW_SLOTS.some((slot) => statuses?.[slot]?.status === "stale");
  const autoOpen = readyCount > 0 || hasStale || generating || hasActiveSlot;
  const [manualOpen, setManualOpen] = useState<boolean>();
  const expanded = manualOpen ?? autoOpen;
  const fingerprints = useProjectsStore((s) => s.assetFingerprints);

  const run = async (slot: ViewSlot | "pack", work: () => Promise<unknown>, targets: ViewSlot[] = []) => {
    if (locked) return;
    setPending(slot);
    setPendingSlots(targets);
    setManualOpen(true);
    try {
      await track(work());
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setPending(undefined);
      setPendingSlots([]);
    }
  };

  const generateSlots = (slots: ViewSlot[]) => {
    if (!slots.length) return;
    if (slots.length === 1) {
      const only = slots[0];
      void run(only, () => enqueueAssetViews(owner, [only], prefix + only, only), [only]);
      return;
    }
    void run("pack", () => enqueueAssetViews(owner, slots, prefix + slots[0]), slots);
  };

  const path = paths[selected];
  const label = t(`views_${selected}`);
  const title = t("views_title");
  const enabled = hasPrimary && !locked;

  return (
    <section
      data-testid="asset-views-section"
      aria-label={title}
      className="mt-1 min-w-0 space-y-2 border-t border-border pt-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <button
          type="button"
          data-testid="asset-views-toggle"
          aria-expanded={expanded}
          aria-label={t(expanded ? "views_collapse" : "views_expand")}
          onClick={() => setManualOpen(!expanded)}
          className="focus-ring inline-flex min-w-0 items-center gap-1.5 rounded-md py-0.5 pr-1 text-left"
        >
          <ChevronRight
            aria-hidden
            className={cn(
              "size-3.5 shrink-0 text-muted-foreground transition-transform duration-150 ease-out",
              expanded && "rotate-90",
            )}
          />
          <h3 className="truncate text-sm font-medium">{title}</h3>
          <span className="shrink-0 rounded-full bg-muted px-1.5 py-0.5 text-[11px] font-normal text-muted-foreground">
            {t("views_optional_badge")}
          </span>
          {readyCount > 0 && (
            <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
              {readyCount}/{VIEW_SLOTS.length}
            </span>
          )}
        </button>
        <AssetViewsGeneratePopover
          owner={owner}
          paths={paths}
          statuses={statuses}
          evaluations={evaluations}
          prefix={prefix}
          missing={missing}
          enabled={enabled}
          generating={generating}
          onGenerate={generateSlots}
        />
      </div>

      {!expanded ? (
        <p className="text-xs leading-relaxed text-muted-foreground">
          {t(hasPrimary ? "views_optional_hint" : "views_need_primary")}
        </p>
      ) : (
        <>
          {!hasPrimary ? (
            <p className="text-xs text-muted-foreground">{t("views_need_primary")}</p>
          ) : readyCount === 0 ? (
            <p className="text-xs text-muted-foreground">{t("views_optional_hint")}</p>
          ) : null}
          <div className="grid grid-cols-3 gap-2">
            {VIEW_SLOTS.map((slot) => {
              const src = paths[slot];
              const working =
                active.has(prefix + slot) ||
                pending === slot ||
                (generating && (pendingSlots.length ? pendingSlots.includes(slot) : true));
              const evalFlag = evaluations?.[prefix + slot]?.find((item) => item.resource_type === "character_views");
              return (
                <AssetViewCard
                  key={slot}
                  owner={owner}
                  slot={slot}
                  prefix={prefix}
                  src={src}
                  stale={statuses?.[slot]?.status === "stale"}
                  working={working}
                  enabled={enabled}
                  locked={locked}
                  evaluation={evalFlag}
                  fingerprint={src ? (fingerprints[src] ?? null) : null}
                  onGenerate={() => generateSlots([slot])}
                  onEdit={() => {
                    setSelected(slot);
                    showDialog("edit");
                  }}
                  onUpload={() => {
                    setSelected(slot);
                    upload.current?.click();
                  }}
                  onDelete={() => {
                    setSelected(slot);
                    showDialog("delete");
                  }}
                />
              );
            })}
          </div>
        </>
      )}

      <input
        hidden
        ref={upload}
        type="file"
        accept=".jpg,.jpeg,.png,.webp"
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) {
            void run(
              selected,
              async () => {
                await API.uploadAssetView(owner, selected, file);
                await refreshAfterWrite(projectName, t);
              },
              [selected],
            );
          }
        }}
      />

      {dialog === "edit" && (
        <ImageEditDialog
          {...control}
          projectName={projectName}
          resourceType="character_view"
          resourceId={prefix + selected}
          hasImage={!!path}
          busy={locked}
        />
      )}
      {dialog === "delete" && (
        <AlertDialog {...control}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{t("views_delete", { name: label })}</AlertDialogTitle>
            </AlertDialogHeader>
            <AlertDialogBody>
              <AlertDialogDescription>{t("views_delete_hint")}</AlertDialogDescription>
            </AlertDialogBody>
            <AlertDialogFooter>
              <AlertDialogCancel>{t("common:cancel")}</AlertDialogCancel>
              <AlertDialogAction
                variant="destructive"
                disabled={locked}
                onClick={() =>
                  void run(
                    selected,
                    async () => {
                      await API.deleteAssetView(owner, selected);
                      await refreshAfterWrite(projectName, t);
                    },
                    [selected],
                  )
                }
              >
                {t("delete")}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      )}
    </section>
  );
}
