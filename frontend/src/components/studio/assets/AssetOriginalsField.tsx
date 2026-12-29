import { materialsApi } from "@/api/materials";
import { PickerButton } from "../materials/MaterialPickerDialog";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ImagePlus, Loader2, Upload, X } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { errMsg } from "@/utils/async";
import { buildEntityRevisionKey } from "@/utils/projects/project-changes";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { updateAssetFields } from "./model/asset-editor-model";
import { rejectIfAssetBusy } from "./model/assetBusyGuard";
import { AssetImageDialog } from "./dialogs/AssetImageDialog";
import { useTrackWrite } from "./model/useAssetWrites";

const IMAGE_ACCEPT = ".png,.jpg,.jpeg,.webp";

type OriginalsAssetType = "character" | "product";

interface AssetOriginalsFieldProps {
  projectName: string;
  name: string;
  assetType: OriginalsAssetType;
  paths: string[];
  busy?: boolean;
}

export function AssetOriginalsField({
  projectName,
  name,
  assetType,
  paths,
  busy = false,
}: AssetOriginalsFieldProps) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const inputRef = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<"upload" | "remove" | null>(null);
  const uploading = pending === "upload";
  const disabled = busy || pending !== null;
  const [viewing, setViewing] = useState<string | null>(null);
  const viewingIndex = viewing === null ? -1 : paths.indexOf(viewing);
  if (viewing !== null && viewingIndex < 0) setViewing(null);
  const track = useTrackWrite();
  const fingerprints = useProjectsStore((s) => s.assetFingerprints);
  const multiple = assetType === "product";
  const urls = paths.map((path) => API.getFileUrl(projectName, path, fingerprints[path] ?? null));
  const thumbUrls = paths.map((path) =>
    API.getFileUrl(projectName, path, fingerprints[path] ?? null, { width: multiple ? 160 : 640 }),
  );
  const altOf = (index: number) =>
    multiple ? t("assets:original_alt_indexed", { name, index: index + 1 }) : t("assets:original_alt", { name });
  const uploadLabel = multiple
    ? t("dashboard:product_upload_refs")
    : paths.length > 0
      ? t("assets:original_replace")
      : t("assets:original_upload");

  const rejectIfImageBusy = () =>
    assetType === "character" && rejectIfAssetBusy("image", assetType, projectName, name, t, "assets:gallery_busy_hint");

  const refresh = () =>
    refreshAfterWrite(projectName, t, { invalidateKeys: [buildEntityRevisionKey(assetType, name)] });

  const remove = async (index: number) => {
    if (disabled || rejectIfImageBusy()) return;
    const patch = multiple
      ? { reference_images: paths.filter((_, i) => i !== index) }
      : { reference_image: "" };
    setPending("remove");
    try {
      await track(updateAssetFields(projectName, assetType, name, patch).then(refresh));
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setPending(null);
    }
  };

  const openFilePicker = () => {
    if (!disabled && !rejectIfImageBusy()) inputRef.current?.click();
  };

  const upload = async (files: File[], rethrow = false) => {
    if (files.length === 0 || disabled) return;
    if (rejectIfImageBusy()) {
      if (rethrow) throw new Error(t("assets:gallery_busy_hint"));
      return;
    }
    setPending("upload");
    let uploaded = 0;
    try {
      await track(
        (async () => {
          for (const file of files) {
            await API.uploadFile(projectName, multiple ? "product_ref" : "character_ref", file, name);
            uploaded += 1;
          }
        })(),
      );
    } catch (err) {
      if (rethrow) throw err;
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      if (uploaded > 0) await track(refresh());
      setPending(null);
    }
  };

  const uploadIcon = uploading ? (
    <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
  ) : multiple ? (
    <ImagePlus aria-hidden data-icon="inline-start" />
  ) : (
    <Upload aria-hidden data-icon="inline-start" />
  );

  return (
    <div className="flex flex-col gap-2">
      {urls.length > 0 ? (
        <ul className="flex flex-wrap gap-2">
          {thumbUrls.map((url, index) => {
            const removeLabel = multiple
              ? t("assets:original_remove_indexed", { name, index: index + 1 })
              : t("assets:original_remove", { name });
            return (
              <li key={paths[index]} className="relative">
                <button
                  type="button"
                  onClick={() => setViewing(paths[index])}
                  aria-label={t("assets:view_image", { name: altOf(index) })}
                  className="focus-ring block overflow-hidden rounded-md border border-border"
                >
                  <img
                    src={url}
                    alt={altOf(index)}
                    className={multiple ? "size-16 object-cover" : "h-28 w-auto max-w-full object-cover"}
                  />
                </button>
                <Tooltip>
                  <TooltipTrigger
                    render={<button type="button" disabled={disabled} />}
                    aria-label={removeLabel}
                    onClick={() => void remove(index)}
                    className="focus-ring absolute right-1 top-1 flex size-6 items-center justify-center rounded-full bg-black/65 text-white hover:bg-black/85 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <X aria-hidden className="size-4" />
                  </TooltipTrigger>
                  <TooltipContent>{removeLabel}</TooltipContent>
                </Tooltip>
              </li>
            );
          })}
        </ul>
      ) : (
        <button
          type="button"
          onClick={openFilePicker}
          disabled={disabled}
          className="focus-ring flex w-full items-center justify-center gap-2 rounded-lg border border-dashed border-border px-3 py-4 text-sm text-muted-foreground transition-colors hover:text-foreground disabled:cursor-not-allowed disabled:opacity-50"
        >
          {uploading ? <Loader2 aria-hidden className="size-4 animate-spin" /> : <Upload aria-hidden className="size-4" />}
          {uploadLabel}
        </button>
      )}
      {urls.length > 0 && (
        <div>
          <Button variant="outline" size="sm" onClick={openFilePicker} disabled={disabled}>
            {uploadIcon}
            {uploadLabel}
          </Button>
        </div>
      )}
      <PickerButton projectName={projectName} purpose="reference_image" disabled={disabled} multiple={multiple}
        onPick={async items => upload(await Promise.all(items.map(item => materialsApi.file(projectName, item))), true)} />
      <input
        ref={inputRef}
        type="file"
        accept={IMAGE_ACCEPT}
        multiple={multiple}
        aria-label={uploadLabel}
        onChange={(e) => { void upload(Array.from(e.target.files ?? [])); e.target.value = ""; }}
        className="hidden"
      />
      <AssetImageDialog
        src={viewingIndex >= 0 ? urls[viewingIndex] : null}
        title={viewingIndex >= 0 ? altOf(viewingIndex) : ""}
        alt={viewingIndex >= 0 ? altOf(viewingIndex) : ""}
        onClose={() => setViewing(null)}
      />
    </div>
  );
}
