import type { TaskItem } from "@/types";

export interface ReferenceAuthoringFailedUnit {
  unit_id: string;
  code: string;
  message: string;
  abort_reason?: string;
}

export interface ReferenceAuthoringPartialResult {
  taskId: string;
  rewrite: boolean;
  instructions: string | null;
  writtenIds: string[];
  failedUnits: ReferenceAuthoringFailedUnit[];
}

function parseFailedUnit(raw: unknown): ReferenceAuthoringFailedUnit | null {
  if (!raw || typeof raw !== "object") return null;
  const record = raw as Record<string, unknown>;
  const unitId = typeof record.unit_id === "string" ? record.unit_id.trim() : "";
  if (!unitId) return null;
  const code = typeof record.code === "string" ? record.code : "";
  const message = typeof record.message === "string" ? record.message.trim() : "";
  const abortReason =
    typeof record.abort_reason === "string" && record.abort_reason.trim()
      ? record.abort_reason.trim()
      : undefined;
  return abortReason
    ? { unit_id: unitId, code, message, abort_reason: abortReason }
    : { unit_id: unitId, code, message };
}

export function parseReferenceAuthoringPartial(
  task: TaskItem | null | undefined,
): ReferenceAuthoringPartialResult | null {
  if (!task || task.task_type !== "text_episode_script" || task.status !== "succeeded") return null;
  const result = task.result;
  if (!result || result.outcome !== "partial") return null;
  if (!Array.isArray(result.failed_units)) return null;
  const failedUnits = result.failed_units
    .map(parseFailedUnit)
    .filter((item): item is ReferenceAuthoringFailedUnit => item !== null);
  if (failedUnits.length === 0) return null;
  const writtenIds = Array.isArray(result.written_ids)
    ? result.written_ids.filter((id): id is string => typeof id === "string" && id.trim().length > 0)
    : [];
  const rawInstructions = task.payload?.instructions;
  const instructions =
    typeof rawInstructions === "string" && rawInstructions.trim() ? rawInstructions.trim() : null;
  return {
    taskId: task.task_id,
    rewrite: task.payload?.rewrite === true,
    instructions,
    writtenIds,
    failedUnits,
  };
}
