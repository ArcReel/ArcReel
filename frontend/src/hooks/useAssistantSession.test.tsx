import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { AgentFailureError, API } from "@/api";
import { apiTransport } from "@/api/transport";
import { AgentDock } from "@/components/studio/agent/AgentDock";
import { AgentComposer } from "@/components/studio/agent/AgentComposer";
import { useAssistantStore } from "@/stores/assistant-store";
import type {
  AcceptedMessageResponse,
  EntriesResponse,
  PendingQuestion,
  QueuedMessage,
  SessionMeta,
  SkillInfo,
} from "@/types";
import { makeEntriesResponse, makeSession, mockIdleSession, userEntry } from "@/test/assistant-session";
import { createDeferred } from "@/test/deferred";
import { FakeSseStream } from "@/test/fakeSseStream";
import { useAssistantSession } from "./useAssistantSession";
import { openSession, setupAssistantSession } from "./assistant-session-test-utils";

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

function queuedMessage(id: string, text: string): QueuedMessage {
  return { id, content: [{ type: "text", text }], timestamp: "2026-02-01T00:00:00Z", state: "queued", revision: 0 };
}

function mockRunningSession(entries: EntriesResponse["entries"] = [], draft: EntriesResponse["draft"] = null, draft_rev = 0) {
  vi.spyOn(API, "listAssistantSessions").mockResolvedValue({
    sessions: [makeSession("session-1", "running")],
  });
  vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session: makeSession("session-1", "running") });
  vi.spyOn(API, "listAssistantEntries").mockResolvedValue(
    makeEntriesResponse({ status: "running", entries, draft, draft_rev }),
  );
}

describe("useAssistantSession", () => {
  let openStreamSpy: MockInstance<typeof API.openAssistantEntriesStream>;

  function streamOptions(index: number) {
    return openStreamSpy.mock.calls[index][0];
  }

  beforeEach(() => {
    openStreamSpy = setupAssistantSession();
    vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue({
      agent_id: null,
      model: null,
      reasoning_effort: null,
      permission_mode: "auto",
      reasoning_efforts_known: false,
      allowed_reasoning_efforts: [],
      hide_reasoning_effort: false,
      reasoning_effort_reset: false,
      reasoning_effort_reset_from: null,
    });
  });

  describe("timeline, streaming, and terminal lifecycle", () => {
    it.each([false, true])("submits only the selected source after edits (deleted=%s)", async deleted => {
      mockIdleSession();
      const { result } = await openSession();
      vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [], favorites: [] });
      const request = vi.spyOn(apiTransport, "request").mockResolvedValue({
        status: "accepted", session_id: "session-1", entry: null, queued_message: null,
      });
      const key = "demo:session-1";
      act(() => useAssistantStore.getState().setSkills(["repo", "user"].map(scope => ({
        name: "org:pack/demo", description: scope, kind: "skill", scope: "engine", skill_id: scope, path: "",
      }))));
      render(<AgentDock agent={result.current} draftKey={key} currentRef={null} onNewSession={vi.fn()} />);
      const input = screen.getByRole("combobox", { name: "Agent 输入" });
      const change = (value: string, selectionStart = value.length) =>
        fireEvent.change(input, { target: { value, selectionStart } });
      change("  🎬 /org:pack/de");
      fireEvent.click(await screen.findByText("user"));
      change("  🎬 /org:pack/demo first\nsecond");
      change("  🎬 check /org:pack/demo first\nsecond", 11);
      if (deleted) {
        change("  🎬 check first\nsecond", 11);
        change("  🎬 check /org:pack/demo first\nsecond");
      } else {
        // Pasting an identical plain-text token before the selected ref keeps the ref on the original token.
        change("  🎬 /org:pack/demo check /org:pack/demo first\nsecond", 20);
        change("  🎬 check /org:pack/demo first\nsecond", 5);
      }
      await act(async () => fireEvent.keyDown(input, { key: "Enter" }));
      const options = request.mock.calls.find(([path]) => path === "/projects/demo/assistant/sessions/send")?.[1];
      const body = JSON.parse(options?.body as string);
      expect(body.content).toBe("🎬 check /org:pack/demo first\nsecond");
      expect(body.skill_refs).toEqual(deleted ? undefined : [{ skill_id: "user", start: 9, end: 23 }]);
    });

    it("sends the episode reference and applies a generated title on the live stream", async () => {
      mockIdleSession();
      const send = vi.spyOn(API, "sendAssistantMessage").mockResolvedValue({
        status: "accepted", session_id: "session-1", entry: userEntry(0, "继续写稿"), queued_message: null,
      });
      const { result } = await openSession();
      vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [], favorites: [] });
      const key = "demo:session-1";
      useAssistantStore.getState().prefillComposerDraft(key, "继续写稿", {
        reference: { kind: "episode", episode_id: 2 },
        title: "拆分镜头",
      });
      render(<AgentDock agent={result.current} draftKey={key} currentRef={null} onNewSession={vi.fn()} />);
      await act(async () => fireEvent.keyDown(screen.getByRole("combobox", { name: "Agent 输入" }), { key: "Enter" }));
      expect(send.mock.calls[0].slice(6)).toEqual([[{ kind: "episode", episode_id: 2 }], undefined]);
      act(() => FakeSseStream.instances.at(-1)!.emit("session_title", { session_id: "session-1", title: "雨夜" }));
      expect(useAssistantStore.getState().sessions[0].title).toBe("雨夜");
    });

    it("keeps existing references and files alongside the prefilled episode chip", async () => {
      mockIdleSession();
      const { result } = await openSession();
      const send = vi.spyOn(API, "sendAssistantMessage").mockResolvedValue({
        status: "accepted", session_id: "session-1", entry: null, queued_message: null,
      });
      const key = "demo:session-1";
      const store = useAssistantStore.getState();
      const episode = { kind: "episode", episode_id: 2 } as const;
      const asset = { kind: "asset", asset_type: "scene", asset_id: "车站" } as const;
      const files = [{ attachment_id: "clip" }];
      store.setComposerReference(key, asset);
      store.prefillComposerDraft(key, "保留对白", { reference: episode });
      await act(async () => { expect(await result.current.sendMessage("保留对白", files, key)).toBe(true); });
      expect(send).toHaveBeenCalledExactlyOnceWith("demo", "保留对白", "session-1", files,
        expect.any(String), undefined, [asset, episode], undefined);
      expect(useAssistantStore.getState().composerDrafts[key]).toBeUndefined();
    });

    it("uses the preset title immediately when sending an authoring request", async () => {
      mockIdleSession();
      const { result } = await openSession();
      const request = vi.spyOn(apiTransport, "request").mockResolvedValue({
        status: "accepted", session_id: "new-id", entry: userEntry(0, "请切分"), queued_message: null,
      });
      await act(async () => {
        result.current.createNewSession();
        await result.current.sendMessage("请切分", undefined, undefined, undefined, "切分剩余原文");
      });
      const options = request.mock.calls.find(([path]) => path === "/projects/demo/assistant/sessions/send")?.[1];
      expect(JSON.parse(options?.body as string)).toMatchObject({ content: "请切分", title: "切分剩余原文" });
      expect(useAssistantStore.getState().sessions[0]).toMatchObject({ id: "new-id", title: "切分剩余原文" });
    });

    it("keeps a streamed title when an earlier list refresh returns", async () => {
      mockIdleSession();
      await openSession();
      const pending = createDeferred<{ sessions: SessionMeta[] }>();
      vi.mocked(API.listAssistantSessions).mockReturnValueOnce(pending.promise);
      act(() => useAssistantStore.getState().requestSessionResync("demo"));
      act(() => FakeSseStream.instances.at(-1)!.emit("session_title", { session_id: "session-1", title: "雨夜" }));
      await act(async () => pending.resolve({ sessions: [makeSession("session-1", "idle"), makeSession("new", "idle")] }));
      expect(useAssistantStore.getState().sessions.map(s => s.title)).toEqual(["雨夜", "new"]);
    });

    it("immediately refreshes skills after a running turn ends", async () => {
      mockRunningSession();
      await openSession();
      const skills = [{ name: "new", scope: "project" as const, description: "New", path: "" }];
      vi.mocked(API.listAssistantSkills).mockResolvedValueOnce({ skills });
      act(() => {
        FakeSseStream.instances[0].emit("status", { status: "running" });
        FakeSseStream.instances[0].emit("status", { status: "completed" });
      });
      expect(API.listAssistantSkills).toHaveBeenLastCalledWith("demo", expect.objectContaining({ fresh: true }));
      await waitFor(() => expect(useAssistantStore.getState().skills).toEqual(skills));
    });

    it("restores a cached agent snapshot while refreshing and throttles focus", async () => {
      mockIdleSession();
      const list = vi.mocked(API.listAssistantSkills).mockImplementation(async (_, options) => ({
        skills: [{ name: String(options?.agentId), scope: "engine", description: "", path: "" }],
      }));
      await openSession();
      const config = useAssistantStore.getState().sessionConfig!;
      const select = (agent_id: number) => useAssistantStore.getState().setSessionConfig({ ...config, agent_id });
      await act(async () => select(1));
      await act(async () => select(2));
      expect(useAssistantStore.getState().skills[0].name).toBe("2");
      list.mockReturnValueOnce(createDeferred<{ skills: SkillInfo[] }>().promise);
      act(() => select(1));
      expect(useAssistantStore.getState().skills[0].name).toBe("1");
      list.mockClear();
      act(() => useAssistantStore.getState().refreshSkills({ onFocus: true }));
      expect(list).not.toHaveBeenCalled();
      vi.spyOn(Date, "now").mockReturnValue(Date.now() + 11_000);
      await act(async () => useAssistantStore.getState().refreshSkills({ onFocus: true }));
      expect(list).toHaveBeenCalledWith("demo", expect.objectContaining({ agentId: 1 }));
    });

    it("loads idle session timeline from entries endpoint and opens stream after last seq", async () => {
      mockIdleSession([
        userEntry(0, "历史消息"),
        { seq: 1, type: "assistant", content: [{ type: "text", text: "回复" }], uuid: "a-1" },
      ]);

      await openSession();

      await waitFor(() => expect(useAssistantStore.getState().turns).toHaveLength(2));
      expect(useAssistantStore.getState().turns[0].content[0].text).toBe("历史消息");
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      expect(streamOptions(0)).toMatchObject({ sessionId: "session-1", after: 1 });
    });

    it("bootstraps running session history via entries endpoint and opens stream after last seq", async () => {
      mockRunningSession(
        [
          userEntry(0, "历史问题"),
          { seq: 1, type: "assistant", content: [{ type: "text", text: "历史回复" }], uuid: "a-1" },
        ],
        { message_id: "msg_live", content: [{ type: "text", text: "进行中" }], rev: 3 },
        3,
      );

      await openSession();

      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      expect(API.listAssistantEntries).toHaveBeenCalledWith("demo", "session-1", -1, expect.any(Object));
      expect(streamOptions(0)).toMatchObject({ sessionId: "session-1", after: 1 });
      expect(useAssistantStore.getState().entries.map((e) => e.seq)).toEqual([0, 1]);
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("进行中");

      // Duplicate seq <= 1 from stream is ignored; seq 2 + newer deltas are applied cleanly.
      const stream = FakeSseStream.instances[0];
      act(() => {
        stream.emit("entry", { seq: 1, type: "assistant", content: [{ type: "text", text: "重复" }], uuid: "a-1" });
        stream.emit("delta", { message_id: "msg_live", delta_type: "text_delta", block_index: 0, rev: 4, text: "…" });
        stream.emit("entry", userEntry(2, "新条目"));
      });
      await waitFor(() => expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("进行中…"));
      expect(useAssistantStore.getState().entries.map((e) => e.seq)).toEqual([0, 1, 2]);
      expect(useAssistantStore.getState().turns[1].content[0].text).toBe("历史回复");
    });

    it("streams entries in seq order, applies rev-gated draft deltas, and replaces draft on authoritative entry", async () => {
      mockRunningSession();
      await openSession();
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
      await waitFor(() => {
        expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("部分内容");
      });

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

    it("reuses open stream and resumes from last seq when closed or resumed mid-load", async () => {
      const deferredEntries = createDeferred<EntriesResponse>();
      vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [makeSession("session-1", "idle")] });
      vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session: makeSession("session-1", "idle") });
      vi.spyOn(API, "listAssistantEntries").mockReturnValue(deferredEntries.promise);

      const hook = renderHook(() => useAssistantSession("demo"));
      act(() => { void hook.result.current.switchSession("session-1"); });
      await waitFor(() => expect(API.listAssistantEntries).toHaveBeenCalled());

      act(() => useAssistantStore.getState().applySessionActivity({
        project_name: "demo",
        session_id: "session-1",
        status: "running",
        attention: null,
        resumed: true,
      }));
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

  it("未打开会话时重连也刷新侧栏，保留读取期间到达的审批", async () => {
    const s = makeSession("s", "running");
    const pending = createDeferred<{ sessions: SessionMeta[] }>();
    vi.spyOn(API, "listAssistantSessions").mockResolvedValueOnce({ sessions: [s] }).mockReturnValueOnce(pending.promise);
    await act(async () => { renderHook(() => useAssistantSession("demo")); });
    act(() => useAssistantStore.getState().requestSessionResync("demo"));
    act(() => useAssistantStore.getState().applySessionActivity({
      project_name: "demo", session_id: "s", status: "running", attention: "approval", resumed: false, title: "审批",
    }));
    await act(async () => pending.resolve({ sessions: [s, { ...makeSession("other", "running"), attention: "question" }] }));
    expect(useAssistantStore.getState().sessions[0].title).toBe("审批");
    expect(useAssistantStore.getState().sessions.map((row) => row.attention)).toEqual(["approval", "question"]);
    expect(useAssistantStore.getState().currentSessionId).toBeNull();
  });

  it("另一窗口新建会话触发的列表逆序返回时，不移除较新列表里的会话", async () => {
    const first = createDeferred<{ sessions: SessionMeta[] }>();
    const second = createDeferred<{ sessions: SessionMeta[] }>();
    const s = makeSession("s", "running");
    vi.spyOn(API, "listAssistantSessions").mockResolvedValueOnce({ sessions: [s] })
      .mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    await act(async () => { renderHook(() => useAssistantSession("demo")); });
    for (const id of ["a", "b"]) {
      act(() => useAssistantStore.getState().applySessionActivity({
        project_name: "demo", session_id: id, status: "running", attention: null, resumed: false,
      }));
    }
    await act(async () => second.resolve({ sessions: [s, makeSession("a", "idle"), makeSession("b", "idle")] }));
    await act(async () => first.resolve({ sessions: [s, makeSession("a", "idle")] }));
    expect(useAssistantStore.getState().sessions.map((row) => row.id)).toEqual(["s", "a", "b"]);
  });

  describe("queued messages", () => {
    async function openRunningWithQueue() {
      mockRunningSession();
      const hook = await openSession();
      await waitFor(() => expect(FakeSseStream.instances).toHaveLength(1));
      const stream = FakeSseStream.instances[0];
      act(() => {
        stream.emit("queue", { session_id: "session-1", messages: [queuedMessage("u-1", "第 3 镜改成黄昏")] });
      });
      return { ...hook, stream };
    }

    it("syncs queue tray snapshots, upserts, and removals, and targets the displayed revision on edit", async () => {
      const { result, stream } = await openRunningWithQueue();
      act(() => {
        stream.emit("queue_upsert", { session_id: "session-1", message: queuedMessage("u-2", "再改第 4 镜") });
      });
      expect(useAssistantStore.getState().queuedMessages.map((m) => m.id)).toEqual(["u-1", "u-2"]);

      const edit = vi.spyOn(API, "updateQueuedMessage").mockResolvedValue({ id: "u-1" });
      const original = useAssistantStore.getState().queuedMessages[0];
      const change = { text: "新稿", images: [] };
      await act(async () => { await result.current.updateQueuedMessage(original, change); });
      expect(edit).toHaveBeenCalledWith("demo", "session-1", original, change);
      act(() => {
        stream.emit("queue", { session_id: "session-1", messages: [queuedMessage("u-1", "新稿")] });
        stream.emit("queue_remove", { session_id: "session-1", id: "u-1" });
      });
      expect(useAssistantStore.getState().queuedMessages).toEqual([]);
    });
  });

  describe("sending messages and status ordering", () => {
    it("retries the edited authoring draft and migrates only unsent text to the new session", async () => {
      mockIdleSession();
      vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [], favorites: [] });
      const { result } = await openSession();
      const receipt = createDeferred<AcceptedMessageResponse>();
      const send = vi.spyOn(API, "sendAssistantMessage").mockRejectedValueOnce(new Error("offline"))
        .mockReturnValueOnce(receipt.promise).mockResolvedValue({
          status: "accepted", session_id: "created", entry: null, queued_message: null,
        });
      const store = useAssistantStore.getState();
      act(() => {
        result.current.createNewSession();
        store.prefillComposerDraft("demo:draft", "写稿", {
          reference: { kind: "episode", episode_id: 2 },
          title: "第 2 集拆分镜头",
        });
      });
      const dock = (key: string) => <AgentDock agent={result.current} draftKey={key} currentRef={null} onNewSession={vi.fn()} />;
      const panel = render(dock("demo:draft"));
      const input = screen.getByRole("combobox", { name: "Agent 输入" });
      fireEvent.change(input, { target: { value: "写稿，保留对白" } });
      await act(async () => fireEvent.keyDown(input, { key: "Enter" }));
      expect(input).toHaveValue("写稿，保留对白");
      fireEvent.click(screen.getByRole("button", { name: "发送消息" }));
      expect(send).toHaveBeenCalledTimes(2);
      expect(send.mock.calls[0]).toEqual(send.mock.calls[1]);
      expect(send).toHaveBeenLastCalledWith("demo", "写稿，保留对白", null, undefined, expect.any(String),
        undefined, [{ kind: "episode", episode_id: 2 }], "第 2 集拆分镜头");
      act(() => store.setInput("下一条"));
      await act(async () => receipt.resolve({ status: "accepted", session_id: "created", entry: null, queued_message: null }));
      panel.rerender(dock("demo:created"));
      expect(input).toHaveValue("下一条");
      expect(useAssistantStore.getState().sessions[0]).toMatchObject({ episode_id: 2, title: "第 2 集拆分镜头" });
      await act(async () => fireEvent.keyDown(input, { key: "Enter" }));
      expect(send).toHaveBeenLastCalledWith("demo", "下一条", "created", undefined, expect.any(String), undefined, [], undefined);
    });

    it("clears the preset new-session title when the draft is emptied", async () => {
      mockIdleSession();
      vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [], favorites: [] });
      const { result } = renderHook(() => useAssistantSession("demo"));
      const send = vi.spyOn(API, "sendAssistantMessage").mockResolvedValue({
        status: "accepted", session_id: "session-1", entry: null, queued_message: null,
      });
      const store = useAssistantStore.getState();
      const key = "demo:draft";
      act(() => {
        result.current.createNewSession();
        store.prefillComposerDraft(key, "草稿", {
          reference: { kind: "episode", episode_id: 1 },
          title: "拆分镜头",
        });
      });
      store.setComposerDraft(key, "  \n");
      store.removeComposerReference(key, { kind: "episode", episode_id: 1 });
      store.setComposerDraft(key, "普通消息");
      expect(useAssistantStore.getState().composerDrafts[key].title).toBeUndefined();
      render(<AgentDock agent={result.current} draftKey={key} currentRef={null} onNewSession={vi.fn()} />);
      const input = screen.getByRole("combobox", { name: "Agent 输入" });
      expect(input).toHaveValue("普通消息");
      await act(async () => fireEvent.keyDown(input, { key: "Enter" }));
      expect(send.mock.calls[0].slice(6)).toEqual([[], undefined]);
    });

    it.each([
      ["demo:session-1", true, "", ""],
      ["demo:session-1", true, "后来追加", "后来追加"],
      ["demo:session-1", false, "后来追加", "原稿\n后来追加"],
      ["demo:draft", true, "后来追加", "后来追加"],
    ] as const)("发送期间重开 %s，接纳=%s，追加=%s", async (key, accepted, extra, expected) => {
      mockIdleSession();
      vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [], favorites: [] });
      const pending = createDeferred<AcceptedMessageResponse>();
      vi.spyOn(API, "sendAssistantMessage").mockReturnValue(pending.promise);
      const { result } = await openSession();
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));
      if (key === "demo:draft") act(() => result.current.createNewSession());
      const conversation = (draftKey: string) => (
        <AgentComposer
          draftKey={draftKey} currentRef={{ kind: "episode", episode_id: 1 }}
          disabled={false} running={false} sending={false} placeholder=""
          onSend={(text, images) => result.current.sendMessage(text, images, draftKey)}
          onQueueAction={result.current.updateQueuedMessage}
          onInterrupt={() => { void result.current.interrupt(); }}
          onSwitchConfig={result.current.updateSessionConfig}
        />
      );
      const first = render(conversation(key));
      const input = () => screen.getByRole("combobox", { name: "Agent 输入" });
      fireEvent.change(input(), { target: { value: "原稿" } });
      const reference = { kind: "episode", episode_id: 1 } as const;
      act(() => useAssistantStore.getState().setComposerReference(key, reference));
      fireEvent.keyDown(input(), { key: "Enter" });
      first.unmount();
      const panel = render(conversation(key));
      if (extra) act(() => useAssistantStore.getState().setInput(extra));
      const id = key === "demo:draft" ? "session-2" : "session-1";
      await act(async () => {
        if (accepted) pending.resolve({ session_id: id, status: "accepted", entry: null, queued_message: null });
        else pending.reject(new Error("offline"));
      });
      expect(useAssistantStore.getState().currentSessionId).toBe(id);
      panel.rerender(conversation(`demo:${id}`));
      expect(input()).toHaveValue(expected);
      expect(useAssistantStore.getState().composerDrafts[`demo:${id}`]?.references).toEqual(expected ? (accepted ? [] : [reference]) : undefined);
      expect(useAssistantStore.getState().composerDrafts["demo:draft"]).toBeUndefined();
    });

    it.each([
      ["codex", "/compact", true],
      ["codex", "/compact 保留分镜表", false],
      ["claude_code", "/compact 保留分镜表", true],
      ["pi", "/compact 保留分镜表", true],
      ["acp", "/compact 保留分镜表", true],
    ] as const)("%s routes references for %s", async (engine_kind, prompt, keep) => {
      mockIdleSession();
      const send = vi.spyOn(API, "sendAssistantMessage").mockResolvedValue({
        session_id: "session-1", status: "accepted", entry: null, queued_message: null,
      });
      const { result } = await openSession();
      const key = "demo:session-1";
      const ref = { kind: "episode", episode_id: 1 } as const;
      await act(async () => {
        useAssistantStore.getState().setComposerReference(key, ref);
        const state = useAssistantStore.getState();
        state.setSessionConfig({ ...state.sessionConfig!, engine_kind });
        await result.current.sendMessage(prompt, undefined, key);
      });
      expect(send.mock.calls[0][6]).toEqual(keep ? [] : [ref]);
      expect(useAssistantStore.getState().composerDrafts[key]?.references ?? []).toEqual(keep ? [ref] : []);
    });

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

      const { result } = await openSession();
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

    it("retires a retry key accepted after switching away from its session", async () => {
      mockIdleSession();
      const retry = createDeferred<AcceptedMessageResponse>();
      const accepted = { session_id: "session-1", status: "accepted", entry: null, queued_message: null } as const;
      const send = vi.spyOn(API, "sendAssistantMessage")
        .mockRejectedValueOnce(new Error("offline"))
        .mockReturnValueOnce(retry.promise)
        .mockResolvedValue(accepted);
      const { result } = await openSession();
      await act(async () => {
        expect(await result.current.sendMessage("hello")).toBe(false);
        const pending = result.current.sendMessage("hello");
        result.current.createNewSession();
        retry.resolve(accepted);
        expect(await pending).toBe(false);
        await result.current.switchSession("session-1");
        expect(await result.current.sendMessage("hello")).toBe(true);
      });
      expect(send.mock.calls[1][4]).toBe(send.mock.calls[0][4]);
      expect(send.mock.calls[2][4]).not.toBe(send.mock.calls[1][4]);
    });

    it("keeps the new draft's retry key when an older session send is accepted", async () => {
      mockIdleSession();
      const older = createDeferred<AcceptedMessageResponse>();
      const send = vi.spyOn(API, "sendAssistantMessage")
        .mockReturnValueOnce(older.promise)
        .mockRejectedValue(new Error("offline"));
      const { result } = await openSession();
      await act(async () => {
        const pending = result.current.sendMessage("older");
        result.current.createNewSession();
        expect(await result.current.sendMessage("draft")).toBe(false);
        older.resolve({ session_id: "session-1", status: "accepted", entry: null, queued_message: null });
        expect(await pending).toBe(false);
        expect(await result.current.sendMessage("draft")).toBe(false);
      });
      expect(send.mock.calls[2][4]).toBe(send.mock.calls[1][4]);
    });

    it("preserves terminal status arriving before send response and locks concurrent sends while in flight", async () => {
      mockIdleSession();
      const deferred = createDeferred<AcceptedMessageResponse>();
      const sendSpy = vi.spyOn(API, "sendAssistantMessage").mockReturnValue(deferred.promise);

      const { result } = await openSession();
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
      const { result } = await openSession();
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
  });

  describe("questions", () => {
    it("preserves the next question and its pending answer across a delayed previous receipt", async () => {
      mockIdleSession();
      const first = createDeferred<Awaited<ReturnType<typeof API.answerAssistantQuestion>>>();
      const second = createDeferred<Awaited<ReturnType<typeof API.answerAssistantQuestion>>>();
      vi.spyOn(API, "answerAssistantQuestion").mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
      const { result } = await openSession();
      const stream = FakeSseStream.instances[0];
      act(() => stream.emit("question", makePendingQuestion("q-1")));
      const oldAnswer = result.current.answerQuestion("q-1", {});
      act(() => stream.emit("question", makePendingQuestion("q-2")));
      const currentAnswer = result.current.answerQuestion("q-2", {});
      first.resolve({ success: true });
      await oldAnswer;
      expect(useAssistantStore.getState().pendingQuestion?.question_id).toBe("q-2");
      expect(useAssistantStore.getState().answeringQuestion).toBe(true);
      second.resolve({ success: true });
      await currentAnswer;
      expect(useAssistantStore.getState().pendingQuestion).toBeNull();
      expect(useAssistantStore.getState().answeringQuestion).toBe(false);
    });

    it("receives question events, submits answers, surfaces failure, and ignores stale answer completions", async () => {
      mockIdleSession();
      const answerSpy = vi
        .spyOn(API, "answerAssistantQuestion")
        .mockRejectedValueOnce(new Error("回答失败"))
        .mockResolvedValueOnce({ success: true });

      const { result } = await openSession();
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
    it("keeps the refreshed skill list when the initial request finishes after a settings change", async () => {
      const pending = createDeferred<{ skills: SkillInfo[] }>();
      vi.spyOn(API, "listAssistantSkills").mockReturnValueOnce(pending.promise).mockResolvedValue({
        skills: [{ name: "dialogue", description: "Style", scope: "global", path: "dialogue/SKILL.md" }],
      });
      renderHook(() => useAssistantSession("demo"));
      act(() => useAssistantStore.setState(state => ({ skillsRevision: state.skillsRevision + 1 })));
      await waitFor(() => expect(useAssistantStore.getState().skills[0]?.name).toBe("dialogue"));
      await act(async () => {
        pending.resolve({ skills: [] });
        await pending.promise;
      });
      expect(useAssistantStore.getState().skills.map(skill => skill.name)).toEqual(["dialogue"]);
    });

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
      vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_p, id) =>
        makeEntriesResponse({ session_id: id, status: "running", entries: [] }),
      );

      const { rerender, result } = renderHook(({ projectName }) => useAssistantSession(projectName), {
        initialProps: { projectName: "project-a" as string | null },
      });

      rerender({ projectName: "project-b" });
      await act(async () => { await result.current.switchSession("session-b"); });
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

      const delayed = createDeferred<Awaited<ReturnType<typeof API.getAssistantSession>>>();
      vi.mocked(API.getAssistantSession).mockReturnValueOnce(delayed.promise);
      const switching = result.current.switchSession("session-c");
      await waitFor(() => expect(useAssistantStore.getState().messagesLoading).toBe(true));
      rerender({ projectName: null });
      expect(useAssistantStore.getState().messagesLoading).toBe(false);
      delayed.resolve({ session: makeSession("session-c", "running") });
      await switching;
      expect(FakeSseStream.instances).toHaveLength(1);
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

      const { result } = await openSession();
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

      await act(async () => {
        expect(await result.current.switchSession("session-2")).toBe(false);
      });
      expect(useAssistantStore.getState().error).toBe("会话内容加载失败，请重新选择该会话重试");

      await act(async () => {
        expect(await result.current.switchSession("session-2")).toBe(true);
      });
      expect(useAssistantStore.getState().turns).toHaveLength(1);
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

      const { result } = await openSession();
      await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

      await act(async () => {
        expect(await result.current.rewriteMessage("u-0", "改写后")).toBe(false);
      });
      expect(useAssistantStore.getState().currentSessionId).toBe("session-1");
      expect(useAssistantStore.getState().error).toBe("改写被拒绝");

      await act(async () => {
        expect(await result.current.rewriteMessage("u-0", "改写后")).toBe(true);
      });
      expect(rewriteSpy.mock.calls[0][5]).toMatch(/\S/);
      expect(rewriteSpy.mock.calls[1][5]).toBe(rewriteSpy.mock.calls[0][5]);
      expect(useAssistantStore.getState().currentSessionId).toBe("session-2");
      expect(useAssistantStore.getState().sessions.map((s) => s.id)).toEqual(["session-2", "session-1", "session-3"]);
      expect(useAssistantStore.getState().sessions[1].archived_readonly).toBe(true);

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
  });

  describe("session configuration and draft defaults", () => {

    it("keeps newer SSE session_config over a stale PATCH response and accepts a newer epoch", async () => {
      mockIdleSession();
      const response = createDeferred<Awaited<ReturnType<typeof API.updateAssistantSessionConfig>>>();
      vi.spyOn(API, "updateAssistantSessionConfig").mockReturnValue(response.promise);

      const { result } = await openSession();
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
