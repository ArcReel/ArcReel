import { API } from "@/api";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import type { RenderKind, RenderOptions, RenderSubmission } from "@/types";
import { submittedTask } from "./single-task";

export async function submitRender(
  projectName: string,
  timelineId: string,
  kind: RenderKind,
  options: RenderOptions,
): Promise<RenderSubmission & { task_id: string }> {
  const { narration, revision } = options;
  const submission =
    kind === "final_cut"
      ? await API.renderFinalCut(projectName, timelineId, options)
      : kind === "jianying_draft"
        ? await API.exportJianyingDraft(projectName, timelineId, { narration, revision })
        : await API.exportStoryboards(projectName, timelineId, kind, revision!);
  const task = submittedTask(submission);
  if (task.deduped) {
    useAppStore.getState().pushToast(i18n.t("dashboard:enqueue_deduped_toast"), "info");
  }
  return task;
}
