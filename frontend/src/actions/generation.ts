import type { ViewOwner, ViewSlot } from "@/types/assets/asset-sheet";
import { API } from "@/api";
import type { VoiceSampleSelection } from "@/api/generation";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import type { GenerationEstimateRequest, SingleTaskSubmission } from "@/types";
import {
  isActiveStatus,
  isResourceKind,
  useTasksStore,
  type ImageEditResourceKind,
  type OptimisticHandle,
} from "@/stores/tasks-store";
import { submittedTask, TaskSubmissionError } from "./single-task";

export interface EnqueueResult {
  taskIds: string[];
  deduped: boolean;
}

function notifyEnqueued(
  deduped: boolean,
  successText: string | null,
): void {
  const { pushToast } = useAppStore.getState();
  if (deduped) {
    pushToast(i18n.t("dashboard:enqueue_deduped_toast"), "info");
  } else if (successText !== null) {
    pushToast(successText, "success");
  }
}

async function submitSingle(
  mark: OptimisticHandle,
  request: () => Promise<SingleTaskSubmission>,
) {
  try {
    const task = submittedTask(await request());
    mark.settle([task.task_id]);
    return task;
  } catch (error) {
    // 冲突只等旧任务解除占用，不能把它当作本次提交的结果。
    if (error instanceof TaskSubmissionError && error.waitForTaskId) mark.settle([error.waitForTaskId], "conflict");
    else mark.rollback();
    throw error;
  }
}

/** 按回执里的真实任务登记占用。跳过、冲突与待确认项不产生任务。 */
export async function enqueueGeneration(projectName: string, request: GenerationEstimateRequest) {
  const { refreshScope: scope, beginOptimisticActive } = useTasksStore.getState();
  // 分镜图提交到收到回执之间，沿用旧图也要看到这次占用。
  const pending = request.action === "storyboard" && request.scope === "single"
    ? beginOptimisticActive(projectName, "storyboard", request.unit_ids[0]) : null;
  const result = await API.submitGeneration(projectName, request).finally(() => pending?.rollback());
  if (useTasksStore.getState().refreshScope !== scope || (scope?.projectName && scope.projectName !== projectName)) return result;
  const submitted = new Set<string>();
  const terminalSubmissions: string[] = [];
  for (const { task, task_id, receipt } of result.generation_batch.members) {
    if (!task || !task_id || (receipt !== "submitted" && receipt !== "existing")) continue;
    if (task.project_name !== projectName || !isResourceKind(task.task_type) || submitted.has(task_id)) continue;
    submitted.add(task_id);
    if (isActiveStatus(task.status)) beginOptimisticActive(projectName, task.task_type, task.resource_id).settle([task_id]);
    else terminalSubmissions.push(task_id);
  }
  if (terminalSubmissions.length) useTasksStore.setState({ terminalSubmissions });
  void useTasksStore.getState().refreshTasks();
  return result;
}

export async function enqueueNarration(project: string, file: string, unit: string) {
  const result = await submitSingle(
    useTasksStore.getState().beginOptimisticActive(project, "tts", unit),
    () => API.generateTts(project, file, unit),
  );
  notifyEnqueued(result.deduped, result.message ?? null);
  void useTasksStore.getState().refreshTasks();
}

export async function enqueueCharacterVoiceSample(
  projectName: string,
  name: string,
  text: string,
  voice: VoiceSampleSelection,
): Promise<EnqueueResult> {
  const res = await submitSingle(
    useTasksStore.getState().beginOptimisticActive(projectName, "voice_sample", name),
    () => API.generateCharacterVoiceSample(projectName, name, text, voice),
  );
  notifyEnqueued(res.deduped, i18n.t("dashboard:voice_sample_task_submitted_toast", { name }));
  return { taskIds: [res.task_id], deduped: res.deduped };
}

export async function enqueueAssetViews(owner: ViewOwner, slots: ViewSlot[], resourceId: string, slot?: ViewSlot) {
  const store = useTasksStore.getState();
  await submitSingle(
    store.beginOptimisticActive(owner.projectName, slot ? "character_view" : "character_view_pack", resourceId),
    () => API.generateAssetViews(owner, slots, slot),
  );
  void store.refreshTasks();
}

export async function enqueueImageEdit(
  projectName: string,
  params: {
    resourceType: ImageEditResourceKind;
    resourceId: string;
    instruction: string;
    scriptFile?: string | null;
  },
): Promise<EnqueueResult> {
  const res = await submitSingle(
    useTasksStore.getState().beginOptimisticActive(projectName, params.resourceType, params.resourceId),
    () => API.editImage(projectName, params),
  );
  notifyEnqueued(res.deduped, res.message ?? null);
  return { taskIds: [res.task_id], deduped: res.deduped };
}
