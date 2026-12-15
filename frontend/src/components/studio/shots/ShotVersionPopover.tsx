import { useEffect, useRef, useState } from "react";
import { ChevronDown, Film } from "lucide-react";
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

type Resource = "storyboards" | "videos" | "reference_videos";

export function versionUrl(project: string, info?: VersionInfo) {
  return info?.file_url ?? (info?.file ? API.getFileUrl(project, info.file, info.version) : null);
}

export function useRestore(resource: Resource, id: string, disabled: boolean, versions: VersionInfo[]) {
  const { t } = useTranslation("dashboard");
  const { location: { project, episode } } = useStudio();
  const task = resource === "storyboards" ? "storyboard" : resource === "videos" ? "video" : "reference_video";
  const active = useActiveResourceIds(task, project);
  const [writing, setWriting] = useState(false);
  const writingRef = useRef(false);
  const blocked = disabled || writing || active.has(id);
  const restore = async (target: VersionInfo, undo = false) => {
    if (writingRef.current || target.restorable === false || isResourceBusy(task, project, id)) return;
    if (undo) {
      const liveDraft = episode ? useShotDrafts.getState().drafts[shotDraftKey({ project, episode, id })] : undefined;
      if (isDirty(liveDraft) || isShotDraftPending(liveDraft)) {
        useAppStore.getState().pushToast(t("shots_unsaved"), "warning");
        return;
      }
    } else if (blocked) {
      return;
    }
    const previous = versions.find((v) => v.is_current && v.restorable !== false);
    const toast = useAppStore.getState().pushToast;
    writingRef.current = true;
    setWriting(true);
    try {
      const result = await API.restoreVersion(project, resource, id, target.version);
      if (result.asset_fingerprints) useProjectsStore.getState().updateAssetFingerprints(result.asset_fingerprints);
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

export function useVersions(project: string, resource: Resource, id: string | null, enabled = true) {
  const [state, setState] = useState<{ key: string; list: VersionInfo[] | null } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const key = `${project}:${resource}:${id}`;
  const revision = useProjectsStore((s) => s.projectSnapshotRevisions[project]);
  useEffect(() => {
    if (!enabled || !id) return;
    const controller = new AbortController();
    API.getVersions(project, resource, id, { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) setState({ key, list: [...res.versions].sort((x, y) => y.version - x.version) });
      })
      .catch(() => {
        if (!controller.signal.aborted) setState({ key, list: null });
      });
    return () => controller.abort();
  }, [enabled, id, key, project, resource, revision, attempt]);
  const current = state?.key === key ? state : null;
  const retry = current?.list === null ? () => {
    setState(null);
    setAttempt((n) => n + 1);
  } : undefined;
  return { list: current?.list, retry };
}

export function VersionReadFailure({ retry }: { retry: () => void }) {
  const { t } = useTranslation("dashboard");
  return (
    <div role="alert" className="flex items-center gap-2 text-sm">
      {t("history_versions")} · {t("common:load_failed")}
      <Button size="sm" variant="secondary" onClick={retry}>{t("common:retry")}</Button>
    </div>
  );
}

export function ShotVersionPopover({ id, resource, history, disabled, compare }: {
  id: string; resource: Resource; history: ReturnType<typeof useVersions>; disabled: boolean; compare: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const [open, setOpen] = useState(false);
  const list = history.list ?? [];
  const current = list.find((v) => v.is_current);
  const { restore, blocked } = useRestore(resource, id, disabled, list);
  const thumb = (v: VersionInfo, mini: boolean) => {
    const url = versionUrl(location.project, v);
    return <span key={v.version} className={mini ? "-ml-1 grid h-6 w-4 place-items-center overflow-hidden rounded border bg-muted" : "surface-media grid h-14 w-16 shrink-0 place-items-center overflow-hidden rounded-lg"}>
      {url && resource === "storyboards" ? <img alt="" loading="lazy" className="size-full object-cover" src={url} />
        : url ? <video aria-hidden muted preload="metadata" className="size-full object-cover" src={url} /> : <Film className="size-3" />}
    </span>;
  };
  return <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger render={<Button size="sm" variant="ghost" className="w-24 shrink-0 justify-end" aria-label={t("history_versions")} disabled={!list.length && !history.retry} />}>
      <span className="flex pl-1">{list.slice(0, 3).map((v) => thumb(v, true))}</span>
      <span className="font-mono">{current ? `v${current.version}` : t("history_versions")}</span><ChevronDown />
    </PopoverTrigger>
    <PopoverContent side="top" align="end" className="glass-surface w-80 overflow-hidden rounded-2xl">
      <b>{id} · {t("history_versions")}</b>
      <div className="max-h-80 space-y-1 overflow-y-auto">
        {history.retry && <VersionReadFailure retry={history.retry} />}
        {list.map((v) => <button key={v.version} type="button" disabled={blocked || v.is_current || v.restorable === false}
          aria-current={v.is_current} className="flex w-full items-center gap-3 rounded-xl p-1.5 text-left enabled:hover:bg-accent aria-current:bg-primary/10"
          onClick={() => { setOpen(false); void restore(v); }}>
          {thumb(v, false)}
          <span className="min-w-0 flex-1">
            <b>v{v.version}{v.is_current && ` · ${t("shots_viewer_current")}`}</b>
            <time className="block text-xs text-muted-foreground">{new Date(v.created_at).toLocaleString()}</time>
            <span className="block truncate text-xs">{v.generation_prompt ?? v.prompt}</span>
          </span>
        </button>)}
      </div>
      {list.length >= 2 && <Button variant="ghost" size="sm" onClick={() => { setOpen(false); compare(); }}>{t("shots_compare_in_viewer")}</Button>}
    </PopoverContent>
  </Popover>;
}
