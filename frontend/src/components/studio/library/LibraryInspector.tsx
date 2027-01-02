import { DERIVATIVE_CONFIG, supportsDerivatives } from "../assets/model/gallery-model";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { FolderInput, ImagePlus, Loader2, Trash2, X } from "lucide-react";
import { API } from "@/api";
import { CopyButton } from "@/components/shared/CopyButton";
import { UnsavedChangesBar } from "@/components/shared/edit-unit/UnsavedChangesBar";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { formatDate } from "@/utils/date-format";
import type { Asset } from "@/types/assets/asset";
import { ASSET_TYPE_ICON } from "../assets/model/asset-type-icons";
import { VIEW_SLOTS, type AssetViews } from "@/types/assets/asset-sheet";
import { AssetImageDialog } from "../assets/dialogs/AssetImageDialog";
import { AssetThumb } from "../assets/AssetThumb";

const IMAGE_ACCEPT = ".png,.jpg,.jpeg,.webp";
const UPDATED_AT_OPTS: Intl.DateTimeFormatOptions = { dateStyle: "medium", timeStyle: "short" };

function LibraryViews({ views, updated }: { views?: AssetViews; updated: string | null }) {
  const { t } = useTranslation("assets");
  const [preview, setPreview] = useState<{ src: string; title: string }>();
  if (!views || !Object.keys(views).length) return null;
  return <section className="space-y-1">
    <h3 className="text-xs font-medium text-muted-foreground">{t("views_title")}</h3>
    <div className="grid grid-cols-3 gap-1">
      {VIEW_SLOTS.map(slot => {
        const thumbSrc = API.getGlobalAssetUrl(views[slot] ?? null, updated, { width: 320 });
        const fullSrc = API.getGlobalAssetUrl(views[slot] ?? null, updated);
        const title = t(`views_${slot}`);
        return thumbSrc && fullSrc && <button type="button" key={slot} title={title} onClick={() => setPreview({ src: fullSrc, title })}
          className="focus-ring overflow-hidden rounded-md border border-border bg-muted/30">
          <img src={thumbSrc} alt={title} loading="lazy" className="aspect-[3/4] w-full object-contain" />
        </button>;
      })}
    </div>
    {preview && <AssetImageDialog src={preview.src} title={preview.title} alt={preview.title} onClose={() => setPreview(undefined)} />}
  </section>;
}

export function LibraryInspector({
  asset,
  closing,
  onClose,
  onApply,
  onDelete,
  onChanged,
}: {
  asset: Asset;
  closing: boolean;
  onClose: () => void;
  onApply: (asset: Asset) => void;
  onDelete: (asset: Asset) => void;
  onChanged: (asset: Asset) => void;
}) {
  const confirmLeave = useConfirmLeave();
  const { t, i18n } = useTranslation(["assets", "dashboard"]);
  useEffect(() => {
    if (closing) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented && !document.querySelector('[role="dialog"], [role="alertdialog"], [role="menu"]')) {
        confirmLeave(onClose);
      }
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [closing, confirmLeave, onClose]);

  const audioUrl = API.getGlobalAssetUrl(asset.audio_path, asset.updated_at);
  const nameId = useId();
  const descriptionId = useId();
  const voiceId = useId();
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const Icon = ASSET_TYPE_ICON[asset.type];
  const config = supportsDerivatives(asset.type) ? DERIVATIVE_CONFIG[asset.type] : null;
  const isCharacter = asset.type === "character";

  const source = useMemo<AssetFields>(
    () => ({ name: asset.name, description: asset.description, voice_style: asset.voice_style }),
    [asset.name, asset.description, asset.voice_style],
  );
  const save = useCallback(
    async (value: AssetFields): Promise<AssetFields> => {
      const name = value.name.trim();
      if (!name) throw new Error(t("name_required"));
      const { asset: saved } = await API.updateAsset(asset.id, { ...value, name });
      onChanged(saved);
      return { name: saved.name, description: saved.description, voice_style: saved.voice_style };
    },
    [asset.id, onChanged, t],
  );
  const unit = useEditUnit({ source, save, leaveTitle: t("edit_leave_title", { name: asset.name }) });

  useLeaveGuard({ dirty: false, saving: uploading, save: unit.save });

  const replaceImage = async (file: File) => {
    if (uploading || unit.status === "saving") return;
    setUploading(true);
    try {
      const { asset: updated } = await API.replaceAssetImage(asset.id, file);
      onChanged(updated);
    } catch (err) {
      useAppStore.getState().pushToast(t("replace_image_failed", { message: errMsg(err) }), "error");
    } finally {
      setUploading(false);
    }
  };

  const busy = uploading || unit.status === "saving";
  return (
    <aside aria-label={asset.name} className="glass-surface relative flex w-full flex-col overflow-hidden max-md:min-h-0 max-md:flex-1 rounded-2xl shadow-overlay">
      <header className="flex items-center gap-2 px-4 pt-3">
        <Icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <Label className="sr-only" htmlFor={nameId}>{t("field.name")}</Label>
        <Input id={nameId} value={unit.value.name} className="min-w-0 flex-1 border-transparent bg-transparent text-base font-semibold shadow-none hover:border-input"
          onChange={event => {
            const name = event.target.value;
            unit.setValue(prev => ({ ...prev, name }));
          }} />
        <Button variant="ghost" size="icon-sm" className="max-md:size-11" aria-label={t("dashboard:studio_inspector_close")}
          onClick={() => confirmLeave(onClose)}><X aria-hidden /></Button>
      </header>
      <div className="min-h-0 overflow-y-auto p-4" role="region" aria-label={t("details_label", { name: asset.name })}>
        <div className="flex flex-col gap-5">
          <div className="flex flex-col gap-2">
            <AssetThumb type={asset.type} preview eager
              imageUrl={API.getGlobalAssetUrl(asset.image_path, asset.updated_at, { width: 1280 })}
              alt={t("asset_image_alt", { name: asset.name })}
              fallback={<Icon aria-hidden className="size-10" />}
              className="rounded-lg border border-border"
            />
            <div className="self-center">
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => fileRef.current?.click()}
              >
                {uploading ? (
                  <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
                ) : (
                  <ImagePlus aria-hidden data-icon="inline-start" />
                )}
                {t(asset.image_path ? "replace_image_action" : "upload_image_action")}
              </Button>
            </div>
            <input
              ref={fileRef}
              type="file"
              accept={IMAGE_ACCEPT}
              hidden
              disabled={busy}
              aria-label={t("upload_image_action")}
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = "";
                if (file) void replaceImage(file);
              }}
            />
          </div>
          {isCharacter && <LibraryViews views={asset.views} updated={asset.updated_at} />}
          {config && asset.derivatives.length > 0 && (
            <section className="space-y-2">
              <h3 className="text-sm font-medium">{t(`${config.prefix}derivatives_with_count`, { n: asset.derivatives.length })}</h3>
              <ul className="grid grid-cols-2 gap-3">
                {asset.derivatives.map((derivative) => (
                  <li key={derivative.name} className="flex min-w-0 flex-col gap-1">
                    <AssetThumb type={asset.type}
                      imageUrl={API.getGlobalAssetUrl(derivative.image_path, asset.updated_at, { width: 320 })}
                      alt={t(`${config.prefix}library_derivative_thumb`, { name: derivative.name })}
                      fallback={<span className="px-2 text-center text-xs">{t(`${config.prefix}derivative_no_sheet`)}</span>}
                      className="rounded-md border border-border"
                    />
                    <TruncatedText text={derivative.name} className="text-sm font-medium" />
                    {isCharacter && <LibraryViews views={derivative.views} updated={asset.updated_at} />}
                    {derivative.description && (
                      <span className="line-clamp-3 text-xs text-muted-foreground">{derivative.description}</span>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={descriptionId}>{t("field.description")}</Label>
            <Textarea
              id={descriptionId}
              value={unit.value.description}
              onChange={(event) => {
                const description = event.target.value;
                unit.setValue((prev) => ({ ...prev, description }));
              }}
            />
          </div>
          {isCharacter && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={voiceId}>{t("field.voice_style")}</Label>
              <Input
                id={voiceId}
                value={unit.value.voice_style}
                onChange={(event) => {
                  const voiceStyle = event.target.value;
                  unit.setValue((prev) => ({ ...prev, voice_style: voiceStyle }));
                }}
              />
            </div>
          )}
          {isCharacter && audioUrl && (
            <audio controls preload="none" src={audioUrl} aria-label={t("reference_audio")} className="w-full" />
          )}
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5 text-xs text-muted-foreground">
            {asset.source_project && <>
              <dt>{t("source_project")}</dt>
              <dd className="min-w-0 break-words">
                <SourceProject name={asset.source_project} title={asset.source_project_title} />
              </dd>
            </>}
            <dt>{t("updated_at")}</dt>
            <dd className="tabular-nums">{formatDate(asset.updated_at, i18n.language, UPDATED_AT_OPTS)}</dd>
          </dl>
        </div>
        <footer className="mt-5 flex flex-wrap items-center justify-between gap-2 border-t pt-4">
          <Button variant="destructive" disabled={busy || unit.dirty} onClick={() => onDelete(asset)}>
            <Trash2 aria-hidden />{t("delete")}
          </Button>
          <Button variant="outline" disabled={busy || unit.dirty} onClick={() => onApply(asset)}>
            <FolderInput aria-hidden />{t("apply_to_project")}
          </Button>
        </footer>
      </div>
      <UnsavedChangesBar unit={unit} busy={uploading} className="mx-4 mb-4 shrink-0" />
    </aside>
  );
}

interface AssetFields {
  name: string;
  description: string;
  voice_style: string;
}

function SourceProject({ name, title }: { name: string; title?: string | null }) {
  const { t } = useTranslation("assets");
  if (title) return title;
  if (title === undefined) return name;
  return (
    <span className="flex min-w-0 flex-col gap-0.5">
      <span>{t("source_project_unavailable")}</span>
      <span className="flex min-w-0 items-center gap-1 text-xs text-muted-foreground">
        <span className="min-w-0 font-mono break-all">{name}</span>
        <CopyButton text={name} label={t("source_project_copy_id")} />
      </span>
    </span>
  );
}
