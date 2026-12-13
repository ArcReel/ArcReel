import { useEffect, useState } from "react";
import { API } from "@/api";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { reportNonAbortError } from "@/utils/async";
import type { GenerationEstimate, GenerationEstimateRequest } from "@/types";

/** 估算跳过原因里已有四语文案的问题码（设定图批量、资产页、默认模型设置共用的说法）。 */
export const SKIP_REASON_KEYS: Record<string, string> = {
  generating: "dashboard:storyboard_batch_skip.generating",
  unsplit: "dashboard:storyboard_batch_skip.unsplit",
  unsaved: "dashboard:storyboard_batch_skip.unsaved",
  video_duration_not_supported: "dashboard:storyboard_batch_skip.video_duration_not_supported",
  image_reference_images_exceeded: "dashboard:storyboard_batch_skip.image_reference_images_exceeded",
  reuse: "dashboard:agent_approval_target_reuse",
  asset_description_required: "assets:sheet_description_required",
  derivative_description_required: "assets:sheet_description_required",
  derivative_owner_sheet_missing: "assets:derivative_owner_sheet_required",
  image_default_model_not_set: "dashboard:image_default_model_not_set",
};

export type EstimateState = { status: "loading" } | { status: "ready"; estimate: GenerationEstimate } | { status: "failed" };

/** 与付费按钮、批量清单共用 POST generation/estimate；价格未知照常显示，不阻止批准。 */
export function useGenerationEstimate(request: GenerationEstimateRequest | null | undefined): EstimateState | null {
  const project = useProjectsStore((s) => s.currentProjectName);
  // 工作区更新时立即撤下旧估算，连续写入合并后再按原审批范围重算。
  const revision = useProjectsStore((s) => (project && request ? (s.projectSnapshotRevisions[project] ?? 0) : null));
  const config = useAppStore((s) => s.capabilitiesRevision);
  const settledRevision = useDebouncedValue(revision);
  const [entry, setEntry] = useState<{ key: string; state: EstimateState } | null>(null);
  const key = `${project}::${revision}::${config}::${JSON.stringify(request)}`;
  useEffect(() => {
    if (!project || !request || revision !== settledRevision) return;
    const controller = new AbortController();
    API.estimateGeneration(project, request, { signal: controller.signal })
      .then((estimate) => {
        if (!controller.signal.aborted) setEntry({ key, state: { status: "ready", estimate } });
      })
      .catch((error: unknown) => {
        reportNonAbortError("generation:estimate", error, controller.signal);
        if (!controller.signal.aborted) setEntry({ key, state: { status: "failed" } });
      });
    return () => controller.abort();
  }, [key, request, project, revision, settledRevision]);
  if (!project || !request) return null;
  return entry?.key === key ? entry.state : { status: "loading" };
}
