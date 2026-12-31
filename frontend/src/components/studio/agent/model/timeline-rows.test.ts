import { describe, expect, it } from "vitest";
import type { ContentBlock, Turn } from "@/types";
import { buildTimelineTail, draftBoundary, splitCommittedRows } from "./timeline-rows";

const user: Turn = { type: "user", uuid: "u1", content: [{ type: "text", text: "检查剧本" }] };
const reply = (...content: ContentBlock[]): Turn => ({ type: "assistant", content });
const text = (value: string): ContentBlock => ({ type: "text", text: value });
const read: ContentBlock = { type: "tool_use", id: "read", name: "Read" };
const thought: ContentBlock = { type: "thinking", thinking: "核对角色" };

function timeline(turns: Turn[], draft: Turn | null = null, active = false) {
  const split = splitCommittedRows(turns, new Set(), active || draft !== null);
  return [...draftBoundary(split, draft, split.frozen), ...buildTimelineTail(split, draft, { active, startedAtMs: 100 })];
}

describe("agent timeline", () => {
  it("pins the timer above the reply and shows thinking only while waiting", () => {
    const header = { kind: "working", key: "working-header", startedAtMs: 100 };
    const waiting = { kind: "thinking", key: "thinking-row" };
    for (const draft of [null, reply(text(""))]) {
      expect(timeline([user], draft, true)).toMatchObject([{ kind: "user" }, header, waiting]);
    }
    expect(timeline([user], reply(text("收到")), true)).toMatchObject([
      { kind: "user" }, header, { kind: "assistant-text", streaming: true },
    ]);
    expect(timeline([user, reply(text("收到"))], null, true)).toMatchObject([
      { kind: "user" }, header, { kind: "assistant-text", showActions: false }, waiting,
    ]);
    expect(timeline([user, reply(text("收到"))], reply(thought), true)).toMatchObject([
      { kind: "user" }, header, { kind: "assistant-text" }, { kind: "work-live" },
    ]);
  });

  it("updates the plan above one continuous work group across draft and committed writes", () => {
    const plan = (value: string): ContentBlock => ({
      type: "tool_use", name: "TodoWrite", input: { todos: [{ content: value, activeForm: value, status: "in_progress" }] },
    });
    const edit: ContentBlock = {
      type: "tool_use", id: "edit", name: "mcp__arcreel__edit_script_batch",
      result: JSON.stringify({ script_patch: { success: true, episode: 1, script: "ep.json", revision: 2, affected_ids: ["E1S1"] } }),
    };
    const generate: ContentBlock = { type: "tool_use", id: "gen", name: "mcp__arcreel__submit_generation" };
    const turns = [user, reply(thought, plan("检查"), read)];
    const group = { key: "u1:reply:0", items: [{ block: thought }, { block: read }] };
    const edited = { ...group, items: [...group.items, { block: edit }], editReceipts: [{ revision: 2 }] };
    const all = { ...edited, items: [...edited.items, { block: generate }] };
    const pinned = (value: string) => [
      { kind: "user" }, { kind: "working" }, { kind: "plan", key: "latest-plan", todos: [{ content: value }] },
    ];
    expect(timeline(turns, null, true)).toMatchObject([...pinned("检查"), { ...group, kind: "work-live" }]);
    expect(timeline(turns, reply(plan("改稿"), edit), true)).toMatchObject([...pinned("改稿"), { ...edited, kind: "work-live" }]);
    turns.push(reply(plan("改稿"), edit));
    expect(timeline(turns, reply(plan("生成")), true)).toMatchObject([...pinned("生成"), { ...edited, kind: "work-live", streaming: false }]);
    expect(timeline(turns, reply(plan("生成"), generate), true)).toMatchObject([...pinned("生成"), { ...all, kind: "work-live" }]);
    turns.push(reply(plan("生成"), generate, plan("结束")));
    expect(timeline(turns)).toMatchObject([
      { kind: "user" }, { kind: "plan", todos: [{ content: "结束" }] }, { ...all, kind: "work-group" },
    ]);
  });

  it("hoists a draft plan above committed text without moving earlier replies into the live tail", () => {
    const history = [user, reply(text("历史")), { ...user, uuid: "u2" }, reply(text("开始"), read)];
    const draft = reply({ type: "tool_use", name: "TodoWrite", input: {
      todos: [{ content: "读稿", activeForm: "读稿", status: "in_progress" }],
    } });
    const split = splitCommittedRows(history, new Set(), true);
    expect(split.frozen.map(row => row.kind)).toEqual(["user", "assistant-text", "user"]);
    expect(buildTimelineTail(split, draft, { active: true, startedAtMs: 1 }).map(row => row.kind))
      .toEqual(["working", "plan", "assistant-text", "work-live"]);
  });

  it("follows the newest thought and tool, then settles into one direct step or a group", () => {
    const history = [user, reply({ type: "thinking", thinking: "准备" }, thought)];
    expect(timeline(history, reply(read)).at(-1)).toMatchObject({
      kind: "work-live", currentItem: { block: read }, streaming: true,
    });
    expect(timeline([reply(read)], null, true).at(-1)).toMatchObject({ kind: "work-live", streaming: false });
    expect(timeline([reply({ type: "thinking", thinking: "" }, read)])[0].kind).toBe("work-single");
    expect(timeline([reply(thought, { ...read, is_error: true })])[0]).toMatchObject({ kind: "work-group", hasError: true });
  });

  it("shows only the newest valid plan across history and draft, retaining failed or malformed writes", () => {
    const todo = { content: "写稿", status: "pending", activeForm: "正在写稿" };
    const plan: ContentBlock = { type: "tool_use", name: "TodoWrite", input: { todos: [todo] } };
    const done = { ...todo, status: "completed" };
    const latest = { ...plan, input: { todos: [done] } };
    expect(timeline([reply(plan), user], reply({ ...plan, input: { todos: [] } }), true).map(row => row.kind))
      .toEqual(["user", "working", "thinking"]);
    const draft = reply(plan, latest, { ...plan, is_error: true }, { ...plan, input: { todos: [{}] } });
    expect(timeline([reply(plan), user], draft)).toMatchObject([
      { kind: "user" }, { kind: "plan", todos: [done] }, { kind: "work-live", items: [{ block: { is_error: true } }, { block: { input: { todos: [{}] } } }] },
    ]);
  });

  it("preserves the group identity as an anonymous thought commits and moves into history", () => {
    const live = timeline([user], reply(thought, read)).at(-1);
    const settled = timeline([user, reply(thought), reply(read), { ...user, uuid: "u2" }])[1];
    expect(live?.kind).toBe("work-live");
    expect(settled).toMatchObject({ kind: "work-group", groupKey: live?.key, spacing: "turn" });
  });

  it("inserts a draft before the interrupt, but after ordinary system events", () => {
    const system: Turn = { type: "system", content: [{ type: "interrupt_notice" }] };
    expect(timeline([user, reply(read), system], reply(text("未完"))).map(row => row.kind))
      .toEqual(["user", "work-single", "assistant-text", "system"]);
    expect(timeline([{ ...system, content: [{ type: "compact_summary", text: "摘要" }] }], reply(text("继续"))).map(row => row.kind))
      .toEqual(["system", "assistant-text"]);
  });

  it("keeps delegation directly accessible and offers one copy action for the complete reply", () => {
    const delegate: ContentBlock = { type: "tool_use", id: "child", name: "delegate_task" };
    expect(timeline([user, reply(text("开始"), read, delegate), reply(text("完成"))]).slice(1)).toMatchObject([
      { kind: "assistant-text", showActions: false },
      { kind: "work-single", spacing: "work" },
      { kind: "subagent", spacing: "tight" },
      { kind: "assistant-text", showActions: true, copyText: "开始\n\n完成", spacing: "turn" },
    ]);
  });
});
