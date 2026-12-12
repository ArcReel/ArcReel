import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { openFocusTarget } from "@/actions/open-focus-target";
import { AgentCopilot } from "@/components/copilot/AgentCopilot";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { SessionMeta } from "@/types";
import { createDeferred } from "@/test/deferred";
import { FakeSseStream } from "@/test/fakeSseStream";

function makeSession(id: string, status: SessionMeta["status"]): SessionMeta {
  return {
    id,
    project_name: "demo",
    title: id,
    status,
    created_at: "2026-02-01T00:00:00Z",
    updated_at: "2026-02-01T00:00:00Z",
  };
}

function mockIdleSession() {
  vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [makeSession("session-1", "idle")] });
  vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session: makeSession("session-1", "idle") });
  vi.spyOn(API, "listAssistantEntries").mockResolvedValue({
    session_id: "session-1",
    status: "idle",
    entries: [],
    draft: null,
    draft_rev: 0,
  });
}

beforeEach(() => {
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
  FakeSseStream.reset();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.spyOn(API, "openAssistantEntriesStream").mockImplementation((options) => new FakeSseStream(options.onEvent));
  vi.spyOn(API, "listAssistantSkills").mockResolvedValue({ skills: [] });
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ direct_connections: [], provider_groups: [] });
});

describe("approval cards", () => {
  async function openApprovals() {
    mockIdleSession();
    useProjectsStore.getState().setCurrentProject("demo", null);
    render(<AgentCopilot />);
    await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
    const stream = FakeSseStream.instances[0];
    return {
      approval(id: string, tool: string) {
        stream.emit("approval", { session_id: "session-1", approval: { approval_id: id, tool_name: tool } });
      },
      resolve(id?: string) {
        stream.emit("approval_resolved", { session_id: "session-1", approval_id: id, decision: "allow_once" });
      },
    };
  }

  it("opens the requested session and responds to the requested approval even when it is not first", async () => {
    await openApprovals();
    vi.mocked(API.getAssistantSession).mockResolvedValue({ session: makeSession("session-2", "running") });
    const respond = vi.spyOn(API, "respondAssistantApproval").mockResolvedValue({ success: true });
    const navigate = vi.fn();
    act(() => openFocusTarget({ kind: "approval", session_id: "session-2", approval_id: "b" }, navigate));
    await waitFor(() => expect(FakeSseStream.instances).toHaveLength(2));
    act(() => {
      for (const id of ["a", "b"]) {
        FakeSseStream.instances[1].emit("approval", {
          session_id: "session-2", approval: { approval_id: id, tool_name: `Read ${id}` },
        });
      }
    });
    expect(screen.getByTestId("agent-approval-card")).toHaveTextContent("Read b");
    await userEvent.click(screen.getByRole("button", { name: "仅本次允许" }));
    expect(respond).toHaveBeenCalledWith("demo", "session-2", "b", "allow_once", undefined);
    expect(screen.getByTestId("agent-approval-card")).toHaveTextContent("Read a");
    expect(navigate).not.toHaveBeenCalled();
  });

  it("shows concurrent approvals in arrival order and advances after a response", async () => {
    const user = userEvent.setup();
    const respond = vi.spyOn(API, "respondAssistantApproval").mockResolvedValue({ success: true });
    const stream = await openApprovals();
    act(() => {
      stream.approval("a", "Read A");
      stream.approval("b", "Read B");
    });
    const card = screen.getByTestId("agent-approval-card");
    expect(card).toHaveTextContent("Read A");
    expect(card).not.toHaveTextContent("Read B");

    await user.click(screen.getByRole("button", { name: "仅本次允许" }));
    expect(respond).toHaveBeenCalledWith("demo", "session-1", "a", "allow_once", undefined);
    expect(screen.getByTestId("agent-approval-card")).toHaveTextContent("Read B");
    expect(screen.getByRole("button", { name: "仅本次允许" })).toBeEnabled();

    act(() => stream.resolve("a"));
    expect(screen.getByTestId("agent-approval-card")).toHaveTextContent("Read B");
    act(() => stream.resolve("b"));
    expect(screen.queryByTestId("agent-approval-card")).not.toBeInTheDocument();
  });

  it("tells the user an always-allow rule was saved after the Agent cancelled the call", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "respondAssistantApproval").mockResolvedValue({ success: true, status: "rule_saved" });
    const stream = await openApprovals();
    act(() => stream.approval("a", "Read A"));

    await user.click(screen.getByRole("button", { name: "始终允许" }));

    expect(screen.queryByTestId("agent-approval-card")).not.toBeInTheDocument();
    expect(useAppStore.getState().toast?.text).toContain("已保存永久允许规则");
  });

  it("updates replayed approvals in place and removes a resolved approval behind the head", async () => {
    const stream = await openApprovals();
    act(() => {
      stream.approval("a", "Read A");
      stream.approval("b", "Read B");
      stream.approval("c", "Read C");
      stream.approval("a", "Updated A");
      stream.resolve("b");
    });
    expect(screen.getByTestId("agent-approval-card")).toHaveTextContent("Updated A");
    act(() => stream.resolve("a"));
    expect(screen.getByTestId("agent-approval-card")).toHaveTextContent("Read C");
    act(() => stream.resolve("c"));
    expect(screen.queryByTestId("agent-approval-card")).not.toBeInTheDocument();
  });

  it("replaces approvals only after a complete replay, including an empty replay", async () => {
    const stream = await openApprovals();
    const options = vi.mocked(API.openAssistantEntriesStream).mock.calls[0][0];
    const pending = () => useAssistantStore.getState().pendingApprovals.map((approval) => approval.approval_id);
    act(() => {
      stream.approval("old", "Old");
      options.onOpen?.();
      stream.approval("incomplete", "Interrupted replay");
      options.onOpen?.();
      stream.approval("new", "Pending");
    });
    expect(pending()).toEqual(["old"]);
    act(() => options.onEvent("status", { status: "running" }));
    expect(pending()).toEqual(["new"]);
    act(() => {
      stream.approval("live", "Live");
      options.onOpen?.();
      options.onEvent("status", { status: "running" });
    });
    expect(pending()).toEqual([]);
  });

  it.each([true, false])("keeps a completed HTTP approval out of replay (buffered first: %s)", async (bufferedFirst) => {
    const request = createDeferred<{ success: boolean }>();
    vi.spyOn(API, "respondAssistantApproval").mockReturnValue(request.promise);
    const stream = await openApprovals();
    const options = vi.mocked(API.openAssistantEntriesStream).mock.calls[0][0];
    act(() => stream.approval("a", "Resolved tool"));
    await userEvent.click(screen.getByRole("button", { name: "仅本次允许" }));
    act(() => {
      options.onOpen?.();
      if (bufferedFirst) stream.approval("a", "Resolved tool");
    });
    await act(async () => request.resolve({ success: true }));
    act(() => {
      if (!bufferedFirst) stream.approval("a", "Resolved tool");
      stream.approval("b", "Pending tool");
      options.onEvent("status", { status: "running" });
    });
    expect(useAssistantStore.getState().pendingApprovals.map((item) => item.approval_id)).toEqual(["b"]);
    expect(screen.getByTestId("agent-approval-card")).toHaveTextContent("Pending tool");
  });

  it("clears the previous project's approvals before the new session list resolves", async () => {
    const stream = await openApprovals();
    act(() => stream.approval("old", "Old"));
    const list = createDeferred<Awaited<ReturnType<typeof API.listAssistantSessions>>>();
    vi.mocked(API.listAssistantSessions).mockReturnValue(list.promise);
    act(() => useProjectsStore.getState().setCurrentProject("other", null));
    expect(useAssistantStore.getState().pendingApprovals).toEqual([]);
    await act(async () => list.reject(new Error("offline")));
    expect(screen.queryByTestId("agent-approval-card")).not.toBeInTheDocument();
  });

  it("lets the next card respond while the previous HTTP request is still settling", async () => {
    const user = userEvent.setup();
    const first = createDeferred<{ success: boolean }>();
    const second = createDeferred<{ success: boolean }>();
    vi.spyOn(API, "respondAssistantApproval")
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const stream = await openApprovals();
    act(() => stream.approval("a", "Read A"));
    const allowOnce = () => screen.getByRole("button", { name: "仅本次允许" });
    await user.click(allowOnce());
    act(() => {
      stream.approval("b", "Read B");
      stream.approval("a", "Updated A");
    });
    expect(allowOnce()).toBeDisabled();
    act(() => stream.resolve("a"));
    expect(screen.getByTestId("agent-approval-card")).toHaveTextContent("Read B");
    expect(allowOnce()).toBeEnabled();

    await user.click(allowOnce());
    await act(async () => first.reject(new Error("A already resolved")));
    expect(allowOnce()).toBeDisabled();
    expect(screen.queryByText("A already resolved")).not.toBeInTheDocument();
    await act(async () => second.resolve({ success: true }));
    expect(screen.queryByTestId("agent-approval-card")).not.toBeInTheDocument();
  });

  it("clears all pending cards on a resolution without an ID", async () => {
    const stream = await openApprovals();
    act(() => {
      stream.approval("a", "Read A");
      stream.approval("b", "Read B");
      stream.resolve();
    });
    expect(screen.queryByTestId("agent-approval-card")).not.toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Agent 输入" })).toBeEnabled();
  });
});
