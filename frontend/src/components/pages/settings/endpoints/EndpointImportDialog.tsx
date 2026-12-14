import { useEffect, useRef, useState } from "react";
import { CircleAlert, Loader2, TriangleAlert, Upload } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useAppStore } from "@/stores/app-store";
import { voidCall } from "@/utils/async";
import type {
  AnyEndpointDefinition,
  ComfyuiMediaType,
  EndpointImportShape,
  EndpointValidateResponse,
} from "@/types";
import { formatNameList } from "@/utils/list-format";
import { EndpointDuplicateChoices } from "./EndpointDuplicateChoices";

const SHAPE_NOTICE_KEYS: Partial<Record<EndpointImportShape, string>> = {
  comfyui_api_workflow: "ce_import_shape_comfyui_api",
  comfyui_ui_workflow: "ce_import_shape_comfyui_ui",
};

const MEDIA_TYPES: readonly ComfyuiMediaType[] = ["video", "image"];

export function EndpointImportDialog({
  open,
  workflowOnly,
  fileName,
  definition: detectedDefinition,
  validation: result,
  busy,
  saving,
  pending,
  mediaType,
  onSource,
  onSourceChange,
  onMediaTypeChange,
  onCreateCopy,
  onOverwrite,
  onBindNodes,
  onCancel,
}: {
  open: boolean;
  workflowOnly?: boolean;
  fileName: string;
  definition: AnyEndpointDefinition | null;
  validation: EndpointValidateResponse | null;
  busy: boolean;
  saving: boolean;
  pending: boolean;
  onSourceChange: () => void;
  onSource: (text: string, fileName: string) => void;
  mediaType: ComfyuiMediaType;
  onMediaTypeChange: (mediaType: ComfyuiMediaType) => void;
  onCreateCopy: () => void;
  onOverwrite: (id: number) => void;
  onBindNodes: () => void;
  onCancel: () => void;
}) {
  const { t, i18n } = useTranslation(["dashboard", "common"]);
  const [source, setSource] = useState({ text: "", fileName: "" });
  const fileRef = useRef<HTMLInputElement>(null);
  const sourceSeq = useRef(0);

  useEffect(() => () => { sourceSeq.current++; }, []);

  const changeSource = (text: string) => {
    sourceSeq.current++;
    setSource({ text, fileName: "" });
    onSourceChange();
  };

  const schemaVersion = result?.schema_version;
  const minAppVersion = result?.min_app_version;
  const shapeNoticeKey = result ? SHAPE_NOTICE_KEYS[result.import_shape] : undefined;
  const isRawWorkflow = result?.import_shape === "comfyui_api_workflow";
  const toBindings = detectedDefinition?.kind === "comfyui";
  const errors = (result?.errors ?? []).filter(
    (issue) => !(isRawWorkflow && issue.code === "comfyui_binding_required"),
  );
  const wrongKind = workflowOnly && result && !toBindings && errors.length === 0;
  const hasErrors = errors.length > 0 || !!wrongKind;

  const subtitle = [
    fileName || (result || pending ? t("ce_import_pasted") : ""),
    detectedDefinition?.meta?.name,
    detectedDefinition?.meta?.version ? `v${detectedDefinition.meta.version}` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <Dialog
      open={open}
      onOpenChange={(next: boolean) => {
        if (!next && !busy) onCancel();
      }}
    >
      <DialogContent size="lg" showCloseButton={false}>
        <DialogHeader>
          <DialogTitle>{t(workflowOnly ? "provider_import_workflow" : "ce_import_title")}</DialogTitle>
          {subtitle && <DialogDescription>{subtitle}</DialogDescription>}
        </DialogHeader>
        <DialogBody>
          <div className="flex flex-col gap-4">
            <div className="flex flex-col gap-2">
              <p className="text-sm text-muted-foreground">{t(workflowOnly ? "provider_workflow_hint" : "ce_import_source_desc")}</p>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy || pending}
                  onClick={() => fileRef.current?.click()}
                >
                  <Upload aria-hidden data-icon="inline-start" />
                  {t("ce_import_pick_file")}
                </Button>
                <input
                  ref={fileRef}
                  type="file"
                  accept="application/json,.json"
                  className="hidden"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    event.target.value = "";
                    if (!file) return;
                    changeSource("");
                    const pick = sourceSeq.current;
                    voidCall(
                      file.text().then((text) => {
                        if (pick !== sourceSeq.current) return;
                        setSource({ text, fileName: file.name });
                        onSource(text, file.name);
                      }),
                      () => {
                        if (pick === sourceSeq.current) useAppStore.getState().pushToast(t("common:load_failed"), "error");
                      },
                    );
                  }}
                />
                <span className="text-xs text-muted-foreground">{t("ce_import_or_paste")}</span>
              </div>
              <Textarea
                mono
                className="min-h-28"
                aria-label={t("ce_import_paste_label")}
                placeholder={t("ce_import_paste_placeholder")}
                spellCheck={false}
                translate="no"
                readOnly={busy && !pending}
                value={source.text}
                onChange={(event) => changeSource(event.target.value)}
              />
              <div className="flex justify-end">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy || pending || source.text.trim() === ""}
                  onClick={() => onSource(source.text, source.fileName)}
                >
                  {t("ce_import_detect")}
                </Button>
              </div>
            </div>

            {pending && (
              <p className="flex items-center gap-2 text-sm text-muted-foreground">
                <Loader2 aria-hidden className="size-4 animate-spin text-primary" />
                {t("common:loading")}
              </p>
            )}

            {shapeNoticeKey && <p className="rounded-md border border-border px-3 py-2 text-sm text-subtle-foreground">{t(shapeNoticeKey)}</p>}

            {schemaVersion && schemaVersion.level !== "direct" && (
              <p className="rounded-md border border-border px-3 py-2 text-sm text-subtle-foreground">
                {t("ce_import_schema_mismatch", {
                  file: schemaVersion.file ?? t("ce_import_schema_unknown"),
                  current: schemaVersion.current,
                })}
              </p>
            )}

            {minAppVersion && !minAppVersion.satisfied && (
              <p className="flex items-start gap-2 rounded-md border border-border px-3 py-2 text-sm text-subtle-foreground">
                <TriangleAlert aria-hidden className="mt-0.5 size-4 shrink-0 text-warn" />
                <span>
                  {t("ce_import_requires_newer_app", {
                    required: minAppVersion.required,
                    current: minAppVersion.current,
                  })}
                </span>
              </p>
            )}

            {isRawWorkflow && (
              <div className="flex flex-col gap-2">
                <span id="ce-import-media-type" className="text-sm font-medium">
                  {t("ce_import_media_type")}
                </span>
                <ToggleGroup
                  aria-labelledby="ce-import-media-type"
                  variant="outline"
                  size="sm"
                  value={[mediaType]}
                  disabled={busy}
                  onValueChange={(next: string[]) => {
                    const picked = MEDIA_TYPES.find((media) => media === next[0]);
                    if (picked) onMediaTypeChange(picked);
                  }}
                >
                  {MEDIA_TYPES.map((media) => (
                    <ToggleGroupItem key={media} value={media}>
                      {t(media === "image" ? "endpoint_image_group" : "endpoint_video_group")}
                    </ToggleGroupItem>
                  ))}
                </ToggleGroup>
                <span className="text-xs text-muted-foreground">{t("ce_import_media_type_note")}</span>
              </div>
            )}

            {result && (errors.length > 0 || result.warnings.length > 0) && (
              <ul className="flex flex-col gap-1.5">
                {errors.map((issue) => (
                  <li key={`e-${issue.path}-${issue.code}`} className="flex items-start gap-2 text-sm text-subtle-foreground">
                    <CircleAlert aria-hidden className="mt-0.5 size-4 shrink-0 text-warn" />
                    <span>{issue.message}</span>
                  </li>
                ))}
                {result.warnings.map((issue) => (
                  <li key={`w-${issue.path}-${issue.code}`} className="flex items-start gap-2 text-sm text-subtle-foreground">
                    <TriangleAlert aria-hidden className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                    <span>{issue.message}</span>
                  </li>
                ))}
              </ul>
            )}

            {(result?.hints?.base_url || (result?.hints?.suggested_models?.length ?? 0) > 0) && (
              <div className="flex flex-col gap-1 text-sm text-muted-foreground">
                {result?.hints?.base_url && <p>{t("ce_import_hint_base_url", { url: result.hints.base_url })}</p>}
                {result?.hints?.suggested_models && result.hints.suggested_models.length > 0 && (
                  <p>
                    {t("ce_import_hint_models", {
                      models: formatNameList(
                        result.hints.suggested_models.map((m) => m.label ?? m.id),
                        i18n.language,
                      ),
                    })}
                  </p>
                )}
              </div>
            )}

            {wrongKind && <p role="alert" className="text-sm text-warn">{t("provider_workflow_hint")}</p>}
            {result && !toBindings && !workflowOnly && (
              <EndpointDuplicateChoices
                duplicates={result.duplicates}
                disabled={busy || hasErrors}
                onOverwrite={onOverwrite}
              />
            )}
          </div>
        </DialogBody>
        <DialogFooter>
          {hasErrors && <p className="mr-auto self-center text-sm text-warn">{t("ce_import_blocked")}</p>}
          <Button variant="outline" onClick={onCancel} disabled={saving}>
            {t("common:cancel")}
          </Button>
          <Button
            disabled={busy || hasErrors || !detectedDefinition || result === null}
            onClick={toBindings ? onBindNodes : onCreateCopy}
          >
            {busy && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {toBindings
              ? t("ce_import_to_bindings")
              : result && result.duplicates.length > 0
                ? t("ce_import_create_copy")
                : t("ce_import_create")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
