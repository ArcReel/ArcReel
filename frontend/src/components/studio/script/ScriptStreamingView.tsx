import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Square } from "lucide-react";
import { ApiRequestError } from "@/api/errors";
import { episodesApi } from "@/api/episodes";
import { Button } from "@/components/ui/button";
import { useTasksStore } from "@/stores/tasks-store";
import { formatTextTaskProgress } from "@/utils/tasks/text-task-progress";
import { errMsg } from "@/utils/async";
import { useScript } from "./useScriptManuscript";

export function ScriptStreamingView() {
  const { t } = useTranslation("dashboard");
  const { latestTask: task, items, running, setNotice } = useScript();
  const progress = useTasksStore(s => task && s.progressById.get(task.task_id));
  const [stopping, setStopping] = useState(false);
  const stop = async () => {
    if (!task) return;
    setNotice("");
    setStopping(true);
    try {
      if (task.status === "queued") {
        try {
          await useTasksStore.getState().cancelTask(task.task_id);
          return;
        } catch (error) {
          // 任务可能刚被 worker 领取，队列不可取消时改为停止同一写稿任务。
          if (!(error instanceof ApiRequestError && error.status === 409)) throw error;
        }
      }
      await episodesApi.stopScriptWriting(task.project_name, task.task_id);
    }
    catch (error) { setNotice(errMsg(error)); }
    finally { setStopping(false); }
  };
  if (!running) return null;
  return <div className="flex min-w-0 items-center gap-2 text-sm">
    <span role="status" className="truncate" title={progress ? formatTextTaskProgress(progress, t) : undefined}>
      {progress ? formatTextTaskProgress(progress, t) : t("writing_active")} · {t("studio_shots_count", { count: items.length })} <i className="sb-caret" />
    </span>
    <Button size="sm" variant="outline" disabled={stopping || (task?.status !== "running" && task?.status !== "queued")} onClick={() => void stop()}>
      <Square />{t("writing_stop")}
    </Button>
  </div>;
}
