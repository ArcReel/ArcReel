import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2, Trash2 } from "lucide-react";
import type { AssetSheetType } from "@/types";
import { groupedVersions, GroupHeading, VersionActions } from "../shared/CandidateVersions";
import { ImageComparison } from "../shots/ShotViewer";
import { ShotPresence } from "../shots/ShotPresence";
import { assetAspect } from "./model/asset-type-icons";
import { API, type VersionInfo } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { errMsg } from "@/utils/async";
import { dismissOnEscape, dismissOnFocusLeave } from "@/utils/inline-confirm";
import { AssetRowsSkeleton } from "../shared/StudioSkeleton";
import { useActiveCandidateGroup, useVersions, VersionReadFailure, versionUrl } from "../shared/versions";
import { dismissEvaluation } from "@/api/versions";
import type { EvaluationFlag } from "@/types/media-evaluation";
import { useAssetEvaluations } from "./useAssetEvaluations";
import { useTrackWrite } from "./model/useAssetWrites";

interface VersionDeleteButtonProps {
  version: number;
  blocked: boolean;
  deleting: boolean;
  onConfirm: () => Promise<void>;
}

function VersionDeleteButton({ version, blocked, deleting, onConfirm }: VersionDeleteButtonProps) {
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
        disabled={deleting || blocked}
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

  const label = t("version_delete_label", { version });
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Button ref={triggerRef} variant="ghost" size="icon-xs" aria-label={label}
            disabled={blocked} onClick={() => setConfirming(true)} />
        }
      >
        <Trash2 aria-hidden />
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

export function useAssetVersions(
  project: string, resource: string, id: string, track: ReturnType<typeof useTrackWrite>, enabled = true,
) {
  const { t } = useTranslation("dashboard");
  const history = useVersions(project, resource, id, enabled);
  const [comparison, compare] = useState<string>();
  if (!enabled && comparison !== undefined) compare(undefined);
  const evaluation = useAssetEvaluations(project)?.[id]?.find(item => item.resource_type === resource);
  const inspection = {
    evaluation,
    onDismiss: (flag: EvaluationFlag) => track(dismissEvaluation(project, id, flag).then(() => refreshAfterWrite(project, t))),
    onCompare: enabled && (history.list?.length ?? 0) > 1 ? () => compare("") : undefined,
  };
  return { ...history, comparison, compare, inspection };
}

export function AssetVersions({ assetType, projectName, resourceType, resourceId, history, busy, checkBusy }: {
  assetType: AssetSheetType; projectName: string; resourceType: string; resourceId: string; history: ReturnType<typeof useAssetVersions>;
  busy?: boolean; checkBusy: () => boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { list, retry, refresh, comparison, compare } = history;
  const [selected, setSelected] = useState<number>();
  const [writing, setWriting] = useState(false);
  const track = useTrackWrite();
  const activeGroup = useActiveCandidateGroup(projectName, resourceType === "character_derivatives" ? "character_derivative" : assetType, resourceId);
  const sibling = (info: VersionInfo) => !!activeGroup && info.candidate_group_id === activeGroup;
  const blocked = (info: VersionInfo) => !!busy || writing || (!sibling(info) && checkBusy());
  if (retry) return <VersionReadFailure retry={retry} />;
  if (!list) return <AssetRowsSkeleton rows={1} />;
  if (!list.length) return null;
  const preview = list.find(v => v.version === selected);
  const toast = useAppStore.getState().pushToast;

  async function write(info: VersionInfo, action: "switch" | "delete") {
    if (busy || writing || info.is_current) return;
    if (!(action === "switch" && sibling(info)) && checkBusy()) {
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

  return <section aria-label={t("assets:gallery_menu_versions")}>
    <div className="scroll-fade-x flex gap-2 overflow-x-auto p-1">
      {groupedVersions(list).map(group => <div className="shrink-0 space-y-1" key={group[0].candidate_group_id || group[0].version}>
        <GroupHeading group={group} compare={compare} />
        <div className="flex gap-2">
      {group.map(v => <div key={v.version} className="group/version w-20 shrink-0">
        <button type="button" aria-label={`v${v.version}`} aria-current={v.is_current} aria-expanded={v.version === selected}
          onClick={() => setSelected(v.version === selected ? undefined : v.version)}
          className="focus-ring relative block w-full overflow-hidden rounded-lg border bg-muted aria-expanded:ring-2 aria-expanded:ring-primary">
          <img style={{ aspectRatio: assetAspect[assetType] }} className="w-full object-contain" loading="lazy" alt=""
            src={v.file ? API.getFileUrl(projectName, v.file, v.version, { width: 160 }) : v.file_url} />
          {v.is_current && <span aria-hidden className="absolute right-1.5 bottom-1.5 size-2 rounded-full bg-primary ring-2 ring-background" />}
        </button>
        <div className="flex min-h-6 items-center justify-between text-xs text-muted-foreground tabular-nums">
          v{v.version}
          {!v.is_current && <div className="transition-opacity md:[@media(hover:hover)]:opacity-0 max-md:[&>button]:size-10 group-hover/version:opacity-100 group-focus-within/version:opacity-100">
            <VersionDeleteButton version={v.version} blocked={!!busy || writing || !v.file}
              deleting={writing} onConfirm={() => track(write(v, "delete"))} />
          </div>}
        </div>
      </div>)}
        </div>
      </div>)}
    </div>
    {comparison !== undefined && <ImageComparison project={projectName} resource={resourceType} id={resourceId}
      list={list} initialGroup={comparison} onClose={() => compare(undefined)} blocked={blocked}
      restore={info => track(write(info, "switch"))} />}
    <ShotPresence className="asset-version-preview">
      {preview && <div className="min-h-0 overflow-hidden">
        <div className="mt-2 space-y-2 rounded-xl bg-muted p-2">
          <img style={{ aspectRatio: assetAspect[assetType] }} className="mx-auto max-h-56 w-full object-contain"
            alt={t("version_preview_alt", { version: preview.version })} src={versionUrl(projectName, preview) ?? undefined} />
          <div className="flex flex-wrap gap-2 text-xs text-muted-foreground">
            <time>{new Date(preview.created_at).toLocaleString()}</time>
            {preview.source === "image_edit" && <span>{t("version_image_edit_badge")}</span>}
          </div>
          <p className="line-clamp-4 text-xs wrap-anywhere">
            {preview.prompt || t(preview.source === "manual_upload" ? "version_manual_upload" : "version_no_notes")}
          </p>
          {list.length > 1 && <Button size="sm" variant="ghost" onClick={() => compare("")}>{t("shots_compare_in_viewer")}</Button>}
          {(!preview.is_current || resourceType === "character_derivatives") && <VersionActions project={projectName} resource={resourceType} id={resourceId} info={preview} inspectionShown={preview.version === history.inspection.evaluation?.version} />}
          {!preview.is_current && preview.restorable !== false && <Button size="sm" variant="outline" disabled={busy || writing}
            onClick={() => void track(write(preview, "switch"))}>{t("switch_to_version")}</Button>}
        </div>
      </div>}
    </ShotPresence>
  </section>;
}
