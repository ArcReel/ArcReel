import { describe, expect, it } from "vitest";
import type { ContentBlock, Turn } from "@/types";
import { buildTimelineTail, draftBoundary, splitCommittedRows } from "./timeline-rows";

const user: Turn = { type: "user", uuid: "u1", content: [{ type: "text", text: "检查剧本" }] };
const reply = (...content: ContentBlock[]): Turn => ({ type: "assistant", content });
const text = (value: string): ContentBlock => ({ type: "text", text: value });
const read: ContentBlock = { type: "tool_use", id: "read", name: "Read" };
const thought: ContentBlock = { type: "thinking", thinking: "核对角色" };

function timeline(turns: Turn[], draft: Turn | null = null, active = false) {
  const split = splitCommittedRows(turns, draftBoundary(draft), new Set(), active);
  return [...split.frozen, ...buildTimelineTail(split, draft, { active, startedAtMs: 100 })];
}

describe("agent timeline", () => {
  it("covers the wait before text, including empty block_start and the gap after a committed reply", () => {
    expect(timeline([user], null, true).at(-1)).toMatchObject({ kind: "working", startedAtMs: 100 });
    expect(timeline([user], reply(text("")), true).at(-1)?.kind).toBe("working");
    expect(timeline([user], reply(text("收到")), true)).toMatchObject([
      { kind: "user" }, { kind: "assistant-text", streaming: true },
    ]);
    expect(timeline([user, reply(text("收到"))], null, true)).toMatchObject([
      { kind: "user" }, { kind: "assistant-text", showActions: false }, { kind: "working" },
    ]);
  });

  it("follows the newest thought and tool, then settles into one direct step or a group", () => {
    const history = [user, reply({ type: "thinking", thinking: "准备" }, thought)];
    expect(timeline(history, reply(read)).at(-1)).toMatchObject({
      kind: "work-live", latestThought: thought, currentItem: { block: read }, streaming: true,
    });
    expect(timeline([reply(read)], null, true)[0]).toMatchObject({ kind: "work-live", streaming: false });
    expect(timeline([reply({ type: "thinking", thinking: "" }, read)])[0].kind).toBe("work-single");
    expect(timeline([reply(thought, { ...read, is_error: true })])[0]).toMatchObject({ kind: "work-group", hasError: true });
  });

  it("shows only the newest valid plan across history and draft, retaining failed or malformed writes", () => {
    const todo = { content: "写稿", status: "pending", activeForm: "正在写稿" };
    const plan: ContentBlock = { type: "tool_use", name: "TodoWrite", input: { todos: [todo] } };
    const done = { ...todo, status: "completed" };
    const latest = { ...plan, input: { todos: [done] } };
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
