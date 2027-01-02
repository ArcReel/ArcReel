import { groupedVersions, GroupHeading, VersionActions } from "../shared/CandidateVersions";
import { DraftBadge } from "../shared/DraftBadge";
import { useActiveCandidateGroup, useVersions, VersionReadFailure, versionUrl } from "../shared/versions";
import { useRef, useState } from "react";
import { ChevronDown, Film, History } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API, type VersionInfo } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { useStudio } from "../studio-context";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "./shot-draft";

export function VersionDraftBadge({ stage, compact, className }: {
  stage: NonNullable<VersionInfo["video_stage"]>; compact?: boolean; className?: string;
}) {
  return <DraftBadge
    compact={compact}
    className={className}
    stageRole={stage.role}
    draftStatus={stage.draft_status}
    draftResolution={stage.draft_resolution}
    expiresAt={stage.draft_expires_at}
    remainingSeconds={stage.draft_remaining_seconds}
    upgradedFromVersion={stage.upgraded_from_version}
    upgradedResolution={stage.upgraded_target_resolution}
    showExpiry
  />;
}

type Resource = "grids" | "storyboards" | "videos" | "reference_videos";

export function useRestore(resource: Resource, id: string, disabled: boolean, versions: VersionInfo[]) {
  const { t } = useTranslation("dashboard");
  const { location: { project, episode } } = useStudio();
  const task = resource === "grids" ? "grid" : resource === "storyboards" ? "storyboard" : resource === "videos" ? "video" : "reference_video";
  const active = useActiveResourceIds(task, project);
  const [writing, setWriting] = useState(false);
  const writingRef = useRef(false);
  const group = useActiveCandidateGroup(project, task, id);
  const blocked = (info: VersionInfo) => disabled || writing || (active.has(id) && !(group && info.candidate_group_id === group));
  const restore = async (target: VersionInfo, undo = false) => {
    if (writingRef.current || target.restorable === false || (isResourceBusy(task, project, id) && !(group && group === target.candidate_group_id))) return;
    if (undo) {
      const liveDraft = episode ? useShotDrafts.getState().drafts[shotDraftKey({ project, episode, id })] : undefined;
      if (isDirty(liveDraft) || isShotDraftPending(liveDraft)) {
        useAppStore.getState().pushToast(t("shots_unsaved"), "warning");
        return;
      }
    } else if (blocked(target)) {
      return;
    }
    const previous = versions.find((v) => v.is_current && v.restorable !== false);
    const toast = useAppStore.getState().pushToast;
    writingRef.current = true;
    setWriting(true);
    try {
      const result = await API.restoreVersion(project, resource, id, target.version);
      if (result.asset_fingerprints) useProjectsStore.getState().updateAssetFingerprints(result.asset_fingerprints);
      if (resource === "grids") useAppStore.getState().invalidateGrids();
      await refreshAfterWrite(project, t, { scope: { episodes: episode ? [episode] : [] } });
      toast(t("shots_restored", { version: target.version }), "success", !undo && previous ? {
        action: { label: t("script_action_undo"), onClick: () => void restore(previous, true) },
      } : undefined);
    } catch (error) {
      toast(errMsg(error), "error");
    } finally {
      writingRef.current = false;
      setWriting(false);
    }
  };
  return { restore, blocked };
}

export function ShotVersionPopover({ id, resource, history, disabled, compare, currentPoster }: {
  id: string;
  resource: Resource;
  history: ReturnType<typeof useVersions>;
  disabled: boolean;
  compare: (group?: string) => void;
  currentPoster?: string | null;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const [open, setOpen] = useState(false);
  const list = history.list ?? [];
  const current = list.find((v) => v.is_current);
  const { restore, blocked } = useRestore(resource, id, disabled, list);
  const isImageResource = resource === "storyboards" || resource === "grids";
  const thumb = (v: VersionInfo, mini: boolean) => {
    const className = mini
      ? "-ml-1 grid h-6 w-4 place-items-center overflow-hidden rounded border bg-muted"
      : "surface-media grid h-14 w-16 shrink-0 place-items-center overflow-hidden rounded-lg";
    if (isImageResource) {
      const url = versionUrl(location.project, v, { width: 160 });
      return <span key={v.version} className={className}>
        {url ? <img alt="" loading="lazy" className="size-full object-cover" src={url} /> : <Film className="size-3" />}
      </span>;
    }
    if (v.is_current && currentPoster) {
      return <span key={v.version} className={className}>
        <img alt="" loading="lazy" className="size-full object-cover" src={currentPoster} />
      </span>;
    }
    if (mini) {
      return <span key={v.version} className={className}><Film className="size-3" /></span>;
    }
    const url = versionUrl(location.project, v);
    return <span key={v.version} className={className}>
      {url ? <video aria-hidden muted preload="metadata" className="size-full object-cover" src={url} /> : <Film className="size-3" />}
    </span>;
  };
  return <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger render={<Button size="sm" variant="ghost" className="w-24 shrink-0 justify-end max-md:h-[40px] max-md:w-[56px] max-md:justify-center max-md:px-1" aria-label={t("history_versions")} disabled={!list.length && !history.retry} />}>
      <span className="flex pl-1 max-md:hidden">{list.slice(0, 3).map((v) => thumb(v, true))}</span>
      {current ? <span className="font-mono max-md:truncate">v{current.version}</span> : <>
        <span className="font-mono max-md:hidden">{t("history_versions")}</span>
        <History aria-hidden className="md:hidden" />
      </>}
      <ChevronDown />
    </PopoverTrigger>
    <PopoverContent side="top" align="end" className="glass-surface w-80 overflow-hidden rounded-2xl">
      <b>{id} · {t("history_versions")}</b>
      <div className="max-h-80 space-y-1 overflow-y-auto">
        {history.retry && <VersionReadFailure retry={history.retry} />}
        {groupedVersions(list).map(group => <div key={group[0].candidate_group_id || group[0].version}>
          <GroupHeading group={group} compare={id => { setOpen(false); compare(id); }} />
          {group.map((v) => <div key={v.version}>
          <button type="button" disabled={blocked(v) || v.is_current || v.restorable === false}
          aria-current={v.is_current} className="flex w-full items-center gap-3 rounded-xl p-1.5 text-left enabled:hover:bg-accent aria-current:bg-primary/10"
          onClick={() => { setOpen(false); void restore(v); }}>
          {thumb(v, false)}
          <span className="min-w-0 flex-1 space-y-0.5">
            <span className="flex flex-wrap items-center justify-between gap-1.5">
              <b className="text-sm">v{v.version}{v.is_current && ` · ${t("shots_viewer_current")}`}</b>
              {v.video_stage && (
                <VersionDraftBadge stage={v.video_stage} compact className="ml-auto max-w-full flex-wrap justify-end" />
              )}
            </span>
            <time className="block text-[11px] text-muted-foreground tabular-nums">{new Date(v.created_at).toLocaleString()}</time>
            <span className="block truncate text-xs text-muted-foreground">{v.generation_prompt ?? v.prompt}</span>
          </span>
        </button>
          <VersionActions project={location.project} resource={resource} id={id} info={v} />
          </div>)}
        </div>)}
      </div>
      {list.length >= 2 && <Button variant="ghost" size="sm" onClick={() => { setOpen(false); compare(); }}>{t("shots_compare_in_viewer")}</Button>}
    </PopoverContent>
  </Popover>;
}
