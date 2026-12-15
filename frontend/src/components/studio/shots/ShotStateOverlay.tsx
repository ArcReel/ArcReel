import { useState } from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle, Clock, Sparkles } from "lucide-react";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogBody } from "@/components/ui/dialog";
import { useTasksStore } from "@/stores/tasks-store";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { useStudio } from "../studio-context";
import { taskPercent, useShotAgent } from "./ShotFilmstripDock";
import type { ShotFacts } from "./episode-shots";
import { GenerateButton } from "./ShotInspector";

export function ShotStateOverlay({ shot, video, disabled }: { shot: ShotFacts; video: boolean; disabled: boolean }) {
  const { t } = useTranslation("dashboard");
  const { location: { project, episode } } = useStudio();
  const [writing, setWriting] = useState(false);
  const [comparing, setComparing] = useState(false);
  const agent = useShotAgent();
  const { task, status, id } = shot;
  const diff = status?.storyboard_stale_diff;
  const run = async (action: () => Promise<unknown>) => {
    setWriting(true);
    try { await action(); }
    catch (error) { useAppStore.getState().pushToast(errMsg(error), "error"); }
    finally { setWriting(false); }
  };
  const keep = () => run(async () => {
    if (!episode || !diff?.keep_token) return;
    await API.keepStoryboardImage(project, { episode_id: episode, unit_id: id, keep_token: diff.keep_token });
    await refreshAfterWrite(project, t, { scope: { episodes: [episode] } });
    setComparing(false);
    useAppStore.getState().pushToast(t("shots_keep_success"), "success");
  });
  const pct = taskPercent(shot);
  const error = task?.error_message || task?.error_detail || task?.error_code;
  const busy = task?.status === "queued" || task?.status === "running";
  const stale = !video && shot.image && status?.storyboard_status === "stale";
  const keepButton = diff?.keep_token && <Button size="sm" disabled={disabled || writing} onClick={() => void keep()}>{t("shots_keep")}</Button>;
  return <>
    {!video && status?.kept_from_older_prompt && <span className="glass-media absolute top-3 left-3 rounded-full px-3 py-1 text-xs">{t("shots_kept")}</span>}
    <div className="absolute inset-x-3 bottom-3 mx-auto max-h-[90%] max-w-xl space-y-2 overflow-y-auto text-sm">
      {busy && <div className="glass-media space-y-2 rounded-2xl p-3">
        <div className="flex items-center gap-2"><Sparkles className="size-4" />
          <b>{t(task.status === "running" ? "shots_generating" : "shots_queued")}</b>
          <span className="min-w-0 flex-1 truncate">{task.model ?? task.provider_id ?? task.task_id}</span>
          {task.status === "queued" ? <Button variant="ghost" size="sm" className="border border-white/15 bg-white/12 text-white hover:bg-white/22 hover:text-white" disabled={disabled || writing}
            onClick={() => void run(() => useTasksStore.getState().cancelTask(task.task_id))}>{t("common:cancel")}</Button>
            : <span className="font-mono">{pct === undefined ? "—" : pct}%</span>}
        </div>
        {task.status === "running" && <>
          <progress max={100} value={pct} className="block h-1.5 w-full accent-white" />
          <p className="text-xs text-white/70">{t("studio_task_locked")}</p>
        </>}
      </div>}
      {task?.status === "failed" && <div className="glass-media flex flex-wrap items-center gap-2 rounded-2xl p-3">
        <AlertTriangle className="size-4 text-amber-300" /><div className="min-w-32 flex-1">
          <b>{t("shots_failed")}</b><p className="max-h-24 overflow-y-auto text-xs wrap-anywhere">{error}</p>
        </div>
        <GenerateButton shot={shot} resource={task.task_type === "storyboard" ? "storyboard" : shot.reference ? "reference_video" : "video"}
          disabled={disabled} dirty={false} retry />
        <Button variant="ghost" size="sm" className="border border-white/15 bg-white/12 text-white hover:bg-white/22 hover:text-white" disabled={disabled} onClick={() => agent(id, t("shots_fix", { id, error }))}>{t("shots_handoff")}</Button>
      </div>}
      {stale && !busy && <div className="glass-media flex flex-wrap items-center gap-2 rounded-2xl p-3">
        <Clock className="size-4 text-amber-300" />
        <div className="min-w-32 flex-1"><b>{t(diff?.prompt_changed ? "shots_prompt_changed" : "shots_stale")}</b>
          <p className="text-xs text-white/75">{diff?.prompt_changed ? t("shots_changed_hint") : diff?.reasons.map((r) => t(`shots_${r}`)).join(" · ")}</p>
        </div>
        {diff && <Button variant="ghost" size="sm" className="border border-white/15 bg-white/12 text-white hover:bg-white/22 hover:text-white" onClick={() => setComparing(true)}>{t("shots_changes")}</Button>}
        {keepButton}
      </div>}
    </div>
    {diff && <Dialog open={comparing} onOpenChange={setComparing}>
      <DialogContent size="lg" className="glass-surface">
        <DialogHeader><DialogTitle>{id} · {t("shots_changes")}</DialogTitle></DialogHeader>
        <DialogBody className="grid grid-cols-[36%_1fr] gap-5">
          <img src={API.getFileUrl(project, diff.snapshot ?? shot.image!, null)} alt={id} className="surface-media max-h-[55vh] w-full rounded-xl object-contain" />
          <div className="space-y-3 wrap-anywhere">
            <p className="text-xs text-warn">{diff.reasons.map((r) => t(`shots_${r}`)).join(" · ")}</p>
            <b>{t("shots_generated_prompt")}</b><p className="whitespace-pre-wrap text-muted-foreground">{diff.generated_prompt ?? "—"}</p>
            <b>{t("shots_current_prompt")}</b><p className="whitespace-pre-wrap">{diff.current_prompt ?? "—"}</p>
            {keepButton}
          </div>
        </DialogBody>
      </DialogContent>
    </Dialog>}
  </>;
}
