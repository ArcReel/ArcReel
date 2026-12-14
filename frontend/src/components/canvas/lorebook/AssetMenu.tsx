import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  CloudDownload,
  CloudUpload,
  Combine,
  History,
  ImageUp,
  Library,
  Maximize2,
  MoreHorizontal,
  PenLine,
  Sparkles,
  Trash2,
} from "lucide-react";
import { API } from "@/api";
import { AddToLibraryDialog, type LibraryImportPreview } from "@/components/assets/AddToLibraryDialog";
import { ProviderAssetBrowserDialog } from "@/components/assets/ProviderAssetBrowserDialog";
import { ProviderAssetUploadDialog } from "@/components/assets/ProviderAssetUploadDialog";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { ImageEditDialog } from "@/components/canvas/timeline/ImageEditButton";
import { VersionTimeMachine } from "@/components/canvas/timeline/VersionTimeMachine";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { isAssetBusy, rejectIfAssetBusy, useAssetBusy } from "./assetBusyGuard";
import { VERSION_RESOURCE, type GalleryAsset } from "./gallery-model";
import { MergeAssetDialog } from "./MergeAssetDialog";
import { ProjectAssetDeleteDialog } from "./ProjectAssetDeleteDialog";
import { useStaleRegenerateConfirm } from "./useStaleRegenerateConfirm";
import type { AssetSheetStatusRow } from "@/types";

type DialogKey = "image-edit" | "versions" | "library" | "merge" | "delete" | "provider-assets" | "provider-upload";

interface MenuProps {
  projectName: string;
  asset: GalleryAsset;
  sheetStatus: AssetSheetStatusRow | undefined;
  imageUrl: string | null;
  generating: boolean;
  busy?: boolean;
  readOnly: boolean;
  libraryPreview?: LibraryImportPreview;
  onView?: (name: string) => void;
  onGenerate?: (name: string) => void;
  onRestoreVersion?: () => Promise<unknown> | void;
  onReload?: () => Promise<unknown> | void;
  onWritingChange?: (name: string, writing: boolean) => void;
  writingNames?: ReadonlySet<string>;
}

export function AssetMenu({
  projectName, asset, sheetStatus, generating, busy: externalBusy = false, readOnly, libraryPreview,
  onView, onGenerate, onRestoreVersion, onReload, onWritingChange, writingNames, imageUrl,
}: MenuProps) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const { type, name } = asset;
  const moreRef = useRef<HTMLButtonElement>(null);
  const uploadRef = useRef<HTMLInputElement>(null);
  const [dialog, setDialog] = useState<DialogKey | null>(null);
  const [uploading, setUploading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const imageOccupied = useAssetBusy("image", type, projectName, name);
  const wholeAssetOccupied = useAssetBusy("whole_asset", type, projectName, name);
  const localBusy = externalBusy || uploading || importing || restoring || deleting;
  const imageBusy = localBusy || generating || imageOccupied;
  const wholeAssetBusy = localBusy || generating || wholeAssetOccupied;
  const writing = uploading || importing || restoring || deleting;
  useEffect(() => {
    if (!writing || !onWritingChange) return;
    onWritingChange(name, true);
    return () => onWritingChange(name, false);
  }, [writing, name, onWritingChange]);
  const mergeable = libraryPreview !== undefined && type !== "product";
  const describable = asset.description.trim().length > 0;
  const staleConfirm = useStaleRegenerateConfirm({
    projectName,
    assetType: type,
    name,
    status: sheetStatus,
    hasSheet: Boolean(asset.sheetPath),
    onGenerate: () => {
      if (!localBusy && !generating && !rejectIfAssetBusy("image", type, projectName, name, t, "assets:gallery_busy_hint")) onGenerate?.(name);
    },
  });

  const handleUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || imageBusy) return;
    if (rejectIfAssetBusy("image", type, projectName, name, t)) return;
    setUploading(true);
    try {
      await API.uploadFile(projectName, type, file, name);
      await onReload?.();
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      // react-doctor-disable-next-line react-doctor/no-unowned-async-error-clear -- 上传在途时 busy 禁用入口并在开头拦截，同一卡片不会有更新的上传共享这个标志；错误走提示，不存本地 state
      setUploading(false);
    }
  };

  const openGuarded = (key: DialogKey) => {
    const dimension = key === "merge" || key === "delete" ? "whole_asset" : "image";
    if (localBusy || generating || rejectIfAssetBusy(dimension, type, projectName, name, t, "assets:gallery_busy_hint")) return;
    setDialog(key);
  };
  const closeDialog = (open: boolean) => {
    if (!open) setDialog(null);
  };

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger
          ref={moreRef}
          render={<Button variant="ghost" size="icon-sm" className="relative shrink-0" />}
          aria-label={t("assets:asset_menu_label", { name })}
        >
          <MoreHorizontal aria-hidden />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-44">
          <DropdownMenuGroup>
            {onView && <DropdownMenuItem disabled={!imageUrl} onClick={() => onView(name)}>
              <Maximize2 aria-hidden />
              {t("assets:gallery_menu_view")}
            </DropdownMenuItem>}
            {!readOnly && (
              <>
                {onGenerate && <DropdownMenuItem disabled={imageBusy || !describable} onClick={() => {
                  if (!localBusy && !generating && !rejectIfAssetBusy("image", type, projectName, name, t, "assets:gallery_busy_hint")) staleConfirm.request();
                }}>
                  <Sparkles aria-hidden />
                  {asset.sheetPath ? t("dashboard:regenerate_design") : t("dashboard:generate_design")}
                </DropdownMenuItem>}
                <DropdownMenuItem disabled={imageBusy} onClick={() => {
                  if (!localBusy && !generating && !rejectIfAssetBusy("image", type, projectName, name, t)) uploadRef.current?.click();
                }}>
                  <ImageUp aria-hidden />
                  {t("assets:upload_sheet")}
                </DropdownMenuItem>
                <DropdownMenuItem disabled={!asset.sheetPath} onClick={() => setDialog("provider-upload")}>
                  <CloudUpload aria-hidden />
                  {t("assets:provider_asset_upload")}
                </DropdownMenuItem>
                <DropdownMenuItem disabled={imageBusy} onClick={() => openGuarded("provider-assets")}>
                  <CloudDownload aria-hidden />
                  {t("assets:provider_asset_select_from_library")}
                </DropdownMenuItem>
                <DropdownMenuItem disabled={imageBusy || !imageUrl} onClick={() => openGuarded("image-edit")}>
                  <PenLine aria-hidden />
                  {t("dashboard:image_edit_action")}
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => setDialog("versions")}>
                  <History aria-hidden />
                  {t("assets:gallery_menu_versions")}
                </DropdownMenuItem>
              </>
            )}
          </DropdownMenuGroup>
          {!readOnly && libraryPreview && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuGroup>
                <DropdownMenuItem disabled={imageBusy} onClick={() => openGuarded("library")}>
                  <Library aria-hidden />
                  {t("assets:add_to_library")}
                </DropdownMenuItem>
                <DropdownMenuItem disabled={wholeAssetBusy} onClick={() => openGuarded("merge")}>
                  <Combine aria-hidden />
                  {t("assets:merge_into")}
                </DropdownMenuItem>
              </DropdownMenuGroup>
            </>
          )}
          {!readOnly && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuGroup>
                <DropdownMenuItem variant="destructive" disabled={wholeAssetBusy} onClick={() => openGuarded("delete")}>
                  <Trash2 aria-hidden />
                  {t("assets:delete")}
                </DropdownMenuItem>
              </DropdownMenuGroup>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      {!readOnly && (
        <>
          <input
            ref={uploadRef}
            type="file"
            accept=".png,.jpg,.jpeg,.webp"
            aria-label={t("assets:upload_sheet")}
            className="hidden"
            onChange={(event) => void handleUpload(event)}
          />
          {staleConfirm.dialog}
          <ProviderAssetBrowserDialog
            open={dialog === "provider-assets"}
            onOpenChange={closeDialog}
            projectName={projectName}
            resourceType={VERSION_RESOURCE[type]}
            resourceId={name}
            checkBusy={() => rejectIfAssetBusy("image", type, projectName, name, t, "assets:gallery_busy_hint") || imageBusy}
            onImportingChange={setImporting}
            onImported={() => refreshAfterWrite(projectName, t)}
          />
          <ProviderAssetUploadDialog
            open={dialog === "provider-upload"}
            onOpenChange={closeDialog}
            projectName={projectName}
            resourceType={VERSION_RESOURCE[type]}
            resourceId={name}
          />
          <ImageEditDialog
            open={dialog === "image-edit"}
            onOpenChange={closeDialog}
            projectName={projectName}
            resourceType={type}
            resourceId={name}
            hasImage={Boolean(imageUrl)}
            busy={imageBusy}
          />
          <VersionTimeMachine
            open={dialog === "versions"}
            onOpenChange={closeDialog}
            anchor={moreRef}
            projectName={projectName}
            resourceType={VERSION_RESOURCE[type]}
            resourceId={name}
            onRestore={onRestoreVersion}
            busy={externalBusy || generating || imageOccupied || uploading || importing || deleting}
            onRestoringChange={setRestoring}
            checkBusy={() => isAssetBusy("image", type, projectName, name)}
          />
          <ProjectAssetDeleteDialog
            open={dialog === "delete"}
            onOpenChange={closeDialog}
            projectName={projectName}
            assetType={type}
            name={name}
            busy={externalBusy || generating || uploading || importing || restoring}
            onDeletingChange={setDeleting}
            onMergeInstead={mergeable ? () => openGuarded("merge") : undefined}
          />
          {libraryPreview && type !== "product" && (
            <>
              <AddToLibraryDialog
                open={dialog === "library"}
                onOpenChange={closeDialog}
                resourceType={type}
                resourceId={name}
                projectName={projectName}
                preview={libraryPreview}
                busy={imageBusy}
              />
              <MergeAssetDialog
                open={dialog === "merge"}
                onOpenChange={closeDialog}
                projectName={projectName}
                assetType={type}
                name={name}
                description={asset.description}
                busy={localBusy || generating}
                writingNames={writingNames}
              />
            </>
          )}
        </>
      )}
    </>
  );
}
