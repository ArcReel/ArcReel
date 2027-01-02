import { describe, expect, it, vi } from "vitest";
import type { DraftDeltaPayload, TimelineEntry } from "@/types";
import {
  applyDraftDelta,
  buildDraftTurn,
  createTimelineProjector,
  mergeEntriesBySeq,
  type DraftMirror,
} from "./entry-projection";

const projectEntriesToTurns = (entries: TimelineEntry[]) => createTimelineProjector().project(entries);

let seqCounter = 0;

function entry(partial: Omit<TimelineEntry, "seq">): TimelineEntry {
  return { seq: seqCounter++, ...partial };
}

function userEntry(text: string, extra: Partial<TimelineEntry> = {}): TimelineEntry {
  return entry({ type: "user", content: [{ type: "text", text }], uuid: `u-${seqCounter}`, ...extra });
}

describe("projectEntriesToTurns", () => {

  it("backfills tool_result into matching tool_use without breaking the assistant merge", () => {
    const turns = projectEntriesToTurns([
      entry({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-1", name: "Read", input: {} }],
        uuid: "a-1",
      }),
      entry({ type: "tool_result", tool_use_id: "tu-1", content: "文件内容", is_error: false, uuid: "tr-1" }),
      entry({ type: "assistant", content: [{ type: "text", text: "读完了" }], uuid: "a-2" }),
    ]);
    expect(turns).toHaveLength(1);
    const toolUse = turns[0].content[0];
    expect(toolUse.result).toBe("文件内容");
    expect(toolUse.is_error).toBe(false);
    expect(turns[0].content[1].text).toBe("读完了");
  });

  it("backfills tool_result into its tool_use across a turn boundary (turn flushed before the result arrived)", () => {
    const turns = projectEntriesToTurns([
      entry({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-1", name: "Bash", input: {} }],
        uuid: "a-1",
      }),
      entry({ type: "system", subtype: "interrupt", uuid: "i-1" }),
      entry({ type: "tool_result", tool_use_id: "tu-1", content: "迟到的结果", is_error: false, uuid: "tr-1" }),
    ]);
    expect(turns.map((t) => t.type)).toEqual(["assistant", "system"]);
    const toolUse = turns[0].content[0];
    expect(toolUse.result).toBe("迟到的结果");
    expect(toolUse.is_error).toBe(false);
    expect(turns.flatMap((t) => t.content).filter((b) => b.type === "tool_result")).toHaveLength(0);
  });

  it("backfills question_answer into its tool_use across a turn boundary", () => {
    const turns = projectEntriesToTurns([
      entry({
        type: "assistant",
        content: [{ type: "tool_use", id: "ask-1", name: "AskUserQuestion", input: {} }],
        uuid: "a-1",
      }),
      entry({ type: "system", subtype: "interrupt", uuid: "i-1" }),
      entry({
        type: "user",
        subtype: "question_answer",
        tool_use_id: "ask-1",
        content: "选择 A",
        answers: { question: "A" },
        uuid: "u-1",
      }),
    ]);

    const toolUse = turns[0].content[0];
    expect(toolUse.result).toBe("选择 A");
    expect(toolUse.is_error).toBe(false);
    expect(toolUse.answers).toEqual({ question: "A" });
    expect(turns.some((t) => t.type === "user")).toBe(true);
  });

  it("updates a task block in place across a turn boundary instead of duplicating it", () => {
    const turns = projectEntriesToTurns([
      entry({ type: "assistant", content: [{ type: "text", text: "启动后台任务" }], uuid: "a-1" }),
      entry({ type: "system", subtype: "task_started", task_id: "t1", description: "分析", uuid: "s-1" }),
      userEntry("继续下一个问题"),
      entry({
        type: "system",
        subtype: "task_notification",
        task_id: "t1",
        summary: "完成",
        task_status: "completed",
        uuid: "s-2",
      }),
    ]);
    const taskBlocks = turns.flatMap((t) => t.content).filter((b) => b.type === "task_progress");
    expect(taskBlocks).toHaveLength(1);
    expect(taskBlocks[0].status).toBe("task_notification");
    expect(taskBlocks[0].task_status).toBe("completed");
    expect(taskBlocks[0].summary).toBe("完成");
  });

  it("projects a typed agent turn failure without sniffing its upstream message", () => {
    const failure = {
      version: 1 as const,
      phase: "turn" as const,
      timestamp: "2026-07-23T01:02:03Z",
      project_name: "demo",
      session_id: "session-1",
      summary: {
        source: "sdk_assistant",
        type: "invalid_request",
        status: 404,
        message: "There's an issue with the selected model (gpt-5.6-sol).",
      },
      raw: {
        assistant_message: {
          error: "invalid_request",
          future_sdk_field: { kept: "verbatim" },
        },
      },
    };

    const turns = projectEntriesToTurns([
      userEntry("你好"),
      entry({
        type: "system",
        subtype: "agent_turn_failure",
        uuid: "failure-1",
        failure,
      }),
    ]);

    expect(turns.map((turn) => turn.type)).toEqual(["user", "system"]);
    expect(turns[1].content).toEqual([{ type: "agent_failure", failure }]);
    expect(turns[1].uuid).toBe("failure-1");
  });

  it("advances a merged assistant turn timestamp to the final assistant entry", () => {
    const turns = projectEntriesToTurns([
      entry({ type: "user", timestamp: "2026-01-01T00:00:00Z", content: "检查" }),
      entry({ type: "assistant", timestamp: "2026-01-01T00:00:01Z", content: [{ type: "tool_use", id: "r1", name: "Read" }] }),
      entry({ type: "tool_result", timestamp: "2026-01-01T00:00:05Z", tool_use_id: "r1", content: "ok" }),
      entry({ type: "assistant", timestamp: "2026-01-01T00:01:01Z", content: [{ type: "text", text: "完成" }] }),
    ]);
    expect(turns).toHaveLength(2);
    expect(turns[1].timestamp).toBe("2026-01-01T00:01:01Z");
  });

  it("does not sniff interrupt echo text in user entries (typing happens at the write point)", () => {
    const turns = projectEntriesToTurns([userEntry("[Request interrupted by user]")]);
    expect(turns.map((t) => t.type)).toEqual(["user"]);
    expect(turns[0].content[0].type).toBe("text");
  });

  it("does not sniff task-notification XML in user entries (typing happens at the write point)", () => {
    const xml =
      "<task-notification><task-id>t9</task-id><tool-use-id>tu-9</tool-use-id>" +
      "<status>completed</status><summary>done</summary></task-notification>";
    const turns = projectEntriesToTurns([userEntry(xml)]);
    expect(turns.map((t) => t.type)).toEqual(["user"]);
  });

  it("denied question_answer backfills the tool_use as error without an answer turn", () => {
    const turns = projectEntriesToTurns([
      entry({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-q", name: "AskUserQuestion", input: {} }],
        uuid: "a-1",
      }),
      entry({
        type: "user",
        subtype: "question_answer",
        tool_use_id: "tu-q",
        content: "session interrupted by user",
        is_error: true,
        uuid: "qa-1",
      }),
    ]);
    expect(turns).toHaveLength(1);
    expect(turns[0].content[0].is_error).toBe(true);
  });

  it("still recognizes the Skill tool_use anchor after it's flushed to an earlier turn by an interrupt", () => {
    const turns = projectEntriesToTurns([
      entry({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-s", name: "Skill", input: { skill: "generate-assets", args: "x" } }],
        uuid: "a-1",
      }),
      entry({ type: "system", subtype: "interrupt", uuid: "i-1" }),
      entry({
        type: "system",
        subtype: "skill_invocation",
        skill_name: "generate-assets",
        skill_args: "x",
        tool_use_id: "tu-s",
        uuid: "s-1",
      }),
    ]);
    expect(turns).toHaveLength(2);
    expect(turns.some((t) => t.content.some((b) => b.type === "skill_invocation"))).toBe(false);
  });

  it("groups subagent entries into sub_turns on the anchoring tool_use instead of the main timeline", () => {
    const turns = projectEntriesToTurns([
      entry({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-agent", name: "Agent", input: { description: "探索" } }],
        uuid: "a-1",
      }),
      userEntry("subagent 内部 prompt", { parent_tool_use_id: "tu-agent" }),
      entry({
        type: "assistant",
        content: [{ type: "text", text: "subagent 回复" }],
        uuid: "a-2",
        parent_tool_use_id: "tu-agent",
      }),
      entry({ type: "tool_result", tool_use_id: "tu-agent", content: "报告", is_error: false, uuid: "tr-1" }),
      entry({ type: "assistant", content: [{ type: "text", text: "主线总结" }], uuid: "a-3" }),
    ]);
    expect(turns).toHaveLength(1);
    const [anchor, summary] = turns[0].content;
    expect(anchor.type).toBe("tool_use");
    expect(anchor.result).toBe("报告");
    expect(summary.text).toBe("主线总结");
    expect(anchor.sub_turns?.map((t) => t.type)).toEqual(["user", "assistant"]);
    expect(anchor.sub_turns?.[1].content[0].text).toBe("subagent 回复");
  });

  it("anchors a nested subagent (subagent launching its own subagent) inside the outer sub-timeline, not as a duplicate top-level card", () => {
    const turns = projectEntriesToTurns([
      entry({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-outer", name: "Agent", input: { description: "外层任务" } }],
        uuid: "a-1",
      }),
      entry({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-inner", name: "Agent", input: { description: "内层任务" } }],
        uuid: "a-2",
        parent_tool_use_id: "tu-outer",
      }),
      entry({
        type: "assistant",
        content: [{ type: "text", text: "内层子智能体回复" }],
        uuid: "a-3",
        parent_tool_use_id: "tu-inner",
      }),
    ]);
    expect(turns).toHaveLength(1);
    const outerAnchor = turns[0].content[0];
    expect(outerAnchor.id).toBe("tu-outer");
    expect(outerAnchor.sub_turns).toHaveLength(1);
    const innerAnchor = outerAnchor.sub_turns?.[0].content[0];
    expect(innerAnchor?.type).toBe("tool_use");
    expect(innerAnchor?.id).toBe("tu-inner");
    expect(innerAnchor?.sub_turns?.[0].content[0].text).toBe("内层子智能体回复");
  });

  it("auto-completes stale task_started blocks whose Agent tool_use has a result", () => {
    const turns = projectEntriesToTurns([
      entry({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-a", name: "Agent", input: {} }],
        uuid: "a-1",
      }),
      entry({ type: "system", subtype: "task_started", task_id: "t2", tool_use_id: "tu-a", uuid: "s-1" }),
      entry({ type: "tool_result", tool_use_id: "tu-a", content: "done", is_error: false, uuid: "tr-1" }),
    ]);
    const anchor = turns[0].content.find((b) => b.type === "tool_use");
    expect(anchor?.task_info?.status).toBe("task_notification");
    expect(anchor?.task_info?.task_status).toBe("completed");
  });

  it("does not mutate input entries", () => {
    const source = [
      entry({
        type: "assistant" as const,
        content: [{ type: "tool_use" as const, id: "tu-1", name: "Read", input: {} }],
        uuid: "a-1",
      }),
      entry({ type: "tool_result" as const, tool_use_id: "tu-1", content: "r", is_error: false, uuid: "tr-1" }),
    ];
    const copy = JSON.parse(JSON.stringify(source)) as TimelineEntry[];
    projectEntriesToTurns(source);
    expect(source).toEqual(copy);
  });
});

describe("applyDraftDelta", () => {
  function delta(partial: Partial<DraftDeltaPayload>): DraftDeltaPayload {
    return {
      message_id: "msg_1",
      delta_type: "text_delta",
      block_index: 0,
      rev: 1,
      ...partial,
    };
  }

  it("accumulates partial JSON and parses once complete", () => {
    let draft = applyDraftDelta(null, delta({ delta_type: "input_json_delta", partial_json: '{"path": "a' }));
    expect(draft.content[0].input).toEqual({});
    draft = applyDraftDelta(draft, delta({ delta_type: "input_json_delta", partial_json: '.txt"}', rev: 2 }));
    expect(draft.content[0].input).toEqual({ path: "a.txt" });
  });

  it("defers JSON.parse until balanced across nested objects, escaped quotes, braces in strings, and unicode", () => {
    const complex = {
      nested: [{ arr: [1, 2, { deep: 'quote " and \\" and \\\\ and braces { } [ ]' }] }],
      unicode: "雨夜霓虹 🎬✨",
    };
    const raw = JSON.stringify(complex);
    const parse = vi.spyOn(JSON, "parse");
    let draft: DraftMirror | null = applyDraftDelta(
      null,
      delta({
        delta_type: "block_start",
        rev: 1,
        block: { type: "tool_use", id: "tu-1", name: "patch_episode_script", input: {} },
      }),
    );
    // Stream 1 char at a time to exercise every escape/string/unicode split boundary.
    for (let i = 0; i < raw.length - 1; i += 1) {
      draft = applyDraftDelta(
        draft,
        delta({ delta_type: "input_json_delta", partial_json: raw[i], rev: i + 2 }),
      );
      expect(draft.content[0].input).toEqual({});
    }
    draft = applyDraftDelta(
      draft,
      delta({ delta_type: "input_json_delta", partial_json: raw[raw.length - 1], rev: raw.length + 1 }),
    );
    expect(parse).toHaveBeenCalledOnce();
    expect(draft.content[0].input).toEqual(complex);

    // Trailing whitespace after balanced object does not re-parse.
    applyDraftDelta(draft, delta({ delta_type: "input_json_delta", partial_json: " \n", rev: raw.length + 2 }));
    expect(parse).toHaveBeenCalledOnce();
  });

  it.each([
    { chunks: ["not-json", " at all"], expected: {} },
    { chunks: ['{"a": [1}}'], expected: {} },
    { chunks: ['{"a": 1}', " extra"], expected: { a: 1 } },
    { chunks: ["[1, 2, 3]"], expected: {} },
  ])("keeps the last valid object without repeatedly parsing $chunks", ({ chunks, expected }) => {
    const parse = vi.spyOn(JSON, "parse");
    let draft: DraftMirror | null = null;
    for (const [idx, partial_json] of chunks.entries()) {
      draft = applyDraftDelta(draft, delta({ delta_type: "input_json_delta", partial_json, rev: idx + 1 }));
    }
    expect(parse.mock.calls.length).toBeLessThanOrEqual(1);
    expect(draft?.content[0].input).toEqual(expected);
  });

  it("initializes balance state lazily from reconnect snapshot prefix even when split mid-escape", () => {
    const snapshotDraft: DraftMirror = {
      message_id: "msg_1",
      parent_tool_use_id: null,
      content: [{ type: "tool_use", id: "tu-1", name: "Write", input: {} }],
      toolJson: { 0: '{"text": "hello \\' },
    };
    let draft = applyDraftDelta(snapshotDraft, delta({ delta_type: "input_json_delta", partial_json: '"world}"', rev: 2 }));
    expect(draft.content[0].input).toEqual({});
    draft = applyDraftDelta(draft, delta({ delta_type: "input_json_delta", partial_json: "}", rev: 3 }));
    expect(draft.content[0].input).toEqual({ text: 'hello "world}' });
  });

  it("parses a streamed tool call larger than 110 KiB with exactly one JSON.parse call", () => {
    const shots = Array.from({ length: 1600 }, (_, i) => ({
      shot_id: `E1S${i}`,
      prompt: `Scene ${i}: "quoted {braces}" & 🎬`,
    }));
    const raw = JSON.stringify({ episode: 1, shots });
    expect(new TextEncoder().encode(raw).byteLength).toBeGreaterThan(110 * 1024);
    const parse = vi.spyOn(JSON, "parse");
    let draft: DraftMirror | null = null;
    let rev = 1;
    for (let i = 0; i < raw.length; i += 40) {
      draft = applyDraftDelta(
        draft,
        delta({ delta_type: "input_json_delta", partial_json: raw.slice(i, i + 40), rev: rev++ }),
      );
    }
    expect(parse).toHaveBeenCalledOnce();
    expect(draft?.content[0].input).toEqual({ episode: 1, shots });
  });
});

describe("buildDraftTurn", () => {
  const draft: DraftMirror = {
    message_id: "msg_1",
    parent_tool_use_id: null,
    content: [{ type: "text", text: "流式中" }],
    toolJson: {},
  };

  it("returns null once the draft is marked replaced (O(1) — no entries scan)", () => {
    expect(buildDraftTurn(draft, true)).toBeNull();
  });
});

describe("createTimelineProjector", () => {
  let seq = 0;
  function e(partial: Omit<TimelineEntry, "seq">): TimelineEntry {
    return { seq: seq++, ...partial };
  }


  it("does not mutate input entries even when reusing cached clones", () => {
    const entries = [
      e({ type: "assistant", content: [{ type: "tool_use", id: "tu-1", name: "Read", input: {} }], uuid: "a-1" }),
      e({ type: "tool_result", tool_use_id: "tu-1", content: "r", is_error: false, uuid: "tr-1" }),
    ];
    const snapshot = JSON.parse(JSON.stringify(entries)) as TimelineEntry[];
    const projector = createTimelineProjector();
    projector.project(entries);
    projector.project([...entries, e({ type: "assistant", content: [{ type: "text", text: "x" }], uuid: "a-2" })]);
    expect(entries).toEqual(snapshot);
  });

  it("returns fresh turn objects each call so mutation folds never corrupt cached blocks", () => {
    const entries: TimelineEntry[] = [
      e({ type: "assistant", content: [{ type: "tool_use", id: "tu-1", name: "Read", input: {} }], uuid: "a-1" }),
    ];
    const projector = createTimelineProjector();
    const first = projector.project(entries);
    const withResult = [
      ...entries,
      e({ type: "tool_result", tool_use_id: "tu-1", content: "回填", is_error: false, uuid: "tr-1" }),
    ];
    const second = projector.project(withResult);
    expect(first[0].content[0].result).toBeUndefined();
    expect(second[0].content[0].result).toBe("回填");
    expect(first[0].content[0]).not.toBe(second[0].content[0]);
  });

  it("evicts internal index caches on reset so stale session state cannot leak into new timelines", () => {
    const projector = createTimelineProjector();
    const first: TimelineEntry[] = [
      e({ type: "assistant", content: [{ type: "tool_use", id: "tu-old", name: "Agent", input: {} }], uuid: "a-1" }),
      e({ type: "system", subtype: "task_started", task_id: "t-old", tool_use_id: "tu-old", description: "旧任务", uuid: "s-1" }),
      e({ type: "assistant", content: [{ type: "text", text: "旧孤儿" }], uuid: "sa-1", parent_tool_use_id: "tu-orphan" }),
      e({ type: "system", subtype: "task_notification", task_id: "t-orphan", tool_use_id: "tu-orphan", task_status: "completed", summary: "旧结论", uuid: "s-2" }),
      e({ type: "tool_result", tool_use_id: "tu-pending", content: "旧回填", is_error: false, uuid: "tr-1" }),
    ];
    projector.project(first);

    const second: TimelineEntry[] = [
      e({
        type: "assistant",
        content: [
          { type: "tool_use", id: "tu-pending", name: "Read", input: {} },
          { type: "tool_use", id: "tu-orphan", name: "Agent", input: {} },
        ],
        uuid: "a-9",
      }),
      e({ type: "system", subtype: "task_progress", task_id: "t-old", tool_use_id: "tu-old", description: "残留进度", uuid: "s-9" }),
    ];
    const out = projector.project(second);
    expect(out).toEqual(projectEntriesToTurns(second));
    expect(out).toHaveLength(1);
    expect(out[0].content[0].result).toBeUndefined();
    expect(out[0].content[1].sub_turns).toBeUndefined();
    expect(out[0].content[1].task_info).toBeUndefined();
  });

  it("stays equivalent to fresh replay through incremental subagent anchoring", () => {
    const stream: TimelineEntry[] = [
      e({ type: "user", content: [{ type: "text", text: "开始" }], uuid: "u-1" }),
      e({ type: "assistant", content: [{ type: "text", text: "孤儿" }], uuid: "sa-1", parent_tool_use_id: "tu-late" }),
      e({ type: "assistant", content: [{ type: "tool_use", id: "tu-late", name: "Agent", input: {} }], uuid: "a-1" }),
      e({ type: "system", subtype: "task_started", task_id: "t1", tool_use_id: "tu-late", description: "外层", uuid: "s-1" }),
      e({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-inner", name: "Agent", input: {} }],
        uuid: "sa-2",
        parent_tool_use_id: "tu-late",
      }),
      e({ type: "assistant", content: [{ type: "text", text: "内层回复" }], uuid: "sa-3", parent_tool_use_id: "tu-inner" }),
      e({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-q", name: "AskUserQuestion", input: {} }],
        uuid: "a-2",
      }),
      e({ type: "system", subtype: "interrupt", uuid: "i-1" }),
      e({
        type: "user",
        subtype: "question_answer",
        tool_use_id: "tu-q",
        content: "answered",
        is_error: false,
        answers: { q: "yes" },
        uuid: "qa-1",
      }),
      e({ type: "tool_result", tool_use_id: "tu-late", content: "外层完成", is_error: false, uuid: "tr-1" }),
      e({ type: "assistant", content: [{ type: "text", text: "总结" }], uuid: "a-3" }),
    ];
    const projector = createTimelineProjector();
    for (let i = 1; i <= stream.length; i++) {
      const prefix = stream.slice(0, i);
      expect(projector.project(prefix), `前缀长度 ${i} 应与全量重放一致`).toEqual(projectEntriesToTurns(prefix));
    }
  });

  it("degrades to a synthetic card instead of dropping the whole timeline when parent_tool_use_id self-references", () => {
    const entries: TimelineEntry[] = [
      e({
        type: "assistant",
        content: [{ type: "tool_use", id: "tu-self", name: "Agent", input: {} }],
        uuid: "a-1",
        parent_tool_use_id: "tu-self",
      }),
    ];
    const turns = projectEntriesToTurns(entries);
    expect(turns).toHaveLength(1);
    expect(turns[0].content[0]).toMatchObject({ type: "tool_use", id: "tu-self" });
  });

  it("degrades to synthetic cards instead of dropping the whole timeline when two subagent groups mutually anchor each other", () => {
    const entries: TimelineEntry[] = [
      e({ type: "assistant", content: [{ type: "tool_use", id: "tu-b", name: "Agent", input: {} }], uuid: "a-1", parent_tool_use_id: "tu-a" }),
      e({ type: "assistant", content: [{ type: "tool_use", id: "tu-a", name: "Agent", input: {} }], uuid: "a-2", parent_tool_use_id: "tu-b" }),
    ];
    const turns = projectEntriesToTurns(entries);
    expect(turns.length).toBeGreaterThan(0);
    const projector = createTimelineProjector();
    expect(projector.project(entries)).toEqual(turns);
  });
});


describe("mergeEntriesBySeq", () => {
  function e(seq: number, uuid: string): TimelineEntry {
    return { seq, type: "user", uuid };
  }

  it("unions two entry lists sorted by seq without duplicates", () => {
    const merged = mergeEntriesBySeq([e(0, "a"), e(2, "c")], [e(1, "b"), e(2, "c-dup"), e(3, "d")]);
    expect(merged.map((x) => x.seq)).toEqual([0, 1, 2, 3]);
    expect(merged[2].uuid).toBe("c");
  });
});

describe("wakeup_terminal_result and subagent timeout projection", () => {
  it("projects wakeup_terminal_result entries as visible blocks instead of dropping them", () => {
    const entries: TimelineEntry[] = [
      {
        seq: 1,
        type: "system",
        subtype: "wakeup_terminal_result",
        uuid: "w-1",
        operation: "delegate_task:review",
        source_kind: "delegated_task",
        reason: "account_changed",
        delivery_id: "del-1",
        terminal_payload: { status: "completed", summary: "审图完成" },
      },
    ];
    const turns = projectEntriesToTurns(entries);
    expect(turns).toHaveLength(1);
    const block = turns[0].content[0];
    expect(block).toMatchObject({
      type: "wakeup_terminal_result",
      reason: "account_changed",
      operation: "delegate_task:review",
    });
  });

  it.each(["structured", "text"])("merges a %s delegation receipt with an earlier outcome", (format) => {
    const projector = createTimelineProjector();
    const call = entry({ type: "assistant", content: [{
      type: "tool_use", id: "call", name: "mcp__arcreel__delegate_task",
      input: { title: "Review", target: '{"engine_kind":"codex","model":"requested"}' },
    }] });
    const task = { task_id: "sub-1", engine_kind: "codex", model: "resolved", status: "queued", work_state: "working" };
    const payload = { delegated_task: task };
    const receipt = entry({
      type: "tool_result", tool_use_id: "call",
      ...(format === "structured" ? { structuredContent: payload } : { content: `Accepted\n${JSON.stringify(payload)}` }),
    });
    expect(projector.project([call])[0].content[0].task_info).toMatchObject({
      title: "Review", target_engine_kind: "codex", target_model: "requested",
    });
    expect(projector.project([call, receipt])[0].content[0].task_info).toMatchObject({
      task_id: "sub-1", target_model: "resolved", task_status: "queued", title: "Review",
    });
    const outcome = entry({
      type: "system", subtype: "subagent_outcome", tool_use_id: "call", delegated_session_id: "sub-1",
      task_status: "interrupted", target_engine_kind: "claude_code", title: "Video review", summary: "Partial",
    });
    for (const entries of [[call, receipt, outcome], [call, outcome, receipt]]) {
      expect(projector.project(entries)[0].content[0].task_info).toMatchObject({
        task_id: "sub-1", target_engine_kind: "claude_code", target_model: "resolved",
        title: "Video review", task_status: "interrupted", summary: "Partial",
      });
    }
  });

  it("matches the child stream and outcome by task ID when MCP assigned its own call ID", () => {
    const call = entry({ type: "assistant", content: [{ type: "tool_use", id: "engine", name: "delegate_task" }] });
    const child = entry({ type: "assistant", parent_tool_use_id: "mcp", delegated_session_id: "sub-1", content: "Draft" });
    const receipt = entry({ type: "tool_result", tool_use_id: "engine", content: '{"delegated_task":{"task_id":"sub-1","status":"queued"}}' });
    const outcome = entry({
      type: "system", subtype: "subagent_outcome", tool_use_id: "mcp", delegated_session_id: "sub-1",
      task_status: "completed", summary: "Done",
    });
    for (const entries of [[call, child, outcome, receipt], [call, receipt, child, outcome]]) {
      const turns = projectEntriesToTurns(entries);
      expect(turns).toHaveLength(1);
      expect(turns[0].content[0].sub_turns?.[0].content[0].text).toBe("Draft");
      expect(turns[0].content[0].task_info).toMatchObject({ task_status: "completed", summary: "Done" });
    }
  });

  it("identifies a waiting delegation from its child stream before the tool returns", () => {
    const turns = projectEntriesToTurns([
      entry({ type: "assistant", content: [{ type: "tool_use", id: "call", name: "delegate_task" }] }),
      entry({ type: "assistant", parent_tool_use_id: "call", delegated_session_id: "sub-wait", content: "Working" }),
    ]);
    expect(turns[0].content[0].task_info).toMatchObject({ task_id: "sub-wait", task_status: "running" });
  });

  it("preserves structured timeout status and timeout_seconds on subagent_outcome", () => {
    const entries: TimelineEntry[] = [
      {
        seq: 1,
        type: "assistant",
        uuid: "a-1",
        content: [{ type: "tool_use", id: "tu-del", name: "delegate_task", input: { description: "审图" } }],
      },
      {
        seq: 2,
        type: "system",
        subtype: "subagent_outcome",
        uuid: "o-1",
        tool_use_id: "tu-del",
        task_status: "timeout",
        timeout_seconds: 120,
        summary: "timed out after 120s",
      },
    ];
    const turns = projectEntriesToTurns(entries);
    const toolUse = turns.flatMap((t) => t.content).find((b) => b.type === "tool_use");
    expect(toolUse?.task_info).toMatchObject({
      type: "task_progress",
      task_status: "timeout",
      timeout_seconds: 120,
    });
  });

  it("syncs terminal outcome to idempotent retry tool calls sharing the same task_id", () => {
    const projector = createTimelineProjector();
    const call1 = entry({ type: "assistant", content: [{ type: "tool_use", id: "call-1", name: "delegate_task", input: { title: "Check" } }] });
    const receipt1 = entry({ type: "tool_result", tool_use_id: "call-1", content: '{"delegated_task":{"task_id":"sub-retry","status":"queued"}}' });
    const sep = entry({ type: "user", content: "retry?" });
    const call2 = entry({ type: "assistant", content: [{ type: "tool_use", id: "call-2", name: "delegate_task", input: { title: "Check" } }] });
    const receipt2 = entry({ type: "tool_result", tool_use_id: "call-2", content: '{"delegated_task":{"task_id":"sub-retry","status":"queued"}}' });
    // Warm the incremental turn cache across separate turns before outcome arrives.
    const before = projector.project([call1, receipt1, sep, call2, receipt2]);
    expect(before[0].content[0].task_info?.task_status).toBe("queued");
    expect(before[2].content[0].task_info?.task_status).toBe("queued");

    const outcome = entry({
      type: "system", subtype: "subagent_outcome", tool_use_id: "call-1", delegated_session_id: "sub-retry",
      task_status: "completed", summary: "All good",
    });
    const after = projector.project([call1, receipt1, sep, call2, receipt2, outcome]);
    expect(after[0].content[0].task_info).toMatchObject({ task_id: "sub-retry", task_status: "completed", summary: "All good" });
    expect(after[2].content[0].task_info).toMatchObject({ task_id: "sub-retry", task_status: "completed", summary: "All good" });
  });

  it("merges restart recovery wakeup_terminal_result into the delegated task card", () => {
    const projector = createTimelineProjector();
    const call = entry({ type: "assistant", content: [{ type: "tool_use", id: "call-1", name: "delegate_task", input: { title: "Audit" } }] });
    const receipt = entry({ type: "tool_result", tool_use_id: "call-1", content: '{"delegated_task":{"task_id":"sub-lost","status":"queued"}}' });
    expect(projector.project([call, receipt])[0].content[0].task_info?.task_status).toBe("queued");

    const wakeup = entry({
      type: "system",
      subtype: "wakeup_terminal_result",
      source_kind: "delegated_task",
      operation: "delegate_task:general",
      delegated_session_id: "sub-lost",
      reason: "delegated_task_interrupted_on_restart",
      delivery_id: "del-lost",
      terminal_payload: { status: "interrupted", summary: "Interrupted on server restart" },
    });
    const after = projector.project([call, receipt, wakeup]);
    expect(after[0].content[0].task_info).toMatchObject({
      task_id: "sub-lost",
      task_status: "interrupted",
      summary: "Interrupted on server restart",
    });
  });

  it("pairs ACP out-of-order tool_result before tool_use and syncs child turns and outcome", () => {
    const projector = createTimelineProjector();
    const user = entry({ type: "user", content: "check audio" });
    const receipt = entry({
      type: "tool_result",
      tool_use_id: "tc-acp-1",
      content:
        '已受理子会话 sub-acp-1，状态 queued。\n{"delegated_task":{"task_id":"sub-acp-1","status":"queued","engine_kind":"acp","model":"reviewer-fast","title":"音轨核查"}}',
    });
    const call = entry({
      type: "assistant",
      content: [
        { type: "tool_use", id: "tc-acp-1", name: "mcp__arcreel__delegate_task", input: { title: "音轨核查" } },
        { type: "text", text: "已派发子任务。" },
      ],
    });
    const running = projector.project([user, receipt, call]);
    // No orphaned tool_result system turn left above the assistant message.
    expect(running.map((t) => t.type)).toEqual(["user", "assistant"]);
    expect(running[1].content[0].task_info).toMatchObject({
      task_id: "sub-acp-1",
      task_status: "queued",
      target_engine_kind: "acp",
      target_model: "reviewer-fast",
      title: "音轨核查",
    });

    const childTurn = entry({
      type: "assistant",
      parent_tool_use_id: "call-server-1",
      delegated_session_id: "sub-acp-1",
      content: [{ type: "text", text: "音轨正常" }],
    });
    const outcome = entry({
      type: "system",
      subtype: "subagent_outcome",
      tool_use_id: "call-server-1",
      delegated_session_id: "sub-acp-1",
      task_status: "completed",
      summary: "音轨正常",
    });
    const done = projector.project([user, receipt, call, childTurn, outcome]);
    expect(done.map((t) => t.type)).toEqual(["user", "assistant"]);
    expect(done[1].content[0].sub_turns).toHaveLength(1);
    expect(done[1].content[0].task_info).toMatchObject({
      task_id: "sub-acp-1",
      task_status: "completed",
      summary: "音轨正常",
    });
  });

  it.each([
    '[Async Delegated Task Completed]\n{"kind":"delegated_task"}',
    '[Async Delegated Task Completed] operation=delegate_task:general delegated_session_id=sub-1\n{"kind":"delegated_task","task_id":"sub-2"}',
  ])("keeps incomplete or inconsistent wakeup text in the user message: %s", (text) => {
    expect(projectEntriesToTurns([userEntry(text)])).toMatchObject([
      { type: "user", content: [{ type: "text", text }] },
    ]);
  });

  it("projects async delegated task completion wakeups as structured report rows linked to the subagent card", () => {
    const projector = createTimelineProjector();
    const call = entry({
      type: "assistant",
      content: [{ type: "tool_use", id: "call-del", name: "delegate_task", input: { title: "素材初审" } }],
    });
    const receipt = entry({
      type: "tool_result",
      tool_use_id: "call-del",
      content: '{"delegated_task":{"task_id":"sub-done","status":"queued","engine_kind":"acp","model":"reviewer-fast"}}',
    });
    const wakeupUser = entry({
      type: "user",
      content: [
        {
          type: "text",
          text: '[Async Delegated Task Completed] operation=delegate_task:general delegated_session_id=sub-done\n{"kind":"delegated_task","ok":true,"task_id":"sub-done","status":"completed","title":"素材初审","summary":"音画正常","target_engine_kind":"acp","target_model":"reviewer-fast"}',
        },
      ],
    });
    const turns = projector.project([call, receipt, wakeupUser]);
    expect(turns.map((t) => t.type)).toEqual(["assistant", "system"]);
    expect(turns[1].content[0]).toMatchObject({
      type: "delegated_task_report",
      task_id: "sub-done",
      tool_use_id: "call-del",
      title: "素材初审",
      task_status: "completed",
      summary: "音画正常",
      target_engine_kind: "acp",
      target_model: "reviewer-fast",
    });
    expect(turns[0].content[0].task_info).toMatchObject({
      task_id: "sub-done",
      task_status: "completed",
      summary: "音画正常",
    });
  });
});
