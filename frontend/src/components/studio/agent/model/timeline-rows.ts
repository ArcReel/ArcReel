import type { ContentBlock, TodoItem, Turn } from "@/types";
import { isSubagentBlock } from "@/utils/agent/subagent";
import { toolReceipt, type ScriptReceipt } from "./receipts";
import { turnPlainText } from "./utils";
import { isPlanBlock, isWorkBlock, segmentWorkBlocks } from "./work-label";

type RowSpacing = "work" | "tight" | "turn";
type WorkItemEntry = { block: ContentBlock; index: number };
type Runtime = { active: boolean; startedAtMs: number | null };
type WorkSegment = { groupKey: string; items: readonly WorkItemEntry[]; editReceipts: readonly ScriptReceipt[] };

export type TimelineRow = { key: string; spacing: RowSpacing } & (
  | { kind: "user"; turn: Turn }
  | { kind: "assistant-text"; block: ContentBlock; streaming: boolean; showActions: boolean; copyText: string; timestamp?: string }
  | { kind: "working"; key: "working-row"; startedAtMs: number | null }
  | (WorkSegment & { kind: "work-live"; latestThought: ContentBlock | null; currentItem: WorkItemEntry; streaming: boolean; startedAtMs: number | null })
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

function workRow(key: string, items: WorkItemEntry[], streaming: boolean, runtime?: Runtime): TimelineRow {
  const editReceipts = items.flatMap(({ block }) => {
    const receipt = toolReceipt(block);
    return receipt?.kind === "edit" ? [receipt] : [];
  });
  if (runtime?.active || streaming) {
    return {
      kind: "work-live", key, groupKey: key, items, editReceipts, streaming, spacing: "turn",
      startedAtMs: runtime?.startedAtMs ?? null,
      currentItem: items[items.length - 1],
      latestThought: [...items].reverse().find(({ block }) => block.type === "thinking")?.block ?? null,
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
  anchor: string, blocks: ContentBlock[], offset: number, streaming: boolean, runtime?: Runtime,
): TimelineRow[] {
  const segments = segmentWorkBlocks(blocks, offset);
  return segments.map(({ work, items }, i): TimelineRow => {
    const { block, index } = items[0];
    const key = `${anchor}:reply:${block.id ?? index}`;
    const last = i === segments.length - 1;
    if (work) return workRow(key, items, last && streaming, last ? runtime : undefined);
    if (isPlanBlock(block)) {
      return { kind: "plan", key: "latest-plan", todos: block.input.todos, active: Boolean(runtime?.active || streaming), spacing: "turn" };
    }
    if (isSubagentBlock(block)) return { kind: "subagent", key, block, index, spacing: "turn" };
    if (block.type === "text") {
      return { kind: "assistant-text", key, block, streaming: last && streaming, showActions: false, copyText: "", spacing: "turn" };
    }
    return { kind: "inline-block", key, block, index, streaming: last && streaming, spacing: "turn" };
  });
}

function latestPlan(turns: readonly Turn[]) {
  for (let i = turns.length - 1; i >= 0; i--) {
    const blocks = turns[i].content;
    for (let j = blocks.length - 1; j >= 0; j--) {
      if (isPlanBlock(blocks[j])) return blocks[j];
    }
  }
}

function showBlock(block: ContentBlock, plan?: ContentBlock) {
  return visible(block) && (!isPlanBlock(block) || (block === plan && block.input.todos.length > 0));
}

export function draftBoundary(draft: Turn | null) {
  const plan = draft ? latestPlan([draft]) : undefined;
  const head = draft?.content.find(block => showBlock(block, plan));
  const start = !head ? null
    : isWorkBlock(head) ? "merge"
    : isPlanBlock(head) || isSubagentBlock(head) ? "work"
    : "tight";
  return { hasPlan: Boolean(plan), start } as const;
}

export interface CommittedTimeline {
  frozen: TimelineRow[];
  tail: ContentBlock[];
  interrupt?: TimelineRow;
  anchor: string;
  offset: number;
}

function takeTrailingWork(blocks: ContentBlock[]): { frozen: ContentBlock[]; tail: ContentBlock[]; offset: number } {
  let offset = blocks.length;
  while (offset > 0 && isWorkBlock(blocks[offset - 1])) offset--;
  return { frozen: blocks.slice(0, offset), tail: blocks.slice(offset), offset };
}

export function splitCommittedRows(
  turns: readonly Turn[], draft: ReturnType<typeof draftBoundary>, arrived: ReadonlySet<string>, active: boolean,
): CommittedTimeline {
  const rows: TimelineRow[] = [];
  const plan = draft.hasPlan ? undefined : latestPlan(turns);
  let anchor = "start";
  let reply: ContentBlock[] = [];
  let timestamp: string | undefined;

  function finishReply(showActions = true) {
    if (!reply.length) return;
    const projected = replyRows(anchor, reply, 0, false);
    const text = [...projected].reverse().find(row => row.kind === "assistant-text");
    if (text && showActions) {
      text.copyText = turnPlainText({ type: "assistant", content: reply });
      text.showActions = true;
      text.timestamp = timestamp;
    }
    rows.push(...projected);
  }

  let interrupt: TimelineRow | undefined;
  turns.forEach((turn, i) => {
    const blocks = turn.content.filter(block => showBlock(block, plan));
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
    reply = [];
    timestamp = undefined;
    if (turn.type === "user") {
      rows.push({ kind: "user", key, turn, spacing: "turn" });
    } else {
      blocks.forEach((block, index) => rows.push({
        kind: "system", key: `${key}:${index}`, turn, block, index, announce: arrived.has(key), spacing: "turn",
      }));
    }
  });

  const shouldHoldTrailingWork = draft.start === "merge" || (active && !draft.start && !interrupt);
  const { frozen: settledReply, tail, offset } = shouldHoldTrailingWork
    ? takeTrailingWork(reply)
    : { frozen: reply, tail: [] as ContentBlock[], offset: reply.length };
  reply = settledReply;
  finishReply(!draft.start && !active);
  const currentPlan = rows.find(row => row.kind === "plan");
  if (currentPlan) currentPlan.active = active;
  const following = tail.length || draft.start === "merge"
    ? "work"
    : draft.start ?? (interrupt ? "tight" : active ? "work" : null);
  return { frozen: spaceRows(rows, following), tail, interrupt, anchor, offset };
}

export function buildTimelineTail(committed: CommittedTimeline, draft: Turn | null, runtime: Runtime): TimelineRow[] {
  const { anchor, tail, offset, interrupt } = committed;
  const plan = draft ? latestPlan([draft]) : undefined;
  const blocks = draft?.content.filter(block => showBlock(block, plan)) ?? [];
  const rows = replyRows(anchor, [...tail, ...blocks], offset, blocks.length > 0, runtime);
  if (interrupt) rows.push({ ...interrupt });
  const end = rows.at(-1);
  if (runtime.active && end?.kind !== "work-live" && !(end?.kind === "assistant-text" && end.streaming)) {
    rows.push({ kind: "working", key: "working-row", startedAtMs: runtime.startedAtMs, spacing: "turn" });
  }
  return spaceRows(rows);
}
