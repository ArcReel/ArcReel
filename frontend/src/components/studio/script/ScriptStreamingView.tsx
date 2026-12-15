import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Square } from "lucide-react";
import { episodesApi } from "@/api/episodes";
import { Button } from "@/components/ui/button";
import { useTasksStore } from "@/stores/tasks-store";
import { formatTextTaskProgress } from "@/utils/tasks/text-task-progress";
import { errMsg } from "@/utils/async";
import { useScript } from "./useScriptManuscript";

export function ScriptStreamingView() {
  const { t } = useTranslation("dashboard");
  const { latestTask: task, items, running, write, setNotice, draft, sourceDirty } = useScript();
  const progress = useTasksStore(s => task && s.progressById.get(task.task_id));
  const [stopping, setStopping] = useState(false);
  const stop = async () => {
    if (!task) return;
    setStopping(true);
    try {
      if (task.status === "queued") await useTasksStore.getState().cancelTask(task.task_id);
      else await episodesApi.stopScriptWriting(task.project_name, task.task_id);
    }
    catch (error) { setNotice(errMsg(error)); }
    finally { setStopping(false); }
  };
  if (!running && task?.status !== "failed" && task?.status !== "cancelled") return null;
  return <section className="mb-4 space-y-3">
    <div className="glass-surface flex flex-wrap items-center gap-2 rounded-xl p-3 text-sm">
      <div role="status" className="min-w-36 flex-1">
        <b>{t(running ? "writing_active" : "writing_stopped")}</b> · {t("studio_shots_count", { count: items.length })}
        <p className="text-xs text-muted-foreground wrap-anywhere">
          {running ? progress && formatTextTaskProgress(progress, t) : task?.error_message}
          {running && <i className="sb-caret" />}
        </p>
      </div>
      {running ? <Button variant="outline" disabled={stopping || (task?.status !== "running" && task?.status !== "queued")} onClick={() => void stop()}>
        <Square />{t("writing_stop")}
      </Button> : <Button disabled={!!draft || sourceDirty} onClick={() => void write()}>
        {t("writing_continue")} · {t("agent_approval_estimate_unknown")}
      </Button>}
    </div>
    {running && [0, 1].map(i => <div className="sb-card space-y-3" aria-hidden key={i}>
      {[24, 89, 68].map(width => <div key={width} className="h-2.5 rounded-full bg-muted" style={{ width: width + "%" }} />)}
    </div>)}
  </section>;
}
