import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import type { ContentBlock, TimelineEntry } from "@/types";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "../studio-context";
import { planStudioLayout } from "../layout/plan-layout";

import { AgentMessageList } from "./AgentMessageList";
import { AgentPanelContent } from "../AgentPanelContent";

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
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  });

  it("shows thinking before the first delta, then follows the live tool through completion", () => {
    const store = useAssistantStore.getState();
    store.setSending(true);
    const view = render(<AgentMessageList />);
    const header = view.getByRole("status");
    expect(header).toHaveTextContent("正在处理");
    expect(view.getByText("正在思考")).toBeVisible();
    act(() => {
      store.setSessionStatus("running");
      store.setSending(false);
    });
    expect(view.getByText("正在思考")).toBeVisible();

    const block = { type: "tool_use", id: "read", name: "Read", input: { file_path: "script.json" } } as const;
    act(() => store.applyDeltas([{ message_id: "live", delta_type: "block_start", block_index: 0, rev: 1, block }]));
    expect(view.queryByText("正在思考")).not.toBeInTheDocument();
    const tool = view.getByRole("button", { name: /读取文件.*script.json/ });
    expect(view.getByRole("status")).toBe(header);
    expect(header.compareDocumentPosition(tool) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    act(() => {
      store.appendEntry({ seq: 1, type: "assistant", message_id: "live", content: [block] });
      store.appendEntry({ seq: 2, type: "tool_result", tool_use_id: "read", content: "OK" });
      store.setSessionStatus("completed");
    });
    expect(header).not.toBeInTheDocument();
    expect(view.queryByText("script.json")).not.toBeInTheDocument();
    fireEvent.click(view.getByRole("button", { name: "已执行 1 步" }));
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
    store.setSessionStatus("running");
    const content: ContentBlock[] = [
      { type: "thinking", thinking: "**检查** [剧本](script.json)" },
      { type: "tool_use", id: "t1", name: "Read", input: { file_path: "first.json" } },
      { type: "tool_use", id: "t2", name: "Read", input: { file_path: "second.json" } },
    ];
    store.setDraftSnapshot({ message_id: "m1", content: [content[0]] }, 1);
    const view = render(<AgentMessageList />);
    const step = view.getByRole("button", { name: /正在思考.*检查 剧本/ });
    expect(step).not.toHaveTextContent("1 步");
    fireEvent.click(step);
    expect(view.getByText("**检查** [剧本](script.json)")).toBeVisible();
    fireEvent.click(step);
    act(() => store.setDraftSnapshot({ message_id: "m1", content }, 2));
    expect(view.queryByText("检查 剧本")).not.toBeInTheDocument();
    fireEvent.click(view.getByRole("button", { name: /读取文件.*second.json.*3 步/ }));
    expect(view.getByText("检查 剧本")).toBeVisible();
    expect(view.getByText("first.json")).toBeVisible();

    act(() => {
      store.appendEntry({ seq: 2, type: "assistant", uuid: "a1", message_id: "m1", content });
      store.setSessionStatus("completed");
    });
    expect(view.getByRole("button", { name: "已执行 3 步" })).toHaveAttribute("aria-expanded", "true");
    act(() => store.appendEntry({ seq: 3, type: "user", uuid: "u2", content: [{ type: "text", text: "继续" }] }));
    expect(view.getByText("second.json")).toBeVisible();
  });

  it("keeps the observed elapsed time and expanded steps when server timestamps are identical", () => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
    try {
      const store = useAssistantStore.getState();
      const timestamp = new Date(2026, 0, 1, 2, 11).toISOString();
      store.setEntries([{ seq: 1, type: "user", uuid: "u1", timestamp, content: [{ type: "text", text: "检查" }] }]);
      store.setSessionStatus("running");
      const content: ContentBlock[] = [
        { type: "thinking", thinking: "检查剧本" },
        { type: "tool_use", id: "read", name: "Read", input: { file_path: "script.json" } },
      ];
      store.setDraftSnapshot({ message_id: "m1", content }, 1);
      const view = render(<AgentMessageList />);
      fireEvent.click(view.getByRole("button", { name: /读取文件.*2 步/ }));
      act(() => { vi.advanceTimersByTime(11000); });
      expect(view.getByRole("status")).toHaveTextContent("正在处理11s");
      act(() => {
        store.appendEntry({ seq: 2, type: "assistant", timestamp, message_id: "m1", content });
        store.setSessionStatus("completed");
        store.appendEntry({ seq: 3, type: "user", uuid: "u2", content: [{ type: "text", text: "下一步" }] });
      });
      expect(view.queryByText("正在处理")).not.toBeInTheDocument();
      const fold = view.getByRole("button", { name: "已处理 11s · 2 步" });
      expect(fold).toHaveAttribute("aria-expanded", "true");
      const [, replyTime] = view.getAllByText("02:11");
      expect(fold).toAppearBefore(replyTime);
      expect(replyTime).toBeVisible();
      expect(view.getByText("script.json")).toBeVisible();
      fireEvent.click(fold);
      expect(fold).toHaveAttribute("aria-expanded", "false");

      // Follow-up sending keeps the prior settled reply intact, and a failed send does not clobber its duration.
      act(() => store.setSending(true));
      expect(view.getByRole("button", { name: "已处理 11s · 2 步" })).toBeVisible();
      act(() => { vi.advanceTimersByTime(5000); });
      act(() => store.setSending(false));
      expect(view.getByRole("button", { name: "已处理 11s · 2 步" })).toBeVisible();

      // Interrupting with a retained draft stops the timer so idle time does not leak into the next turn.
      act(() => {
        store.setSessionStatus("running");
        store.setDraftSnapshot({ message_id: "m2", content: [{ type: "thinking", thinking: "中断前" }] }, 1);
      });
      act(() => { vi.advanceTimersByTime(10000); });
      act(() => store.setSessionStatus("interrupted"));
      expect(view.queryByRole("status")).not.toBeInTheDocument();
      act(() => { vi.advanceTimersByTime(60000); });
      act(() => {
        store.clearDraft();
        store.appendEntry({ seq: 4, type: "user", uuid: "u3", timestamp, content: [{ type: "text", text: "重试" }] });
        store.setSessionStatus("running");
      });
      act(() => { vi.advanceTimersByTime(5000); });
      act(() => {
        store.appendEntry({ seq: 5, type: "assistant", timestamp, message_id: "m3", content: [{ type: "tool_use", id: "r2", name: "Read" }] });
        store.setSessionStatus("completed");
      });
      expect(view.getByRole("button", { name: "已处理 5s · 1 步" })).toBeVisible();
      view.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("docks the plan above the composer, keeps updates open and dismisses only the completed snapshot", () => {
    const store = useAssistantStore.getState();
    const plan = (id: string, status: string, activeForm = "正在写剧本"): ContentBlock => ({
      type: "tool_use", id, name: "TodoWrite", input: { todos: [{ status, content: "写剧本", activeForm }] },
    });
    store.setEntries([
      { seq: 1, type: "user", content: [{ type: "text", text: "创作" }] },
      { seq: 2, type: "assistant", content: [plan("p1", "in_progress")] },
    ]);
    const view = renderAgentPanel();
    const strip = view.getByTestId("agent-plan");
    expect(view.getByLabelText("对话记录")).not.toContainElement(strip);
    expect(strip).toAppearBefore(view.getByRole("combobox", { name: "Agent 输入" }));
    const button = view.getByRole("button", { name: /计划.*正在写剧本.*0\/1/ });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(view.queryByRole("button", { name: "隐藏计划" })).not.toBeInTheDocument();
    fireEvent.click(button);
    expect(view.getByRole("region", { name: "待办清单" })).toHaveAttribute("tabindex", "0");
    act(() => store.appendEntry({ seq: 3, type: "assistant", content: [plan("p2", "in_progress", "正在改稿")] }));
    expect(button).toHaveTextContent("正在改稿");
    expect(button).toHaveAttribute("aria-expanded", "true");

    const content = [plan("p3", "completed")];
    act(() => store.setDraftSnapshot({ message_id: "done", content }, 1));
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveTextContent("全部完成");
    fireEvent.click(view.getByRole("button", { name: "隐藏计划" }));
    act(() => store.appendEntry({ seq: 4, type: "assistant", message_id: "done", content }));
    expect(view.queryByTestId("agent-plan")).not.toBeInTheDocument();
    act(() => store.appendEntry({ seq: 5, type: "assistant", content: [plan("p4", "completed")] }));
    expect(view.getByTestId("agent-plan")).toHaveTextContent("1/1");
    act(() => store.setSessionConfig({
      agent_id: null, model: null, reasoning_effort: null, permission_mode: "auto",
      connection_missing: false, account_changed: false, archived_readonly: true, capabilities: null,
      reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: false,
    }));
    expect(view.getByTestId("agent-plan")).toHaveTextContent("1/1");
  });

  it("restores focus when a focused code block is replaced during hydration", async () => {
    await import("streamdown");

    useAssistantStore.getState().setEntries(makeConversationEntries(25));
    const view = render(<AgentMessageList />);
    const viewport = view.container.querySelector('[data-slot="message-scroller-viewport"]') as HTMLElement;
    const host = document.createElement("div");
    const placeholder = document.createElement("div");
    placeholder.setAttribute("data-streamdown", "code-block-body");
    placeholder.tabIndex = 0;
    const first = placeholder.cloneNode() as HTMLElement;
    host.append(first, placeholder);
    viewport.appendChild(host);
    first.focus();
    placeholder.focus();
    await Promise.resolve(); // Let the first block’s queued focusout run before hydration.
    expect(placeholder).toHaveFocus();

    const hydrated = placeholder.cloneNode() as HTMLElement;
    host.replaceChild(hydrated, placeholder);
    document.body.focus();
    await waitFor(() => expect(hydrated).toHaveFocus());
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
          <AgentPanelContent />
        </StudioAgentContext.Provider>
      </StudioContext.Provider>,
    );
  }

  it("keeps an open edit receipt below the same group when the plan and tool change", () => {
    useProjectsStore.setState({
      currentProjectName: "demo",
      currentProjectData: { title: "Demo", content_mode: "drama", style: "", characters: {}, episodes: [
        { episode: 8, title: "开篇", script_file: "opening.json" },
        { episode: 1, title: "后续", script_file: "episode.json" },
      ] },
    });
    const patch = {
      success: true, episode: 1, script: "episode.json", revision: 2, before_revision: 1, affected_ids: ["E1S1"],
      preview: { shot_id: "E1S1", before: "旧稿", after: "新稿" },
    };
    const store = useAssistantStore.getState();
    const plan = (activeForm: string): ContentBlock => ({
      type: "tool_use", name: "TodoWrite", input: { todos: [{ status: "in_progress", content: "改稿", activeForm }] },
    });
    store.setSessionStatus("running");
    store.setEntries([
      { seq: 1, type: "assistant", content: [
        plan("正在改稿"),
        { type: "thinking", thinking: "改稿" },
        { type: "tool_use", name: "mcp__arcreel__edit_script_batch", id: "edit" },
      ] },
      { seq: 2, type: "tool_result", tool_use_id: "edit", content: JSON.stringify({ script_patch: patch }) },
    ]);
    const openFocus = vi.fn();
    const view = renderAgentPanel(openFocus);
    const locate = view.getByRole("button", { name: /定位 E1S1/ });
    expect(locate).toHaveTextContent("第 2 集 · 镜头 E1S1");
    fireEvent.click(locate);
    expect(openFocus).toHaveBeenCalledWith({ kind: "shot", episode_id: 1, shot_id: "E1S1" });
    expect(view.getByRole("button", { name: "撤销" })).toBeEnabled();
    expect(view.container).not.toHaveTextContent("新稿");
    fireEvent.click(view.getByRole("button", { name: "对比" }));
    expect(view.container).toHaveTextContent("新稿");
    expect(view.container).toHaveTextContent("旧稿");

    const planButton = view.getByRole("button", { name: /计划.*正在改稿/ });
    act(() => store.setDraftSnapshot({ message_id: "generate", content: [
      plan("准备生成"), { type: "tool_use", id: "gen", name: "mcp__arcreel__submit_generation" },
    ] }, 1));
    const tool = view.getByRole("button", { name: /提交生成/ });
    expect(view.getByRole("button", { name: /计划.*准备生成/ })).toBe(planButton);
    expect(view.getByRole("button", { name: /定位 E1S1/ })).toBe(locate);
    expect(tool.compareDocumentPosition(locate) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(view.container).toHaveTextContent("新稿");
    act(() => {
      store.clearDraft();
      store.setSessionStatus("completed");
    });
    expect(view.getByRole("button", { name: "已执行 2 步" })).toHaveAttribute("aria-expanded", "false");
    expect(view.getByRole("button", { name: /定位 E1S1/ })).toBe(locate);
    expect(view.container).toHaveTextContent("新稿");
  });

  it("keeps the draft delegation open through commit and shows the outcome instead of its receipt", () => {
    const store = useAssistantStore.getState();
    store.setCurrentSessionId("s-1");
    const view = renderAgentPanel();
    const block = { type: "tool_use", id: "call", name: "delegate_task", input: {
      task: "Review footage", target: { engine_kind: "codex", model: "gpt-test" },
    } } as const;
    act(() => store.applyDeltas([{ message_id: "draft", delta_type: "block_start", block_index: 0, rev: 1, block }]));
    fireEvent.click(view.getByRole("button", { name: /Review footage/ }));
    expect(view.getByRole("heading", { name: "Review footage" })).toHaveTextContent("codex · gpt-test");
    act(() => {
      store.appendEntry({ seq: 1, type: "assistant", message_id: "draft", content: [block] });
      store.appendEntry({ seq: 2, type: "tool_result", tool_use_id: "call", content: '{"task_id":"sub-1","status":"queued"}' });
      store.appendEntry({
        seq: 3, type: "assistant", parent_tool_use_id: "call",
        content: [{ type: "tool_use", id: "sub-plan", name: "TodoWrite", input: {
          todos: [{ status: "in_progress", content: "核查分镜", activeForm: "正在核查分镜" }],
        } }],
      });
    });
    expect(view.getByRole("button", { name: /取消任务/ })).toBeEnabled();
    expect(view.getByTestId("studio-agent-subagent")).toHaveTextContent("正在核查分镜");
    act(() => store.appendEntry({
      seq: 4, type: "system", subtype: "subagent_outcome", tool_use_id: "call", delegated_session_id: "sub-1",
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
