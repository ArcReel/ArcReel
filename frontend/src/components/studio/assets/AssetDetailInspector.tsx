import { buildEntityRevisionKey } from "@/utils/projects/project-changes";
import { materialsApi } from "@/api/materials";
import { PickerButton } from "../materials/MaterialPickerDialog";
import { VersionActions } from "../shared/CandidateVersions";
import { TargetCatalog } from "../shared/TargetOverrideControls";
import { SheetControls } from "./SheetControls";
import { useAssetEvaluations } from "./useAssetEvaluations";
import { useVersions } from "../shared/versions";
import { useCallback, useId, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { API } from "@/api";
import { CrossfadeImage } from "@/components/studio/shared/CrossfadeImage";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { UnsavedChangesBar } from "@/components/shared/edit-unit/UnsavedChangesBar";
import { useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { PromptPreview } from "@/components/studio/shared/PromptPreview";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { AssetVersions } from "./AssetVersions";
import { AssetAppearances } from "./AssetAppearances";
import { Textarea } from "@/components/ui/textarea";
import { useProjectsStore } from "@/stores/projects-store";
import { DEFAULT_CHARACTER_VOICE_BINDING } from "@/types";
import type { AssetSheetStatusRow, AssetSheetType, Character, Product } from "@/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { ASSET_SHEET_TYPE_ICON, sheetPreviewStyle } from "./model/asset-type-icons";
import { isAssetBusy, rejectIfAssetBusy, useAssetBusy } from "./model/assetBusyGuard";
import { AssetDialogs } from "./AssetDialogs";
import { type SheetSelection, SheetStaleBanner, sheetReason, useSheetGeneration } from "./sheet-generation";
import { AssetAliasesField } from "./AssetAliasesField";
import { AssetImageDialog } from "./dialogs/AssetImageDialog";
import { AssetOriginalsField } from "./AssetOriginalsField";
import { hasUsableDescription } from "./model/description";
import {
  assetFieldsEqual,
  assetFieldsOf,
  assetFieldsPatch,
  normalizeAssetFields,
  updateAssetFields,
  type AssetFields,
} from "./model/asset-editor-model";
import { AssetDerivativesField } from "./AssetDerivativesField";
import { CharacterVoiceField } from "./CharacterVoiceField";
import { EditableAssetName } from "./EditableAssetName";
import { DERIVATIVE_CONFIG, supportsDerivatives, GALLERY_THUMB_WIDTH, VERSION_RESOURCE, markerOf, toGalleryAsset, type GalleryAssetSource } from "./model/gallery-model";
import { GalleryStatusMarker } from "./GalleryStatusMarker";
import { GenerateButton } from "./GenerateButton";
import { AssetWriteProvider, useAssetWrites } from "./model/useAssetWrites";
import { useStaleRegenerateConfirm } from "./useStaleRegenerateConfirm";

const DESCRIPTION_PLACEHOLDER = {
  character: "dashboard:character_desc_placeholder",
  scene: "dashboard:scene_desc_placeholder",
  prop: "dashboard:prop_desc_placeholder",
  product: "dashboard:product_desc_placeholder",
} as const satisfies Record<AssetSheetType, string>;

function EditorSection({
  title,
  htmlFor,
  action,
  children,
}: {
  title: string;
  htmlFor?: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col gap-2">
      <div className="flex min-h-7 items-center justify-between gap-2 max-md:flex-wrap">
        {htmlFor ? <Label htmlFor={htmlFor}>{title}</Label> : <h3 className="text-sm font-medium">{title}</h3>}
        {action}
      </div>
      {children}
    </section>
  );
}

interface AssetDetailInspectorProps {
  projectName: string;
  assetType: AssetSheetType;
  name: string;
  asset: GalleryAssetSource;
  sheetStatus: AssetSheetStatusRow | undefined;
  generating: boolean;
  batchAvailable: boolean;
  onRenamed: (from: string, to: string) => void;
  studio: SheetSelection;
}

export function AssetDetailInspector({
  projectName,
  assetType,
  name,
  asset,
  sheetStatus,
  generating,
  batchAvailable,
  onRenamed,
  studio,
}: AssetDetailInspectorProps) {
  const { t } = useTranslation(["assets", "dashboard", "common"]);
  const descriptionId = useId();
  const brandId = useId();
  const sellingPointsId = useId();
  const [viewingSheet, setViewingSheet] = useState(false);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const voiceBinding = useProjectsStore(
    (s) => s.currentProjectData?.character_voice_binding ?? DEFAULT_CHARACTER_VOICE_BINDING,
  );
  const writes = useAssetWrites();
  const [menuBusy, setMenuBusy] = useState(false);
  const occupied = useAssetBusy("image", assetType, projectName, name);

  const source = useMemo(() => assetFieldsOf(assetType, asset), [assetType, asset]);
  const save = useCallback(
    async (value: AssetFields, saved: AssetFields) => {
      await updateAssetFields(projectName, assetType, name, assetFieldsPatch(assetType, value, saved));
      await refreshAfterWrite(projectName, t);
      return normalizeAssetFields(value);
    },
    [projectName, assetType, name, t],
  );
  const unit = useEditUnit<AssetFields>({
    source,
    allowNavigation: studio.allowNavigation,
    save,
    isEqual: assetFieldsEqual,
    leaveTitle: t("assets:edit_leave_title", { name }),
  });
  const { value, setValue } = unit;
  useLeaveGuard({ dirty: false, saving: writes.writing || menuBusy, save: unit.save, allowNavigation: studio.allowNavigation });

  const saving = unit.status === "saving";
  const writingBusy = saving || writes.writing || menuBusy;
  const imageBusy = writingBusy || generating || occupied;

  const gallery = toGalleryAsset(assetType, name, asset);
  const sheetFp = useProjectsStore((s) => (gallery.sheetPath ? s.getAssetFingerprint(gallery.sheetPath) : null));
  const sheetUrl =
    gallery.sheetPath && sheetStatus?.status !== "missing"
      ? API.getFileUrl(projectName, gallery.sheetPath, sheetFp)
      : null;
  const imageUrl = sheetUrl && sheetUrl !== failedUrl ? sheetUrl : null;
  const Icon = ASSET_SHEET_TYPE_ICON[assetType];
  const imageAlt = t("assets:asset_image_alt", { name });

  const [count, setCount] = useState(1);
  const sheet = useSheetGeneration(projectName, `${assetType}/${name}`, !!gallery.sheetPath && sheetStatus?.status !== "missing", !generating, count, () => setCount(1));
  const submit = () => writes.track(sheet.generate());
  const history = useVersions(projectName, VERSION_RESOURCE[assetType], name);
  const selected = history.list?.find(version => version.is_current);
  const fallback = useAssetEvaluations(projectName)?.[name]?.find(item =>
    item.resource_type === VERSION_RESOURCE[assetType] && item.version === selected?.version);
  const current = selected && !selected.evaluation && fallback
    ? { ...selected, evaluation: fallback.evaluation_state ? undefined : fallback, evaluation_state: fallback.evaluation_state }
    : selected;
  const basis = current?.artifact_image_basis;
  const staleConfirm = useStaleRegenerateConfirm({
    original: basis?.inputs?.asset?.description,
    projectName,
    assetType,
    name,
    status: sheetStatus,
    hasSheet: Boolean(gallery.sheetPath),
    imageUrl, saved: unit.savedValue.description, draft: value.description,
  });

  const generate = () => {
    if (imageBusy || rejectIfAssetBusy("image", assetType, projectName, name, t, "assets:gallery_busy_hint")) return;
    const willBeStale = value.description !== unit.savedValue.description;
    void unit.saveAndGenerate(() => {
      if (!rejectIfAssetBusy("image", assetType, projectName, name, t, "assets:gallery_busy_hint")) return submit();
    }, {
      confirm: async () => {
        if (!(await staleConfirm.confirm({ willBeStale }))) return false;
        return !rejectIfAssetBusy("image", assetType, projectName, name, t, "assets:gallery_busy_hint");
      },
    });
  };

  const setField = <K extends keyof AssetFields>(key: K, next: AssetFields[K]) =>
    setValue((prev) => ({ ...prev, [key]: next }));

  const generateLabel = unit.dirty
    ? t("common:save_and_generate")
    : imageUrl
      ? t("dashboard:regenerate_design")
      : t("dashboard:generate_design");
  const describable = hasUsableDescription(value.description);
  const derivatives = "derivatives" in asset ? asset.derivatives : undefined;
  const character = assetType === "character" ? (asset as Character) : null;
  const product = assetType === "product" ? (asset as Product) : null;
  const aliases = "aliases" in asset ? (asset.aliases ?? []) : [];
  const originals = character
    ? character.reference_image
      ? [character.reference_image]
      : []
    : (product?.reference_images ?? []);

  return (
    <AssetWriteProvider value={writes.track}>
      <TargetCatalog>
      <header className="space-y-1 px-4 pt-3">
        <div className="flex min-w-0 items-center gap-2">
          <div className="min-w-0 flex-1">
            <EditableAssetName
              projectName={projectName}
              name={name}
              assetType={assetType}
              busy={writingBusy || unit.dirty}
              onRenamed={onRenamed}
              renderTitle={(hidden) => (
                <h2 className={cn("min-w-0 text-base font-semibold", hidden && "sr-only")}>
                  <TruncatedText text={name} />
                </h2>
              )}
            />
          </div>
          <AssetDialogs
            projectName={projectName}
            asset={gallery}
            imageUrl={imageUrl}
            generating={generating}
            busy={saving || writes.writing || unit.dirty}
            onWritingChange={setMenuBusy}
            libraryPreview={product ? undefined : {
              description: gallery.description, sheetPath: gallery.sheetPath,
              voiceStyle: character?.voice_style, hasReferenceAudio: !!character?.reference_audio,
              derivativeCount: gallery.derivativeCount,
            }}
          />
        </div>
        {studio.derivative && (
          <button type="button" className="focus-ring w-fit max-w-full truncate text-left text-xs text-muted-foreground hover:underline"
            onClick={() => studio.selectDerivative(null)}>
            {name}/{studio.derivative}
            {!Object.hasOwn(derivatives ?? {}, studio.derivative) && ` · ${t("assets:sheet_removed")}`}
          </button>
        )}
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        <div className="flex flex-col gap-6">
          <section aria-label={t("assets:sheet_section")} className="flex flex-col gap-3">
            <div style={sheetPreviewStyle(assetType)}
              className={cn("relative mx-auto max-h-[300px] overflow-hidden rounded-xl", !imageUrl && "bg-muted/50")}>
              {imageUrl ? (
                <button
                  type="button"
                  onClick={() => setViewingSheet(true)}
                  aria-label={t("assets:view_image", { name: imageAlt })}
                  className="focus-ring block size-full"
                >
                  <CrossfadeImage
                    src={imageUrl}
                    previewSrc={gallery.sheetPath && API.getFileUrl(projectName, gallery.sheetPath, sheetFp, { width: GALLERY_THUMB_WIDTH })}
                    alt={imageAlt}
                    className="object-contain"
                    onError={() => setFailedUrl(imageUrl)}
                    fallback={null}
                  />
                </button>
              ) : (
                <div className="flex size-full flex-col items-center justify-center gap-2 text-muted-foreground">
                  <Icon aria-hidden className="size-8" />
                  <span className="text-sm">{t("assets:no_sheet")}</span>
                </div>
              )}
              {sheetStatus && <GalleryStatusMarker
                marker={markerOf(gallery, sheetStatus, generating)}
                className="absolute top-2 left-2"
              />}
            </div>
            <SheetStaleBanner project={projectName} row={sheetStatus} dirty={unit.dirty}
              disabled={imageBusy || !imageUrl || sheetStatus?.current_text !== value.description.trim()} />
            <div className="flex flex-wrap items-center gap-1">
              {current && <VersionActions compact project={projectName} resource={VERSION_RESOURCE[assetType]} id={name} info={current} />}
              <PickerButton purpose="asset_sheet" projectName={projectName} disabled={imageBusy || unit.dirty}
                onPick={async ([item]) => {
                  if (!("id" in item) || rejectIfAssetBusy("image", assetType, projectName, name, t, "assets:gallery_busy_hint")) return;
                  await materialsApi.apply(projectName, item.id, { target_kind: "asset_sheet", asset_type: assetType, asset_name: name });
                  await refreshAfterWrite(projectName, t, { invalidateKeys: [buildEntityRevisionKey(assetType, name)] });
                }} />
            </div>
            <AssetVersions assetType={assetType} history={history} projectName={projectName} resourceType={VERSION_RESOURCE[assetType]} resourceId={name}
              busy={writingBusy || unit.dirty} checkBusy={() => isAssetBusy("image", assetType, projectName, name)} />
            <div className="flex flex-col gap-1.5">
              <SheetControls price={sheet.skipped ? "" : sheet.price} project={projectName} type={assetType} name={name} value={asset} disabled={imageBusy}
                references={sheetStatus?.image_to_image ?? (!!character?.reference_image || !!product?.reference_images?.length)} count={count} change={setCount} />
              <GenerateButton
                variant={sheetStatus?.status === "current" || batchAvailable || unit.dirty ? "outline" : "default"}
                onClick={generate}
                loading={generating}
                disabled={!describable || imageBusy || sheet.loading || (!!sheet.skipped && !(unit.dirty && sheet.needsDescription))}
                label={sheet.price && !sheet.skipped ? `${generateLabel} · ${sheet.price}` : generateLabel}
                className="h-auto min-h-9 w-full whitespace-normal py-1.5"
              />
              {describable && sheet.skipped && !sheet.needsDescription && !generating && (
                <p className="text-xs text-muted-foreground">{sheetReason(sheet.skipped)}</p>
              )}
              {describable ? null : (
                <p className="text-xs text-muted-foreground">{t("assets:sheet_description_required")}</p>
              )}
            </div>
          </section>

          {supportsDerivatives(assetType) && (
            <EditorSection title={t(`assets:${DERIVATIVE_CONFIG[assetType].prefix}derivatives`)}>
              <AssetDerivativesField
                studio={studio}
                projectName={projectName}
                assetType={assetType}
                ownerName={name}
                derivatives={derivatives ?? {}}
                ownerHasSheet={Boolean(sheetUrl)}
                busy={writingBusy}
              />
            </EditorSection>
          )}

          <EditorSection
            title={t("assets:field.description")}
            htmlFor={descriptionId}
            action={
              <PromptPreview
                title={t("assets:prompt_preview_title", { name })}
                beforeOpen={unit.save}
                saveFirst={unit.dirty}
                disabled={saving}
                load={(signal) => API.previewAssetPrompt(projectName, assetType, name, value.description, { signal })}
              />
            }
          >
            <Textarea
              id={descriptionId}
              value={value.description}
              onChange={(e) => setField("description", e.target.value)}
              rows={3}
              placeholder={t(DESCRIPTION_PLACEHOLDER[assetType])}
            />
          </EditorSection>

          <AssetAppearances row={studio.derivative ? studio.byId.get(`${assetType}/${name}/${studio.derivative}`) : sheetStatus} />
          {(character || product) && (
            <EditorSection title={product ? t("dashboard:product_reference_images") : t("assets:original_section")}>
              <AssetOriginalsField
                projectName={projectName}
                name={name}
                assetType={product ? "product" : "character"}
                paths={originals}
                busy={assetType === "character" ? imageBusy : writingBusy}
              />
            </EditorSection>
          )}

          {product && (
            <>
              <EditorSection title={t("dashboard:product_brand_label")} htmlFor={brandId}>
                <Input
                  id={brandId}
                  value={value.brand}
                  onChange={(e) => setField("brand", e.target.value)}
                  placeholder={t("dashboard:product_brand_placeholder")}
                />
              </EditorSection>
              <EditorSection title={t("dashboard:product_selling_points_label")} htmlFor={sellingPointsId}>
                <Textarea
                  id={sellingPointsId}
                  value={value.sellingPoints}
                  onChange={(e) => setField("sellingPoints", e.target.value)}
                  rows={3}
                  placeholder={t("dashboard:product_selling_points_placeholder")}
                />
              </EditorSection>
            </>
          )}

          {character && (
            <CharacterVoiceField
              projectName={projectName}
              name={name}
              voiceStyle={value.voiceStyle}
              onVoiceStyleChange={(next) => setField("voiceStyle", next)}
              referenceAudio={character.reference_audio}
              voiceBinding={voiceBinding}
              busy={writingBusy}
            />
          )}

          {assetType !== "product" && (
            <EditorSection title={t("assets:aliases_label")}>
              <AssetAliasesField
                projectName={projectName}
                name={name}
                assetType={assetType}
                aliases={aliases}
                busy={writingBusy}
              />
            </EditorSection>
          )}
        </div>
      </div>

      <UnsavedChangesBar unit={unit} saveVariant="outline" className="mx-5 mb-4 shrink-0" />

      <AssetImageDialog
        src={viewingSheet ? imageUrl : null}
        title={name}
        alt={imageAlt}
        onClose={() => setViewingSheet(false)}
      />
      {staleConfirm.dialog}
      </TargetCatalog>
    </AssetWriteProvider>
  );
}
