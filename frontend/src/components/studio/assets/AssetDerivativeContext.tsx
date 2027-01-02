import { SaveToGlobal } from "../shared/SaveToGlobal";
import { useAssetDialog } from "./dialogs/useAssetDialog";
import { useRef, useState } from "react";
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
  Trash2,
  X,
} from "lucide-react";
import { API, derivativeResourceId } from "@/api";
import { ProviderDialog } from "./AssetDialogs";
import { CopyButton } from "@/components/shared/CopyButton";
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
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { normalizeAssetName } from "@/utils/reference-mentions";
import type { DerivativeOwnerType } from "@/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { DERIVATIVE_CONFIG } from "./model/gallery-model";
import type { SheetSelection } from "./sheet-generation";
import { useTrackWrite } from "./model/useAssetWrites";

type RowDialog = "delete" | "provider-assets" | "provider-upload";

export function AssetDerivativeContext({
  studio, projectName, assetType, ownerName, name, referenced, busy, hasImage,
  rejectIfBusy, onEdit, onUpload, onImportingChange,
}: {
  studio: SheetSelection;
  projectName: string;
  assetType: DerivativeOwnerType;
  ownerName: string;
  name: string;
  referenced: boolean | null;
  busy: boolean;
  hasImage: boolean;
  rejectIfBusy: () => boolean;
  onEdit: () => void;
  onUpload: () => void;
  onImportingChange: (value: boolean) => void;
}) {
  const { t } = useTranslation(["assets", "common", "dashboard"]);
  const { prefix, resource } = DERIVATIVE_CONFIG[assetType];
  const resourceId = derivativeResourceId(ownerName, name);
  const token = `@[${resourceId}]`;
  const renameInputRef = useRef<HTMLInputElement>(null);
  const track = useTrackWrite();
  const { dialog, showDialog, control } = useAssetDialog<RowDialog>();
  const [renaming, setRenaming] = useState(false);
  const [renameDraft, setRenameDraft] = useState("");
  const [pending, setPending] = useState(false);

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
      await API.renameAssetDerivative(projectName, assetType, ownerName, name, next);
      if (await refreshAfterWrite(projectName, t) === "success") studio.selectDerivative(next, name);
    });
    if (ok) setRenaming(false);
  };

  const handleDelete = async () => {
    const ok = await run(async () => {
      await API.deleteAssetDerivative(projectName, assetType, ownerName, name);
      if (await refreshAfterWrite(projectName, t) === "success") studio.selectDerivative(null, name);
    });
    if (ok) control.onOpenChange(false);
  };

  const openGuarded = (key: RowDialog) => {
    if (!rejectIfBusy()) showDialog(key);
  };

  return (
    <div className="flex min-w-0 items-center gap-1 rounded-lg bg-muted/60 px-2 py-1">
      {renaming ? (
        <form
          className="flex min-w-0 flex-1 items-center gap-1"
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
          <Button type="submit" variant="ghost" size="icon-sm" disabled={busy} aria-label={t("assets:derivative_rename_confirm")}>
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
        <>
          <code className="min-w-0 flex-1 truncate font-mono text-xs" title={token}>{token}</code>
          <CopyButton text={token} label={t("assets:derivative_copy_token", { token })} />
          <span className="max-w-[40%] truncate text-xs text-muted-foreground">
            {t(referenced === null ? "assets:derivative_reference_unknown"
              : referenced ? "assets:derivative_referenced" : "assets:derivative_unreferenced")}
          </span>
          <Button variant="ghost" size="icon-xs" disabled={busy} onClick={startRename}
            aria-label={t(`assets:${prefix}derivative_rename`)} title={t(`assets:${prefix}derivative_rename`)}>
            <Pencil aria-hidden />
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<Button variant="ghost" size="icon-sm" className="shrink-0" />}
              aria-label={t("assets:derivative_menu_label", { name })}
            >
              <MoreHorizontal aria-hidden />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="min-w-40">
              <DropdownMenuGroup>
                {hasImage && <SaveToGlobal project={projectName} resource={resource} id={resourceId} />}
                <DropdownMenuItem disabled={busy} onClick={onUpload}>
                  <ImageUp aria-hidden />
                  {t(`assets:${prefix}derivative_upload`)}
                </DropdownMenuItem>
                <DropdownMenuItem disabled={!hasImage} onClick={() => showDialog("provider-upload")}>
                  <CloudUpload aria-hidden />
                  {t("assets:provider_asset_upload")}
                </DropdownMenuItem>
                <DropdownMenuItem disabled={busy} onClick={() => openGuarded("provider-assets")}>
                  <CloudDownload aria-hidden />
                  {t("assets:provider_asset_select_from_library")}
                </DropdownMenuItem>
                <DropdownMenuItem disabled={busy || !hasImage} onClick={onEdit}>
                  <PenLine aria-hidden />
                  {t("dashboard:image_edit_action")}
                </DropdownMenuItem>
              </DropdownMenuGroup>
              <DropdownMenuSeparator />
              <DropdownMenuGroup>
                <DropdownMenuItem variant="destructive" disabled={busy} onClick={() => openGuarded("delete")}>
                  <Trash2 aria-hidden />
                  {t("assets:delete")}
                </DropdownMenuItem>
              </DropdownMenuGroup>
            </DropdownMenuContent>
          </DropdownMenu>
        </>
      )}
      <ProviderDialog
        dialog={dialog}
        {...control}
        projectName={projectName}
        resourceType={resource}
        resourceId={resourceId}
        checkBusy={rejectIfBusy}
        onImportingChange={onImportingChange}
        onImported={() => refreshAfterWrite(projectName, t)}
      />
      <AlertDialog
        open={dialog === "delete" && control.open}
        onOpenChangeComplete={dialog === "delete" ? control.onOpenChangeComplete : undefined}
        onOpenChange={(open) => {
          if (!open && !pending) control.onOpenChange(false);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t(`assets:${prefix}derivative_delete_title`, { name })}</AlertDialogTitle>
          </AlertDialogHeader>
          <AlertDialogBody tabIndex={0} role="region" aria-label={t(`assets:${prefix}derivative_delete_title`, { name })}>
            <AlertDialogDescription>
              {t(
                referenced === true
                  ? `assets:${prefix}derivative_delete_description_referenced`
                  : referenced === null
                    ? `assets:${prefix}derivative_delete_description_unknown`
                    : `assets:${prefix}derivative_delete_description`,
                { token },
              )}
            </AlertDialogDescription>
          </AlertDialogBody>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={pending}>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" disabled={busy} onClick={() => void handleDelete()}>
              {pending ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
              {t("assets:delete")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
