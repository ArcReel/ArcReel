import { TargetCatalog } from "../shared/TargetOverrideControls";
import { useCallback, useId, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { API } from "@/api";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { UnsavedChangesBar } from "@/components/shared/edit-unit/UnsavedChangesBar";
import { PartialSaveError, useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { AssetAppearances } from "./AssetAppearances";
import { Textarea } from "@/components/ui/textarea";
import { useProjectsStore } from "@/stores/projects-store";
import { DEFAULT_CHARACTER_VOICE_BINDING } from "@/types";
import type { AssetSheetStatusRow, AssetSheetType, Character, Product } from "@/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useAssetBusy } from "./model/assetBusyGuard";
import { AssetDialogs } from "./AssetDialogs";
import type { SheetSelection } from "./sheet-generation";
import { AssetAliasesField } from "./AssetAliasesField";
import { AssetOriginalsField } from "./AssetOriginalsField";
import {
  assetFieldsEqual,
  assetFieldsOf,
  assetFieldsPatch,
  normalizeAssetFields,
  updateAssetFields,
  type AssetFields,
} from "./model/asset-editor-model";
import { CharacterVoiceField } from "./CharacterVoiceField";
import { EditableAssetName } from "./EditableAssetName";
import { DERIVATIVE_CONFIG, supportsDerivatives, toGalleryAsset, type GalleryAssetSource } from "./model/gallery-model";
import { AssetWriteProvider, useAssetWrites } from "./model/useAssetWrites";

import { RetainedEditUnit } from "@/components/shared/edit-unit/RetainedEditUnit";
import { errMsg } from "@/utils/async";
import { useAssetEvaluations } from "./useAssetEvaluations";
import { AssetVariantSwitcher } from "./AssetVariantSwitcher";
import { AssetSheetEditor, type SelectedDerivative } from "./AssetSheetEditor";

function EditorSection({
  title,
  htmlFor,
  children,
}: {
  title: string;
  htmlFor?: string;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col gap-2">
      <div className="flex min-h-7 items-center justify-between gap-2 max-md:flex-wrap">
        {htmlFor ? <Label htmlFor={htmlFor}>{title}</Label> : <h3 className="text-sm font-medium">{title}</h3>}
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

export function AssetDetailInspector(props: AssetDetailInspectorProps) {
  const { t } = useTranslation("assets");
  const { assetType, asset, studio } = props;
  const selected = studio.derivative;
  const focusSwitcherRef = useRef(false);
  const evaluations = useAssetEvaluations(props.projectName);
  const writes = useAssetWrites();
  const derivatives = "derivatives" in asset ? asset.derivatives : undefined;
  const derivative = useMemo(() => {
    if (!supportsDerivatives(assetType) || !selected || !derivatives || !Object.hasOwn(derivatives, selected)) return;
    return { type: assetType, name: selected, entry: derivatives[selected] };
  }, [assetType, selected, derivatives]);
  const prefix = supportsDerivatives(assetType) ? DERIVATIVE_CONFIG[assetType].prefix : "";
  return (
    <AssetWriteProvider value={writes.track}>
      <TargetCatalog>
        <RetainedEditUnit identity={derivative?.name ?? ""} value={derivative}
          message={t(`${prefix}editor_derivative_removed`)}>
          {shown => <FocusedInspector key={shown?.name ?? ""} {...props} derivative={shown}
            evaluations={evaluations} writes={writes} focusSwitcherRef={focusSwitcherRef} />}
        </RetainedEditUnit>
      </TargetCatalog>
    </AssetWriteProvider>
  );
}

function splitInspectorPatch(
  assetType: AssetSheetType,
  value: AssetFields,
  saved: AssetFields,
  derivative?: SelectedDerivative,
) {
  const ownerPatch = assetFieldsPatch(assetType, value, saved);
  if (!derivative || value.description === saved.description) {
    return { derivativeDescription: undefined, ownerPatch };
  }
  const { description: _derivativeOwned, ...ownerOnlyPatch } = ownerPatch;
  return { derivativeDescription: value.description, ownerPatch: ownerOnlyPatch };
}

function FocusedInspector({
  derivative, evaluations, writes, focusSwitcherRef,
  projectName,
  assetType,
  name,
  asset,
  sheetStatus,
  generating,
  batchAvailable,
  onRenamed,
  studio,
}: AssetDetailInspectorProps & {
  derivative?: SelectedDerivative;
  evaluations: ReturnType<typeof useAssetEvaluations>;
  writes: ReturnType<typeof useAssetWrites>;
  focusSwitcherRef: RefObject<boolean>;
}) {
  const { t } = useTranslation(["assets", "dashboard", "common"]);
  const confirmLeave = useConfirmLeave();
  const brandId = useId();
  const sellingPointsId = useId();
  const [importing, setImporting] = useState(false);
  const voiceBinding = useProjectsStore(
    (s) => s.currentProjectData?.character_voice_binding ?? DEFAULT_CHARACTER_VOICE_BINDING,
  );
  const [menuBusy, setMenuBusy] = useState(false);
  const occupied = useAssetBusy("image", assetType, projectName, name);

  const source = useMemo(() => {
    const fields = assetFieldsOf(assetType, asset);
    return derivative ? { ...fields, description: derivative.entry.description } : fields;
  }, [assetType, asset, derivative]);
  const save = useCallback(
    async (value: AssetFields, saved: AssetFields) => {
      const { derivativeDescription, ownerPatch } = splitInspectorPatch(assetType, value, saved, derivative);
      if (derivative && derivativeDescription !== undefined) {
        await API.updateAssetDerivative(projectName, derivative.type, name, derivative.name, { description: derivativeDescription });
      }
      if (Object.keys(ownerPatch).length) {
        try {
          await updateAssetFields(projectName, assetType, name, ownerPatch);
        } catch (cause) {
          if (derivativeDescription === undefined) throw cause;
          await refreshAfterWrite(projectName, t);
          throw new PartialSaveError(errMsg(cause), { saved: { ...saved, description: derivativeDescription }, cause });
        }
      }
      await refreshAfterWrite(projectName, t);
      return normalizeAssetFields(value);
    },
    [projectName, assetType, name, derivative, t],
  );
  const unit = useEditUnit<AssetFields>({
    source,
    allowNavigation: studio.allowNavigation,
    save,
    isEqual: assetFieldsEqual,
    leaveTitle: t("assets:edit_leave_title", { name: derivative ? `${name}/${derivative.name}` : name }),
  });
  const { value, setValue } = unit;
  useLeaveGuard({ dirty: false, saving: writes.writing || menuBusy || importing, save: unit.save, allowNavigation: to => studio.allowNavigation(to, true) });

  const saving = unit.status === "saving";
  const writingBusy = saving || writes.writing || menuBusy || importing;
  const imageBusy = writingBusy || generating || occupied;

  const gallery = toGalleryAsset(assetType, name, asset);
  const row = derivative ? studio.byId.get(`${assetType}/${name}/${derivative.name}`) : sheetStatus;
  const setField = <K extends keyof AssetFields>(key: K, next: AssetFields[K]) =>
    setValue((prev) => ({ ...prev, [key]: next }));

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
    <>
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
            generating={generating}
            busy={saving || writes.writing || importing || unit.dirty}
            onWritingChange={setMenuBusy}
            libraryPreview={product ? undefined : {
              description: gallery.description, sheetPath: gallery.sheetPath,
              voiceStyle: character?.voice_style, hasReferenceAudio: !!character?.reference_audio,
              derivativeCount: gallery.derivativeCount,
              viewCount: character && [character, ...Object.values(character.derivatives ?? {})]
                .reduce((n, look) => n + Object.keys(look.views ?? {}).length, 0) || 0,
            }}
          />
        </div>
        {studio.derivative && !Object.hasOwn(derivatives ?? {}, studio.derivative) && (
          <button type="button" className="focus-ring block w-full truncate rounded-md bg-warn/10 px-2 py-1 text-left text-xs text-warn hover:underline"
            onClick={() => confirmLeave(() => studio.selectDerivative(null))}>
            {name}/{studio.derivative} · {t("assets:sheet_removed")}
          </button>
        )}
      </header>
      {supportsDerivatives(assetType) && (
        <AssetVariantSwitcher studio={studio} projectName={projectName} assetType={assetType} ownerName={name}
          derivatives={derivatives ?? {}} basePath={gallery.sheetPath} focusSwitcherRef={focusSwitcherRef}
          guardSwitch={unit.dirty || saving} generating={generating} busy={writingBusy} />
      )}
      <div className="min-h-0 flex-1 overflow-y-auto px-4 pt-2 pb-4">
        <AssetSheetEditor projectName={projectName} assetType={assetType} name={name} asset={asset}
          derivative={derivative} evaluations={evaluations} row={row} studio={studio} unit={unit} busy={writingBusy}
          ownerHasSheet={!!gallery.sheetPath && sheetStatus?.status !== "missing"}
          ownerGenerating={generating} batchAvailable={batchAvailable} onImportingChange={setImporting} />
        <div className="mt-4 flex flex-col gap-4 border-t border-border pt-4">
          <AssetAppearances row={row} />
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

      <UnsavedChangesBar unit={unit} busy={writingBusy} saveVariant="outline" className="mx-4 mb-4 shrink-0" />
    </>
  );
}
