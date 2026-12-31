import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import type { ContentBlock, TimelineEntry } from "@/types";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "../studio-context";
import { planStudioLayout } from "../layout/plan-layout";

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
  });

  it("shows thinking before the first delta, then follows the live tool through completion", () => {
    const store = useAssistantStore.getState();
    store.setSending(true);
    const view = render(<AgentMessageList />);
    expect(view.getByText("正在思考")).toBeVisible();
    act(() => {
      store.setSessionStatus("running");
      store.setSending(false);
    });
    expect(view.getByText("正在思考")).toBeVisible();

    const block = { type: "tool_use", id: "read", name: "Read", input: { file_path: "script.json" } } as const;
    act(() => store.applyDelta({ message_id: "live", delta_type: "block_start", block_index: 0, rev: 1, block }));
    expect(view.queryByText("正在思考")).not.toBeInTheDocument();
    expect(view.getByRole("button", { name: /读取文件.*script.json/ })).toBeVisible();
    act(() => {
      store.appendEntry({ seq: 1, type: "assistant", message_id: "live", content: [block] });
      store.appendEntry({ seq: 2, type: "tool_result", tool_use_id: "read", content: "OK" });
      store.setSessionStatus("completed");
    });
    fireEvent.click(view.getByRole("button", { name: /读取文件.*script.json/ }));
    expect(view.getByText("OK")).toBeVisible();
  });

  it("skips zero seconds and catches up immediately when the tab becomes visible", () => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    try {
      const store = useAssistantStore.getState();
      store.setSessionStatus("running");
      const view = render(<AgentMessageList />);
      const status = view.getByRole("status");
      expect(status).not.toHaveTextContent("0s");
      act(() => { vi.advanceTimersByTime(1000); });
      expect(status).toHaveTextContent("1s");
      hidden.mockReturnValue(true);
      fireEvent(document, new Event("visibilitychange"));
      act(() => { vi.advanceTimersByTime(64000); });
      expect(status).toHaveTextContent("1s");
      hidden.mockReturnValue(false);
      fireEvent(document, new Event("visibilitychange"));
      expect(status).toHaveTextContent("1m 05s");
      view.unmount();
    } finally {
      hidden.mockRestore();
      vi.useRealTimers();
    }
  });

  it("keeps expanded live steps open through commit and the next user message", () => {
    const store = useAssistantStore.getState();
    store.setEntries([{ seq: 1, type: "user", uuid: "u1", content: [{ type: "text", text: "读文件" }] }]);
    const content: ContentBlock[] = [
      { type: "thinking", thinking: "**检查** [剧本](script.json)" },
      { type: "tool_use", id: "t1", name: "Read", input: { file_path: "first.json" } },
      { type: "tool_use", id: "t2", name: "Read", input: { file_path: "second.json" } },
    ];
    store.setDraftSnapshot({ message_id: "m1", content }, 1);
    const view = render(<AgentMessageList />);
    expect(view.getByText("检查 剧本")).toBeVisible();
    fireEvent.click(view.getByRole("button", { name: /读取文件.*second.json/ }));
    expect(view.getByText("first.json")).toBeVisible();

    act(() => store.appendEntry({ seq: 2, type: "assistant", uuid: "a1", message_id: "m1", content }));
    expect(view.getByRole("button", { name: /读取文件 ×2/ })).toHaveAttribute("aria-expanded", "true");
    act(() => store.appendEntry({ seq: 3, type: "user", uuid: "u2", content: [{ type: "text", text: "继续" }] }));
    expect(view.getByText("second.json")).toBeVisible();
  });

  it("folds a completed plan and respects reopening it during the next update", () => {
    const store = useAssistantStore.getState();
    const plan = (status: string): ContentBlock => ({
      type: "tool_use", name: "TodoWrite", input: { todos: [{ status, content: "写剧本", activeForm: "正在写剧本" }] },
    });
    store.setEntries([{ seq: 1, type: "assistant", content: [plan("in_progress")] }]);
    const view = render(<AgentMessageList />);
    const button = () => view.getByRole("button", { name: /计划/ });
    expect(button()).toHaveAttribute("aria-expanded", "true");
    act(() => store.appendEntry({ seq: 2, type: "assistant", content: [plan("completed")] }));
    expect(button()).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(button());
    act(() => store.appendEntry({ seq: 3, type: "assistant", content: [plan("completed")] }));
    expect(view.getByText("写剧本")).toBeVisible();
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

      // Unmounting disconnects all observers cleanly (0 leaked observers).
      view.unmount();
      expect(activeObservers).toBe(0);
    } finally {
      globalThis.MutationObserver = OrigMO;
    }
  });

  function renderAgentPanel() {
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
      openFocus: vi.fn(),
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

  it("keeps edit actions beside collapsed steps and reveals the diff on demand", () => {
    const patch = {
      success: true, episode: 1, script: "episode.json", revision: 2, before_revision: 1, affected_ids: ["E1S1"],
      preview: { shot_id: "E1S1", before: "旧稿", after: "新稿" },
    };
    useAssistantStore.getState().setEntries([
      { seq: 1, type: "assistant", content: [
        { type: "thinking", thinking: "改稿" },
        { type: "tool_use", name: "mcp__arcreel__edit_script_batch", id: "edit" },
      ] },
      { seq: 2, type: "tool_result", tool_use_id: "edit", content: JSON.stringify({ script_patch: patch }) },
    ]);
    const view = renderAgentPanel();
    expect(view.getByRole("button", { name: /定位 E1S1/ })).toBeEnabled();
    expect(view.getByRole("button", { name: "撤销" })).toBeEnabled();
    expect(view.container).not.toHaveTextContent("新稿");
    fireEvent.click(view.getByRole("button", { name: "对比" }));
    expect(view.container).toHaveTextContent("新稿");
    expect(view.container).toHaveTextContent("旧稿");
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
});
