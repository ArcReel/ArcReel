import type { FocusTarget } from "../projects/focus";
import type { WorkflowAdmission } from "../workflow";
import type { EpisodeItemRef } from "../project";


export type TaskStatus =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled";
export type TaskMediaType = "image" | "video" | "audio" | "text" | "render";

type TaskReceipt = "submitted" | "existing" | "conflict" | "blocked" | "failed" | "pending";

interface TaskReceiptRow {
  receipt: TaskReceipt;
  problem?: { code: string; detail: string; action: string; params: Record<string, unknown> } | null;
}

export interface GenerationMember extends TaskReceiptRow {
  unit_id: string;
  task_id: string | null;
  task_type: string | null;
  task: Pick<TaskItem, "task_id" | "project_name" | "task_type" | "resource_id" | "status" | "candidate_group_id" | "candidate_index"> | null;
  status: TaskStatus | "blocked" | "pending";
  deduped: boolean;
}

export interface GenerationSubmission {
  generation_batch: {
    batch_id: string;
    project: string;
    members: GenerationMember[];
    counts?: BatchProgress["counts"];
    skipped: { unit_id: string; reason?: "no_longer_missing" }[];
    done: boolean;
  };
  batch_admission?: WorkflowAdmission;
}

export interface SingleTaskSubmission {
  task_id: string | null;
  deduped: boolean;
  success?: boolean;
  message?: string;
  receipt?: TaskReceipt;
  generation_batch?: {
    members: TaskReceiptRow[];
  };
}

export type TaskProgress = { task_id: string; seq: number } & (
  | { phase: "waiting"; model: string }
  | { phase: "receiving"; characters: number; thinking: boolean }
  | { phase: "retrying"; error: string; attempt: number; max_attempts: number }
);

export interface BatchProgress {
  batch_id: string;
  submission_state: "submitting" | "submitted";
  done: boolean;
  counts: Record<TaskStatus | "blocked" | "total", number>;
  members: {
    unit_id: string;
    status: TaskStatus;
    task: Pick<TaskItem, "task_id" | "task_type" | "resource_id" | "resource_type" | "script_file"> & { origin_window_id?: string; target?: FocusTarget };
    target_deleted: boolean;
    failed_units: string[];
    written_count: number;
  }[];
}

export interface TaskItem {
  candidate_group_id?: string | null;
  candidate_index?: number | null;
  scope_kind?: "global" | "project";
  batch_id?: string | null;
  progress?: TaskProgress;
  task_id: string;
  project_name: string;
  task_type: string;
  media_type: TaskMediaType;
  resource_id: string;
  episode?: number | null;
  item_id?: string | null;
  position?: number | null;
  resource_ref?: EpisodeItemRef | null;
  resource_type: string | null;
  script_file: string | null;
  payload: Record<string, unknown>;
  status: TaskStatus;
  result: Record<string, unknown> | null;
  error_message: string | null;
  error_code?: string;
  error_params?: Record<string, unknown>;
  error_detail?: string;
  cancelled_by: "user" | "cascade" | "interrupted" | null;
  provider_id: string | null;
  model?: string | null;
  provider_job_id: string | null;
  source: "webui" | "agent";
  queued_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
}

export interface TaskStats {
  queued: number;
  running: number;
  succeeded: number;
  failed: number;
  cancelled: number;
  total: number;
}

export function isTerminalStatus(status: TaskStatus): boolean {
  return status === "succeeded" || status === "failed" || status === "cancelled";
}
