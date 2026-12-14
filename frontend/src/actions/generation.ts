import { API, derivativeResourceId } from "@/api";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import type { GenerationEstimateRequest, SingleTaskSubmission } from "@/types";
import {
  isActiveStatus,
  isResourceKind,
  useTasksStore,
  type ImageEditResourceKind,
  type OptimisticHandle,
  type ResourceKind,
} from "@/stores/tasks-store";
import { submittedTask, TaskSubmissionError } from "./single-task";

export interface EnqueueResult {
  taskIds: string[];
  deduped: boolean;
}

function notifyEnqueued(
  deduped: boolean,
  successText: string | null,
  successTone: "success" | "info" = "success",
): void {
  const { pushToast } = useAppStore.getState();
  if (deduped) {
    pushToast(i18n.t("dashboard:enqueue_deduped_toast"), "info");
  } else if (successText !== null) {
    pushToast(successText, successTone);
  }
}

function markResource(
  projectName: string,
  resourceKind: ResourceKind,
  resourceId: string,
  pendingTaskType: string,
): OptimisticHandle {
  return useTasksStore
    .getState()
    .beginOptimisticActive(projectName, resourceKind, resourceId, pendingTaskType);
}

async function submit<T>(
  marks: readonly OptimisticHandle[],
  request: () => Promise<T>,
  taskIdsOf: (res: T, markIndex: number) => string[],
): Promise<T> {
  try {
    const res = await request();
    marks.forEach((m, index) => m.settle(taskIdsOf(res, index)));
    return res;
  } catch (e) {
    // 冲突只等旧任务解除占用，不能把它当作本次提交的结果。
    const activeId = e instanceof TaskSubmissionError && e.waitForTaskId;
    for (const m of marks) {
      if (activeId) m.settle([activeId], "conflict");
      else m.rollback();
    }
    throw e;
  }
}

function submitSingle(
  marks: readonly OptimisticHandle[],
  request: () => Promise<SingleTaskSubmission>,
) {
  return submit(marks, async () => submittedTask(await request()), (res) => [res.task_id]);
}

/** 按回执里的真实任务登记占用。跳过、冲突与待确认项不产生任务。 */
export async function enqueueGeneration(projectName: string, request: GenerationEstimateRequest) {
  const scope = useTasksStore.getState().refreshScope;
  const result = await API.submitGeneration(projectName, request);
  if (useTasksStore.getState().refreshScope !== scope || (scope?.projectName && scope.projectName !== projectName)) return result;
  const submitted = new Set<string>();
  const terminalSubmissions: string[] = [];
  for (const { task, task_id, receipt } of result.generation_batch.members) {
    if (!task || !task_id || (receipt !== "submitted" && receipt !== "existing")) continue;
    if (task.project_name !== projectName || !isResourceKind(task.task_type) || submitted.has(task_id)) continue;
    submitted.add(task_id);
    if (isActiveStatus(task.status)) markResource(projectName, task.task_type, task.resource_id, task.task_type).settle([task_id]);
    else terminalSubmissions.push(task_id);
  }
  if (terminalSubmissions.length) useTasksStore.setState({ terminalSubmissions });
  void useTasksStore.getState().refreshTasks();
  return result;
}

export async function enqueueCharacterDerivative(
  projectName: string,
  characterName: string,
  derivativeName: string,
): Promise<EnqueueResult> {
  const resourceId = derivativeResourceId(characterName, derivativeName);
  const res = await submitSingle(
    [markResource(projectName, "character_derivative", resourceId, "character_derivative")],
    () => API.generateCharacterDerivative(projectName, characterName, derivativeName),
  );
  notifyEnqueued(res.deduped, res.message ?? null);
  return { taskIds: [res.task_id], deduped: res.deduped };
}

export async function enqueueCharacterVoiceSample(
  projectName: string,
  name: string,
  text: string,
  voice: string,
): Promise<EnqueueResult> {
  const res = await submitSingle(
    [markResource(projectName, "voice_sample", name, "voice_sample")],
    () => API.generateCharacterVoiceSample(projectName, name, text, voice),
  );
  notifyEnqueued(res.deduped, i18n.t("dashboard:voice_sample_task_submitted_toast", { name }));
  return { taskIds: [res.task_id], deduped: res.deduped };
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
    [markResource(projectName, params.resourceType, params.resourceId, "image_edit")],
    () => API.editImage(projectName, params),
  );
  notifyEnqueued(res.deduped, res.message ?? null);
  return { taskIds: [res.task_id], deduped: res.deduped };
}

function memberTaskIds(batch: { members: ReadonlyArray<{ task_id?: string | null }> }): string[] {
  return batch.members.flatMap((member) => (member.task_id ? [member.task_id] : []));
}

export async function enqueueScriptWriting({ project, episode, redo }: {
  project: string;
  episode: number;
  redo?: number;
}): Promise<EnqueueResult> {
  const kind = "text_script_writing";
  const { batch } = await submit(
    [markResource(project, kind, `episode-${episode}`, kind)],
    () => API.writeScript(project, episode, redo),
    (response) => memberTaskIds(response.batch),
  );
  const taskIds = memberTaskIds(batch);
  if (!taskIds.length) throw new Error(i18n.t("dashboard:reference_batch_enqueue_none_queued_title"));
  return { taskIds, deduped: batch.members.some((member) => member.deduped === true) };
}

export const EPISODE_PLANNING_SLOTS = ["episode-planning", "episode-planning-next"] as const;

export async function enqueueEpisodePlanning(
  projectName: string,
  instructions: string | null,
): Promise<EnqueueResult> {
  const res = await submit(
    [markResource(projectName, "text_episode_plan", EPISODE_PLANNING_SLOTS[0], "text_episode_plan")],
    () => API.planEpisodes(projectName, instructions),
    (response) => memberTaskIds(response.batch),
  );
  const taskIds = memberTaskIds(res.batch);
  const deduped = res.batch.members.some((member) => member.deduped === true);
  notifyEnqueued(deduped, null);
  return { taskIds, deduped };
}
