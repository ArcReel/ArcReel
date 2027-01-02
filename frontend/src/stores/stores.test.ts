import { describe, expect, it, beforeEach } from "vitest";
import { useAppStore } from "./app-store";
import { useAssistantStore } from "./assistant-store";
import { useProjectsStore } from "./projects-store";
import { useTasksStore } from "./tasks-store";
import type { TimelineEntry } from "@/types";

function resetAllStores(): void {
  useAppStore.setState(useAppStore.getInitialState(), true);
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useTasksStore.setState(useTasksStore.getInitialState(), true);
}

describe("stores", () => {
  beforeEach(() => {
    resetAllStores();
  });

  it("setEntries merges by seq instead of overwriting newer local entries", () => {
    const assistant = useAssistantStore.getState();
    assistant.resetTimeline();
    assistant.appendEntry({ seq: 2, type: "user", uuid: "sent", content: [{ type: "text", text: "新" }] });
    assistant.setEntries([
      { seq: 0, type: "user", uuid: "a", content: [{ type: "text", text: "旧1" }] },
      { seq: 1, type: "assistant", uuid: "b", content: [{ type: "text", text: "旧2" }] },
    ]);
    expect(useAssistantStore.getState().entries.map((e) => e.seq)).toEqual([0, 1, 2]);
  });

  it("setDraftSnapshot restores accumulated tool JSON so later suffix deltas parse", () => {
    const assistant = useAssistantStore.getState();
    assistant.resetTimeline();
    assistant.setDraftSnapshot(
      {
        message_id: "msg_1",
        content: [{ type: "tool_use", id: "tu-1", name: "Write", input: {} }],
        rev: 5,
        tool_json: { 0: '{"path": "a' },
      },
      5,
    );
    assistant.applyDeltas([{
      message_id: "msg_1",
      delta_type: "input_json_delta",
      block_index: 0,
      rev: 6,
      partial_json: '.txt"}',
    }]);
    const draft = useAssistantStore.getState().draft;
    expect(draft?.content[0].input).toEqual({ path: "a.txt" });
  });

  it("does not treat a fresh draft as replaced by a stale committed message_id after a full setState reset", () => {
    const assistant = useAssistantStore.getState();
    assistant.resetTimeline();
    assistant.appendEntry({
      seq: 0,
      type: "assistant",
      message_id: "msg_1",
      uuid: "a-1",
      content: [{ type: "text", text: "上一会话" }],
    });
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);
    useAssistantStore.getState().setDraftSnapshot(
      { message_id: "msg_1", content: [{ type: "text", text: "新会话草稿" }], rev: 1 },
      1,
    );
    expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("新会话草稿");
  });

  it("self-heals the incremental projector after a full setState reset even when the next cohort reuses stale head/tail entry object references", () => {
    const entryX: TimelineEntry = { seq: 0, type: "user", uuid: "x", content: [{ type: "text", text: "开头" }] };
    const entryA: TimelineEntry = { seq: 2, type: "user", uuid: "a", content: [{ type: "text", text: "结尾" }] };
    const entryMid1: TimelineEntry = { seq: 1, type: "user", uuid: "m1", content: [{ type: "text", text: "会话一中段" }] };
    const entryMid2: TimelineEntry = { seq: 1, type: "user", uuid: "m2", content: [{ type: "text", text: "会话二中段" }] };

    const assistant = useAssistantStore.getState();
    assistant.resetTimeline();
    assistant.setEntries([entryX, entryMid1, entryA]);
    expect(useAssistantStore.getState().turns).toHaveLength(3);

    useAssistantStore.setState(useAssistantStore.getInitialState(), true);

    useAssistantStore.getState().setEntries([entryX, entryMid2, entryA]);
    const turns = useAssistantStore.getState().turns;
    expect(turns).toHaveLength(3);
    expect(turns.map((t) => t.content[0].text)).toEqual(["开头", "会话二中段", "结尾"]);
  });
});
