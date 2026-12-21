import { useEffect, useState } from "react";
import { API } from "@/api";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore, workspaceRequestRevision } from "@/stores/projects-store";
import { selectWorkflowEpisodeTaskSignal, useTasksStore } from "@/stores/tasks-store";
import { errMsg, reportNonAbortError } from "@/utils/async";
import type { GenerationEstimate, GenerationEstimateRequest } from "@/types";

/** 估算跳过原因里已有四语文案的问题码（设定图批量、资产页、默认模型设置共用的说法）。 */
export const SKIP_REASON_KEYS: Record<string, string> = {
  generating: "dashboard:storyboard_batch_skip.generating",
  unsplit: "dashboard:storyboard_batch_skip.unsplit",
  unsaved: "dashboard:storyboard_batch_skip.unsaved",
  video_duration_not_supported: "dashboard:storyboard_batch_skip.video_duration_not_supported",
  image_reference_images_exceeded: "dashboard:storyboard_batch_skip.image_reference_images_exceeded",
  reuse: "dashboard:agent_approval_target_reuse",
  no_longer_missing: "dashboard:export_skip_resolved",
  asset_description_required: "assets:sheet_description_required",
  derivative_description_required: "assets:sheet_description_required",
  derivative_owner_sheet_missing: "assets:derivative_owner_sheet_required",
  image_default_model_not_set: "dashboard:image_default_model_not_set",
};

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
