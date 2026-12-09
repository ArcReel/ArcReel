import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { AgentFailureError, API, ApiRequestError } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import type {
  AcceptedMessageResponse,
  EntriesResponse,
  PendingQuestion,
  QueuedMessage,
  QueuedMessageWithdrawalResponse,
  SessionMeta,
  SkillInfo,
  TimelineEntry,
} from "@/types";
import { createDeferred } from "@/test/deferred";
import { FakeSseStream } from "@/test/fakeSseStream";
import { useAssistantSession } from "./useAssistantSession";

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

function makePendingQuestion(questionId = "q-1"): PendingQuestion {
  return {
    question_id: questionId,
    questions: [
      {
        header: "输出",
        question: "输出格式是什么？",
        multiSelect: false,
        options: [
          { label: "摘要", description: "简洁输出" },
          { label: "详细", description: "完整说明" },
        ],
      },
    ],
  };
}

function makeEntriesResponse(overrides: Partial<EntriesResponse> = {}): EntriesResponse {
  return {
    session_id: "session-1",
    status: "idle",
    entries: [],
    draft: null,
    draft_rev: 0,
    ...overrides,
  };
}

function userEntry(seq: number, text: string): TimelineEntry {
  return { seq, type: "user", content: [{ type: "text", text }], uuid: `u-${seq}` };
}

function queuedMessage(id: string, text: string): QueuedMessage {
  return { id, content: [{ type: "text", text }], timestamp: "2026-02-01T00:00:00Z", state: "queued" };
}

function mockIdleSession(entries: TimelineEntry[] = []) {
  vi.spyOn(API, "listAssistantSessions").mockResolvedValue({
    sessions: [makeSession("session-1", "idle")],
  });
  vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session: makeSession("session-1", "idle") });
  vi.spyOn(API, "listAssistantEntries").mockResolvedValue(makeEntriesResponse({ entries }));
}

function mockRunningSession() {
  vi.spyOn(API, "listAssistantSessions").mockResolvedValue({
    sessions: [makeSession("session-1", "running")],
  });
  vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session: makeSession("session-1", "running") });
}

describe("useAssistantSession", () => {
  let openStreamSpy: MockInstance<typeof API.openAssistantEntriesStream>;

  function streamOptions(index: number) {
    return openStreamSpy.mock.calls[index][0];
  }

  beforeEach(() => {
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);
    FakeSseStream.reset();
    localStorage.clear();
    vi.restoreAllMocks();
    openStreamSpy = vi
      .spyOn(API, "openAssistantEntriesStream")
      .mockImplementation((options) => new FakeSseStream(options.onEvent));
    vi.spyOn(API, "listAssistantSkills").mockResolvedValue({ skills: [] });
    vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue({
      connection_id: null,
      model: null,
      reasoning_effort: null,
      permission_mode: "full-access",
      reasoning_efforts_known: false,
      allowed_reasoning_efforts: [],
      hide_reasoning_effort: false,
      reasoning_effort_reset: false,
      reasoning_effort_reset_from: null,
    });
  });

  describe("timeline, streaming, and terminal lifecycle", () => {
    it("loads idle session timeline from entries endpoint and opens stream after last seq", async () => {
      mockIdleSession([
        userEntry(0, "历史消息"),
        { seq: 1, type: "assistant", content: [{ type: "text", text: "回复" }], uuid: "a-1" },
      ]);

      renderHook(() => useAssistantSession("demo"));

      await waitFor(() => expect(useAssistantStore.getState().turns).toHaveLength(2));
      expect(useAssistantStore.getState().turns[0].content[0].text).toBe("历史消息");
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      expect(streamOptions(0)).toMatchObject({ sessionId: "session-1", after: 1 });
    });

    it("surfaces session_list_load_failed independently across createNewSession and recovers via retrySessionList", async () => {
      const listSpy = vi
        .spyOn(API, "listAssistantSessions")
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValueOnce({ sessions: [makeSession("session-1", "idle")] });
      vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session: makeSession("session-1", "idle") });
      vi.spyOn(API, "listAssistantEntries").mockResolvedValue(
        makeEntriesResponse({ session_id: "session-1", entries: [userEntry(0, "恢复成功")] }),
      );

      const { result } = renderHook(() => useAssistantSession("demo"));

      await waitFor(() =>
        expect(useAssistantStore.getState().sessionListError).toBe("会话列表加载失败，请重试"),
      );
      expect(useAssistantStore.getState().error).toBeNull();
      expect(useAssistantStore.getState().messagesLoading).toBe(false);

      // Clicking "New Session" clears transient error, NOT the failed session list retry banner
      act(() => result.current.createNewSession());
      expect(useAssistantStore.getState().isDraftSession).toBe(true);
      expect(useAssistantStore.getState().sessionListError).toBe("会话列表加载失败，请重试");

      await act(async () => {
        await result.current.retrySessionList();
      });
      expect(listSpy).toHaveBeenCalledTimes(2);
      expect(useAssistantStore.getState().sessionListError).toBeNull();
      expect(useAssistantStore.getState().error).toBeNull();
      expect(useAssistantStore.getState().currentSessionId).toBe("session-1");
      expect(useAssistantStore.getState().isDraftSession).toBe(false);
      expect(useAssistantStore.getState().turns).toHaveLength(1);
    });

    it("keeps an in-flight draft send alive across retrySessionList and preserves sessionListError across local list writes", async () => {
      const listSpy = vi
        .spyOn(API, "listAssistantSessions")
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValueOnce({ sessions: [makeSession("session-old", "idle")] });

      let resolveSend!: (value: {
        session_id: string;
        status: string;
        entry: ReturnType<typeof userEntry>;
        queued_message: null;
      }) => void;
      vi.spyOn(API, "sendAssistantMessage").mockImplementation(
        () =>
          new Promise((resolve) => {
            resolveSend = resolve;
          }),
      );

      const { result } = renderHook(() => useAssistantSession("demo"));

      await waitFor(() =>
        expect(useAssistantStore.getState().sessionListError).toBe("会话列表加载失败，请重试"),
      );

      // Start sending from a draft session while the session list banner is still shown
      act(() => result.current.createNewSession());
      let sendPromise!: Promise<boolean>;
      act(() => {
        sendPromise = result.current.sendMessage("草稿里的第一条消息");
      });
      await waitFor(() => expect(useAssistantStore.getState().sending).toBe(true));

      // Retry session list while the draft send is still in flight
      await act(async () => {
        await result.current.retrySessionList();
      });
      expect(listSpy).toHaveBeenCalledTimes(2);
      expect(useAssistantStore.getState().sessionListError).toBeNull();
      expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-old"]);
      // Must NOT auto-switch to session-old or invalidate the in-flight draft send
      expect(useAssistantStore.getState().currentSessionId).toBeNull();

      // Now complete the draft send: result must be applied rather than dropped
      let sent = false;
      await act(async () => {
        resolveSend({
          session_id: "session-new",
          status: "running",
          entry: userEntry(0, "草稿里的第一条消息"),
          queued_message: null,
        });
        sent = await sendPromise;
      });
      expect(sent).toBe(true);
      expect(useAssistantStore.getState().currentSessionId).toBe("session-new");
      expect(useAssistantStore.getState().isDraftSession).toBe(false);
      expect(useAssistantStore.getState().turns).toHaveLength(1);
      expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-new", "session-old"]);
      expect(FakeSseStream.instances).toHaveLength(1);
      expect(streamOptions(0)).toMatchObject({ sessionId: "session-new" });

      // Partial local list writes (e.g. send succeeding before list retry) must not clear sessionListError
      act(() => useAssistantStore.getState().setSessionListError("会话列表加载失败，请重试"));
      act(() => useAssistantStore.getState().setSessions([makeSession("session-new", "running")]));
      expect(useAssistantStore.getState().sessionListError).toBe("会话列表加载失败，请重试");
    });

    it("streams entries in seq order, applies rev-gated draft deltas, and replaces draft on authoritative entry", async () => {
      mockRunningSession();
      renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      const stream = FakeSseStream.instances[0];

      act(() => {
        stream.emit("entry", userEntry(0, "hello"));
        stream.emit("draft", {
          session_id: "session-1",
          draft: { message_id: "msg_1", content: [{ type: "text", text: "部分" }], rev: 5 },
          rev: 5,
        });
        stream.emit("delta", { message_id: "msg_1", delta_type: "text_delta", block_index: 0, rev: 5, text: "重复" });
        stream.emit("delta", { message_id: "msg_1", delta_type: "text_delta", block_index: 0, rev: 6, text: "内容" });
      });
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("部分内容");

      act(() => {
        stream.emit("entry", {
          seq: 1,
          type: "assistant",
          message_id: "msg_1",
          content: [{ type: "text", text: "部分内容（权威）" }],
          uuid: "a-1",
        });
        stream.emit("entry", { ...userEntry(1, "重复"), type: "assistant" });
      });

      const state = useAssistantStore.getState();
      expect(state.draftTurn).toBeNull();
      expect(state.entries.map((e) => e.seq)).toEqual([0, 1]);
      expect(state.turns[1].content[0].text).toBe("部分内容（权威）");
    });

    it("keeps draft when interrupted, clears draft on completed, and keeps resident stream open for later turns", async () => {
      mockIdleSession([userEntry(0, "第一轮")]);
      vi.spyOn(API, "sendAssistantMessage").mockResolvedValue({
        session_id: "session-1",
        status: "accepted",
        entry: userEntry(1, "第二轮"),
        queued_message: null,
      });

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      const stream = FakeSseStream.instances[0];

      act(() => {
        stream.emit("draft", {
          session_id: "session-1",
          draft: { message_id: "msg_1", content: [{ type: "text", text: "被中断的回复" }], rev: 1 },
          rev: 1,
        });
        stream.emit("status", { status: "interrupted" });
      });
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("被中断的回复");
      expect(stream.close).not.toHaveBeenCalled();

      act(() => stream.emit("status", { status: "completed" }));
      expect(useAssistantStore.getState().draftTurn).toBeNull();

      await act(async () => {
        await result.current.sendMessage("第二轮");
      });
      act(() => {
        stream.emit("status", { status: "running" });
        stream.emit("entry", { seq: 2, type: "assistant", content: [{ type: "text", text: "第二轮回复" }], uuid: "a-2" });
        stream.emit("status", { status: "completed" });
      });
      expect(FakeSseStream.instances).toHaveLength(1);
      expect(useAssistantStore.getState().entries.map((e) => e.seq)).toEqual([0, 1, 2]);
      expect(useAssistantStore.getState().sessionStatus).toBe("completed");
    });

    it("reuses open stream and resumes from last seq when closed or resumed mid-load", async () => {
      const deferredEntries = createDeferred<EntriesResponse>();
      vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [makeSession("session-1", "idle")] });
      vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session: makeSession("session-1", "idle") });
      vi.spyOn(API, "listAssistantEntries").mockReturnValue(deferredEntries.promise);

      renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(API.listAssistantEntries).toHaveBeenCalled());

      act(() => useAssistantStore.getState().notifySessionResumed("demo", "session-1"));
      expect(FakeSseStream.instances).toHaveLength(0);

      await act(async () => {
        deferredEntries.resolve(makeEntriesResponse({ entries: [userEntry(0, "历史消息")] }));
        await deferredEntries.promise;
      });
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      expect(streamOptions(0)).toMatchObject({ sessionId: "session-1", after: 0 });

      FakeSseStream.instances[0].closed = true;
      act(() => useAssistantStore.getState().requestSessionResync("demo"));
      expect(FakeSseStream.instances).toHaveLength(2);
      expect(streamOptions(1)).toMatchObject({ sessionId: "session-1", after: 0 });
    });
  });

  describe("queued messages", () => {
    async function openRunningWithQueue() {
      mockRunningSession();
      const hook = renderHook(({ projectName }) => useAssistantSession(projectName), {
        initialProps: { projectName: "demo" },
      });
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      const stream = FakeSseStream.instances[0];
      act(() => {
        stream.emit("queue", { session_id: "session-1", messages: [queuedMessage("u-1", "第 3 镜改成黄昏")] });
      });
      return { ...hook, stream };
    }

    it("syncs queue tray snapshots, upserts, and removals, and deduplicates edit-to-composer between HTTP and SSE", async () => {
      const { result, stream } = await openRunningWithQueue();
      act(() => {
        stream.emit("queue_upsert", { session_id: "session-1", message: queuedMessage("u-2", "再改第 4 镜") });
      });
      expect(useAssistantStore.getState().queuedMessages.map((m) => m.id)).toEqual(["u-1", "u-2"]);

      vi.spyOn(API, "withdrawQueuedMessage").mockResolvedValue({
        session_id: "session-1",
        id: "u-1",
        outcome: "withdrawn",
        message: queuedMessage("u-1", "第 3 镜改成黄昏"),
      });
      await act(async () => {
        await result.current.withdrawQueuedMessage("u-1", "edit");
      });
      act(() => {
        stream.emit("queue_remove", {
          session_id: "session-1",
          id: "u-1",
          withdrawn: "edit",
          message: queuedMessage("u-1", "第 3 镜改成黄昏"),
        });
        // Another page edits u-2 -> dropped from tray without touching this page's composer
        stream.emit("queue_remove", {
          session_id: "session-1",
          id: "u-2",
          withdrawn: "edit",
          message: queuedMessage("u-2", "再改第 4 镜"),
        });
      });

      expect(useAssistantStore.getState().composerAppends).toEqual([[{ type: "text", text: "第 3 镜改成黄昏" }]]);
      expect(useAssistantStore.getState().queuedMessages).toEqual([]);
    });

    it("notifies when withdrawing an already-accepted message and still catches a subsequent edit cancel via SSE", async () => {
      const { result, stream } = await openRunningWithQueue();
      vi.spyOn(API, "withdrawQueuedMessage").mockResolvedValue({
        session_id: "session-1",
        id: "u-1",
        outcome: "accepted",
        message: null,
      });

      await act(async () => {
        await result.current.withdrawQueuedMessage("u-1", "edit");
      });
      expect(useAppStore.getState().toast?.text).toBe("已被 Agent 接收，这条消息会照常进入对话");

      act(() => {
        stream.emit("queue_remove", {
          session_id: "session-1",
          id: "u-1",
          withdrawn: "edit",
          message: queuedMessage("u-1", "第 3 镜改成黄昏"),
        });
      });
      expect(useAssistantStore.getState().composerAppends).toEqual([[{ type: "text", text: "第 3 镜改成黄昏" }]]);
      expect(useAssistantStore.getState().queuedMessages).toEqual([]);
    });

    it("resends an unsent queued message without touching composer input", async () => {
      const { result, stream } = await openRunningWithQueue();
      act(() => {
        stream.emit("queue_upsert", {
          session_id: "session-1",
          message: { ...queuedMessage("u-1", "第 3 镜改成黄昏"), state: "unsent" },
        });
      });
      vi.spyOn(API, "resendQueuedMessage").mockImplementation(async () => {
        stream.emit("queue_upsert", { session_id: "session-1", message: queuedMessage("u-1", "第 3 镜改成黄昏") });
        return { session_id: "session-1", id: "u-1", queued_message: queuedMessage("u-1", "第 3 镜改成黄昏") };
      });

      await act(async () => {
        await result.current.resendQueuedMessage("u-1");
      });
      expect(useAssistantStore.getState().queuedMessages).toEqual([queuedMessage("u-1", "第 3 镜改成黄昏")]);
      expect(useAssistantStore.getState().composerAppends).toEqual([]);
    });

    it.each(["session", "project"] as const)(
      "returns a late edit to the shared input after switching %s without touching its tray or error",
      async (navigation) => {
        const { result, rerender } = await openRunningWithQueue();
        vi.mocked(API.getAssistantSession).mockImplementation(async (_project, sessionId) => ({
          session: makeSession(sessionId, "running"),
        }));
        const delayed = createDeferred<QueuedMessageWithdrawalResponse>();
        vi.spyOn(API, "withdrawQueuedMessage").mockReturnValue(delayed.promise);
        let editing = Promise.resolve();
        act(() => {
          editing = result.current.withdrawQueuedMessage("u-1", "edit");
        });

        if (navigation === "session") {
          await act(async () => {
            await result.current.switchSession("session-2");
          });
        } else {
          rerender({ projectName: "other" });
        }
        await waitFor(() => expect(FakeSseStream.instances).toHaveLength(2));
        const nextMessage = queuedMessage("u-2", "当前会话消息");
        act(() => {
          useAssistantStore.getState().setQueuedMessages([nextMessage]);
          useAssistantStore.getState().setError("当前会话错误");
        });
        await act(async () => {
          delayed.resolve({
            session_id: "session-1",
            id: "u-1",
            outcome: "withdrawn",
            message: queuedMessage("u-1", "第 3 镜改成黄昏"),
          });
          await editing;
        });

        expect(useAssistantStore.getState().currentSessionId).toBe(navigation === "session" ? "session-2" : "session-1");
        expect(useAssistantStore.getState().composerAppends).toEqual([[{ type: "text", text: "第 3 镜改成黄昏" }]]);
        expect(useAssistantStore.getState().queuedMessages).toEqual([nextMessage]);
        expect(useAssistantStore.getState().error).toBe("当前会话错误");
      },
    );
  });

  describe("sending messages and status ordering", () => {
    it("reuses idempotency key on retry after failure, mints fresh key for different content, and separates startup failures", async () => {
      mockIdleSession();
      const sendSpy = vi
        .spyOn(API, "sendAssistantMessage")
        .mockRejectedValueOnce(new Error("发送失败"))
        .mockResolvedValueOnce({
          session_id: "session-1",
          status: "accepted",
          entry: userEntry(0, "hello"),
          queued_message: null,
        })
        .mockRejectedValueOnce(
          new AgentFailureError("Agent 启动失败", {
            version: 1,
            phase: "startup",
            timestamp: "2026-07-23T01:02:03Z",
            project_name: "demo",
            session_id: "session-1",
            summary: { source: "local_exception", type: "ProcessError", message: "exited" },
            raw: {},
          }),
        );

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

      await act(async () => {
        expect(await result.current.sendMessage("hello")).toBe(false);
      });
      expect(useAssistantStore.getState().error).toBe("发送失败");

      await act(async () => {
        expect(await result.current.sendMessage("hello")).toBe(true);
      });
      expect(sendSpy.mock.calls[1][4]).toBe(sendSpy.mock.calls[0][4]);
      expect(useAssistantStore.getState().entries.map((e) => e.seq)).toEqual([0]);

      await act(async () => {
        expect(await result.current.sendMessage("another")).toBe(false);
      });
      expect(sendSpy.mock.calls[2][4]).not.toBe(sendSpy.mock.calls[1][4]);
      expect(useAssistantStore.getState().startupFailure?.summary.type).toBe("ProcessError");
      expect(useAssistantStore.getState().error).toBeNull();
    });

    it("preserves terminal status arriving before send response and locks concurrent sends while in flight", async () => {
      mockIdleSession();
      const deferred = createDeferred<AcceptedMessageResponse>();
      const sendSpy = vi.spyOn(API, "sendAssistantMessage").mockReturnValue(deferred.promise);

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      const stream = FakeSseStream.instances[0];

      let sendPromise!: Promise<boolean>;
      act(() => {
        sendPromise = result.current.sendMessage("hello");
      });
      act(() => {
        stream.emit("status", { status: "running" });
        stream.emit("entry", userEntry(0, "hello"));
        stream.emit("status", { status: "completed" });
      });

      expect(useAssistantStore.getState().sending).toBe(true);
      await act(async () => {
        expect(await result.current.sendMessage("duplicate")).toBe(false);
        deferred.resolve({
          session_id: "session-1",
          status: "accepted",
          entry: userEntry(0, "hello"),
          queued_message: null,
        });
        expect(await sendPromise).toBe(true);
      });

      expect(sendSpy).toHaveBeenCalledTimes(1);
      expect(useAssistantStore.getState().sessionStatus).toBe("completed");
      expect(useAssistantStore.getState().sending).toBe(false);

      // Unknown SSE status must not overwrite the current valid session status
      act(() => {
        stream.emit("status", { status: "unknown_future_state" });
      });
      expect(useAssistantStore.getState().sessionStatus).toBe("completed");
    });

    it("preserves terminal error status when queue_remove and status error arrive before queued send response", async () => {
      mockRunningSession();
      const deferred = createDeferred<AcceptedMessageResponse>();
      vi.spyOn(API, "sendAssistantMessage").mockReturnValue(deferred.promise);

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      const stream = FakeSseStream.instances[0];

      let sendPromise!: Promise<boolean>;
      act(() => {
        sendPromise = result.current.sendMessage("queued-then-discarded");
      });
      act(() => {
        stream.emit("queue_upsert", { session_id: "session-1", message: queuedMessage("q-1", "queued-then-discarded") });
        stream.emit("queue_remove", { session_id: "session-1", id: "q-1" });
        stream.emit("status", { session_id: "session-1", status: "error" });
      });

      await act(async () => {
        deferred.resolve({
          session_id: "session-1",
          status: "accepted",
          entry: null,
          queued_message: queuedMessage("q-1", "queued-then-discarded"),
        });
        expect(await sendPromise).toBe(true);
      });

      expect(useAssistantStore.getState().sessionStatus).toBe("error");
      expect(useAssistantStore.getState().queuedMessages).toEqual([]);
      expect(useAssistantStore.getState().sending).toBe(false);
    });

    it("resumes at continuous cursor if gap read fails and discards a late gap read after switching away and back", async () => {
      vi.spyOn(API, "listAssistantSessions").mockResolvedValue({
        sessions: [makeSession("session-1", "idle"), makeSession("session-2", "idle")],
      });
      vi.spyOn(API, "getAssistantSession").mockImplementation(async (_p, id) => ({
        session: makeSession(id, "idle"),
      }));
      const listEntriesSpy = vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_p, id) =>
        makeEntriesResponse({
          session_id: id,
          entries: [userEntry(0, id === "session-1" ? "first" : "second")],
        }),
      );
      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(openStreamSpy).toHaveBeenCalledTimes(1));

      // Part 1: gap read fails -> resumes stream at continuous cursor (after: 0)
      const failingGap = createDeferred<EntriesResponse>();
      listEntriesSpy.mockReturnValueOnce(failingGap.promise);
      vi.spyOn(API, "sendAssistantMessage").mockResolvedValue({
        session_id: "session-1",
        status: "accepted",
        entry: userEntry(2, "accepted"),
        queued_message: null,
      });

      const firstSend = result.current.sendMessage("accepted");
      await waitFor(() => expect(listEntriesSpy).toHaveBeenCalledTimes(2));
      FakeSseStream.instances[0].close();

      await act(async () => {
        failingGap.reject(new Error("offline"));
        expect(await firstSend).toBe(true);
      });
      expect(useAssistantStore.getState().entries).toEqual([userEntry(0, "first")]);
      expect(streamOptions(1)).toMatchObject({ sessionId: "session-1", after: 0 });

      // Part 2: gap read resolves AFTER switching away to session-2 and back to session-1 -> discarded
      const staleGap = createDeferred<EntriesResponse>();
      listEntriesSpy.mockReturnValueOnce(staleGap.promise);
      const staleSend = result.current.sendMessage("stale-accepted");
      await waitFor(() => expect(listEntriesSpy).toHaveBeenCalledTimes(3));

      await act(async () => {
        await result.current.switchSession("session-2");
        await result.current.switchSession("session-1");
      });
      await waitFor(() => expect(useAssistantStore.getState().messagesLoading).toBe(false));
      const before = useAssistantStore.getState();
      const streamsBefore = openStreamSpy.mock.calls.length;

      await act(async () => {
        staleGap.resolve(makeEntriesResponse({ entries: [userEntry(1, "obsolete")] }));
        expect(await staleSend).toBe(false);
      });
      expect(useAssistantStore.getState()).toMatchObject({
        currentSessionId: "session-1",
        entries: before.entries,
        sending: before.sending,
        sessionStatus: before.sessionStatus,
        error: before.error,
      });
      expect(openStreamSpy).toHaveBeenCalledTimes(streamsBefore);
    });

    it("ignores delayed send completion and resolves false after switching sessions mid-flight", async () => {
      vi.spyOn(API, "listAssistantSessions").mockResolvedValue({
        sessions: [makeSession("session-1", "idle"), makeSession("session-2", "idle")],
      });
      vi.spyOn(API, "getAssistantSession").mockImplementation(async (_p, id) => ({
        session: makeSession(id, "idle"),
      }));
      vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_p, id) =>
        makeEntriesResponse({
          session_id: id,
          entries: id === "session-2" ? [userEntry(0, "session-2")] : [],
        }),
      );
      const deferred = createDeferred<AcceptedMessageResponse>();
      vi.spyOn(API, "sendAssistantMessage").mockReturnValue(deferred.promise);

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

      let sendPromise!: Promise<boolean>;
      act(() => {
        sendPromise = result.current.sendMessage("hello");
      });
      await waitFor(() => expect(useAssistantStore.getState().sending).toBe(true));

      await act(async () => {
        await result.current.switchSession("session-2");
      });
      expect(useAssistantStore.getState().sending).toBe(false);

      await act(async () => {
        deferred.resolve({
          session_id: "session-1",
          status: "accepted",
          entry: userEntry(0, "hello"),
          queued_message: null,
        });
        expect(await sendPromise).toBe(false);
      });
      expect(useAssistantStore.getState().currentSessionId).toBe("session-2");
      expect(useAssistantStore.getState().turns).toHaveLength(1);
    });
  });

  describe("questions", () => {
    it("receives question events, submits answers, surfaces failure, and ignores stale answer completions", async () => {
      mockIdleSession();
      const answerSpy = vi
        .spyOn(API, "answerAssistantQuestion")
        .mockRejectedValueOnce(new Error("回答失败"))
        .mockResolvedValueOnce({ success: true });

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));

      act(() => FakeSseStream.instances[0].emit("question", makePendingQuestion("q-1")));
      expect(useAssistantStore.getState().pendingQuestion?.question_id).toBe("q-1");

      await act(async () => {
        await result.current.answerQuestion("q-1", { "输出格式是什么？": "摘要" });
      });
      expect(useAssistantStore.getState().pendingQuestion?.question_id).toBe("q-1");
      expect(useAssistantStore.getState().error).toBe("回答失败");

      await act(async () => {
        await result.current.answerQuestion("q-1", { "输出格式是什么？": "摘要" });
      });
      expect(answerSpy).toHaveBeenCalledTimes(2);
      expect(useAssistantStore.getState().pendingQuestion).toBeNull();

      // Clears pending question on new session & ignores stale answer completion after round trip
      act(() => FakeSseStream.instances[0].emit("question", makePendingQuestion("q-old")));
      const staleAnswer = createDeferred<Awaited<ReturnType<typeof API.answerAssistantQuestion>>>();
      answerSpy.mockReturnValueOnce(staleAnswer.promise);
      const pending = result.current.answerQuestion("q-old", {});
      act(() => result.current.createNewSession());
      expect(useAssistantStore.getState().pendingQuestion).toBeNull();
      expect(useAssistantStore.getState().answeringQuestion).toBe(false);

      await act(async () => {
        staleAnswer.reject(new Error("stale failure"));
        await pending;
      });
      expect(useAssistantStore.getState().error).toBeNull();
    });
  });

  describe("session and project lifecycle isolation", () => {
    it("resets timeline on project switch and ignores delayed sessions, skills, and loadSession responses", async () => {
      const deferredSessionsA = createDeferred<{ sessions: SessionMeta[] }>();
      const deferredSkillsA = createDeferred<{ skills: SkillInfo[] }>();
      vi.spyOn(API, "listAssistantSessions").mockImplementation((projectName) => {
        if (projectName === "project-a") return deferredSessionsA.promise;
        return Promise.resolve({ sessions: [makeSession("session-b", "running")] });
      });
      vi.spyOn(API, "listAssistantSkills").mockImplementation((projectName) => {
        if (projectName === "project-a") return deferredSkillsA.promise;
        return Promise.resolve({
          skills: [{ name: "b-skill", description: "d", scope: "project", path: "/p" }],
        });
      });
      vi.spyOn(API, "getAssistantSession").mockImplementation(async (_p, id) => ({
        session: makeSession(id, "running"),
      }));

      const { rerender } = renderHook(({ projectName }) => useAssistantSession(projectName), {
        initialProps: { projectName: "project-a" as string | null },
      });

      rerender({ projectName: "project-b" });
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      expect(streamOptions(0)).toMatchObject({ projectName: "project-b", sessionId: "session-b", after: -1 });
      expect(useAssistantStore.getState().skills.map((s) => s.name)).toEqual(["b-skill"]);

      await act(async () => {
        deferredSessionsA.resolve({ sessions: [makeSession("session-a", "running")] });
        deferredSkillsA.resolve({
          skills: [{ name: "a-skill", description: "d", scope: "project", path: "/p" }],
        });
        await Promise.all([deferredSessionsA.promise, deferredSkillsA.promise]);
      });

      expect(useAssistantStore.getState().currentSessionId).toBe("session-b");
      expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-b"]);
      expect(useAssistantStore.getState().skills.map((s) => s.name)).toEqual(["b-skill"]);
      expect(FakeSseStream.instances).toHaveLength(1);

      // Leaving project resets loading state
      rerender({ projectName: null });
      expect(useAssistantStore.getState().messagesLoading).toBe(false);
    });

    it("aborts previous loadSession on rapid session switching and prevents delayed init auto-selection after user action", async () => {
      const deferredInit = createDeferred<{ sessions: SessionMeta[] }>();
      const deferredEntries2 = createDeferred<EntriesResponse>();
      vi.spyOn(API, "listAssistantSessions").mockReturnValue(deferredInit.promise);
      vi.spyOn(API, "getAssistantSession").mockImplementation(async (_p, id) => ({
        session: makeSession(id, "idle"),
      }));
      vi.spyOn(API, "listAssistantEntries").mockImplementation((_p, id) => {
        if (id === "session-2") return deferredEntries2.promise;
        return Promise.resolve(makeEntriesResponse({ session_id: id, entries: [userEntry(0, `${id}-0`)] }));
      });

      const { result } = renderHook(() => useAssistantSession("demo"));
      act(() => {
        void result.current.switchSession("session-2");
      });
      await act(async () => {
        await result.current.switchSession("session-3");
      });

      await act(async () => {
        deferredInit.resolve({ sessions: [makeSession("session-1", "running")] });
        deferredEntries2.resolve(makeEntriesResponse({ session_id: "session-2", entries: [userEntry(0, "S2-0")] }));
        await Promise.all([deferredInit.promise, deferredEntries2.promise]);
      });

      expect(useAssistantStore.getState().currentSessionId).toBe("session-3");
      expect(useAssistantStore.getState().turns[0].content[0].text).toBe("session-3-0");
    });

    it("surfaces failed session switch and allows retrying the same session", async () => {
      vi.spyOn(API, "listAssistantSessions").mockResolvedValue({
        sessions: [makeSession("session-1", "idle"), makeSession("session-2", "idle")],
      });
      let failedOnce = false;
      vi.spyOn(API, "getAssistantSession").mockImplementation(async (_p, id) => {
        if (id === "session-2" && !failedOnce) {
          failedOnce = true;
          throw new Error("network down");
        }
        return { session: makeSession(id, "idle") };
      });
      vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_p, id) =>
        makeEntriesResponse({ session_id: id, entries: [userEntry(0, id)] }),
      );

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

      await act(async () => {
        await result.current.switchSession("session-2");
      });
      expect(useAssistantStore.getState().error).toBe("会话内容加载失败，请重新选择该会话重试");

      await act(async () => {
        await result.current.switchSession("session-2");
      });
      expect(useAssistantStore.getState().turns).toHaveLength(1);
      expect(useAssistantStore.getState().error).toBeNull();
    });

    it("ignores stale interrupt failure after switching project or creating a new session", async () => {
      mockRunningSession();
      const interrupted = createDeferred<Awaited<ReturnType<typeof API.interruptAssistantSession>>>();
      vi.spyOn(API, "interruptAssistantSession").mockReturnValue(interrupted.promise);

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));

      let request!: Promise<void>;
      act(() => {
        request = result.current.interrupt();
      });
      act(() => result.current.createNewSession());
      expect(useAssistantStore.getState().interrupting).toBe(false);

      await act(async () => {
        interrupted.reject(new Error("old interrupt failed"));
        await request;
      });
      expect(useAssistantStore.getState().error).toBeNull();
    });
  });

  describe("rewrite and delete sessions", () => {
    it("switches to branch session on rewrite, keeps origin & reuses key on rejection, and avoids yank on stale completion", async () => {
      const listSpy = vi.spyOn(API, "listAssistantSessions").mockResolvedValue({
        sessions: [makeSession("session-1", "idle"), makeSession("session-3", "idle")],
      });
      vi.spyOn(API, "getAssistantSession").mockImplementation(async (_p, id) => ({
        session: makeSession(id, "idle"),
      }));
      vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_p, id) =>
        makeEntriesResponse({ session_id: id, entries: [userEntry(0, id)] }),
      );
      const rewriteSpy = vi
        .spyOn(API, "rewriteAssistantMessage")
        .mockRejectedValueOnce(new Error("改写被拒绝"))
        .mockResolvedValueOnce({
          status: "accepted",
          session_id: "session-2",
          origin_session_id: "session-1",
          entry: userEntry(0, "改写后"),
          queued_message: null,
        });

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

      await act(async () => {
        expect(await result.current.rewriteMessage("u-0", "改写后")).toBe(false);
      });
      expect(useAssistantStore.getState().currentSessionId).toBe("session-1");
      expect(useAssistantStore.getState().error).toBe("改写被拒绝");

      await act(async () => {
        expect(await result.current.rewriteMessage("u-0", "改写后")).toBe(true);
      });
      expect(rewriteSpy.mock.calls[1][5]).toBe(rewriteSpy.mock.calls[0][5]);
      expect(useAssistantStore.getState().currentSessionId).toBe("session-2");
      expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-2", "session-3"]);

      // Delayed rewrite after switching away reconciles list without yanking current session
      const staleRewrite = createDeferred<AcceptedMessageResponse & { origin_session_id: string | null }>();
      rewriteSpy.mockReturnValueOnce(staleRewrite.promise);
      act(() => {
        void result.current.rewriteMessage("u-0", "再次改写");
      });
      await act(async () => {
        await result.current.switchSession("session-3");
      });
      listSpy.mockResolvedValue({ sessions: [makeSession("session-4", "running"), makeSession("session-3", "idle")] });

      await act(async () => {
        staleRewrite.resolve({
          status: "accepted",
          session_id: "session-4",
          origin_session_id: "session-2",
          entry: null,
          queued_message: null,
        });
        await staleRewrite.promise;
      });
      expect(useAssistantStore.getState().currentSessionId).toBe("session-3");
      await waitFor(() =>
        expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-4", "session-3"]),
      );
    });

    it.each(["rewrite", "summary_branch"] as const)("marks a %s startup failure with its origin", async (origin) => {
      mockIdleSession([userEntry(0, "原始消息")]);
      const failure = {
        version: 1,
        phase: "startup" as const,
        timestamp: "2026-07-23T01:02:03Z",
        project_name: "demo",
        session_id: "session-1",
        summary: { source: "local_exception", type: "ProcessError", message: "failed" },
        raw: {},
      };
      vi.spyOn(
        API,
        origin === "rewrite" ? "rewriteAssistantMessage" : "branchAssistantSessionFromSummary",
      ).mockRejectedValue(new AgentFailureError("Agent 启动失败", failure));

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

      await act(async () => {
        const op =
          origin === "rewrite"
            ? result.current.rewriteMessage("u-0", "改写后的消息")
            : result.current.branchFromSummary();
        expect(await op).toBe(false);
      });
      expect(useAssistantStore.getState().startupFailure).toEqual(failure);
      expect(useAssistantStore.getState().startupFailureOrigin).toBe(origin);
    });

    it("deletes sessions, defers stale rewrite reconciliation during delete, and leaves a background-deleted session", async () => {
      let listCalls = 0;
      vi.spyOn(API, "listAssistantSessions").mockImplementation(() => {
        listCalls += 1;
        if (listCalls === 1) {
          return Promise.resolve({ sessions: [makeSession("session-1", "idle"), makeSession("session-2", "idle")] });
        }
        return Promise.resolve({ sessions: [makeSession("session-2", "idle")] });
      });
      vi.spyOn(API, "getAssistantSession").mockImplementation(async (_p, id) => ({
        session: makeSession(id, "idle"),
      }));
      vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_p, id) =>
        makeEntriesResponse({ session_id: id, entries: [userEntry(0, id)] }),
      );
      const deleteDeferred = createDeferred<{ success: boolean }>();
      const deleteSpy = vi.spyOn(API, "deleteAssistantSession").mockReturnValueOnce(deleteDeferred.promise);
      const rewriteDeferred = createDeferred<AcceptedMessageResponse & { origin_session_id: string | null }>();
      vi.spyOn(API, "rewriteAssistantMessage").mockReturnValueOnce(rewriteDeferred.promise);

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

      // Rewrite finishes while current session is being deleted -> refresh deferred until delete settles
      act(() => {
        void result.current.rewriteMessage("u-0", "改写");
      });
      let deletingCurrent!: Promise<boolean>;
      await act(async () => {
        deletingCurrent = result.current.deleteSession("session-1");
        rewriteDeferred.resolve({
          status: "accepted",
          session_id: "session-branch",
          origin_session_id: "session-1",
          entry: null,
          queued_message: null,
        });
        await rewriteDeferred.promise;
      });
      expect(listCalls).toBe(1);

      await act(async () => {
        deleteDeferred.resolve({ success: true });
        expect(await deletingCurrent).toBe(true);
      });
      expect(useAssistantStore.getState().currentSessionId).toBe("session-2");

      // Delete remaining session: failed first (returns false), then succeeds (returns true & clears)
      deleteSpy.mockRejectedValueOnce(new Error("delete failed")).mockResolvedValueOnce({ success: true });
      await act(async () => {
        expect(await result.current.deleteSession("session-2")).toBe(false);
      });
      expect(useAssistantStore.getState().currentSessionId).toBe("session-2");

      await act(async () => {
        expect(await result.current.deleteSession("session-2")).toBe(true);
      });
      expect(useAssistantStore.getState().sessions).toEqual([]);
      expect(useAssistantStore.getState().currentSessionId).toBeNull();
    });

    it("leaves a session deleted in the background if the user switched into it before deletion finished", async () => {
      vi.spyOn(API, "listAssistantSessions").mockResolvedValue({
        sessions: [makeSession("session-1", "idle"), makeSession("session-2", "idle")],
      });
      vi.spyOn(API, "getAssistantSession").mockImplementation(async (_p, id) => ({
        session: makeSession(id, "idle"),
      }));
      vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_p, id) =>
        makeEntriesResponse({ session_id: id, entries: [userEntry(0, id)] }),
      );
      const deleteDeferred = createDeferred<{ success: boolean }>();
      vi.spyOn(API, "deleteAssistantSession").mockReturnValue(deleteDeferred.promise);

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

      let deleting!: Promise<boolean>;
      act(() => {
        deleting = result.current.deleteSession("session-2");
      });
      await act(async () => {
        await result.current.switchSession("session-2");
      });
      expect(useAssistantStore.getState().currentSessionId).toBe("session-2");

      await act(async () => {
        deleteDeferred.resolve({ success: true });
        expect(await deleting).toBe(true);
      });

      expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-1"]);
      expect(useAssistantStore.getState().currentSessionId).toBe("session-1");
    });
  });

  describe("session configuration and draft defaults", () => {
    it("clears previous sessionConfig on createNewSession and ignores stale defaults after draft config update", async () => {
      const histSession = {
        ...makeSession("session-hist", "idle"),
        connection_id: 99,
        model: "old-model",
        reasoning_effort: "high" as const,
      };
      vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [histSession] });
      vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session: histSession });
      vi.spyOn(API, "listAssistantEntries").mockResolvedValue(makeEntriesResponse({ session_id: "session-hist" }));
      const defaultsDeferred = createDeferred<Awaited<ReturnType<typeof API.getAgentSessionDefaults>>>();
      vi.spyOn(API, "getAgentSessionDefaults").mockReturnValue(defaultsDeferred.promise);
      vi.spyOn(API, "updateAgentSessionDefaults").mockResolvedValue({
        connection_id: 2,
        model: "new-draft-model",
        reasoning_effort: "low",
        permission_mode: "full-access",
        reasoning_efforts_known: true,
        allowed_reasoning_efforts: ["low", "high"],
        hide_reasoning_effort: false,
        reasoning_effort_reset: false,
        reasoning_effort_reset_from: null,
      });

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().sessionConfig?.connection_id).toBe(99));

      act(() => result.current.createNewSession());
      expect(useAssistantStore.getState().sessionConfig).toBeNull();

      await act(async () => {
        expect(
          await result.current.updateSessionConfig({ connection_id: 2, model: "new-draft-model", reasoning_effort: "low" }),
        ).toBe(true);
      });
      await act(async () => {
        defaultsDeferred.resolve({
          connection_id: 1,
          model: "stale-default-model",
          reasoning_effort: "max",
          permission_mode: "full-access",
          reasoning_efforts_known: false,
          allowed_reasoning_efforts: [],
          hide_reasoning_effort: false,
          reasoning_effort_reset: false,
          reasoning_effort_reset_from: null,
        });
        await defaultsDeferred.promise;
      });
      expect(useAssistantStore.getState().sessionConfig?.model).toBe("new-draft-model");
    });

    it("keeps newer SSE session_config over a stale PATCH response and accepts a newer epoch", async () => {
      mockIdleSession();
      const response = createDeferred<Awaited<ReturnType<typeof API.updateAssistantSessionConfig>>>();
      vi.spyOn(API, "updateAssistantSessionConfig").mockReturnValue(response.promise);

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));

      act(() => {
        void result.current.updateSessionConfig({ model: "first" });
      });
      act(() => {
        FakeSseStream.instances[0].emit("session_config", {
          session_id: "session-1",
          model: "second",
          config_epoch: "epoch-a",
          config_revision: 2,
        });
      });

      await act(async () => {
        response.resolve({
          session: { ...makeSession("session-1", "idle"), model: "first" },
          config_epoch: "epoch-a",
          config_revision: 1,
          switch_mode: "hot",
          reasoning_efforts_known: false,
          allowed_reasoning_efforts: [],
          hide_reasoning_effort: false,
          reasoning_effort_reset: false,
          reasoning_effort_reset_from: null,
        });
        await response.promise;
      });
      expect(useAssistantStore.getState().sessionConfig?.model).toBe("second");

      act(() => {
        FakeSseStream.instances[0].emit("session_config", {
          session_id: "session-1",
          model: "after-restart",
          config_epoch: "epoch-b",
          config_revision: 1,
        });
      });
      expect(useAssistantStore.getState().sessionConfig?.model).toBe("after-restart");
    });

    it("reloads session defaults when draft config update fails after cancelling initial defaults GET", async () => {
      vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [] });
      const initialDefaults = createDeferred<Awaited<ReturnType<typeof API.getAgentSessionDefaults>>>();
      const defaultsSpy = vi
        .spyOn(API, "getAgentSessionDefaults")
        .mockReturnValueOnce(initialDefaults.promise)
        .mockResolvedValueOnce({
          connection_id: 1,
          model: "recovered-default-model",
          reasoning_effort: "medium",
          permission_mode: "full-access",
          reasoning_efforts_known: true,
          allowed_reasoning_efforts: ["low", "medium", "high"],
          hide_reasoning_effort: false,
          reasoning_effort_reset: false,
          reasoning_effort_reset_from: null,
        });
      vi.spyOn(API, "updateAgentSessionDefaults").mockRejectedValueOnce(
        new ApiRequestError("配置保存失败", undefined, 502, { raw_detail: "upstream timeout" }),
      );

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(defaultsSpy).toHaveBeenCalledTimes(1));

      await act(async () => {
        expect(await result.current.updateSessionConfig({ model: "broken-model" })).toBe(false);
      });

      await waitFor(() =>
        expect(useAssistantStore.getState().sessionConfig?.model).toBe("recovered-default-model"),
      );
      expect(defaultsSpy).toHaveBeenCalledTimes(2);
      expect(useAssistantStore.getState().error).toBe("配置保存失败");
      expect(useAssistantStore.getState().errorDetail).toBe("upstream timeout");
    });

    it("does not overwrite a user-created draft when an in-flight retrySessionList resolves", async () => {
      const retryDeferred = createDeferred<{ sessions: SessionMeta[] }>();
      vi.spyOn(API, "listAssistantSessions")
        .mockRejectedValueOnce(new Error("initial list failed"))
        .mockReturnValueOnce(retryDeferred.promise);
      const getSessionSpy = vi.spyOn(API, "getAssistantSession");

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().sessionListError).toBeTruthy());

      let retryPromise!: Promise<void>;
      act(() => {
        retryPromise = result.current.retrySessionList();
      });
      act(() => {
        result.current.createNewSession();
      });
      expect(useAssistantStore.getState().isDraftSession).toBe(true);
      expect(useAssistantStore.getState().currentSessionId).toBeNull();

      await act(async () => {
        retryDeferred.resolve({ sessions: [makeSession("session-hist", "idle")] });
        await retryPromise;
      });

      expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-hist"]);
      expect(useAssistantStore.getState().sessionListError).toBeNull();
      expect(useAssistantStore.getState().isDraftSession).toBe(true);
      expect(useAssistantStore.getState().currentSessionId).toBeNull();
      expect(getSessionSpy).not.toHaveBeenCalled();
    });

    it("does not resurrect a session deleted while retrySessionList is in flight", async () => {
      const retryDeferred = createDeferred<{ sessions: SessionMeta[] }>();
      vi.spyOn(API, "listAssistantSessions")
        .mockRejectedValueOnce(new Error("initial list failed"))
        .mockReturnValueOnce(retryDeferred.promise);
      vi.spyOn(API, "sendAssistantMessage").mockResolvedValueOnce({
        status: "accepted",
        session_id: "session-new",
        entry: userEntry(0, "hello"),
        queued_message: null,
      });
      vi.spyOn(API, "deleteAssistantSession").mockResolvedValueOnce({ success: true });

      const { result } = renderHook(() => useAssistantSession("demo"));
      await waitFor(() => expect(useAssistantStore.getState().sessionListError).toBeTruthy());

      await act(async () => {
        await result.current.sendMessage("hello");
      });
      expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-new"]);

      let retryPromise!: Promise<void>;
      act(() => {
        retryPromise = result.current.retrySessionList();
      });
      await act(async () => {
        expect(await result.current.deleteSession("session-new")).toBe(true);
      });
      expect(useAssistantStore.getState().sessions).toEqual([]);

      await act(async () => {
        retryDeferred.resolve({
          sessions: [makeSession("session-new", "idle"), makeSession("session-older", "idle")],
        });
        await retryPromise;
      });

      expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-older"]);
      expect(useAssistantStore.getState().sessionListError).toBeNull();
    });
  });
});
