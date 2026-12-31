
import { delegationInfo, delegationReceipt, isDelegation, parseDelegatedTaskWakeup } from "./subagent";
import { tryParseJson } from "@/utils/json";
import type {
  ContentBlock,
  DraftDeltaPayload,
  DraftState,
  TimelineEntry,
  Turn,
} from "@/types";

function entryBlocks(entry: TimelineEntry): ContentBlock[] {
  const content = entry.content;
  if (Array.isArray(content)) return content;
  if (typeof content === "string" && content) return [{ type: "text", text: content }];
  return [];
}

function blocksText(blocks: ContentBlock[]): string {
  return blocks
    .filter((b) => b.type === "text")
    .map((b) => b.text ?? "")
    .join("\n");
}

function cloneBlock(block: ContentBlock): ContentBlock {
  return structuredClone(block);
}

export function mergeEntriesBySeq(
  existing: TimelineEntry[],
  incoming: TimelineEntry[],
): TimelineEntry[] {
  if (existing.length === 0) return [...incoming].sort((a, b) => a.seq - b.seq);
  if (incoming.length === 0) return existing;
  const bySeq = new Map<number, TimelineEntry>();
  for (const entry of existing) bySeq.set(entry.seq, entry);
  for (const entry of incoming) {
    if (!bySeq.has(entry.seq)) bySeq.set(entry.seq, entry);
  }
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}


interface InternalTurn {
  type: Turn["type"];
  content: ContentBlock[];
  uuid?: string;
  timestamp?: string;
  version: number;
}

interface ToolUseSite {
  fold: Fold;
  turn: InternalTurn;
  block: ContentBlock;
}

interface Fold {
  committed: InternalTurn[];
  cursor: InternalTurn | null;
  group: SubagentGroup | null;
  version: number;
  displayVersion: number;
  display: Turn[];
}

interface SubagentGroup {
  delegatedSessionId?: string;
  id: string;
  fold: Fold;
  anchor: ToolUseSite | null;
}

interface PendingToolResult {
  fold: Fold;
  entry: TimelineEntry;
  resultText: string;
  turn: InternalTurn;
  block: ContentBlock;
}

export interface TimelineProjector {
  project(entries: TimelineEntry[]): Turn[];
  readonly size: number;
}

export function createTimelineProjector(): TimelineProjector {
  let source: TimelineEntry[] = [];
  let count = 0;

  let versionCounter = 0;
  let main: Fold = newFold();
  let groups = new Map<string, SubagentGroup>();
  let pendingGroups = new Set<SubagentGroup>();
  let subagentOutcomes = new Map<string, ContentBlock>();
  let toolUseSites = new Map<string, ToolUseSite>();
  let taskSites = new Map<string, Set<ToolUseSite>>();
  let pendingToolResults = new Map<string, PendingToolResult>();
  let turnViewCache = new WeakMap<InternalTurn, { version: number; turn: Turn }>();
  let composed: Turn[] = [];
  let composedDirty = true;

  function newFold(): Fold {
    return { committed: [], cursor: null, group: null, version: 0, displayVersion: -1, display: [] };
  }

  function reset(): void {
    versionCounter = 0;
    main = newFold();
    groups = new Map();
    pendingGroups = new Set();
    subagentOutcomes = new Map();
    toolUseSites = new Map();
    taskSites = new Map();
    pendingToolResults = new Map();
    turnViewCache = new WeakMap();
    composed = [];
    composedDirty = true;
    count = 0;
  }

  function anchorCreatesCycle(anchorFold: Fold, targetFold: Fold): boolean {
    const seen = new Set<Fold>();
    let current: Fold | null = anchorFold;
    while (current) {
      if (current === targetFold) return true;
      if (seen.has(current)) return false;
      seen.add(current);
      current = current.group?.anchor?.fold ?? null;
    }
    return false;
  }

  function touch(fold: Fold, turn: InternalTurn): void {
    composedDirty = true;
    turn.version = ++versionCounter;
    const seen = new Set<Fold>();
    let current: Fold | null = fold;
    while (current && !seen.has(current)) {
      seen.add(current);
      current.version = ++versionCounter;
      const anchor: ToolUseSite | null = current.group?.anchor ?? null;
      if (!anchor) break;
      anchor.turn.version = ++versionCounter;
      current = anchor.fold;
    }
  }

  function startTurn(fold: Fold, type: Turn["type"], content: ContentBlock[], entry: TimelineEntry): InternalTurn {
    if (fold.cursor) fold.committed.push(fold.cursor);
    const turn: InternalTurn = { type, content, uuid: entry.uuid, timestamp: entry.timestamp, version: 0 };
    fold.cursor = turn;
    touch(fold, turn);
    return turn;
  }

  function attachSystemBlock(fold: Fold, entry: TimelineEntry, block: ContentBlock): InternalTurn {
    if (fold.cursor && fold.cursor.type === "assistant") {
      fold.cursor.content.push(block);
      touch(fold, fold.cursor);
      return fold.cursor;
    }
    return startTurn(fold, "system", [block], entry);
  }

  function findTaskBlock(content: ContentBlock[], taskId: string): ContentBlock | null {
    for (const block of content) {
      if (block.type === "task_progress" && block.task_id === taskId) return block;
    }
    return null;
  }

  function findTaskSite(fold: Fold, taskId: string): { turn: InternalTurn; block: ContentBlock } | null {
    if (fold.cursor) {
      const found = findTaskBlock(fold.cursor.content, taskId);
      if (found) return { turn: fold.cursor, block: found };
    }
    for (let i = fold.committed.length - 1; i >= 0; i -= 1) {
      const turn = fold.committed[i];
      const found = findTaskBlock(turn.content, taskId);
      if (found) return { turn, block: found };
    }
    return null;
  }

  function applyTaskBlock(fold: Fold, entry: TimelineEntry, taskBlock: ContentBlock, updateOnly: boolean): void {
    const taskId = taskBlock.task_id;
    if (taskId && updateOnly) {
      const site = findTaskSite(fold, taskId);
      if (site) {
        const existing = site.block;
        existing.status = taskBlock.status;
        if (taskBlock.summary) existing.summary = taskBlock.summary;
        if (taskBlock.task_status) existing.task_status = taskBlock.task_status;
        if (taskBlock.usage) existing.usage = taskBlock.usage;
        touch(fold, site.turn);
        return;
      }
    }
    attachSystemBlock(fold, entry, taskBlock);
  }

  function removePendingResultBlock(pending: PendingToolResult): void {
    const idx = pending.turn.content.indexOf(pending.block);
    if (idx !== -1) pending.turn.content.splice(idx, 1);
    if (pending.turn.content.length === 0) {
      if (pending.fold.cursor === pending.turn) {
        pending.fold.cursor = pending.fold.committed.pop() ?? null;
      } else {
        const turnIdx = pending.fold.committed.indexOf(pending.turn);
        if (turnIdx !== -1) pending.fold.committed.splice(turnIdx, 1);
      }
      pending.fold.version = ++versionCounter;
      composedDirty = true;
      return;
    }
    touch(pending.fold, pending.turn);
  }

  function applyToolResultToSite(site: ToolUseSite, entry: TimelineEntry, resultText: string): void {
    site.block.result = resultText;
    if (isDelegation(site.block)) {
      const receipt = delegationReceipt(entry, resultText);
      site.block.task_info = receipt;
      if (receipt.task_id) {
        registerToolUse(site.fold, site.turn, site.block, receipt.task_id);
        let linked = taskSites.get(receipt.task_id);
        if (!linked) {
          linked = new Set();
          taskSites.set(receipt.task_id, linked);
        }
        linked.add(site);
      }
    }
    site.block.is_error = Boolean(entry.is_error);
    if (entry.timestamp && site.turn === site.fold.cursor) site.turn.timestamp = entry.timestamp;
    touch(site.fold, site.turn);
  }

  function registerToolUse(fold: Fold, turn: InternalTurn, block: ContentBlock, id = block.id): void {
    if (!id) return;
    if (!toolUseSites.has(id)) toolUseSites.set(id, { fold, turn, block });
    const site = toolUseSites.get(id);
    const group = groups.get(id);
    if (group && !group.anchor && site && !anchorCreatesCycle(site.fold, group.fold)) {
      group.anchor = site;
      pendingGroups.delete(group);
      touch(site.fold, site.turn);
    }
    const pending = pendingToolResults.get(id);
    if (pending && pending.fold === fold && site && site.block === block) {
      pendingToolResults.delete(id);
      removePendingResultBlock(pending);
      applyToolResultToSite(site, pending.entry, pending.resultText);
    }
  }

  function groupFoldFor(parentId: string): Fold {
    let group = groups.get(parentId);
    if (!group) {
      const fold = newFold();
      group = { id: parentId, fold, anchor: null };
      fold.group = group;
      groups.set(parentId, group);
      const site = toolUseSites.get(parentId);
      if (site && !anchorCreatesCycle(site.fold, fold)) {
        group.anchor = site;
        touch(site.fold, site.turn);
      } else {
        pendingGroups.add(group);
      }
      composedDirty = true;
    }
    return group.fold;
  }

  function recordTaskOutcome(keys: (string | null | undefined)[], outcome: ContentBlock): void {
    const touched = new Set<ToolUseSite>();
    for (const rawKey of keys) {
      if (!rawKey) continue;
      subagentOutcomes.set(rawKey, outcome);
      const site = toolUseSites.get(rawKey);
      if (site) touched.add(site);
      const linked = taskSites.get(rawKey);
      if (linked) {
        for (const s of linked) touched.add(s);
      }
    }
    for (const site of touched) touch(site.fold, site.turn);
    composedDirty = true;
  }

  function subagentKey(toolId: string, entry: TimelineEntry): string {
    return toolUseSites.has(toolId) ? toolId : entry.delegated_session_id ?? toolId;
  }

  function appendOne(entry: TimelineEntry): void {
    const fold = entry.parent_tool_use_id ? groupFoldFor(subagentKey(entry.parent_tool_use_id, entry)) : main;

    if (fold.group && entry.delegated_session_id) fold.group.delegatedSessionId = entry.delegated_session_id;

    if (entry.type === "assistant") {
      const blocks = entryBlocks(entry).map(cloneBlock);
      let turn: InternalTurn;
      if (fold.cursor && fold.cursor.type === "assistant") {
        fold.cursor.content.push(...blocks);
        if (entry.timestamp) fold.cursor.timestamp = entry.timestamp;
        turn = fold.cursor;
        touch(fold, turn);
      } else {
        turn = startTurn(fold, "assistant", blocks, entry);
      }
      for (const block of blocks) {
        if (block.type === "tool_use") registerToolUse(fold, turn, block);
      }
      return;
    }

    if (entry.type === "tool_result") {
      const resultText = typeof entry.content === "string" ? entry.content : blocksText(entryBlocks(entry));
      let site: ToolUseSite | null = null;
      if (entry.tool_use_id) {
        const hit = toolUseSites.get(entry.tool_use_id);
        if (hit && hit.fold === fold) site = hit;
      }
      if (site) {
        applyToolResultToSite(site, entry, resultText);
      } else {
        const orphanBlock: ContentBlock = {
          type: "tool_result",
          tool_use_id: entry.tool_use_id ?? undefined,
          content: resultText,
          is_error: Boolean(entry.is_error),
        };
        const orphanTurn = attachSystemBlock(fold, entry, orphanBlock);
        if (entry.tool_use_id) {
          pendingToolResults.set(entry.tool_use_id, {
            fold,
            entry,
            resultText,
            turn: orphanTurn,
            block: orphanBlock,
          });
        }
      }
      return;
    }

    if (entry.type === "system") {
      if (entry.subtype === "agent_turn_failure" && entry.failure) {
        startTurn(
          fold,
          "system",
          [{ type: "agent_failure", failure: structuredClone(entry.failure) }],
          entry,
        );
        return;
      }
      if (entry.subtype === "skill_invocation") {
        const site = entry.tool_use_id != null ? toolUseSites.get(entry.tool_use_id) : null;
        const anchored = site != null && site.fold === fold;
        if (!anchored) {
          attachSystemBlock(fold, entry, {
            type: "skill_invocation",
            skill_name: entry.skill_name ?? undefined,
            skill_args: entry.skill_args ?? undefined,
            tool_use_id: entry.tool_use_id ?? undefined,
          });
        }
        return;
      }
      if (entry.subtype === "interrupt") {
        startTurn(fold, "system", [{ type: "interrupt_notice" }], entry);
        return;
      }
      if (entry.subtype === "wakeup_terminal_result") {
        startTurn(
          fold,
          "system",
          [
            {
              type: "wakeup_terminal_result",
              delivery_id: entry.delivery_id,
              source_kind: entry.source_kind,
              operation: entry.operation,
              batch_id: entry.batch_id ?? null,
              delegated_session_id: entry.delegated_session_id ?? null,
              tool_use_id: entry.tool_use_id ?? undefined,
              reason: entry.reason,
              terminal_payload: entry.terminal_payload ? structuredClone(entry.terminal_payload) : undefined,
            },
          ],
          entry,
        );
        if (entry.source_kind === "delegated_task" && (entry.delegated_session_id || entry.tool_use_id)) {
          const payload = entry.terminal_payload;
          const payloadStatus =
            (typeof payload?.task_status === "string" && payload.task_status) ||
            (typeof payload?.status === "string" && payload.status) ||
            (entry.reason === "delegated_task_interrupted_on_restart" ? "interrupted" : undefined);
          const taskId =
            (typeof payload?.task_id === "string" && payload.task_id) || entry.delegated_session_id || undefined;
          recordTaskOutcome([entry.tool_use_id, entry.delegated_session_id, taskId], {
            type: "task_progress",
            status: "task_notification",
            task_id: taskId,
            target_engine_kind:
              typeof payload?.target_engine_kind === "string" ? payload.target_engine_kind : undefined,
            target_model: typeof payload?.target_model === "string" ? payload.target_model : undefined,
            title: typeof payload?.title === "string" ? payload.title : undefined,
            description: typeof payload?.description === "string" ? payload.description : "",
            summary: typeof payload?.summary === "string" ? payload.summary : undefined,
            task_status: payloadStatus,
            tool_use_id: entry.tool_use_id ?? undefined,
          });
        }
        return;
      }
      if (entry.subtype === "subagent_outcome") {
        if (entry.tool_use_id || entry.task_id || entry.delegated_session_id) {
          const key = entry.tool_use_id ? subagentKey(entry.tool_use_id, entry) : undefined;
          const taskId = entry.task_id ?? entry.delegated_session_id ?? undefined;
          recordTaskOutcome([key, entry.tool_use_id, taskId], {
            type: "task_progress",
            status: "task_notification",
            task_id: taskId,
            target_engine_kind: entry.target_engine_kind ?? undefined,
            target_model: entry.target_model ?? undefined,
            title: entry.title ?? undefined,
            description: entry.description ?? "",
            summary: entry.summary ?? undefined,
            task_status: entry.task_status ?? undefined,
            timeout_seconds: entry.timeout_seconds ?? undefined,
            tool_use_id: entry.tool_use_id ?? undefined,
          });
        }
        return;
      }
      if (entry.subtype !== "task_started" && entry.subtype !== "task_progress" && entry.subtype !== "task_notification") {
        return;
      }
      applyTaskBlock(
        fold,
        entry,
        {
          type: "task_progress",
          task_id: entry.task_id ?? undefined,
          status: entry.subtype,
          description: entry.description ?? "",
          summary: entry.summary ?? undefined,
          task_status: entry.task_status ?? undefined,
          usage: entry.usage ?? undefined,
          tool_use_id: entry.tool_use_id ?? undefined,
        },
        entry.subtype !== "task_started",
      );
      return;
    }

    if (entry.subtype === "compact_summary") {
      startTurn(fold, "system", [{ type: "compact_summary", text: blocksText(entryBlocks(entry)) }], entry);
      return;
    }
    if (entry.subtype === "question_answer") {
      const resultText = typeof entry.content === "string" ? entry.content : blocksText(entryBlocks(entry));
      const answers = entry.answers ?? undefined;
      let site: ToolUseSite | null = null;
      if (entry.tool_use_id) {
        const hit = toolUseSites.get(entry.tool_use_id);
        if (hit && hit.fold === fold) site = hit;
      }
      if (site) {
        site.block.result = resultText;
        site.block.is_error = Boolean(entry.is_error);
        if (answers) site.block.answers = { ...answers };
        touch(site.fold, site.turn);
      }
      if (entry.is_error) {
        if (!site) {
          attachSystemBlock(fold, entry, {
            type: "tool_result",
            tool_use_id: entry.tool_use_id ?? undefined,
            content: resultText,
            is_error: true,
          });
        }
        return;
      }
      startTurn(fold, "user", [{ type: "question_answer", answers, text: resultText }], entry);
      return;
    }

    const userBlocks = entryBlocks(entry);
    const wakeupReport = parseDelegatedTaskWakeup(entry, blocksText(userBlocks));
    if (wakeupReport) {
      if (wakeupReport.task_id) {
        recordTaskOutcome([wakeupReport.task_id], {
          type: "task_progress",
          status: "task_notification",
          task_id: wakeupReport.task_id,
          title: wakeupReport.title,
          task_status: wakeupReport.task_status,
          summary: wakeupReport.summary,
          target_engine_kind: wakeupReport.target_engine_kind,
          target_model: wakeupReport.target_model,
        });
      }
      startTurn(fold, "system", [wakeupReport], entry);
      return;
    }

    startTurn(fold, "user", userBlocks.map(cloneBlock), entry);
  }


  function foldDisplay(fold: Fold): Turn[] {
    if (fold.displayVersion === fold.version) return fold.display;
    const internal = fold.cursor ? [...fold.committed, fold.cursor] : [...fold.committed];
    fold.display = internal.map(turnView);
    fold.displayVersion = fold.version;
    return fold.display;
  }

  function turnView(turn: InternalTurn): Turn {
    const cached = turnViewCache.get(turn);
    if (cached && cached.version === turn.version) return cached.turn;
    const built = buildTurnView(turn);
    turnViewCache.set(turn, { version: turn.version, turn: built });
    return built;
  }

  function buildTurnView(turn: InternalTurn): Turn {
    const content: ContentBlock[] = [];
    let toolUseById: Map<string, ContentBlock> | null = null;
    let completedAgentIds: Set<string> | null = null;
    for (const block of turn.content) {
      if (block.type === "tool_use") {
        const view = { ...block };
        if (block.id) {
          const taskId = block.task_info?.task_id;
          const group = groups.get(block.id) ?? (taskId ? groups.get(taskId) : undefined);
          if (group && group.anchor?.block === block) view.sub_turns = foldDisplay(group.fold);
          const outcome = subagentOutcomes.get(block.id) ?? (taskId ? subagentOutcomes.get(taskId) : undefined);
          if (isDelegation(block)) view.task_info = delegationInfo(block, outcome, group?.delegatedSessionId);
          else if (outcome && !view.task_info) view.task_info = { ...outcome };
          (toolUseById ??= new Map()).set(block.id, view);
          if (view.name === "Agent" && view.result !== undefined) (completedAgentIds ??= new Set()).add(block.id);
        }
        content.push(view);
      } else if (block.type === "delegated_task_report") {
        const anchorId = block.task_id ? toolUseSites.get(block.task_id)?.block.id : undefined;
        content.push({ ...block, tool_use_id: anchorId ?? block.tool_use_id });
      } else if (block.type === "task_progress") {
        content.push({ ...block });
      } else {
        content.push(block);
      }
    }
    if (completedAgentIds) {
      const completed = completedAgentIds;
      for (const block of content) {
        if (
          block.type === "task_progress" &&
          block.status === "task_started" &&
          block.tool_use_id &&
          completed.has(block.tool_use_id)
        ) {
          block.status = "task_notification";
          block.task_status = "completed";
        }
      }
    }
    let finalContent = content;
    if (toolUseById) {
      const anchors = toolUseById;
      finalContent = content.filter((block) => {
        if (block.type !== "task_progress" || !block.tool_use_id) return true;
        const anchor = anchors.get(block.tool_use_id);
        if (!anchor) return true;
        anchor.task_info = block;
        return false;
      });
    }
    return { type: turn.type, content: finalContent, uuid: turn.uuid, timestamp: turn.timestamp };
  }

  function compose(): Turn[] {
    if (!composedDirty) return composed;
    const out = [...foldDisplay(main)];
    for (const group of pendingGroups) {
      const card: ContentBlock = { type: "tool_use", id: group.id, name: "Agent", input: {}, sub_turns: foldDisplay(group.fold) };
      const outcome = subagentOutcomes.get(group.id);
      if (outcome) card.task_info = { ...outcome };
      out.push({ type: "system", content: [card], uuid: `subagent-${group.id}` });
    }
    composed = out;
    composedDirty = false;
    return out;
  }

  return {
    project(entries: TimelineEntry[]): Turn[] {
      const extendsPrefix =
        entries.length >= count &&
        (count === 0 || (entries[0] === source[0] && entries[count - 1] === source[count - 1]));
      if (!extendsPrefix) reset();
      for (let i = count; i < entries.length; i++) appendOne(entries[i]);
      source = entries;
      count = entries.length;
      return compose();
    },
    get size(): number {
      return count;
    },
  };
}

export function projectEntriesToTurns(entries: TimelineEntry[]): Turn[] {
  return createTimelineProjector().project(entries);
}


export function collectCommittedMessageIds(entries: TimelineEntry[]): Set<string> {
  const ids = new Set<string>();
  for (const entry of entries) {
    if (entry.type === "assistant" && entry.message_id != null) ids.add(entry.message_id);
  }
  return ids;
}

export function isDraftReplaced(
  draft: DraftState | null,
  committedMessageIds: ReadonlySet<string>,
): boolean {
  if (!draft || !draft.message_id) return false;
  return committedMessageIds.has(draft.message_id);
}

export function buildDraftTurn(draft: DraftState | null, replaced: boolean): Turn | null {
  if (!draft || !draft.message_id) return null;
  if (draft.parent_tool_use_id) return null;
  if (replaced) return null;
  const content = (draft.content ?? []).filter(Boolean).map((block) =>
    isDelegation(block) ? { ...block, task_info: delegationInfo(block) } : block,
  );
  if (content.length === 0) return null;
  return {
    type: "assistant",
    content,
    uuid: `draft-${draft.message_id}`,
  };
}

interface ToolJsonBalanceState {
  depth: number;
  started: boolean;
  isObject: boolean;
  inString: boolean;
  escaped: boolean;
  malformed: boolean;
}

function emptyJsonBalance(): ToolJsonBalanceState {
  return {
    depth: 0,
    started: false,
    isObject: false,
    inString: false,
    escaped: false,
    malformed: false,
  };
}

function isJsonWhitespace(code: number): boolean {
  return code === 0x20 || code === 0x09 || code === 0x0a || code === 0x0d;
}

function isBalancedJsonObject(state: ToolJsonBalanceState): boolean {
  return !state.malformed && state.started && state.isObject && !state.inString && state.depth === 0;
}

function advanceJsonBalance(prev: ToolJsonBalanceState, chunk: string): ToolJsonBalanceState {
  if (prev.malformed || chunk.length === 0) return prev;
  let { depth, started, isObject, inString, escaped } = prev;
  let malformed = false;
  for (let i = 0; i < chunk.length; i += 1) {
    const code = chunk.charCodeAt(i);
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (code === 0x5c) {
        escaped = true;
      } else if (code === 0x22) {
        inString = false;
      }
      continue;
    }

    if (!started) {
      if (isJsonWhitespace(code)) continue;
      started = true;
      if (code === 0x7b) {
        isObject = true;
        depth = 1;
      } else if (code === 0x5b) {
        isObject = false;
        depth = 1;
      } else {
        malformed = true;
        break;
      }
      continue;
    }

    if (depth === 0) {
      if (isJsonWhitespace(code)) continue;
      malformed = true;
      break;
    }

    if (code === 0x22) {
      inString = true;
    } else if (code === 0x7b || code === 0x5b) {
      depth += 1;
    } else if (code === 0x7d || code === 0x5d) {
      depth -= 1;
      if (depth < 0) {
        malformed = true;
        break;
      }
    }
  }
  return { depth, started, isObject, inString, escaped, malformed };
}

export interface DraftMirror extends DraftState {
  toolJson: Record<number, string>;
  toolJsonBalance?: Record<number, ToolJsonBalanceState>;
}

export function applyDraftDelta(
  draft: DraftMirror | null,
  payload: DraftDeltaPayload,
): DraftMirror {
  const base: DraftMirror =
    draft && draft.message_id === payload.message_id
      ? {
          ...draft,
          content: [...draft.content],
          toolJson: { ...draft.toolJson },
          toolJsonBalance: { ...(draft.toolJsonBalance ?? {}) },
        }
      : {
          message_id: payload.message_id,
          parent_tool_use_id: payload.parent_tool_use_id ?? null,
          content: [],
          toolJson: {},
          toolJsonBalance: {},
        };
  const index = payload.block_index;

  if (payload.delta_type === "block_start") {
    base.content[index] = payload.block ? cloneBlock(payload.block) : { type: "text", text: "" };
    delete base.toolJson[index];
    if (base.toolJsonBalance) delete base.toolJsonBalance[index];
    return base;
  }

  if (payload.delta_type === "text_delta") {
    const block = base.content[index]?.type === "text" ? { ...base.content[index] } : { type: "text" as const, text: "" };
    block.text = `${block.text ?? ""}${payload.text ?? ""}`;
    base.content[index] = block;
    return base;
  }

  if (payload.delta_type === "thinking_delta") {
    const block =
      base.content[index]?.type === "thinking" ? { ...base.content[index] } : { type: "thinking" as const, thinking: "" };
    block.thinking = `${block.thinking ?? ""}${payload.thinking ?? ""}`;
    base.content[index] = block;
    return base;
  }

  if (payload.delta_type === "input_json_delta") {
    const block =
      base.content[index]?.type === "tool_use"
        ? { ...base.content[index] }
        : { type: "tool_use" as const, id: undefined, name: "", input: {} };
    const prevRaw = base.toolJson[index] ?? "";
    const chunk = payload.partial_json ?? "";
    const balanceMap = (base.toolJsonBalance ??= {});
    const prevBalance =
      balanceMap[index] ?? (prevRaw.length > 0 ? advanceJsonBalance(emptyJsonBalance(), prevRaw) : emptyJsonBalance());
    const nextBalance = advanceJsonBalance(prevBalance, chunk);
    balanceMap[index] = nextBalance;

    const updated = `${prevRaw}${chunk}`;
    base.toolJson[index] = updated;
    // 仅在顶层 JSON 对象首次配平闭合时调用 JSON.parse，避免流式分片期间 O(L^2) 重复解析
    if (!isBalancedJsonObject(prevBalance) && isBalancedJsonObject(nextBalance)) {
      const parsed = tryParseJson(updated);
      if (parsed.ok && parsed.value && typeof parsed.value === "object" && !Array.isArray(parsed.value)) {
        block.input = parsed.value as Record<string, unknown>;
      }
    }
    base.content[index] = block;
    return base;
  }

  return base;
}
