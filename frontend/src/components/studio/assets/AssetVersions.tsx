import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2, Trash2 } from "lucide-react";
import { cn } from "cn";
import { API, type VersionInfo } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { errMsg } from "@/utils/async";
import { dismissOnEscape, dismissOnFocusLeave } from "@/utils/inline-confirm";
import { AssetRowsSkeleton } from "../shared/StudioSkeleton";
import { type useVersions, VersionReadFailure, versionUrl } from "../shared/versions";
import { useTrackWrite } from "./model/useAssetWrites";

interface VersionDeleteButtonProps {
  version: number;
  disabledReason: string | null;
  blocked: boolean;
  deleting: boolean;
  onConfirm: () => Promise<void>;
}

function VersionDeleteButton({ version, disabledReason, blocked, deleting, onConfirm }: VersionDeleteButtonProps) {
  const { t } = useTranslation("dashboard");
  const [confirming, setConfirming] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const returnFocusRef = useRef(false);

  useEffect(() => {
    if (confirming) {
      confirmRef.current?.focus();
    } else if (returnFocusRef.current) {
      returnFocusRef.current = false;
      triggerRef.current?.focus();
    }
  }, [confirming]);

  const dismiss = (returnFocus: boolean) => {
    if (deleting) return;
    returnFocusRef.current = returnFocus;
    setConfirming(false);
  };

  if (confirming) {
    return (
      <Button
        ref={confirmRef}
        variant="destructive"
        size="xs"
        aria-label={t("version_delete_confirm_label", { version })}
        disabled={deleting || blocked || disabledReason !== null}
        onBlur={(event) => dismissOnFocusLeave(event, dismiss)}
        onKeyDown={(event) => dismissOnEscape(event, dismiss)}
        onClick={(event) => {
          if (event.detail > 1) return;
          void onConfirm().finally(() => {
            returnFocusRef.current = true;
            setConfirming(false);
          });
        }}
      >
        {deleting ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
        {t("version_delete_confirm")}
      </Button>
    );
  }

  const label = disabledReason ?? t("version_delete_label", { version });
  return (
    <span className={cn("inline-flex", disabledReason !== null && "cursor-not-allowed opacity-50")}>
      <Tooltip>
        <TooltipTrigger
          render={
            <Button
              ref={triggerRef}
              variant="ghost"
              size="icon-xs"
              aria-label={label}
              aria-disabled={disabledReason !== null || undefined}
              disabled={blocked}
              onClick={disabledReason === null ? () => setConfirming(true) : undefined}
            />
          }
        >
          <Trash2 aria-hidden />
        </TooltipTrigger>
        <TooltipContent>{label}</TooltipContent>
      </Tooltip>
    </span>
  );
}

export function AssetVersions({ projectName, resourceType, resourceId, history, busy, checkBusy }: {
  projectName: string; resourceType: string; resourceId: string; history: ReturnType<typeof useVersions>;
  busy?: boolean; checkBusy: () => boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { list, retry, refresh } = history;
  const [selected, setSelected] = useState<number>();
  const [writing, setWriting] = useState(false);
  const track = useTrackWrite();
  if (retry) return <VersionReadFailure retry={retry} />;
  if (!list) return <AssetRowsSkeleton rows={1} />;
  if (!list.length) return null;
  const preview = list.find(v => v.version === selected);
  const toast = useAppStore.getState().pushToast;

  async function write(info: VersionInfo, action: "switch" | "delete") {
    if (busy || writing || info.is_current) return;
    if (checkBusy()) {
      toast(t(action === "switch" ? "version_restore_busy_hint" : "version_delete_busy_hint"), "error");
      return;
    }
    const { version, file } = info;
    setWriting(true);
    try {
      if (action === "switch") {
        const result = await API.restoreVersion(projectName, resourceType, resourceId, version);
        if (result.asset_fingerprints) useProjectsStore.getState().updateAssetFingerprints(result.asset_fingerprints);
        await refreshAfterWrite(projectName, t);
      } else if (file) {
        const { record } = await API.deleteFileViewEntry(projectName, file);
        toast(t("version_moved_to_trash", { version }), "info", {
          action: { label: t("trash_restore"), onClick: () => {
            void API.restoreTrashRecord(projectName, record.id).then(refresh)
              .catch((error: unknown) => toast(t("trash_action_failed", { message: errMsg(error) }), "error"))
              .finally(() => useAppStore.getState().invalidateTrash());
          } },
        });
        useAppStore.getState().invalidateTrash();
      }
      setSelected(undefined);
    } catch (error) {
      toast(t(action === "switch" ? "switch_version_failed" : "version_delete_failed", { version, message: errMsg(error) }), "error");
    } finally {
      refresh();
      setWriting(false);
    }
  }

  return <section aria-label={t("assets:gallery_menu_versions")} className="space-y-2">
    <div className="flex gap-2 overflow-x-auto p-1">
      {list.map(v => <div key={v.version} className="w-20 shrink-0">
        <button type="button" aria-label={`v${v.version}`} aria-current={v.is_current} aria-pressed={v.version === selected}
          onClick={() => setSelected(v.version === selected ? undefined : v.version)}
          className="focus-ring block w-full overflow-hidden rounded-lg border bg-muted aria-pressed:ring-2 aria-pressed:ring-primary">
          <img className="aspect-video w-full object-cover" loading="lazy" alt=""
            src={v.file ? API.getFileUrl(projectName, v.file, v.version, { width: 160 }) : v.file_url} />
        </button>
        <div className="flex items-center justify-between text-xs tabular-nums">
          v{v.version}{v.is_current && <span className="text-primary">{t("current_version_badge")}</span>}
          <VersionDeleteButton version={v.version} disabledReason={v.is_current ? t("version_delete_current_hint") : null}
            blocked={!!busy || writing || !v.file} deleting={writing} onConfirm={() => track(write(v, "delete"))} />
        </div>
      </div>)}
    </div>
    {preview && <div className="space-y-2 rounded-xl bg-muted p-2">
      <img className="max-h-56 w-full object-contain" alt={t("version_preview_alt", { version: preview.version })}
        src={versionUrl(projectName, preview) ?? undefined} />
      <div className="flex flex-wrap gap-2 text-xs text-muted-foreground">
        <time>{new Date(preview.created_at).toLocaleString()}</time>
        {preview.source === "image_edit" && <span>{t("version_image_edit_badge")}</span>}
      </div>
      <p className="line-clamp-4 text-xs wrap-anywhere">
        {preview.prompt || t(preview.source === "manual_upload" ? "version_manual_upload" : "version_no_notes")}
      </p>
      {!preview.is_current && preview.restorable !== false && <Button size="sm" disabled={busy || writing}
        onClick={() => void track(write(preview, "switch"))}>{t("switch_to_version")}</Button>}
    </div>}
  </section>;
}
