import type { ContentBlock, TimelineEntry } from "@/types";
import { tryParseJson } from "@/utils/json";

export function isDelegation(block: ContentBlock): boolean {
  return block.type === "tool_use" && (block.name === "delegate_task" || block.name === "mcp__arcreel__delegate_task");
}

export function isSubagentBlock(block: ContentBlock): boolean {
  return block.type === "tool_use" && (block.name === "Agent" || block.name === "Task" || !!block.sub_turns || isDelegation(block));
}

function text(value: unknown): string | undefined {
  return typeof value === "string" ? value.trim() || undefined : undefined;
}

function object(value: unknown): Record<string, unknown> {
  if (typeof value === "string") {
    const parsed = tryParseJson(value);
    value = parsed.ok ? parsed.value : null;
  }
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

export function delegationReceipt(entry: TimelineEntry, result: string): ContentBlock {
  const payload = object(entry.structuredContent ?? entry.structured_content ?? result.trim().split("\n").at(-1));
  const envelope = object(payload.structuredContent ?? payload);
  const task = object(envelope.delegated_task ?? envelope);
  return {
    type: "task_progress",
    task_id: text(task.task_id) ?? text(task.delegated_session_id),
    task_status: text(task.status) ?? text(task.task_status) ?? (task.work_state === "working" ? "running" : undefined),
    target_engine_kind: text(task.engine_kind) ?? text(task.target_engine_kind),
    target_model: text(task.model) ?? text(task.target_model),
    title: text(task.title),
    summary: text(task.summary),
  };
}

export function delegationInfo(block: ContentBlock, outcome?: ContentBlock, childId?: string): ContentBlock {
  const input = block.input;
  const target = object(input?.target);
  const receipt = block.task_info;
  return {
    type: "task_progress",
    ...outcome,
    task_id: outcome?.task_id ?? receipt?.task_id ?? childId,
    task_status: outcome?.task_status ?? receipt?.task_status ?? (childId ? "running" : undefined),
    title: outcome?.title ?? receipt?.title ?? text(input?.title),
    target_engine_kind: outcome?.target_engine_kind ?? receipt?.target_engine_kind ?? text(target.engine_kind) ?? text(input?.target_engine_kind),
    target_model: outcome?.target_model ?? receipt?.target_model ?? text(target.model) ?? text(input?.target_model),
    summary: outcome?.summary ?? receipt?.summary,
  };
}

const DELEGATED_WAKEUP_HEADER = /^\[Async Delegated Task Completed\] operation=(delegate_task(?::\S+)?) delegated_session_id=(\S+)\r?\n/;

export function parseDelegatedTaskWakeup(entry: TimelineEntry, rawText: string): ContentBlock | null {
  const trimmed = rawText.trim();
  const header = DELEGATED_WAKEUP_HEADER.exec(trimmed);
  if (!header) return null;
  const payload = object(trimmed.slice(header[0].length));
  const taskId = text(payload.task_id) ?? text(payload.delegated_session_id);
  if (payload.kind !== "delegated_task" || taskId !== header[2]) return null;
  if (payload.operation !== undefined && payload.operation !== header[1]) return null;
  if (payload.delegated_session_id !== undefined && payload.delegated_session_id !== taskId) return null;
  const status = text(payload.status) ?? (payload.ok === false ? "failed" : "completed");
  return {
    type: "delegated_task_report",
    task_id: taskId,
    title: text(payload.title),
    task_status: status,
    summary: text(payload.summary) ?? text(payload.error),
    target_engine_kind: text(payload.target_engine_kind),
    target_model: text(payload.target_model),
    timestamp: entry.timestamp,
  };
}
