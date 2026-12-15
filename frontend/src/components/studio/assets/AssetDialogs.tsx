import { Suspense, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  CloudDownload,
  CloudUpload,
  Combine,
  ImageUp,
  Library,
  MoreHorizontal,
  PenLine,
  Trash2,
} from "lucide-react";
import { API } from "@/api";
import { AddToLibraryDialog, type LibraryImportPreview } from "./dialogs/AddToLibraryDialog";
import type { ProviderAssetBrowserDialogProps } from "./dialogs/ProviderAssetBrowserDialog";
import { lazyNamed } from "@/utils/lazy-component";
import { AssetRowsSkeleton } from "../shared/StudioSkeleton";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { ImageEditDialog } from "./dialogs/ImageEditDialog";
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
import { rejectIfAssetBusy, useAssetBusy } from "./model/assetBusyGuard";
import { VERSION_RESOURCE, type GalleryAsset } from "./model/gallery-model";
import { MergeAssetDialog } from "./dialogs/MergeAssetDialog";
import { ProjectAssetDeleteDialog } from "./dialogs/ProjectAssetDeleteDialog";

const Browse = lazyNamed(() => import("./dialogs/ProviderAssetBrowserDialog"), "ProviderAssetBrowserDialog");
const Upload = lazyNamed(() => import("./dialogs/ProviderAssetUploadDialog"), "ProviderAssetUploadDialog");

type DialogKey = "image-edit" | "library" | "merge" | "delete" | "provider-assets" | "provider-upload";

interface MenuProps {
  projectName: string;
  asset: GalleryAsset;
  imageUrl: string | null;
  generating: boolean;
  busy: boolean;
  libraryPreview?: LibraryImportPreview;
  onWritingChange: (writing: boolean) => void;
}

export function AssetDialogs({
  projectName, asset, generating, busy: externalBusy, libraryPreview, onWritingChange, imageUrl,
}: MenuProps) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const { type, name } = asset;
  const uploadRef = useRef<HTMLInputElement>(null);
  const [dialog, setDialog] = useState<DialogKey | null>(null);
  const [uploading, setUploading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const imageOccupied = useAssetBusy("image", type, projectName, name);
  const wholeAssetOccupied = useAssetBusy("whole_asset", type, projectName, name);
  const localBusy = externalBusy || uploading || importing || deleting;
  const imageBusy = localBusy || generating || imageOccupied;
  const wholeAssetBusy = localBusy || generating || wholeAssetOccupied;
  const writing = uploading || importing || deleting;
  useEffect(() => {
    if (!writing) return;
    onWritingChange(true);
    return () => onWritingChange(false);
  }, [writing, onWritingChange]);
  const mergeable = libraryPreview !== undefined && type !== "product";
  const handleUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || imageBusy) return;
    if (rejectIfAssetBusy("image", type, projectName, name, t)) return;
    setUploading(true);
    try {
      await API.uploadFile(projectName, type, file, name);
      await refreshAfterWrite(projectName, t);
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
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
          render={<Button variant="ghost" size="icon-sm" className="relative shrink-0" />}
          aria-label={t("assets:asset_menu_label", { name })}
        >
          <MoreHorizontal aria-hidden />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-44">
          <DropdownMenuGroup>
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
          </DropdownMenuGroup>
          {libraryPreview && (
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
          <DropdownMenuSeparator />
          <DropdownMenuGroup>
            <DropdownMenuItem variant="destructive" disabled={wholeAssetBusy} onClick={() => openGuarded("delete")}>
              <Trash2 aria-hidden />
              {t("assets:delete")}
            </DropdownMenuItem>
          </DropdownMenuGroup>
        </DropdownMenuContent>
      </DropdownMenu>
      <input
        ref={uploadRef}
        type="file"
        accept=".png,.jpg,.jpeg,.webp"
        aria-label={t("assets:upload_sheet")}
        className="hidden"
        onChange={(event) => void handleUpload(event)}
      />
      <ProviderDialog
        dialog={dialog}
        onOpenChange={closeDialog}
        projectName={projectName}
        resourceType={VERSION_RESOURCE[type]}
        resourceId={name}
        checkBusy={() => rejectIfAssetBusy("image", type, projectName, name, t, "assets:gallery_busy_hint") || imageBusy}
        onImportingChange={setImporting}
        onImported={() => refreshAfterWrite(projectName, t)}
      />
      {dialog === "image-edit" && <ImageEditDialog open
        onOpenChange={closeDialog}
        projectName={projectName}
        resourceType={type}
        resourceId={name}
        hasImage={Boolean(imageUrl)}
        busy={imageBusy}
      />}
      {dialog === "delete" && <ProjectAssetDeleteDialog open
        onOpenChange={closeDialog}
        projectName={projectName}
        assetType={type}
        name={name}
        busy={externalBusy || generating || uploading || importing}
        onDeletingChange={setDeleting}
        onMergeInstead={mergeable ? () => openGuarded("merge") : undefined}
      />}
      {libraryPreview && type !== "product" && (
        <>
          {dialog === "library" && <AddToLibraryDialog open
            onOpenChange={closeDialog}
            resourceType={type}
            resourceId={name}
            projectName={projectName}
            preview={libraryPreview}
            busy={imageBusy}
          />}
          {dialog === "merge" && <MergeAssetDialog open
            onOpenChange={closeDialog}
            projectName={projectName}
            assetType={type}
            name={name}
            description={asset.description}
            busy={localBusy || generating}
          />}
        </>
      )}
    </>
  );
}

export function ProviderDialog({ dialog, ...props }: Omit<ProviderAssetBrowserDialogProps, "open"> & { dialog: string | null }) {
  if (dialog !== "provider-assets" && dialog !== "provider-upload") return null;
  return <Suspense fallback={<AssetRowsSkeleton />}>
    {dialog === "provider-assets" ? <Browse open {...props} /> : <Upload open {...props} />}
  </Suspense>;
}
