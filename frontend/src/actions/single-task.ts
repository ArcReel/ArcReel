import { ApiRequestError } from "@/api/errors";
import i18n from "@/i18n";
import type { SingleTaskSubmission } from "@/types";

export class TaskSubmissionError extends ApiRequestError {
  readonly waitForTaskId?: string;

  constructor(submission: SingleTaskSubmission) {
    const member = submission.generation_batch?.members[0];
    const problem = member?.problem;
    const message = submission.message || problem?.detail || i18n.t("workflow:problem_generation_enqueue_failed");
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
