import type { ContentBlock, TodoItem, Turn } from "@/types";
import { parseIsoTimestamp } from "@/utils/date-format";
import { isSubagentBlock } from "@/utils/agent/subagent";
import { toolReceipt, type ScriptReceipt } from "./receipts";
import { turnPlainText } from "./utils";
import { isPlanBlock, segmentWorkBlocks } from "./work-label";

type RowSpacing = "work" | "tight" | "turn";
type WorkItemEntry = { block: ContentBlock; index: number };
type Runtime = { active: boolean; startedAtMs: number | null };
type WorkSegment = { groupKey: string; items: readonly WorkItemEntry[]; editReceipts: readonly ScriptReceipt[] };

export type TimelineRow = { key: string; spacing: RowSpacing } & (
  | { kind: "user"; turn: Turn }
  | { kind: "assistant-text"; block: ContentBlock; streaming: boolean; showActions: boolean; copyText: string; timestamp?: string }
  | { kind: "working"; key: "working-header"; startedAtMs: number | null }
  | { kind: "thinking"; key: "thinking-row" }
  | (WorkSegment & { kind: "work-live"; currentItem: WorkItemEntry; streaming: boolean })
  | { kind: "work-single"; item: WorkItemEntry; editReceipt: ScriptReceipt | null }
  | (WorkSegment & { kind: "work-group"; hasError: boolean })
  | (WorkSegment & { kind: "turn-fold"; hasError: boolean; durationMs: number | null; timestamp?: string; anchor: string })
  | { kind: "subagent"; block: ContentBlock; index: number }
  | { kind: "inline-block"; block: ContentBlock; index: number; streaming: boolean }
  | { kind: "system"; turn: Turn; block: ContentBlock; index: number; announce: boolean }
);

function visible(block: ContentBlock) {
  switch (block.type) {
    case "tool_use": return !isPlanBlock(block);
    case "text": return Boolean(block.text?.trim());
    case "thinking": return Boolean(block.thinking?.trim());
    case "image": return Boolean(block.source?.data);
    case "agent_failure": return Boolean(block.failure);
    default: return true;
  }
}

function workFamily(row: TimelineRow) {
  if (row.kind === "system") {
    return row.block.type === "delegated_task_report" || row.block.type === "wakeup_terminal_result";
  }
  return row.kind !== "user" && row.kind !== "assistant-text" && row.kind !== "inline-block";
}

function spaceRows(rows: TimelineRow[], following: "work" | "tight" | null = null) {
  for (const [i, row] of rows.entries()) {
    const next = rows[i + 1];
    const after = next ? next.kind === "user" ? null : workFamily(next) ? "work" : "tight" : following;
    row.spacing = !after ? "turn" : after === "work" && workFamily(row) ? "work" : "tight";
  }
  return rows;
}

type ReplyState =
  | { kind: "live"; anchor: string; streaming: boolean; active: boolean }
  | { kind: "settled"; anchor: string; userTimestamp?: string; timestamp?: string };

function workRow(key: string, items: WorkItemEntry[], state: ReplyState | null): TimelineRow {
  const editReceipts = items.flatMap(({ block }) => {
    const receipt = toolReceipt(block);
    return receipt?.kind === "edit" ? [receipt] : [];
  });
  const segment = { key, groupKey: key, items, editReceipts, spacing: "turn" } as const;
  if (state?.kind === "live" && (state.active || state.streaming)) {
    return { ...segment, kind: "work-live", streaming: state.streaming, currentItem: items[items.length - 1] };
  }
  const hasError = items.some(({ block }) => block.is_error || block.task_status === "failed" || block.task_status === "timeout");
  if (state?.kind === "settled") {
    const { anchor, userTimestamp, timestamp } = state;
    const diff = timestamp && userTimestamp
      ? parseIsoTimestamp(timestamp).getTime() - parseIsoTimestamp(userTimestamp).getTime()
      : NaN;
    const durationMs = Number.isFinite(diff) && diff >= 1000 ? diff : null;
    return { ...segment, kind: "turn-fold", hasError, anchor, timestamp, durationMs };
  }
  if (items.length === 1) {
    return { kind: "work-single", key, item: items[0], editReceipt: editReceipts[0] ?? null, spacing: "turn" };
  }
  return { ...segment, kind: "work-group", hasError };
}

function replyRows(blocks: ContentBlock[], state: ReplyState): TimelineRow[] {
  const streaming = state.kind === "live" && state.streaming;
  const segments = segmentWorkBlocks(blocks);
  return segments.map(({ work, items }, i): TimelineRow => {
    const { block, index } = items[0];
    const key = `${state.anchor}:reply:${block.id ?? index}`;
    const last = i === segments.length - 1;
    if (work) {
      const atBoundary = state.kind === "settled" ? i === 0 : last;
      return workRow(key, items, atBoundary ? state : null);
    }
    if (isSubagentBlock(block)) return { kind: "subagent", key, block, index, spacing: "turn" };
    if (block.type === "text") {
      return { kind: "assistant-text", key, block, streaming: last && streaming, showActions: false, copyText: "", spacing: "turn" };
    }
    return { kind: "inline-block", key, block, index, streaming: last && streaming, spacing: "turn" };
  });
}

export function latestSessionPlan(
  turns: readonly Turn[], draftTurn: Turn | null,
): { key: string; todos: readonly TodoItem[] } | null {
  for (let i = turns.length; i >= 0; i--) {
    const turn = i === turns.length ? draftTurn : turns[i];
    if (turn?.type !== "assistant") continue;
    for (let j = turn.content.length - 1; j >= 0; j--) {
      const block = turn.content[j];
      if (isPlanBlock(block)) {
        const todos = block.input.todos;
        return { key: `${block.id ?? `${i}:${j}`}:${JSON.stringify(todos)}`, todos };
      }
    }
  }
  return null;
}

export interface CommittedTimeline {
  frozen: TimelineRow[];
  tail: ContentBlock[];
  interrupt?: TimelineRow;
  anchor: string;
}

export function splitCommittedRows(
  turns: readonly Turn[], arrived: ReadonlySet<string>, tracking: boolean,
): CommittedTimeline {
  const rows: TimelineRow[] = [];
  let anchor = "start";
  let reply: ContentBlock[] = [];
  let userTimestamp: string | undefined;
  let timestamp: string | undefined;

  function finishReply() {
    if (!reply.length) return;
    const projected = replyRows(reply, { kind: "settled", anchor, userTimestamp, timestamp });
    const text = [...projected].reverse().find(row => row.kind === "assistant-text");
    if (text) {
      text.copyText = turnPlainText({ type: "assistant", content: reply });
      text.showActions = true;
      text.timestamp = timestamp;
    }
    rows.push(...projected);
    reply = [];
    timestamp = undefined;
  }

  let interrupt: TimelineRow | undefined;
  turns.forEach((turn, i) => {
    const blocks = turn.content.filter(visible);
    if (!blocks.length) return;
    if (turn.type === "assistant") {
      reply.push(...blocks);
      timestamp = turn.timestamp ?? timestamp;
      return;
    }
    const key = turn.uuid ?? `turn-${i}`;
    if (i === turns.length - 1 && turn.type === "system" && blocks[0].type === "interrupt_notice") {
      interrupt = { kind: "system", key, turn, block: blocks[0], index: 0, announce: false, spacing: "turn" };
      return;
    }
    finishReply();
    anchor = key;
    userTimestamp = turn.type === "user" ? turn.timestamp : undefined;
    if (turn.type === "user") {
      rows.push({ kind: "user", key, turn, spacing: "turn" });
    } else {
      blocks.forEach((block, index) => rows.push({
        kind: "system", key: `${key}:${index}`, turn, block, index, announce: arrived.has(key), spacing: "turn",
      }));
    }
  });

  if (!tracking) finishReply();
  const following = tracking ? "work" : interrupt ? "tight" : null;
  return {
    frozen: spaceRows(rows, following),
    tail: reply, interrupt, anchor,
  };
}

export function buildTimelineTail(committed: CommittedTimeline, draft: Turn | null, runtime: Runtime): TimelineRow[] {
  const { anchor, tail, interrupt } = committed;
  const blocks = draft?.content.filter(visible) ?? [];
  const rows = replyRows([...tail, ...blocks], {
    kind: "live",
    anchor,
    streaming: runtime.active && blocks.length > 0,
    active: runtime.active,
  });
  if (interrupt) rows.push({ ...interrupt });
  if (runtime.active) {
    rows.unshift({ kind: "working", key: "working-header", startedAtMs: runtime.startedAtMs, spacing: "turn" });
    const end = rows.at(-1);
    if (end?.kind !== "work-live" && !(end?.kind === "assistant-text" && end.streaming)) {
      rows.push({ kind: "thinking", key: "thinking-row", spacing: "turn" });
    }
  }
  return spaceRows(rows);
}
