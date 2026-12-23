import { useEffect, useState } from "react";
import { API } from "@/api";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore, workspaceRequestRevision } from "@/stores/projects-store";
import { selectWorkflowEpisodeTaskSignal, useTasksStore } from "@/stores/tasks-store";
import { errMsg, reportNonAbortError } from "@/utils/async";
import type { GenerationEstimate, GenerationEstimateRequest } from "@/types";

export type EstimateState =
  | { status: "loading" }
  | { status: "ready"; estimate: GenerationEstimate }
  | { status: "failed"; message: string; retry: () => void };

/** 与付费按钮、批量清单共用 POST generation/estimate；未返回报价时仍可批准。 */
export function useGenerationEstimate(
  request: GenerationEstimateRequest | null | undefined, projectName?: string,
): EstimateState | null {
  const project = useProjectsStore((s) => projectName ?? s.currentProjectName);
  const revision = useProjectsStore((s) => project && request ? workspaceRequestRevision(s, project) : null);
  const config = useAppStore((s) => s.capabilitiesRevision);
  // 失败或取消可能只释放任务占用，不改项目快照。任务阶段变化与项目写入合并后按原请求重算。
  const taskSignal = useTasksStore((s) =>
    project && request ? selectWorkflowEpisodeTaskSignal(s, project, request.episode_id ?? null) : "",
  );
  const liveSignal = `${revision}::${taskSignal}`;
  const settledSignal = useDebouncedValue(liveSignal);
  const [entry, setEntry] = useState<{ key: string; state: EstimateState } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const key = `${project}::${liveSignal}::${config}::${attempt}::${JSON.stringify(request)}`;
  useEffect(() => {
    if (!project || !request || liveSignal !== settledSignal) return;
    const controller = new AbortController();
    API.estimateGeneration(project, request, { signal: controller.signal })
      .then((estimate) => {
        if (!controller.signal.aborted) setEntry({ key, state: { status: "ready", estimate } });
      })
      .catch((error: unknown) => {
        reportNonAbortError("generation:estimate", error, controller.signal);
        if (!controller.signal.aborted) {
          setEntry({ key, state: { status: "failed", message: errMsg(error), retry: () => setAttempt((n) => n + 1) } });
        }
      });
    return () => controller.abort();
  }, [key, request, project, liveSignal, settledSignal]);
  if (!project || !request) return null;
  return entry?.key === key ? entry.state : { status: "loading" };
}
