import type { ContentBlock, TodoItem, Turn } from "@/types";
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
  | { kind: "plan"; todos: readonly TodoItem[]; active: boolean }
  | { kind: "subagent"; block: ContentBlock; index: number }
  | { kind: "inline-block"; block: ContentBlock; index: number; streaming: boolean }
  | { kind: "system"; turn: Turn; block: ContentBlock; index: number; announce: boolean }
);

function visible(block: ContentBlock) {
  switch (block.type) {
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

function workRow(key: string, items: WorkItemEntry[], streaming: boolean, active: boolean): TimelineRow {
  const editReceipts = items.flatMap(({ block }) => {
    const receipt = toolReceipt(block);
    return receipt?.kind === "edit" ? [receipt] : [];
  });
  if (active || streaming) {
    return {
      kind: "work-live", key, groupKey: key, items, editReceipts, streaming, spacing: "turn",
      currentItem: items[items.length - 1],
    };
  }
  if (items.length === 1) {
    return { kind: "work-single", key, item: items[0], editReceipt: editReceipts[0] ?? null, spacing: "turn" };
  }
  return {
    kind: "work-group", key, groupKey: key, items, editReceipts, spacing: "turn",
    hasError: items.some(({ block }) => block.is_error || block.task_status === "failed" || block.task_status === "timeout"),
  };
}

function replyRows(
  anchor: string, blocks: ContentBlock[], todos: readonly TodoItem[] | undefined, streaming = false, active = false,
): TimelineRow[] {
  const segments = segmentWorkBlocks(blocks);
  const rows = segments.map(({ work, items }, i): TimelineRow => {
    const { block, index } = items[0];
    const key = `${anchor}:reply:${block.id ?? index}`;
    const last = i === segments.length - 1;
    if (work) return workRow(key, items, last && streaming, last && active);
    if (isSubagentBlock(block)) return { kind: "subagent", key, block, index, spacing: "turn" };
    if (block.type === "text") {
      return { kind: "assistant-text", key, block, streaming: last && streaming, showActions: false, copyText: "", spacing: "turn" };
    }
    return { kind: "inline-block", key, block, index, streaming: last && streaming, spacing: "turn" };
  });
  if (todos?.length) {
    rows.unshift({ kind: "plan", key: "latest-plan", todos, active: active || streaming, spacing: "turn" });
  }
  return rows;
}

function latestPlan(turns: readonly Turn[]) {
  for (let i = turns.length - 1; i >= 0; i--) {
    const turn = turns[i];
    for (let j = turn.content.length - 1; j >= 0; j--) {
      const block = turn.content[j];
      if (isPlanBlock(block)) return { turn, todos: block.input.todos };
    }
  }
}

export interface CommittedTimeline {
  frozen: TimelineRow[];
  frozenPlanIndex: number;
  tail: ContentBlock[];
  todos?: readonly TodoItem[];
  interrupt?: TimelineRow;
  anchor: string;
}

export function splitCommittedRows(
  turns: readonly Turn[], arrived: ReadonlySet<string>, tracking: boolean,
): CommittedTimeline {
  const rows: TimelineRow[] = [];
  const plan = latestPlan(turns);
  let frozenPlanIndex = -1;
  let anchor = "start";
  let reply: ContentBlock[] = [];
  let todos: readonly TodoItem[] | undefined;
  let timestamp: string | undefined;

  function finishReply() {
    if (!reply.length && !todos) return;
    const projected = replyRows(anchor, reply, todos);
    const text = [...projected].reverse().find(row => row.kind === "assistant-text");
    if (text) {
      text.copyText = turnPlainText({ type: "assistant", content: reply });
      text.showActions = true;
      text.timestamp = timestamp;
    }
    if (todos?.length) frozenPlanIndex = rows.length;
    rows.push(...projected);
    reply = [];
    todos = undefined;
    timestamp = undefined;
  }

  let interrupt: TimelineRow | undefined;
  turns.forEach((turn, i) => {
    const blocks = turn.content.filter(visible);
    if (!blocks.length) return;
    if (turn.type === "assistant") {
      if (turn === plan?.turn) todos = plan.todos;
      const content = blocks.filter(block => !isPlanBlock(block));
      reply.push(...content);
      if (content.length) timestamp = turn.timestamp ?? timestamp;
      return;
    }
    const key = turn.uuid ?? `turn-${i}`;
    if (i === turns.length - 1 && turn.type === "system" && blocks[0].type === "interrupt_notice") {
      interrupt = { kind: "system", key, turn, block: blocks[0], index: 0, announce: false, spacing: "turn" };
      return;
    }
    finishReply();
    anchor = key;
    if (turn.type === "user") {
      rows.push({ kind: "user", key, turn, spacing: "turn" });
    } else {
      blocks.forEach((block, index) => rows.push({
        kind: "system", key: `${key}:${index}`, turn, block, index, announce: arrived.has(key), spacing: "turn",
      }));
    }
  });

  // A new plan can precede even committed text, so keep the whole open reply together.
  if (!tracking) finishReply();
  const following = tracking ? "work" : interrupt ? "tight" : null;
  return {
    frozen: spaceRows(rows, following), frozenPlanIndex,
    tail: reply, todos, interrupt, anchor,
  };
}

// Drop only the superseded plan. The other cached rows keep their identity across deltas.
export function draftBoundary<T>(committed: CommittedTimeline, draft: Turn | null, frozen: T[]): T[] {
  const index = committed.frozenPlanIndex;
  if (index < 0 || !draft?.content.some(isPlanBlock)) return frozen;
  return frozen.filter((_, i) => i !== index);
}

export function buildTimelineTail(committed: CommittedTimeline, draft: Turn | null, runtime: Runtime): TimelineRow[] {
  const { anchor, tail, interrupt } = committed;
  const todos = (draft && latestPlan([draft]))?.todos ?? committed.todos;
  const blocks = draft?.content.filter(block => visible(block) && !isPlanBlock(block)) ?? [];
  const rows = replyRows(anchor, [...tail, ...blocks], todos, blocks.length > 0, runtime.active);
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
