import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAssistantStore } from "@/stores/assistant-store";
import type { EntriesResponse, SessionMeta, TimelineEntry } from "@/types";
import { createDeferred } from "@/test/deferred";
import { FakeSseStream } from "@/test/fakeSseStream";
import { useAssistantSession } from "./useAssistantSession";

async function openSession() {
  const hook = renderHook(() => useAssistantSession("demo"));
  await act(async () => { await hook.result.current.switchSession("session-1"); });
  return hook;
}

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

function mockIdleSession() {
  vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [makeSession("session-1", "idle")] });
  vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session: makeSession("session-1", "idle") });
  vi.spyOn(API, "listAssistantEntries").mockResolvedValue(makeEntriesResponse());
}

describe("useAssistantSession summary branch", () => {
  beforeEach(() => {
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);
    FakeSseStream.reset();
    localStorage.clear();
    vi.restoreAllMocks();
    vi.spyOn(API, "openAssistantEntriesStream").mockImplementation((options) => new FakeSseStream(options.onEvent));
    vi.spyOn(API, "listAssistantSkills").mockResolvedValue({ skills: [] });
  });

  it("reuses a summary branch key for retries of an unfinished attempt and mints a fresh key after completion", async () => {
    mockIdleSession();
    const branch = vi.spyOn(API, "branchAssistantSessionFromSummary").mockRejectedValue(new Error("network offline"));
    const { result } = await openSession();
    await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

    await act(async () => {
      await result.current.branchFromSummary("first");
      await result.current.branchFromSummary("first");
      await result.current.branchFromSummary("second");
    });

    branch.mockResolvedValueOnce({
      status: "accepted",
      branch_mode: "summary",
      session_id: "branch",
      origin_session_id: "session-1",
      entry: userEntry(0, "摘要"),
      queued_message: null,
    });
    vi.mocked(API.getAssistantSession).mockImplementation(async (_, id) => ({ session: makeSession(id, "idle") }));

    await act(async () => {
      expect(await result.current.branchFromSummary("second")).toBe(true);
      await result.current.switchSession("session-1");
      await result.current.branchFromSummary("second");
    });

    const keys = branch.mock.calls.map((call) => call[5]);
    expect(keys).toHaveLength(5);
    expect(keys[0]).toEqual(expect.any(String));
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[0]);
    expect(keys[3]).toBe(keys[2]);
    expect(keys[4]).not.toBe(keys[3]);
  });

  it.each(["accepted", "lost"])("refreshes the list after a stale summary branch response (%s)", async (response) => {
    const original = [makeSession("session-1", "idle"), makeSession("session-3", "idle")];
    const list = vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: original });
    vi.spyOn(API, "getAssistantSession").mockImplementation(async (_, id) => ({ session: makeSession(id, "idle") }));
    vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_, id) => makeEntriesResponse({ session_id: id }));
    const deferred = createDeferred<Awaited<ReturnType<typeof API.branchAssistantSessionFromSummary>>>();
    vi.spyOn(API, "branchAssistantSessionFromSummary").mockReturnValue(deferred.promise);

    const { result } = await openSession();
    await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

    let pending!: Promise<boolean>;
    act(() => {
      pending = result.current.branchFromSummary();
    });
    await act(async () => {
      await result.current.switchSession("session-3");
    });

    const sessions = [makeSession("branch", "running"), ...original];
    list.mockResolvedValue({ sessions });
    await act(async () => {
      if (response === "accepted") {
        deferred.resolve({
          status: "accepted",
          branch_mode: "summary",
          session_id: "branch",
          origin_session_id: "session-1",
          entry: userEntry(0, "摘要"),
          queued_message: null,
        });
      } else {
        deferred.reject(new Error("response lost"));
      }
      expect(await pending).toBe(false);
    });
    expect(useAssistantStore.getState().currentSessionId).toBe("session-3");
    expect(useAssistantStore.getState().sessions).toEqual(sessions);
  });

  it("keeps unfinished summary branch client keys isolated per origin session even for identical prompts", async () => {
    const sessions = [makeSession("session-1", "idle"), makeSession("session-2", "idle")];
    vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions });
    vi.spyOn(API, "getAssistantSession").mockImplementation(async (_, id) => ({ session: makeSession(id, "idle") }));
    vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_, id) => makeEntriesResponse({ session_id: id }));
    const branch = vi.spyOn(API, "branchAssistantSessionFromSummary").mockRejectedValue(new Error("network offline"));
    const { result } = await openSession();
    await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

    await act(async () => {
      await result.current.branchFromSummary("same-retry-prompt");
      await result.current.switchSession("session-2");
      await result.current.branchFromSummary("same-retry-prompt");
      await result.current.switchSession("session-1");
      await result.current.branchFromSummary("same-retry-prompt");
    });

    const keys = branch.mock.calls.map((call) => call[5]);
    expect(keys).toHaveLength(3);
    expect(keys[0]).toEqual(expect.any(String));
    expect(keys[1]).not.toBe(keys[0]);
    expect(keys[2]).toBe(keys[0]);
  });

  it("preserves a newer retry attempt key when an earlier stale branch request resolves", async () => {
    const sessions = [makeSession("session-1", "idle"), makeSession("session-2", "idle")];
    vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions });
    vi.spyOn(API, "getAssistantSession").mockImplementation(async (_, id) => ({ session: makeSession(id, "idle") }));
    vi.spyOn(API, "listAssistantEntries").mockImplementation(async (_, id) => makeEntriesResponse({ session_id: id }));
    const firstDeferred = createDeferred<Awaited<ReturnType<typeof API.branchAssistantSessionFromSummary>>>();
    const secondDeferred = createDeferred<Awaited<ReturnType<typeof API.branchAssistantSessionFromSummary>>>();
    const branch = vi
      .spyOn(API, "branchAssistantSessionFromSummary")
      .mockReturnValueOnce(firstDeferred.promise)
      .mockReturnValueOnce(secondDeferred.promise)
      .mockRejectedValueOnce(new Error("third attempt"));
    const { result } = await openSession();
    await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

    let firstReq!: Promise<boolean>;
    act(() => {
      firstReq = result.current.branchFromSummary("same-prompt");
    });
    await act(async () => {
      await result.current.switchSession("session-2");
      await result.current.switchSession("session-1");
    });
    let secondReq!: Promise<boolean>;
    act(() => {
      secondReq = result.current.branchFromSummary("same-prompt");
    });

    await act(async () => {
      firstDeferred.resolve({
        status: "accepted",
        branch_mode: "summary",
        session_id: "branch-1",
        origin_session_id: "session-1",
        entry: userEntry(0, "摘要"),
        queued_message: null,
      });
      await firstReq;
    });
    await act(async () => {
      secondDeferred.reject(new Error("network lost"));
      await secondReq;
    });
    await act(async () => {
      await result.current.branchFromSummary("same-prompt");
    });

    const keys = branch.mock.calls.map((call) => call[5]);
    expect(keys).toHaveLength(3);
    expect(keys[0]).toEqual(expect.any(String));
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).toBe(keys[0]);
  });

  it("serializes client_key in the fetch body and reuses it across retries", async () => {
    mockIdleSession();
    const sentBodies: Array<Record<string, unknown>> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
      sentBodies.push(JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>);
      throw new TypeError("Failed to fetch");
    });
    const { result } = await openSession();
    await waitFor(() => expect(useAssistantStore.getState().currentSessionId).toBe("session-1"));

    await act(async () => {
      await result.current.branchFromSummary("retry-body");
      await result.current.branchFromSummary("retry-body");
    });

    expect(sentBodies).toHaveLength(2);
    expect(typeof sentBodies[0].client_key).toBe("string");
    expect(String(sentBodies[0].client_key).length).toBeGreaterThan(0);
    expect(sentBodies[1].client_key).toBe(sentBodies[0].client_key);
  });
});
