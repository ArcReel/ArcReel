import { TaskElapsedReadout } from "@/components/shared/task-status/TaskElapsedReadout";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useTasksStore } from "@/stores/tasks-store";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { taskPercent, useShotAgent } from "./ShotFilmstripDock";
import type { ShotFacts } from "./episode-shots";
import { ShotPresence } from "./ShotPresence";
import { UpgradeRetryButton } from "./DraftUpgradeControls";
import { GenerateButton } from "./ShotGenerateButton";

export function ShotStateOverlay({ shot, video, disabled, comparingMedia }: {
  shot: ShotFacts; video: boolean; disabled: boolean; comparingMedia?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const [writingId, setWritingId] = useState<string>();
  const writing = writingId === shot.id;
  const agent = useShotAgent();
  const { task, status, id } = shot;
  const run = async (action: () => Promise<unknown>) => {
    setWritingId(id);
    try { await action(); }
    catch (error) { useAppStore.getState().pushToast(errMsg(error), "error"); }
    finally { setWritingId((current) => current === id ? undefined : current); }
  };
  const pct = taskPercent(shot);
  const error = task?.error_message || task?.error_detail || task?.error_code;
  const busy = task?.status === "queued" || task?.status === "running";
  const failedPayload = task?.status === "failed" ? task.payload : undefined;
  const failedGenOpts = failedPayload?.generation_options && typeof failedPayload.generation_options === "object"
    ? failedPayload.generation_options as Record<string, unknown> : undefined;
  const failedUpgrade = failedPayload?.video_operation === "draft_upgrade";
  const failedDraft = Boolean(failedPayload?.draft || failedGenOpts?.draft);
  const failedResolution = typeof failedGenOpts?.resolution === "string"
    ? failedGenOpts.resolution
    : typeof failedPayload?.target_resolution === "string" ? failedPayload.target_resolution : undefined;
  const failedSourceVersion = typeof failedPayload?.source_version === "number" ? failedPayload.source_version : undefined;
  const videoResource = shot.reference ? "reference_video" : "video";
  return <>
    {!video && status?.kept_from_older_prompt && <span className="absolute top-3 left-3"><span className="glass-surface inline-block rounded-full px-3 py-1 text-xs text-foreground">{t("shots_kept")}</span></span>}
    <div className={`pointer-events-none absolute inset-x-0 mx-auto max-w-[37.5rem] space-y-2 overflow-y-auto p-3 text-sm [&>*]:pointer-events-auto ${comparingMedia ? "bottom-14 max-h-[calc(100%-3.5rem)]" : "bottom-0 max-h-[90%]"}`}>
      <ShotPresence className="shot-status">{busy && <div className="glass-surface text-foreground space-y-2 rounded-2xl p-3">
        <div className="flex items-center gap-2"><Sparkles className="size-4" />
          <b>{t(task.status === "running" ? "shots_generating" : "shots_queued")}</b>
          <span className="min-w-0 flex-1 truncate text-muted-foreground">{task.model ?? task.provider_id ?? task.task_id}</span>
          <TaskElapsedReadout task={task} className="text-xs tabular-nums" />
          {task.status === "queued" ? <Button variant="outline" size="sm" disabled={disabled || writing}
            onClick={() => void run(() => useTasksStore.getState().cancelTask(task.task_id))}>{t("common:cancel")}</Button>
            : pct !== undefined && <span className="tabular-nums">{pct}%</span>}
        </div>
        {task.status === "running" &&
          <progress max={100} value={pct} className="block h-1.5 w-full accent-primary" />
        }
      </div>}</ShotPresence>
      <ShotPresence className="shot-status">{task?.status === "failed" && <div className="glass-surface text-foreground flex flex-wrap items-center gap-2 rounded-2xl p-3">
        <AlertTriangle className="size-4 text-warn" /><div className="min-w-32 flex-1">
          <b>{t("shots_failed")}</b><p className="max-h-24 overflow-y-auto text-xs text-muted-foreground wrap-anywhere">{error}</p>
        </div>
        {failedUpgrade
          ? <UpgradeRetryButton resource={videoResource} id={id} sourceVersion={failedSourceVersion}
            resolution={failedResolution} disabled={disabled} />
          : <GenerateButton shot={shot} resource={task.task_type === "storyboard" ? "storyboard" : videoResource}
            videoMode={task.task_type === "storyboard" ? undefined : failedDraft ? "draft" : undefined}
            resolution={task.task_type === "storyboard" ? undefined : failedResolution}
            disabled={disabled} dirty={false} retry />}
        <Button variant="outline" size="sm" disabled={disabled} onClick={() => agent(id, t("shots_fix", { id, error }))}>{t("shots_handoff")}</Button>
      </div>}</ShotPresence>
    </div>
  </>;
}
