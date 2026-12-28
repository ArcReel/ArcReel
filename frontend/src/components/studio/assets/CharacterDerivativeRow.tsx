import { useAssetDialog } from "./dialogs/useAssetDialog";
import { SheetControls } from "./SheetControls";
import { MediaScoreBadge } from "../shared/MediaScoreBadge";
import { useAssetEvaluations } from "./useAssetEvaluations";
import { useVersions } from "../shared/versions";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Check,
  CloudDownload,
  CloudUpload,
  ImageUp,
  Loader2,
  MoreHorizontal,
  PenLine,
  Pencil,
  Shirt,
  Trash2,
  X,
} from "lucide-react";
import { API, CHARACTER_DERIVATIVE_RESOURCE_TYPE, derivativeResourceId } from "@/api";
import { ProviderDialog } from "./AssetDialogs";
import { ImageEditDialog } from "./dialogs/ImageEditDialog";
import { AssetVersions } from "./AssetVersions";
import { CrossfadeImage } from "@/components/studio/shared/CrossfadeImage";
import { CopyButton } from "@/components/shared/CopyButton";
import { UnsavedChangesBar } from "@/components/shared/edit-unit/UnsavedChangesBar";
import { useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { PromptPreview } from "@/components/studio/shared/PromptPreview";
import { TruncatedText } from "@/components/shared/TruncatedText";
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
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { normalizeAssetName } from "@/utils/reference-mentions";
import type { EstimateState } from "@/hooks/useGenerationEstimate";
import type { CharacterDerivative } from "@/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { hasActiveDerivativeId, isAssetBusy, rejectIfAssetBusy, useAssetBusy } from "./model/assetBusyGuard";
import { hasUsableDescription } from "./model/description";
import type { GalleryMarker } from "./model/gallery-model";
import { GalleryStatusMarker } from "./GalleryStatusMarker";
import { type SheetSelection, KeepSheet, sheetReason, sheetGeneration } from "./sheet-generation";
import { GenerateButton } from "./GenerateButton";
import { useTrackWrite } from "./model/useAssetWrites";
import { useStaleRegenerateConfirm } from "./useStaleRegenerateConfirm";

function derivativeToken(characterName: string, derivativeName: string): string {
  return `@[${characterName}/${derivativeName}]`;
}

type RowDialog = "image-edit" | "delete" | "provider-assets" | "provider-upload";

interface CharacterDerivativeRowProps {
  studio: SheetSelection;
  quote: EstimateState | null;
  projectName: string;
  characterName: string;
  name: string;
  derivative: CharacterDerivative;
  ownerHasSheet: boolean;
  busy: boolean;
  onView: (image: { src: string; alt: string; title: string }) => void;
  onRenamed: (from: string, to: string) => void;
}

export function CharacterDerivativeRow({
  studio,
  quote,
  projectName,
  characterName,
  name,
  derivative,
  ownerHasSheet,
  busy,
  onView,
  onRenamed,
}: CharacterDerivativeRowProps) {
  const { t } = useTranslation(["assets", "common", "dashboard"]);
  const descriptionId = useId();
  const renameInputRef = useRef<HTMLInputElement>(null);
  const uploadRef = useRef<HTMLInputElement>(null);
  const track = useTrackWrite();
  const { dialog, showDialog, control } = useAssetDialog<RowDialog>();
  const [renaming, setRenaming] = useState(false);
  const [renameDraft, setRenameDraft] = useState("");
  const [pending, setPending] = useState(false);
  const [importing, setImporting] = useState(false);
  const importSettled = useRef<(() => void) | null>(null);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);

  const resourceId = derivativeResourceId(characterName, name);
  const generating = hasActiveDerivativeId(useActiveResourceIds("character_derivative", projectName), resourceId);
  const token = derivativeToken(characterName, name);

  const save = useCallback(
    async (value: string) => {
      await track(
        API.updateCharacterDerivative(projectName, characterName, name, value).then(() =>
          refreshAfterWrite(projectName, t),
        ),
      );
    },
    [track, projectName, characterName, name, t],
  );
  const unit = useEditUnit<string>({
    source: derivative.description,
    allowNavigation: studio.allowNavigation,
    save,
    leaveTitle: t("assets:edit_leave_title", { name: resourceId }),
  });
  const saving = unit.status === "saving";
  const occupied = useAssetBusy("derivative_image", "character", projectName, resourceId);
  const rowBusy = busy || occupied || saving || importing || pending;

  const handleImportingChange = (value: boolean) => {
    setImporting(value);
    if (value) {
      void track(
        new Promise<void>((resolve) => {
          importSettled.current = resolve;
        }),
      );
    } else {
      importSettled.current?.();
      importSettled.current = null;
    }
  };
  useEffect(() => () => importSettled.current?.(), []);

  const unitId = `character/${resourceId}`;
  const studioRow = studio.byId.get(unitId);
  const effectiveReferenced = studioRow?.referenced !== undefined ? studioRow.referenced : derivative.referenced;
  const sheetPath = studioRow?.status === "missing" ? "" : (derivative.character_sheet ?? "");
  const sheetFp = useProjectsStore((s) => (sheetPath ? s.getAssetFingerprint(sheetPath) : null));
  const sheetUrl = sheetPath ? API.getFileUrl(projectName, sheetPath, sheetFp) : null;
  const thumbUrl = sheetPath ? API.getFileUrl(projectName, sheetPath, sheetFp, { width: 640 }) : null;
  const imageUrl = sheetUrl && thumbUrl !== failedUrl ? sheetUrl : null;
  const imageAlt = t("assets:library_derivative_thumb", { name: resourceId });
  const describable = hasUsableDescription(unit.value);
  const marker: GalleryMarker = generating ? "generating"
    : studioRow?.keep_token ? "description"
    : !hasUsableDescription(derivative.description) ? "no-description"
    : studioRow?.status ?? "blocked";

  const rejectIfBusy = () => {
    if (rowBusy) {
      useAppStore.getState().pushToast(t("assets:derivative_busy_hint"), "info");
      return true;
    }
    return rejectIfAssetBusy("derivative_image", "character", projectName, resourceId, t, "assets:derivative_busy_hint");
  };

  const [count, setCount] = useState(1);
  const sheet = sheetGeneration(projectName, unitId, !!sheetPath, generating ? null : quote, count, () => setCount(1));
  const handleGenerate = async () => {
    if (rejectIfAssetBusy("derivative_image", "character", projectName, resourceId, t, "assets:derivative_busy_hint")) return;
    await track(sheet.generate());
  };

  const history = useVersions(projectName, CHARACTER_DERIVATIVE_RESOURCE_TYPE, resourceId, studio.derivative === name);
  const current = history.list?.find(version => version.is_current);
  const flag = useAssetEvaluations(projectName)?.[resourceId]?.find(item =>
    item.resource_type === CHARACTER_DERIVATIVE_RESOURCE_TYPE && (!current || item.version === current.version));
  const evaluation = current?.evaluation ?? flag;
  const basis = current?.artifact_image_basis;
  const staleConfirm = useStaleRegenerateConfirm({
    original: basis?.inputs?.asset?.description,
    projectName,
    assetType: "character",
    name: characterName,
    derivativeName: name,
    status: studioRow,
    hasSheet: Boolean(sheetPath),
    imageUrl, saved: unit.savedValue, draft: unit.value,
  });

  const generate = () => {
    if (rejectIfBusy()) return;
    const willBeStale = unit.value !== unit.savedValue;
    void unit.saveAndGenerate(handleGenerate, {
      confirm: async () => {
        if (!(await staleConfirm.confirm({ willBeStale }))) return false;
        return !rejectIfBusy();
      },
    });
  };

  const run = async (work: () => Promise<unknown>): Promise<boolean> => {
    if (rejectIfBusy()) return false;
    setPending(true);
    try {
      await track(work());
      return true;
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
      return false;
    } finally {
      setPending(false);
    }
  };

  const startRename = () => {
    if (rejectIfBusy()) return;
    setRenameDraft(name);
    setRenaming(true);
    requestAnimationFrame(() => renameInputRef.current?.select());
  };

  const submitRename = async () => {
    const next = normalizeAssetName(renameDraft);
    if (!next || next === name) {
      setRenaming(false);
      return;
    }
    const ok = await run(async () => {
      await API.renameCharacterDerivative(projectName, characterName, name, next);
      onRenamed(name, next);
      if (await refreshAfterWrite(projectName, t) === "success") studio.selectLook(next, name);
    });
    if (ok) setRenaming(false);
  };

  const handleDelete = async () => {
    const ok = await run(async () => {
      await API.deleteCharacterDerivative(projectName, characterName, name);
      unit.discard();
      if (await refreshAfterWrite(projectName, t) === "success") studio.selectLook(null, name);
    });
    if (ok) control.onOpenChange(false);
  };

  const handleUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    await run(() =>
      API.uploadCharacterDerivativeSheet(projectName, characterName, name, file).then((result) => {
        useProjectsStore.getState().updateAssetFingerprints(result.asset_fingerprints);
        return refreshAfterWrite(projectName, t);
      }),
    );
  };

  const openGuarded = (key: RowDialog) => {
    if (!rejectIfBusy()) showDialog(key);
  };

  const thumbnail = (
    <div className="relative aspect-video w-28 shrink-0 overflow-hidden rounded-md border border-border bg-muted/40">
      {imageUrl ? (
        <button
          type="button"
          onClick={() => onView({ src: imageUrl, alt: imageAlt, title: resourceId })}
          aria-label={t("assets:view_image", { name: imageAlt })}
          className="focus-ring block size-full"
        >
          <CrossfadeImage
            src={thumbUrl}
            alt={imageAlt}
            className="object-contain"
            loading="lazy"
            onError={() => setFailedUrl(thumbUrl)}
            fallback={null}
          />
        </button>
      ) : (
        <div className="flex size-full items-center justify-center text-muted-foreground">
          <Shirt aria-hidden className="size-5" />
        </div>
      )}
      {studioRow && <GalleryStatusMarker marker={marker} className="absolute top-1 left-1" />}
    </div>
  );

  return (
    <li className="flex flex-col gap-2 p-3 aria-current:bg-primary/5"
      data-asset={unitId}
      aria-current={studio.derivative === name || undefined}
      ref={useCallback((node: HTMLLIElement | null) => {
        if (studio.derivative === name) node?.scrollIntoView({ block: "nearest" });
      }, [studio.derivative, name])}>
      <div className="flex min-w-0 gap-3">
        {thumbnail}
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          {renaming ? (
            <form
              className="flex items-center gap-1"
              onSubmit={(e) => {
                e.preventDefault();
                void submitRename();
              }}
            >
              <Input
                ref={renameInputRef}
                aria-label={t("assets:derivative_rename_label", { name })}
                value={renameDraft}
                disabled={pending}
                onChange={(e) => setRenameDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    e.preventDefault();
                    e.stopPropagation();
                    if (!pending) setRenaming(false);
                  }
                }}
                className="h-7 min-w-0 flex-1"
              />
              <Button type="submit" variant="ghost" size="icon-sm" disabled={rowBusy} aria-label={t("assets:derivative_rename_confirm")}>
                {pending ? <Loader2 aria-hidden className="animate-spin" /> : <Check aria-hidden />}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                disabled={pending}
                onClick={() => setRenaming(false)}
                aria-label={t("common:cancel")}
              >
                <X aria-hidden />
              </Button>
            </form>
          ) : (
            <div className="flex min-h-7 min-w-0 items-center gap-1">
              <h4 className="min-w-0 flex-1 text-sm font-medium">
                <button type="button" className="focus-ring block w-full text-left hover:underline"
                  aria-pressed={studio.derivative === name}
                  onClick={() => studio.selectLook(studio.derivative === name ? null : name)}>
                  <TruncatedText text={name} focusable={false} />
                </button>
              </h4>
              <MediaScoreBadge evaluation={evaluation} pending={!evaluation && current?.evaluation_state === "pending"} />
              <DropdownMenu>
                <DropdownMenuTrigger
                  render={<Button variant="ghost" size="icon-sm" className="shrink-0" />}
                  aria-label={t("assets:derivative_menu_label", { name })}
                >
                  <MoreHorizontal aria-hidden />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="min-w-40">
                  <DropdownMenuGroup>
                    <DropdownMenuItem disabled={rowBusy} onClick={startRename}>
                      <Pencil aria-hidden />
                      {t("assets:derivative_rename")}
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      disabled={rowBusy}
                      onClick={() => {
                        if (!rejectIfBusy()) uploadRef.current?.click();
                      }}
                    >
                      <ImageUp aria-hidden />
                      {t("assets:derivative_upload")}
                    </DropdownMenuItem>
                    <DropdownMenuItem disabled={!sheetPath} onClick={() => showDialog("provider-upload")}>
                      <CloudUpload aria-hidden />
                      {t("assets:provider_asset_upload")}
                    </DropdownMenuItem>
                    <DropdownMenuItem disabled={rowBusy} onClick={() => openGuarded("provider-assets")}>
                      <CloudDownload aria-hidden />
                      {t("assets:provider_asset_select_from_library")}
                    </DropdownMenuItem>
                    <DropdownMenuItem disabled={rowBusy || !imageUrl} onClick={() => openGuarded("image-edit")}>
                      <PenLine aria-hidden />
                      {t("dashboard:image_edit_action")}
                    </DropdownMenuItem>
                  </DropdownMenuGroup>
                  <DropdownMenuSeparator />
                  <DropdownMenuGroup>
                    <DropdownMenuItem variant="destructive" disabled={rowBusy} onClick={() => openGuarded("delete")}>
                      <Trash2 aria-hidden />
                      {t("assets:delete")}
                    </DropdownMenuItem>
                  </DropdownMenuGroup>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )}
          <div className="flex min-w-0 items-center gap-1">
            <code className="min-w-0 truncate rounded-sm bg-muted px-1.5 py-0.5 font-mono text-xs text-subtle-foreground">
              {token}
            </code>
            <CopyButton text={token} label={t("assets:derivative_copy_token", { token })} />
          </div>
          {effectiveReferenced === undefined ? null : (
            <p className="text-xs text-muted-foreground">
              {t(
                effectiveReferenced === null
                  ? "assets:derivative_reference_unknown"
                  : effectiveReferenced
                    ? "assets:derivative_referenced"
                    : "assets:derivative_unreferenced",
              )}
            </p>
          )}
        </div>
      </div>

      {studio.derivative === name && <AssetVersions assetType="character" history={history} key={resourceId} projectName={projectName}
        resourceType={CHARACTER_DERIVATIVE_RESOURCE_TYPE} resourceId={resourceId} busy={busy || saving || importing || pending || unit.dirty}
        checkBusy={() => isAssetBusy("derivative_image", "character", projectName, resourceId)} />}
      <Textarea
        id={descriptionId}
        aria-label={t("assets:derivative_description_of", { name })}
        placeholder={t("assets:derivative_description_placeholder")}
        value={unit.value}
        onChange={(e) => unit.setValue(e.target.value)}
        rows={2}
      />

      <UnsavedChangesBar unit={unit} saveVariant="outline" />
      <SheetControls price={sheet.skipped ? "" : sheet.price} project={projectName} type="character" name={characterName} derivative={name} value={derivative}
        disabled={rowBusy} references count={count} change={setCount} />
      <div className="flex flex-wrap items-center gap-1.5">
        <GenerateButton
          onClick={generate}
          loading={generating}
          className="h-auto min-h-8 max-w-full whitespace-normal py-1"
          disabled={rowBusy || !ownerHasSheet || !describable || sheet.loading || (!!sheet.skipped && !(unit.dirty && sheet.needsDescription))}
          label={(
            unit.dirty
              ? t("common:save_and_generate")
              : sheetPath
                ? t("assets:derivative_regenerate")
                : t("assets:derivative_generate")
          ) + (sheet.price && !sheet.skipped ? ` · ${sheet.price}` : "")}
          size="sm"
          variant="outline"
        />
        {studioRow?.keep_token && (
          <KeepSheet project={projectName} row={studioRow} disabled={rowBusy || unit.dirty || !imageUrl || unit.value.trim() !== studioRow.description}/>
        )}
        <PromptPreview
          title={t("assets:prompt_preview_title", { name: resourceId })}
          beforeOpen={unit.save}
          saveFirst={unit.dirty}
          disabled={saving}
          load={(signal) =>
            API.previewAssetPrompt(projectName, "character", characterName, unit.value, {
              signal,
              derivativeName: name,
            })
          }
        />
      </div>
      {ownerHasSheet && describable && sheet.skipped && !sheet.needsDescription && !generating && (
        <p className="text-xs text-muted-foreground">{sheetReason(sheet.skipped)}</p>
      )}
      {ownerHasSheet ? (
        describable ? null : (
          <p className="text-xs text-muted-foreground">{t("assets:sheet_description_required")}</p>
        )
      ) : (
        <p className="text-xs text-muted-foreground">{t("assets:derivative_owner_sheet_required")}</p>
      )}

      <input
        ref={uploadRef}
        type="file"
        accept=".png,.jpg,.jpeg,.webp"
        aria-label={t("assets:derivative_upload_of", { name: resourceId })}
        className="hidden"
        onChange={(event) => void handleUpload(event)}
      />
      {staleConfirm.dialog}
      <ProviderDialog
        dialog={dialog}
        {...control}
        projectName={projectName}
        resourceType={CHARACTER_DERIVATIVE_RESOURCE_TYPE}
        resourceId={resourceId}
        checkBusy={rejectIfBusy}
        onImportingChange={handleImportingChange}
        onImported={() => refreshAfterWrite(projectName, t)}
      />
      {dialog === "image-edit" && <ImageEditDialog {...control}
        projectName={projectName}
        resourceType="character_derivative"
        resourceId={resourceId}
        hasImage={Boolean(imageUrl)}
        busy={rowBusy}
      />}
      <AlertDialog
        open={dialog === "delete" && control.open}
        onOpenChangeComplete={dialog === "delete" ? control.onOpenChangeComplete : undefined}
        onOpenChange={(open) => {
          if (!open && !pending) control.onOpenChange(false);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("assets:derivative_delete_title", { name })}</AlertDialogTitle>
          </AlertDialogHeader>
          <AlertDialogBody tabIndex={0} role="region" aria-label={t("assets:derivative_delete_title", { name })}>
            <AlertDialogDescription>
              {t(
                effectiveReferenced === true
                  ? "assets:derivative_delete_description_referenced"
                  : effectiveReferenced === null
                    ? "assets:derivative_delete_description_unknown"
                    : "assets:derivative_delete_description",
                { token },
              )}
            </AlertDialogDescription>
          </AlertDialogBody>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={pending}>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" disabled={rowBusy} onClick={() => void handleDelete()}>
              {pending ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
              {t("assets:delete")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </li>
  );
}
