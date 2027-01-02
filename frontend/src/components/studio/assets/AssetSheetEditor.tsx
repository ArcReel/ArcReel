import { useId, useRef, useState } from "react";
import { ChevronDown, PenLine, Upload } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { API, derivativeResourceId } from "@/api";
import { materialsApi } from "@/api/materials";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { buildEntityRevisionKey } from "@/utils/projects/project-changes";
import { errMsg } from "@/utils/async";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import type { AssetDerivativeEntry, AssetSheetStatusRow, AssetSheetType, DerivativeOwnerType } from "@/types";
import type { EditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { PickerButton } from "../materials/MaterialPickerDialog";
import { SheetSaveMenu } from "../shared/CandidateVersions";
import { CrossfadeImage } from "../shared/CrossfadeImage";
import { MediaScoreBadge } from "../shared/MediaScoreBadge";
import { PromptPreview } from "../shared/PromptPreview";
import { useVersions } from "../shared/versions";
import { AssetImageDialog } from "./dialogs/AssetImageDialog";
import { ImageEditDialog } from "./dialogs/ImageEditDialog";
import { useAssetDialog } from "./dialogs/useAssetDialog";
import { AssetDerivativeContext } from "./AssetDerivativeContext";
import { AssetViewsStrip } from "./AssetViewsStrip";
import { AssetVersions } from "./AssetVersions";
import { GalleryStatusMarker } from "./GalleryStatusMarker";
import { GenerateButton } from "./GenerateButton";
import { SheetControls } from "./SheetControls";
import type { AssetFields } from "./model/asset-editor-model";
import { ASSET_SHEET_TYPE_ICON, sheetPreviewStyle } from "./model/asset-type-icons";
import { hasActiveDerivativeId, isAssetBusy, rejectIfAssetBusy, useAssetBusy } from "./model/assetBusyGuard";
import { DESCRIPTION_PLACEHOLDER, hasUsableDescription } from "./model/description";
import { DERIVATIVE_CONFIG, GALLERY_THUMB_WIDTH, VERSION_RESOURCE, markerOf, toGalleryAsset, type GalleryAssetSource } from "./model/gallery-model";
import { useTrackWrite } from "./model/useAssetWrites";
import { type SheetSelection, SheetStaleBanner, sheetReason, useSheetGeneration } from "./sheet-generation";
import type { useAssetEvaluations } from "./useAssetEvaluations";
import { useStaleRegenerateConfirm } from "./useStaleRegenerateConfirm";

export interface SelectedDerivative {
  type: DerivativeOwnerType;
  name: string;
  entry: AssetDerivativeEntry;
}

export function AssetSheetEditor({
  projectName, assetType, name, asset, derivative, studio, row, unit, ownerHasSheet, ownerGenerating,
  busy, batchAvailable, onImportingChange, evaluations,
}: {
  projectName: string;
  assetType: AssetSheetType;
  name: string;
  asset: GalleryAssetSource;
  derivative?: SelectedDerivative;
  studio: SheetSelection;
  row?: AssetSheetStatusRow;
  unit: EditUnit<AssetFields>;
  ownerHasSheet: boolean;
  ownerGenerating: boolean;
  evaluations: ReturnType<typeof useAssetEvaluations>;
  busy: boolean;
  batchAvailable: boolean;
  onImportingChange: (value: boolean) => void;
}) {
  const { t } = useTranslation(["assets", "common", "dashboard"]);
  const track = useTrackWrite();
  const descriptionId = useId();
  const uploadRef = useRef<HTMLInputElement>(null);
  const [viewing, setViewing] = useState(false);
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const { dialog, showDialog, control } = useAssetDialog<"edit">();
  const config = derivative && DERIVATIVE_CONFIG[derivative.type];
  const prefix = config?.prefix ?? "";
  const resource = config?.resource ?? VERSION_RESOURCE[assetType];
  const task = config?.task ?? assetType;
  const resourceId = derivative ? derivativeResourceId(name, derivative.name) : name;
  const target = derivative?.entry ?? asset;
  const gallery = toGalleryAsset(assetType, resourceId, target);
  const path = row?.status === "missing" ? null : gallery.sheetPath;
  const fingerprint = useProjectsStore(s => path ? s.getAssetFingerprint(path) : null);
  const url = path ? API.getFileUrl(projectName, path, fingerprint) : null;
  const imageUrl = url === failedUrl ? null : url;
  const imageAlt = derivative ? t(`assets:${prefix}library_derivative_thumb`, { name: resourceId }) : t("assets:asset_image_alt", { name });
  const Icon = ASSET_SHEET_TYPE_ICON[assetType];
  const active = useActiveResourceIds(task, projectName);
  const generating = derivative ? hasActiveDerivativeId(active, resourceId) : ownerGenerating;
  const dimension = derivative ? "derivative_image" : "image";
  const occupied = useAssetBusy(dimension, assetType, projectName, resourceId);
  const imageBusy = busy || generating || occupied;
  const rejectBusy = () => rejectIfAssetBusy(dimension, assetType, projectName, resourceId, t,
    derivative ? `assets:${prefix}derivative_busy_hint` : "assets:gallery_busy_hint");

  const history = useVersions(projectName, resource, resourceId);
  const current = history.list?.find(version => version.is_current);
  const total = history.list?.length ?? 0;
  const evaluation = current?.evaluation ?? evaluations?.[resourceId]?.find(item =>
    item.resource_type === resource && (!current || item.version === current.version));
  const [count, setCount] = useState(1);
  const sheet = useSheetGeneration(projectName, `${assetType}/${resourceId}`, !!path, !generating, count, () => setCount(1));
  const description = unit.value.description;
  const saved = unit.savedValue.description;
  const staleConfirm = useStaleRegenerateConfirm({
    original: current?.artifact_image_basis?.inputs?.asset?.description,
    projectName, assetType, name, derivativeName: derivative?.name, status: row,
    hasSheet: !!path, imageUrl, saved, draft: description,
  });
  const generate = () => {
    if (imageBusy || rejectBusy()) return;
    void unit.saveAndGenerate(() => {
      if (!rejectBusy()) return track(sheet.generate());
    }, {
      confirm: async () => await staleConfirm.confirm({ willBeStale: description !== saved }) && !rejectBusy(),
    });
  };
  const generateLabel = unit.dirty ? t("common:save_and_generate")
    : derivative ? t(path ? "assets:derivative_regenerate" : `assets:${prefix}derivative_generate`)
    : t(imageUrl ? "dashboard:regenerate_design" : "dashboard:generate_design");
  const needsOwner = derivative && !ownerHasSheet;
  const describable = hasUsableDescription(description);
  const hint = needsOwner ? t(`assets:${prefix}derivative_owner_sheet_required`)
    : !describable ? t("assets:sheet_description_required")
    : sheet.skipped && !sheet.needsDescription && !generating ? sheetReason(sheet.skipped) : null;

  const locked = imageBusy || unit.dirty;
  const upload = async (file: File) => {
    if (derivative) {
      const result = await API.uploadAssetDerivativeSheet(projectName, derivative.type, name, derivative.name, file);
      useProjectsStore.getState().updateAssetFingerprints(result.asset_fingerprints);
    } else {
      await API.uploadFile(projectName, assetType, file, name);
    }
    await refreshAfterWrite(projectName, t);
  };
  const openUpload = () => { if (!locked && !rejectBusy()) uploadRef.current?.click(); };
  const openEdit = () => { if (!locked && imageUrl && !rejectBusy()) showDialog("edit"); };
  const references = !!derivative || (row?.image_to_image ??
    (("reference_image" in asset && !!asset.reference_image) || ("reference_images" in asset && !!asset.reference_images?.length)));

  return (
    <section aria-label={t("assets:sheet_section")} className="flex flex-col gap-2">
      {derivative && <AssetDerivativeContext
        studio={studio} projectName={projectName} assetType={derivative.type} ownerName={name} name={derivative.name}
        referenced={row?.referenced !== undefined ? row.referenced : derivative.entry.referenced ?? null}
        busy={locked} hasImage={!!imageUrl} rejectIfBusy={() => locked || rejectBusy()}
        onUpload={openUpload} onEdit={openEdit} onImportingChange={onImportingChange}
      />}
      <div style={sheetPreviewStyle(assetType)} className={cn(
        "surface-media relative mx-auto max-h-[300px] overflow-hidden rounded-xl border border-border bg-muted/50",
        assetType === "character" ? "max-w-44" : assetType !== "scene" && "max-w-52",
      )}>
        {imageUrl ? (
          <button type="button" onClick={() => setViewing(true)} aria-label={t("assets:view_image", { name: imageAlt })}
            className="focus-ring block size-full">
            <CrossfadeImage src={imageUrl} alt={imageAlt} className="object-contain" fallback={null}
              previewSrc={path && API.getFileUrl(projectName, path, fingerprint, { width: GALLERY_THUMB_WIDTH })}
              onError={() => setFailedUrl(imageUrl)} />
          </button>
        ) : (
          <div className="flex size-full flex-col items-center justify-center gap-2 text-muted-foreground">
            <Icon aria-hidden className="size-8" />
            <span className="text-sm">{t(derivative ? `assets:${prefix}derivative_no_sheet` : "assets:no_sheet")}</span>
          </div>
        )}
        <div className="pointer-events-none absolute inset-x-1.5 top-1.5 flex flex-wrap items-start justify-between gap-1">
          {(row || generating) && <GalleryStatusMarker marker={markerOf(gallery, row, generating)} />}
          <div className="ml-auto flex rounded-md bg-background/95 empty:hidden">
            <MediaScoreBadge evaluation={evaluation} pending={!evaluation && current?.evaluation_state === "pending"} />
          </div>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-1">
        <Button variant="outline" size="xs" onClick={openUpload} disabled={locked}>
          <Upload aria-hidden />{t("assets:sheet_upload_action")}
        </Button>
        <input ref={uploadRef} type="file" accept=".png,.jpg,.jpeg,.webp" className="hidden"
          aria-label={derivative ? t(`assets:${prefix}derivative_upload_of`, { name: resourceId }) : t("assets:upload_sheet")}
          onChange={event => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file && !locked && !rejectBusy()) void track(upload(file)).catch((error: unknown) =>
              useAppStore.getState().pushToast(errMsg(error), "error"));
          }} />
        <PickerButton purpose="asset_sheet" projectName={projectName} label={t("assets:sheet_library_action")} disabled={locked}
          onPick={async ([item]) => {
            if (!("id" in item) || locked || rejectBusy()) return;
            await track(materialsApi.apply(projectName, item.id, {
              target_kind: "asset_sheet", asset_type: assetType, asset_name: name,
              ...(derivative && { derivative_name: derivative.name }),
            }).then(() => refreshAfterWrite(projectName, t, { invalidateKeys: [buildEntityRevisionKey(assetType, name)] })));
          }} />
        <Button variant="outline" size="xs" onClick={openEdit} disabled={locked || !imageUrl}>
          <PenLine aria-hidden />{t("assets:sheet_edit_action")}
        </Button>
        {(current || imageUrl) && <SheetSaveMenu project={projectName} resource={resource} id={resourceId}
          info={current} hasMedia={!!imageUrl} />}
        {total > 0 && <Button size="xs" variant={total > 1 ? "outline" : "ghost"} aria-expanded={versionsOpen}
          className="ml-auto font-mono text-muted-foreground aria-expanded:text-primary"
          onClick={() => setVersionsOpen(open => !open)}>
          {current && `v${current.version}`}
          {total > 1 && current && " / "}
          {(total > 1 || !current) && t("assets:sheet_version_total", { n: total })}
          <ChevronDown aria-hidden className={cn(versionsOpen && "rotate-180")} />
        </Button>}
      </div>
      {(history.retry || versionsOpen) && <AssetVersions assetType={assetType} history={history} projectName={projectName}
        resourceType={resource} resourceId={resourceId} busy={busy || unit.dirty}
        checkBusy={() => isAssetBusy(dimension, assetType, projectName, resourceId)} />}
      <SheetStaleBanner project={projectName} row={row} dirty={unit.dirty}
        disabled={imageBusy || !imageUrl || row?.current_text !== description.trim()} />
      <div className="flex min-h-7 items-center justify-between gap-2">
        <Label htmlFor={descriptionId} className="min-w-0 wrap-anywhere">
          {derivative ? t(`assets:${prefix}derivative_description`) : t("assets:field.description")}
        </Label>
        <PromptPreview title={t("assets:prompt_preview_title", { name: resourceId })}
          beforeOpen={unit.save} saveFirst={unit.dirty} disabled={busy}
          load={signal => API.previewAssetPrompt(projectName, assetType, name, description, { signal, derivativeName: derivative?.name })} />
      </div>
      <Textarea id={descriptionId} value={description} rows={3}
        placeholder={derivative ? t(`assets:${prefix}derivative_description_placeholder`) : t(DESCRIPTION_PLACEHOLDER[assetType])}
        onChange={event => unit.setValue({ ...unit.value, description: event.target.value })} />
      <SheetControls project={projectName} name={name} value={target} disabled={imageBusy} references={references}
        {...(derivative ? { type: derivative.type, derivative: derivative.name } : { type: assetType })}
        count={count} change={setCount} price={sheet.skipped ? "" : sheet.price} />
      <GenerateButton variant={row?.status === "current" || batchAvailable || unit.dirty ? "outline" : "default"}
        onClick={generate} loading={generating}
        disabled={imageBusy || needsOwner || !describable || sheet.loading || (!!sheet.skipped && !(unit.dirty && sheet.needsDescription))}
        label={sheet.price && !sheet.skipped ? `${generateLabel} · ${sheet.price}` : generateLabel}
        className="h-auto min-h-9 w-full whitespace-normal py-1.5" />
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      <AssetImageDialog src={viewing ? imageUrl : null} title={resourceId} alt={imageAlt} onClose={() => setViewing(false)} />
      {dialog === "edit" && <ImageEditDialog {...control} projectName={projectName}
        resourceType={task} resourceId={resourceId} hasImage={!!imageUrl} busy={imageBusy} />}
      {assetType === "character" && <AssetViewsStrip key={resourceId} projectName={projectName} name={name}
        derivative={derivative?.name} hasPrimary={!!path && row?.status !== "blocked"} busy={locked}
        views={"views" in target ? target.views : undefined} statuses={row?.views} evaluations={evaluations} />}
      {staleConfirm.dialog}
    </section>
  );
}
