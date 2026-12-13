import { ApiRequestError } from "@/api/errors";
import i18n from "@/i18n";
import type { SingleTaskSubmission } from "@/types";

export class TaskSubmissionError extends ApiRequestError {
  readonly waitForTaskId?: string;

  constructor(submission: SingleTaskSubmission) {
    const member = submission.generation_batch?.members[0];
    const problem = member?.problem;
    const t = i18n.getFixedT(null, "workflow");
    const fallback = submission.message || problem?.detail || t("problem_generation_enqueue_failed");
    const summary = problem ? t(`problem_${problem.code}`, { defaultValue: fallback }) : fallback;
    // 冲突提示已经说明本次未提交和何时重试。
    const step = problem && problem.code !== "generation_active_task_conflict" && problem.action !== "none"
      ? t(`action_${problem.action}`, { defaultValue: "" })
      : "";
    const message = step ? `${summary} ${t("next_step", { step })}` : summary;
    super(message, undefined, undefined, problem);
    const id = problem?.params.task_id;
    if ((submission.receipt ?? member?.receipt) === "conflict" && typeof id === "string") {
      this.waitForTaskId = id;
    }
  }
}

export function submittedTask<T extends SingleTaskSubmission>(submission: T) {
  if (submission.success === false || !submission.task_id) throw new TaskSubmissionError(submission);
  return { ...submission, task_id: submission.task_id };
}
