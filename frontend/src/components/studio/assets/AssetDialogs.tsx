import { SaveToGlobal } from "../shared/SaveToGlobal";
import { useAssetDialog } from "./dialogs/useAssetDialog";
import { Suspense, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  CloudDownload,
  CloudUpload,
  Combine,
  Library,
  MoreHorizontal,
  Trash2,
} from "lucide-react";
import { AddToLibraryDialog, type LibraryImportPreview } from "./dialogs/AddToLibraryDialog";
import type { ProviderAssetBrowserDialogProps } from "./dialogs/ProviderAssetBrowserDialog";
import { lazyNamed } from "@/utils/lazy-component";
import { AssetRowsSkeleton } from "../shared/StudioSkeleton";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { rejectIfAssetBusy, useAssetBusy } from "./model/assetBusyGuard";
import { VERSION_RESOURCE, type GalleryAsset } from "./model/gallery-model";
import { MergeAssetDialog } from "./dialogs/MergeAssetDialog";
import { ProjectAssetDeleteDialog } from "./dialogs/ProjectAssetDeleteDialog";

const Browse = lazyNamed(() => import("./dialogs/ProviderAssetBrowserDialog"), "ProviderAssetBrowserDialog");
const Upload = lazyNamed(() => import("./dialogs/ProviderAssetUploadDialog"), "ProviderAssetUploadDialog");

type DialogKey = "library" | "merge" | "delete" | "provider-assets" | "provider-upload";

interface MenuProps {
  projectName: string;
  asset: GalleryAsset;
  hasImage: boolean;
  generating: boolean;
  busy: boolean;
  libraryPreview?: LibraryImportPreview;
  onWritingChange: (writing: boolean) => void;
}

export function AssetDialogs({
  projectName, asset, hasImage, generating, busy: externalBusy, libraryPreview, onWritingChange,
}: MenuProps) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const { type, name } = asset;
  const { dialog, showDialog, control } = useAssetDialog<DialogKey>();
  const [importing, setImporting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const imageOccupied = useAssetBusy("image", type, projectName, name);
  const wholeAssetOccupied = useAssetBusy("whole_asset", type, projectName, name);
  const localBusy = externalBusy || importing || deleting;
  const imageBusy = localBusy || generating || imageOccupied;
  const wholeAssetBusy = localBusy || generating || wholeAssetOccupied;
  const writing = importing || deleting;
  useEffect(() => {
    if (!writing) return;
    onWritingChange(true);
    return () => onWritingChange(false);
  }, [writing, onWritingChange]);
  const mergeable = libraryPreview !== undefined && type !== "product";
  const openGuarded = (key: DialogKey) => {
    const dimension = key === "merge" || key === "delete" ? "whole_asset" : "image";
    if (localBusy || generating || rejectIfAssetBusy(dimension, type, projectName, name, t, "assets:gallery_busy_hint")) return;
    showDialog(key);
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
            {hasImage && <SaveToGlobal project={projectName} resource={VERSION_RESOURCE[type]} id={name} />}
            <DropdownMenuItem disabled={!asset.sheetPath} onClick={() => showDialog("provider-upload")}>
              <CloudUpload aria-hidden />
              {t("assets:provider_asset_upload")}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={imageBusy} onClick={() => openGuarded("provider-assets")}>
              <CloudDownload aria-hidden />
              {t("assets:provider_asset_select_from_library")}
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
      <ProviderDialog
        dialog={dialog}
        {...control}
        projectName={projectName}
        resourceType={VERSION_RESOURCE[type]}
        resourceId={name}
        checkBusy={() => rejectIfAssetBusy("image", type, projectName, name, t, "assets:gallery_busy_hint") || imageBusy}
        onImportingChange={setImporting}
        onImported={() => refreshAfterWrite(projectName, t)}
      />
      {dialog === "delete" && <ProjectAssetDeleteDialog {...control}
        projectName={projectName}
        assetType={type}
        name={name}
        busy={externalBusy || generating || importing}
        onDeletingChange={setDeleting}
        onMergeInstead={mergeable ? () => openGuarded("merge") : undefined}
      />}
      {libraryPreview && type !== "product" && (
        <>
          {dialog === "library" && <AddToLibraryDialog {...control}
            resourceType={type}
            resourceId={name}
            projectName={projectName}
            preview={libraryPreview}
            busy={imageBusy}
          />}
          {dialog === "merge" && <MergeAssetDialog {...control}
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

export function ProviderDialog({ dialog, ...props }: ProviderAssetBrowserDialogProps & { dialog: string | null }) {
  if (dialog !== "provider-assets" && dialog !== "provider-upload") return null;
  return <Suspense fallback={<AssetRowsSkeleton />}>
    {dialog === "provider-assets" ? <Browse {...props} /> : <Upload {...props} />}
  </Suspense>;
}
