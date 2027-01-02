import { Profiler, type ProfilerOnRenderCallback } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { TimelineEntry } from "@/types";
import { AgentMessageList } from "./AgentMessageList";
import * as MessageRowMod from "./MessageRow";
import * as TimelineWorkRowsMod from "./TimelineWorkRows";

function buildLongTranscript(turnPairs: number): { entries: TimelineEntry[]; nextSeq: number } {
  const entries: TimelineEntry[] = [];
  let seq = 1;
  const now = Date.now();
  for (let i = 1; i <= turnPairs; i += 1) {
    const ts = new Date(now - (turnPairs - i) * 60_000).toISOString();
    entries.push({
      seq: seq++,
      type: "user",
      uuid: `u-${i}`,
      timestamp: ts,
      content: [{ type: "text", text: `用户消息 ${i}` }],
    });
    entries.push({
      seq: seq++,
      type: "assistant",
      uuid: `a-${i}-1`,
      message_id: `m-${i}-1`,
      timestamp: ts,
      content: [{ type: "tool_use", id: `tu-${i}`, name: "read_script", input: { episode: 1 } }],
    });
    entries.push({
      seq: seq++,
      type: "tool_result",
      tool_use_id: `tu-${i}`,
      content: '{"ok":true}',
      timestamp: ts,
    });
    entries.push({
      seq: seq++,
      type: "assistant",
      uuid: `a-${i}-2`,
      message_id: `m-${i}-2`,
      timestamp: ts,
      content: [{ type: "text", text: `已完成第 ${i} 组镜头调整。` }],
    });
  }
  return { entries, nextSeq: seq };
}

describe("AgentMessageList render isolation and windowing", () => {
  beforeEach(() => {
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("windows 150-turn transcripts on mount, loads earlier messages on demand, and isolates fold toggle & SSE updates", async () => {
    const { entries, nextSeq } = buildLongTranscript(150);
    let seq = nextSeq;
    useAssistantStore.getState().setEntries(entries);
    useAssistantStore.getState().setSessionStatus("idle");

    const assistantMemo = MessageRowMod.AssistantTextRow as unknown as { type: (...args: unknown[]) => unknown };
    const workMemo = TimelineWorkRowsMod.TimelineWorkRow as unknown as { type: (...args: unknown[]) => unknown };
    const assistantRenderSpy = vi.spyOn(assistantMemo, "type");
    const workRenderSpy = vi.spyOn(workMemo, "type");

    let commits = 0;
    const onRender: ProfilerOnRenderCallback = () => {
      commits += 1;
    };

    const view = render(
      <Profiler id="agent-transcript" onRender={onRender}>
        <AgentMessageList />
      </Profiler>,
    );

    // 1) Initial mount only renders the recent tail window (36 frozen rows instead of all 450)
    const initialItems = view.container.querySelectorAll('[data-slot="message-scroller-item"]');
    expect(initialItems.length).toBeLessThan(60);
    expect(initialItems.length).toBeGreaterThanOrEqual(30);
    expect(screen.getByText("已完成第 150 组镜头调整。")).toBeInTheDocument();
    expect(screen.queryByText("已完成第 1 组镜头调整。")).not.toBeInTheDocument();

    // Load-earlier button prepends older rows without breaking existing ones
    const loadEarlierBtn = screen.getByTestId("agent-load-earlier");
    fireEvent.click(loadEarlierBtn);
    const afterLoadMoreItems = view.container.querySelectorAll('[data-slot="message-scroller-item"]');
    expect(afterLoadMoreItems.length).toBeGreaterThan(initialItems.length);

    // 2) Toggling 1 collapsed work fold must ONLY re-render that 1 TimelineWorkRow (0 AssistantTextRow renders)
    commits = 0;
    assistantRenderSpy.mockClear();
    workRenderSpy.mockClear();
    const trigger = view.container.querySelector('[data-slot="collapsible-trigger"]') as HTMLElement;
    expect(trigger).toBeTruthy();
    fireEvent.click(trigger);

    expect(commits).toBeGreaterThanOrEqual(1);
    expect(assistantRenderSpy).toHaveBeenCalledTimes(0);
    expect(workRenderSpy).toHaveBeenCalledTimes(1);

    // 3) Live SSE streaming delta must NOT re-render any historical AssistantTextRow or TimelineWorkRow
    act(() => {
      useAssistantStore.getState().appendEntry({
        seq: seq++,
        type: "user",
        uuid: "u-live",
        timestamp: new Date().toISOString(),
        content: [{ type: "text", text: "继续检查最新镜次" }],
      });
      useAssistantStore.getState().setSessionStatus("running");
      useAssistantStore.getState().setDraftSnapshot(
        { message_id: "live-1", parent_tool_use_id: null, content: [{ type: "text", text: "Hello " }], tool_json: {} },
        1,
      );
    });

    assistantRenderSpy.mockClear();
    workRenderSpy.mockClear();
    act(() => {
      useAssistantStore.getState().applyDeltas([
        { message_id: "live-1", rev: 2, block_index: 0, delta_type: "text_delta", text: "world!" },
      ]);
    });
    // Only the single live streaming assistant text row renders; 0 historical work rows render
    expect(assistantRenderSpy).toHaveBeenCalledTimes(1);
    expect(workRenderSpy).toHaveBeenCalledTimes(0);

    // 4) Appending 1 SSE entry to the live tail must NOT re-render any historical rows
    assistantRenderSpy.mockClear();
    workRenderSpy.mockClear();
    act(() => {
      useAssistantStore.getState().appendEntry({
        seq: seq++,
        type: "assistant",
        uuid: "live-entry-1",
        message_id: "live-msg-commit",
        timestamp: new Date().toISOString(),
        content: [{ type: "tool_use", id: "live-tu-1", name: "read_script", input: { episode: 1 } }],
      });
    });
    // Only the live tail renders (<= 1 assistant text row and <= 1 live work row), never the 150 historical rows
    expect(assistantRenderSpy.mock.calls.length).toBeLessThanOrEqual(1);
    expect(workRenderSpy.mock.calls.length).toBeLessThanOrEqual(1);
  });
});
