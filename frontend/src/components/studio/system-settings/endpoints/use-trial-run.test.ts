import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createDeferred } from "@/test/deferred";
import type { TrialRunInfo } from "@/types";

import { useTrialRun } from "./use-trial-run";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const RUNNING: TrialRunInfo = {
  id: "run-1",
  status: "running",
  provider: "example.test",
  model: "video-1",
  media_type: "video",
  created_at: 1,
  finished_at: null,
  api_call_id: null,
  provider_job_id: null,
  stages: {},
  request: null,
  submit_response: null,
  result_response: null,
  poll_responses: [],
  extractions: {},
  video_url: null,
  duration_seconds: null,
  error: null,
  error_code: null,
  error_action: null,
  has_artifact: false,
};

const SUCCEEDED: TrialRunInfo = { ...RUNNING, status: "succeeded", finished_at: 2, api_call_id: 7 };

type Route = "create" | "read" | "cancel";
type Reply = TrialRunInfo | number | (() => Promise<Response>);

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function requestUrl(input: RequestInfo | URL): string {
  return typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
}

function stubTrialRunServer(replies: Partial<Record<Route, Reply[]>>) {
  const queues: Record<Route, Reply[]> = { create: [RUNNING], read: [], cancel: [], ...replies };
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = requestUrl(input);
    const route: Route = url.endsWith("/cancel") ? "cancel" : init?.method === "POST" ? "create" : "read";
    const queue = queues[route];
    const reply = queue.length > 1 ? queue.shift() : queue[0];
    if (reply === undefined) throw new Error(`unexpected ${route} request: ${url}`);
    if (typeof reply === "function") return reply();
    if (typeof reply === "number") {
      return Promise.resolve(json({ detail: reply === 404 ? "not found" : "network down" }, reply));
    }
    return Promise.resolve(json(reply));
  });
  vi.stubGlobal("fetch", fetchMock);
  return {
    replies: queues,
    requested: (route: Route) =>
      fetchMock.mock.calls.filter(([input, init]) => {
        const url = requestUrl(input);
        if (route === "cancel") return url.endsWith("/cancel");
        return !url.endsWith("/cancel") && (route === "create") === (init?.method === "POST");
      }).map(([input]) => requestUrl(input)),
  };
}

async function startedTrial(replies: Partial<Record<Route, Reply[]>>) {
  const server = stubTrialRunServer(replies);
  const hook = renderHook(() => useTrialRun());
  await act(() => hook.result.current.start({ parameters: {} as never }));
  return { ...hook, server };
}

describe("useTrialRun cancel", () => {
  it("shows the kept result when the cancel arrives after the provider already returned", async () => {
    const { result, server } = await startedTrial({ cancel: [404], read: [SUCCEEDED] });

    await act(() => result.current.cancel());

    expect(server.requested("read")).toEqual(["/api/v1/custom-endpoints/trial-runs/run-1"]);
    expect(result.current.run).toEqual(SUCCEEDED);
    expect(result.current.finished).toBe(true);
    expect(result.current.cancelled).toBe(false);
    expect(result.current.error).toBeNull();
  });

  it("resumes polling after a stopped poll reads a nonterminal run on late cancel", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const networkDown = () => Promise.reject(new TypeError("network down"));
    const { result, server } = await startedTrial({ read: [networkDown] });
    for (let attempt = 0; attempt < 5; attempt += 1) {
      await act(() => vi.advanceTimersByTimeAsync(2000));
    }
    expect(result.current.pollStopped).toBe(true);
    server.replies.cancel.push(404);
    server.replies.read.splice(0, 1, RUNNING, SUCCEEDED);

    await act(() => result.current.cancel());
    expect(result.current.pollStopped).toBe(false);
    await act(() => vi.advanceTimersByTimeAsync(2000));

    expect(result.current.run).toEqual(SUCCEEDED);
    expect(result.current.finished).toBe(true);
    expect(result.current.cancelled).toBe(false);
  });

  it("clears the trial as cancelled when the run is gone on read-back too", async () => {
    const { result } = await startedTrial({ cancel: [404], read: [404] });

    await act(() => result.current.cancel());

    expect(result.current.run).toBeNull();
    expect(result.current.cancelled).toBe(true);
    expect(result.current.error).toBeNull();
  });

  it("clears the trial as cancelled without reading back when the cancel succeeds", async () => {
    const { result, server } = await startedTrial({ cancel: [() => Promise.resolve(new Response(null, { status: 204 }))] });

    await act(() => result.current.cancel());

    expect(server.requested("read")).toEqual([]);
    expect(result.current.run).toBeNull();
    expect(result.current.cancelled).toBe(true);
  });

  it("keeps the run and reports the error when the read-back fails for another reason", async () => {
    const { result } = await startedTrial({ cancel: [404], read: [503] });

    await act(() => result.current.cancel());

    expect(result.current.run).toEqual(RUNNING);
    expect(result.current.cancelled).toBe(false);
    expect(result.current.error).toBe("network down");
  });

  it("does not read back a late 404 cancellation after starting a new run", async () => {
    const reply = createDeferred<Response>();
    const next = { ...RUNNING, id: "run-2" };
    const { result, server } = await startedTrial({ create: [RUNNING, next], cancel: [() => reply.promise] });

    const cancelling = result.current.cancel();
    await act(() => result.current.start({ parameters: {} as never }));
    await act(async () => {
      reply.resolve(json({ detail: "not found" }, 404));
      await cancelling;
    });

    expect(server.requested("read")).toEqual([]);
    expect(result.current.run).toEqual(next);
    expect(result.current.cancelled).toBe(false);
  });

  it.each([
    ["the kept result", 200],
    ["not found", 404],
    ["a server error", 503],
  ] as const)("leaves a newly started run alone when the old cancel reads back %s", async (_, status) => {
    const reading = createDeferred<void>();
    const reply = createDeferred<Response>();
    const next = { ...RUNNING, id: "run-2" };
    const { result } = await startedTrial({
      create: [RUNNING, next],
      cancel: [404],
      read: [() => {
        reading.resolve();
        return reply.promise;
      }],
    });

    const cancelling = result.current.cancel();
    await reading.promise;
    await act(() => result.current.start({ parameters: {} as never }));
    await act(async () => {
      reply.resolve(json(status === 200 ? SUCCEEDED : { detail: "read failed" }, status));
      await cancelling;
    });

    expect(result.current.run).toEqual(next);
    expect(result.current.cancelled).toBe(false);
    expect(result.current.error).toBeNull();
  });
});
