import type { ContentBlock, TodoItem, Turn } from "@/types";
import { composeAllTurns } from "./utils";


export interface DisplayItem {
  key: string;
  turn: Turn;
  streaming: boolean;
}

export function isTodoList(value: unknown): value is TodoItem[] {
  return Array.isArray(value) && value.every((item: unknown) =>
    typeof item === "object" && item !== null &&
    "content" in item && typeof item.content === "string" &&
    "activeForm" in item && typeof item.activeForm === "string" &&
    "status" in item &&
    (item.status === "pending" || item.status === "in_progress" || item.status === "completed"),
  );
}

/** 计划（TodoWrite）跟随消息流，只保留最新的一版；更早的版本整块不显示。 */
export function isPlanBlock(block: ContentBlock): block is ContentBlock & { input: { todos: TodoItem[] } } {
  return block.type === "tool_use" && block.name === "TodoWrite" && block.is_error !== true && isTodoList(block.input?.todos);
}

function latestPlan(composed: Turn[]): ContentBlock | null {
  for (let i = composed.length - 1; i >= 0; i -= 1) {
    const content = composed[i].content ?? [];
    for (let j = content.length - 1; j >= 0; j -= 1) {
      if (isPlanBlock(content[j])) return content[j];
    }
  }
  return null;
}

export function draftContainsPlan(draftTurn: Turn | null): boolean {
  if (!draftTurn) return false;
  return (draftTurn.content ?? []).some(isPlanBlock);
}

function isInterruptTurn(turn: Turn | undefined): boolean {
  return turn?.type === "system" && (turn.content ?? []).some((b) => b.type === "interrupt_notice");
}

export interface SplitCommittedItems {
  frozen: DisplayItem[];
  tail: DisplayItem[];
  previousKey: string | undefined;
}

export function splitCommittedDisplayItems(turns: Turn[], hideAllPlans = false): SplitCommittedItems {
  const plan = hideAllPlans ? null : latestPlan(turns);
  const current = (block: ContentBlock) => (plan !== null && block === plan) || !isPlanBlock(block);
  const visible = (block: ContentBlock) => isVisibleBlock(block) && current(block);
  const items: DisplayItem[] = [];
  turns.forEach((composed, index) => {
    if (!(composed.content ?? []).some(visible)) return;
    const turn = composed.type === "assistant"
      ? { ...composed, content: composed.content.filter(visible) }
      : composed;

    const previous = items.at(-1);
    if (turn.type === "assistant" && previous?.turn.type === "assistant") {
      previous.turn = {
        ...previous.turn,
        content: [...previous.turn.content, ...turn.content],
        timestamp: turn.timestamp ?? previous.turn.timestamp,
      };
      return;
    }

    const key = turn.type === "assistant"
      ? `${previous?.key ?? "start"}:reply`
      : (turn.uuid ?? `turn-${index}`);
    items.push({ key, turn, streaming: false });
  });

  let tailStart = items.length;
  const last = items.at(-1);
  if (last && isInterruptTurn(last.turn)) {
    tailStart = items.length - 1;
    if (tailStart > 0 && items[tailStart - 1].turn.type === "assistant") {
      tailStart -= 1;
    }
  } else if (last?.turn.type === "assistant") {
    tailStart = items.length - 1;
  }

  return {
    frozen: tailStart === items.length ? items : items.slice(0, tailStart),
    tail: tailStart === items.length ? [] : items.slice(tailStart),
    previousKey: tailStart > 0 ? items[tailStart - 1].key : undefined,
  };
}

export function buildTailDisplayItems(
  tail: DisplayItem[],
  previousKey: string | undefined,
  draftTurn: Turn | null,
): DisplayItem[] {
  if (!draftTurn) return tail;

  const draftPlan = latestPlan([draftTurn]);
  const current = (block: ContentBlock) => block === draftPlan || !isPlanBlock(block);
  const filteredDraft: Turn = draftTurn.type === "assistant"
    ? { ...draftTurn, content: draftTurn.content.filter(current) }
    : draftTurn;

  const last = tail.at(-1);
  const trailingInterrupt = last && isInterruptTurn(last.turn) ? last : null;
  const baseAssistant = trailingInterrupt
    ? (tail.length >= 2 && tail[tail.length - 2].turn.type === "assistant" ? tail[tail.length - 2] : null)
    : (last?.turn.type === "assistant" ? last : null);

  const mergedDraft: DisplayItem = baseAssistant
    ? {
        key: baseAssistant.key,
        turn: {
          ...baseAssistant.turn,
          content: [...baseAssistant.turn.content, ...filteredDraft.content],
          timestamp: filteredDraft.timestamp ?? baseAssistant.turn.timestamp,
        },
        streaming: true,
      }
    : {
        key: `${previousKey ?? "start"}:reply`,
        turn: filteredDraft,
        streaming: true,
      };

  return trailingInterrupt ? [mergedDraft, trailingInterrupt] : [mergedDraft];
}

export function buildDisplayItems(turns: Turn[], draftTurn: Turn | null): DisplayItem[] {
  const items: DisplayItem[] = [];
  const all = composeAllTurns(turns, draftTurn);
  const plan = latestPlan(all);
  const current = (block: ContentBlock) => block === plan || !isPlanBlock(block);
  const visible = (block: ContentBlock) => isVisibleBlock(block) && current(block);
  all.forEach((composed, index) => {
    const streaming = composed === draftTurn;
    if (!streaming && !(composed.content ?? []).some(visible)) return;
    const turn = composed.type === "assistant"
      ? { ...composed, content: composed.content.filter(streaming ? current : visible) }
      : composed;

    const previous = items.at(-1);
    if (turn.type === "assistant" && previous?.turn.type === "assistant") {
      previous.turn = {
        ...previous.turn,
        content: [...previous.turn.content, ...turn.content],
        timestamp: turn.timestamp ?? previous.turn.timestamp,
      };
      previous.streaming ||= streaming;
      return;
    }

    const key = turn.type === "assistant"
      ? `${previous?.key ?? "start"}:reply`
      : (turn.uuid ?? `turn-${index}`);
    items.push({ key, turn, streaming });
  });
  return items;
}

function isVisibleBlock(block: ContentBlock): boolean {
  switch (block.type) {
    case "text":
      return Boolean(block.text?.trim());
    case "thinking":
      return Boolean(block.thinking?.trim());
    case "image":
      return Boolean(block.source?.data);
    case "agent_failure":
      return Boolean(block.failure);
    default:
      return true;
  }
}
