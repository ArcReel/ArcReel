import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import type { TimelineEntry, Turn } from "@/types";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "../studio-context";
import { planStudioLayout } from "../layout/plan-layout";

const renderedTurnUuids: string[] = [];
let headerRenders = 0;

// Count work inside the real memoized user and assistant rows.
vi.mock("./model/utils", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./model/utils")>();
  return {
    ...actual,
    turnPlainText(turn: Turn) {
      renderedTurnUuids.push(turn.uuid ?? "unknown");
      return actual.turnPlainText(turn);
    },
  };
});

vi.mock("./AgentHeader", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./AgentHeader")>();
  const React = await import("react");
  return {
    ...actual,
    AgentHeader(props: React.ComponentProps<typeof actual.AgentHeader>) {
      headerRenders += 1;
      return React.createElement(actual.AgentHeader, props);
    },
  };
});

import { AgentMessageList } from "./AgentMessageList";
import { StudioAgentPanel } from "../StudioAgentPanel";

function makeConversationEntries(pairCount: number): TimelineEntry[] {
  const entries: TimelineEntry[] = [];
  for (let i = 0; i < pairCount; i += 1) {
    entries.push({
      seq: i * 2,
      type: "user",
      uuid: `u-${i}`,
      content: [{ type: "text", text: `用户消息 ${i}` }],
    });
    entries.push({
      seq: i * 2 + 1,
      type: "assistant",
      uuid: `a-${i}`,
      message_id: `msg-${i}`,
      content: [{ type: "text", text: `助手回复 ${i} **已完成**` }],
    });
  }
  entries.push({
    seq: pairCount * 2,
    type: "user",
    uuid: "u-last",
    content: [{ type: "text", text: "请流式总结" }],
  });
  return entries;
}

describe("AgentMessageList streaming isolation and delegated observer", () => {
  beforeEach(() => {
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);
    renderedTurnUuids.length = 0;
  });

  it("causes 0 committed MessageRow re-renders during 30 streaming text_delta chunks", async () => {
    await import("streamdown");
    useAssistantStore.getState().setEntries(makeConversationEntries(40));

    const view = render(<AgentMessageList />);
    await act(async () => {
      await Promise.resolve();
    });

    // Initial mount rendered all 81 committed turns.
    expect(renderedTurnUuids).toHaveLength(81);
    renderedTurnUuids.length = 0;

    act(() => useAssistantStore.getState().setSending(true));
    let rev = 1;
    act(() => {
      useAssistantStore.getState().applyDelta({
        message_id: "draft-live",
        delta_type: "block_start",
        block_index: 0,
        rev: rev++,
        block: { type: "text", text: "" },
      });
    });

    for (let i = 0; i < 30; i += 1) {
      act(() => {
        useAssistantStore.getState().applyDelta({
          message_id: "draft-live",
          delta_type: "text_delta",
          block_index: 0,
          rev: rev++,
          text: `片段${i} `,
        });
      });
    }

    // Every single render during streaming belonged ONLY to the draft row — 0 committed MessageRows re-rendered!
    const committedRerenders = renderedTurnUuids.filter((uuid) => uuid !== "draft-draft-live");
    expect(committedRerenders).toEqual([]);
    expect(renderedTurnUuids.length).toBeGreaterThanOrEqual(30);
    expect(view.container).toHaveTextContent("片段29");
    view.unmount();
  });

  it("keeps expanded work steps open when the next user message arrives", () => {
    const store = useAssistantStore.getState();
    store.setEntries([
      { seq: 1, type: "user", uuid: "u1", content: [{ type: "text", text: "读文件" }] },
      {
        seq: 2,
        type: "assistant",
        uuid: "a1",
        message_id: "m1",
        content: [{ type: "tool_use", id: "t1", name: "Read", input: {} }],
      },
    ]);
    const view = render(<AgentMessageList />);
    const steps = () => view.getByRole("button", { name: /工作记录/ });
    fireEvent.click(steps());
    expect(steps()).toHaveAttribute("aria-expanded", "true");

    act(() => store.appendEntry({ seq: 3, type: "user", uuid: "u2", content: [{ type: "text", text: "继续" }] }));
    expect(steps()).toHaveAttribute("aria-expanded", "true");
  });

  it("delegates code-block focus preservation to a single container observer and restores focus on swap", async () => {
    await import("streamdown");

    let observeCalls = 0;
    let activeObservers = 0;
    let peakObservers = 0;
    const OrigMO = globalThis.MutationObserver;
    class CountingMO {
      private inner: MutationObserver;
      private observing = false;
      constructor(cb: MutationCallback) {
        this.inner = new OrigMO(cb);
      }
      observe(target: Node, options?: MutationObserverInit) {
        observeCalls += 1;
        if (!this.observing) {
          this.observing = true;
          activeObservers += 1;
          if (activeObservers > peakObservers) peakObservers = activeObservers;
        }
        return this.inner.observe(target, options);
      }
      disconnect() {
        if (this.observing) {
          this.observing = false;
          activeObservers -= 1;
        }
        return this.inner.disconnect();
      }
      takeRecords() {
        return this.inner.takeRecords();
      }
    }
    globalThis.MutationObserver = CountingMO as unknown as typeof MutationObserver;

    try {
      useAssistantStore.getState().setEntries(makeConversationEntries(25));
      const view = render(<AgentMessageList />);
      await act(async () => {
        await Promise.resolve();
      });

      // Only the message scroller's own observer (at most 1) is active when unfocused — NOT 25+ StreamMarkdown observers!
      expect(peakObservers).toBeLessThanOrEqual(1);

      const viewport = view.container.querySelector('[data-slot="message-scroller-viewport"]') as HTMLElement;
      expect(viewport).not.toBeNull();

      // Simulate a Streamdown code-block placeholder being focused and swapped by hydrated DOM.
      const host = document.createElement("div");
      const placeholder = document.createElement("div");
      placeholder.setAttribute("data-streamdown", "code-block-body");
      placeholder.tabIndex = 0;
      const first = placeholder.cloneNode() as HTMLElement;
      host.append(first, placeholder);
      viewport.appendChild(host);

      const beforeFocusObserveCalls = observeCalls;
      first.focus();
      placeholder.focus();
      await Promise.resolve(); // Let the first block’s queued focusout run before hydration.
      expect(placeholder).toHaveFocus();
      expect(observeCalls).toBe(beforeFocusObserveCalls + 1);

      const hydrated = document.createElement("div");
      hydrated.setAttribute("data-streamdown", "code-block-body");
      hydrated.tabIndex = 0;
      host.replaceChild(hydrated, placeholder);
      document.body.focus();

      await waitFor(() => {
        expect(hydrated).toHaveFocus();
      });

      view.unmount();
      expect(activeObservers).toBe(0);
    } finally {
      globalThis.MutationObserver = OrigMO;
    }
  });

  function renderAgentPanel(openFocus = vi.fn()) {
    const studioCtx: StudioContextValue = {
      location: {
        project: "demo",
        view: "workbench",
        stage: "shots",
        episode: 1,
        selection: null,
        session: "s-1",
        approvalId: null,
        settingsTab: null,
      },
      layout: planStudioLayout({
        viewportWidth: 1600,
        rootFontSize: 14,
        stage: "shots",
        inspectorKind: "none",
        wideStage: false,
        agentOpen: true,
        sidebarPreference: "full",
        inspectorDrawerOpen: false,
      }),
      go: vi.fn(),
      openFocus,
      openNotification: vi.fn(),
      canReturn: false,
      returnToOrigin: vi.fn(),
      dismissReturn: vi.fn(),
      openSession: vi.fn(),
      closeAgent: vi.fn(),
    };
    const agentApi: AssistantSessionApi = {
      sendMessage: vi.fn(),
      renameSession: vi.fn(),
      rewriteMessage: vi.fn(),
      branchFromSummary: vi.fn(),
      answerQuestion: vi.fn(),
      respondApproval: vi.fn(),
      interrupt: vi.fn(),
      createNewSession: vi.fn(),
      retrySessionList: vi.fn(),
      switchSession: vi.fn(),
      deleteSession: vi.fn(),
      updateQueuedMessage: vi.fn(),
      updateSessionConfig: vi.fn(),
    };

    return render(
      <StudioContext.Provider value={studioCtx}>
        <StudioAgentContext.Provider value={agentApi}>
          <StudioAgentPanel />
        </StudioAgentContext.Provider>
      </StudioContext.Provider>,
    );
  }

  it("shows the episode position on an edit receipt but navigates by episode ID", () => {
    useProjectsStore.setState({
      currentProjectName: "demo",
      currentProjectData: { title: "Demo", content_mode: "drama", style: "", characters: {}, episodes: [
        { episode: 8, title: "开篇", script_file: "opening.json" },
        { episode: 1, title: "后续", script_file: "episode.json" },
      ] },
    });
    const patch = { success: true, episode: 1, script: "episode.json", revision: 2, affected_ids: ["E1S1"] };
    useAssistantStore.getState().setEntries([
      { seq: 1, type: "assistant", content: [{ type: "tool_use", name: "mcp__arcreel__edit_script_batch", id: "edit" }] },
      { seq: 2, type: "tool_result", tool_use_id: "edit", content: JSON.stringify({ script_patch: patch }) },
    ]);
    const openFocus = vi.fn();
    const view = renderAgentPanel(openFocus);
    const locate = view.getByRole("button", { name: /定位 E1S1/ });
    expect(locate).toHaveTextContent("第 2 集 · 镜头 E1S1");
    fireEvent.click(locate);
    expect(openFocus).toHaveBeenCalledWith({ kind: "shot", episode_id: 1, shot_id: "E1S1" });
  });

  it("keeps the draft delegation open through commit and shows the outcome instead of its receipt", () => {
    const store = useAssistantStore.getState();
    store.setCurrentSessionId("s-1");
    const view = renderAgentPanel();
    const block = { type: "tool_use", id: "call", name: "delegate_task", input: {
      task: "Review footage", target: { engine_kind: "codex", model: "gpt-test" },
    } } as const;
    act(() => store.applyDelta({ message_id: "draft", delta_type: "block_start", block_index: 0, rev: 1, block }));
    fireEvent.click(view.getByRole("button", { name: /Review footage/ }));
    expect(view.getByRole("heading", { name: "Review footage" })).toHaveTextContent("codex · gpt-test");
    act(() => {
      store.appendEntry({ seq: 1, type: "assistant", message_id: "draft", content: [block] });
      store.appendEntry({ seq: 2, type: "tool_result", tool_use_id: "call", content: '{"task_id":"sub-1","status":"queued"}' });
    });
    expect(view.getByRole("button", { name: /取消任务/ })).toBeEnabled();
    act(() => store.appendEntry({
      seq: 3, type: "system", subtype: "subagent_outcome", tool_use_id: "call", delegated_session_id: "sub-1",
      task_status: "completed", summary: "Review complete",
    }));
    expect(view.getByTestId("studio-agent-subagent")).toHaveTextContent("Review complete");
    expect(view.queryByRole("button", { name: /取消任务/ })).not.toBeInTheDocument();
  });

  it("allows retry after a failed cancellation while the child is still running", async () => {
    const store = useAssistantStore.getState();
    store.setCurrentSessionId("s-1");
    store.setEntries([
      { seq: 1, type: "assistant", content: [{ type: "tool_use", id: "call", name: "delegate_task", input: { title: "Read" } }] },
      { seq: 2, type: "tool_result", tool_use_id: "call", content: '{"task_id":"sub-1","status":"starting"}' },
    ]);
    const view = renderAgentPanel();
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({}, { status: 503 }));
    try {
      await act(async () => { fireEvent.click(view.getByRole("button", { name: /取消任务/ })); });
      expect(useAppStore.getState().toast?.text).toBe("取消失败，请重试");
      expect(view.getByRole("button", { name: /取消任务/ })).toBeEnabled();
    } finally {
      fetch.mockRestore();
    }
  });

  it("does not offer ArcReel cancellation for native Agent or Task calls", () => {
    const store = useAssistantStore.getState();
    store.setCurrentSessionId("s-1");
    store.setEntries([{ seq: 1, type: "assistant", content: [
      { type: "tool_use", id: "agent", name: "Agent", input: { description: "Explore" } },
      { type: "tool_use", id: "task", name: "Task", input: { prompt: "Inspect" } },
    ] }, { seq: 2, type: "system", subtype: "task_started", tool_use_id: "task", task_id: "native", task_status: "running" }]);
    const view = renderAgentPanel();
    expect(view.getByRole("button", { name: /Explore/ })).toBeVisible();
    expect(view.queryByRole("button", { name: /取消任务/ })).not.toBeInTheDocument();
    fireEvent.click(view.getByRole("button", { name: /Inspect/ }));
    expect(view.queryByRole("button", { name: /取消任务/ })).not.toBeInTheDocument();
  });

  it("does not re-render StudioAgentPanel or committed MessageRows during streaming deltas", async () => {
    await import("streamdown");
    useAssistantStore.getState().setCurrentSessionId("s-1");
    useAssistantStore.getState().setEntries(makeConversationEntries(10));

    const view = renderAgentPanel();
    await act(async () => {
      await Promise.resolve();
    });

    headerRenders = 0;
    renderedTurnUuids.length = 0;

    let rev = 1;
    act(() => {
      useAssistantStore.getState().applyDelta({
        message_id: "draft-panel",
        delta_type: "block_start",
        block_index: 0,
        rev: rev++,
        block: { type: "text", text: "" },
      });
    });
    for (let i = 0; i < 30; i += 1) {
      act(() => {
        useAssistantStore.getState().applyDelta({
          message_id: "draft-panel",
          delta_type: "text_delta",
          block_index: 0,
          rev: rev++,
          text: `t${i} `,
        });
      });
    }

    expect(headerRenders).toBe(0);
    expect(renderedTurnUuids.filter((uuid) => uuid !== "draft-draft-panel")).toEqual([]);
    expect(view.container).toHaveTextContent("t29");
    view.unmount();
  });
});
