import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { flushStream, stubSseFetch } from "@/test/fakeSseFetch";
import { openSseStream, SseStreamError, type SseMessage } from "./sse-stream";

describe("openSseStream", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(Math, "random").mockReturnValue(0.5);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    Reflect.deleteProperty(document, "visibilityState");
  });

  /** 覆盖 jsdom 的只读 `document.visibilityState`；afterEach 删除自有属性即还原。 */
  const setVisibility = (state: DocumentVisibilityState) => {
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  };

  it("connects with the supplied headers and dispatches parsed events", async () => {
    const fake = stubSseFetch();
    const messages: SseMessage[] = [];
    const onOpen = vi.fn();
    const handle = openSseStream({
      url: "/api/v1/stream",
      headers: () => ({ Authorization: "Bearer jwt-1" }),
      onMessage: (message) => messages.push(message),
      onOpen,
    });
    await flushStream();

    expect(fake.connections).toHaveLength(1);
    expect(fake.latest.url).toBe("/api/v1/stream");
    expect(fake.latest.headers.get("Authorization")).toBe("Bearer jwt-1");
    expect(fake.latest.headers.get("Accept")).toBe("text/event-stream");
    expect(fake.latest.headers.has("Last-Event-ID")).toBe(false);
    expect(onOpen).toHaveBeenCalledTimes(1);

    fake.latest.emit("entry", { seq: 0 }, "0");
    fake.latest.write("data: {\"plain\":true}\n\n");
    await flushStream();

    expect(messages).toEqual([
      { event: "entry", data: '{"seq":0}', id: "0" },
      { event: "message", data: '{"plain":true}', id: undefined },
    ]);
    expect(handle.lastEventId).toBe("0");
    handle.close();
  });

  it("reconnects after the server closes the stream, carrying Last-Event-ID", async () => {
    const fake = stubSseFetch();
    const onError = vi.fn();
    const onOpen = vi.fn();
    const handle = openSseStream({
      url: "/api/v1/stream",
      headers: () => ({ Authorization: "Bearer jwt-1" }),
      onMessage: () => {},
      onOpen,
      onError,
    });
    await flushStream();
    fake.latest.emit("entry", { seq: 3 }, "3");
    fake.latest.end();
    await flushStream();

    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError.mock.calls[0][0]).toBeInstanceOf(SseStreamError);
    expect((onError.mock.calls[0][0] as SseStreamError).retryable).toBe(true);
    expect(fake.connections).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(999);
    expect(fake.connections).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    await flushStream();

    expect(fake.connections).toHaveLength(2);
    expect(fake.latest.headers.get("Last-Event-ID")).toBe("3");
    expect(fake.latest.headers.get("Authorization")).toBe("Bearer jwt-1");
    expect(onOpen).toHaveBeenCalledTimes(2);
    expect(handle.closed).toBe(false);
    handle.close();
  });

  it("tracks id-only blocks and drops Last-Event-ID after an empty id field", async () => {
    const fake = stubSseFetch();
    const messages: SseMessage[] = [];
    const handle = openSseStream({
      url: "/api/v1/stream",
      headers: () => ({}),
      onMessage: (message) => messages.push(message),
    });
    await flushStream();

    fake.latest.emit("entry", { seq: 3 }, "3");
    fake.latest.write("id: 7\n\n");
    await flushStream();
    expect(messages).toHaveLength(1);
    expect(handle.lastEventId).toBe("7");

    fake.latest.write("id:\n\n");
    fake.latest.end();
    await flushStream();
    expect(handle.lastEventId).toBeNull();

    await vi.advanceTimersByTimeAsync(1000);
    await flushStream();
    expect(fake.connections).toHaveLength(2);
    expect(fake.latest.headers.has("Last-Event-ID")).toBe(false);
    handle.close();
  });

  it("backs off exponentially across consecutive failures and resets only after an event arrives", async () => {
    const fake = stubSseFetch((index) => (index < 3 ? 503 : 200));
    const messages: SseMessage[] = [];
    const handle = openSseStream({ url: "/api/v1/stream", onMessage: (message) => messages.push(message) });
    await flushStream();
    expect(fake.connections).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(1000);
    await flushStream();
    expect(fake.connections).toHaveLength(2);

    await vi.advanceTimersByTimeAsync(1999);
    await flushStream();
    expect(fake.connections).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);
    await flushStream();
    expect(fake.connections).toHaveLength(3);

    await vi.advanceTimersByTimeAsync(4000);
    await flushStream();
    expect(fake.connections).toHaveLength(4);

    fake.latest.end();
    await flushStream();
    await vi.advanceTimersByTimeAsync(7999);
    await flushStream();
    expect(fake.connections).toHaveLength(4);
    await vi.advanceTimersByTimeAsync(1);
    await flushStream();
    expect(fake.connections).toHaveLength(5);

    fake.latest.emit("entry", { seq: 1 }, "1");
    await flushStream();
    expect(messages).toHaveLength(1);
    fake.latest.end();
    await flushStream();
    await vi.advanceTimersByTimeAsync(1000);
    await flushStream();
    expect(fake.connections).toHaveLength(6);
    handle.close();
  });

  it("honours the server retry field for the next reconnect delay", async () => {
    const fake = stubSseFetch();
    const handle = openSseStream({ url: "/api/v1/stream", onMessage: () => {} });
    await flushStream();
    fake.latest.write("retry: 250\n\n");
    fake.latest.end();
    await flushStream();

    await vi.advanceTimersByTimeAsync(250);
    await flushStream();
    expect(fake.connections).toHaveLength(2);
    handle.close();
  });

  it("stops permanently when the server rejects the request, releasing the visibility listener", async () => {
    const fake = stubSseFetch(401);
    const onError = vi.fn();
    const addListener = vi.spyOn(document, "addEventListener");
    const removeListener = vi.spyOn(document, "removeEventListener");
    const handle = openSseStream({ url: "/api/v1/stream", onMessage: () => {}, onError });
    await flushStream();

    expect(onError).toHaveBeenCalledTimes(1);
    const error = onError.mock.calls[0][0] as SseStreamError;
    expect(error.status).toBe(401);
    expect(error.retryable).toBe(false);
    expect(handle.closed).toBe(true);

    const registered = addListener.mock.calls.find(([type]) => type === "visibilitychange");
    expect(registered).toBeDefined();
    expect(removeListener).toHaveBeenCalledWith("visibilitychange", registered![1]);

    await vi.advanceTimersByTimeAsync(60_000);
    expect(fake.connections).toHaveLength(1);
  });

  it("reports rejections, interruptions and server closes in the current language", async () => {
    await i18n.changeLanguage("en");
    try {
      const rejected = vi.fn();
      stubSseFetch(403);
      openSseStream({ url: "/api/v1/stream", onMessage: () => {}, onError: rejected });
      await flushStream();
      expect((rejected.mock.calls[0][0] as SseStreamError).message).toBe("Event stream rejected: HTTP 403");

      const fake = stubSseFetch();
      const failures = vi.fn();
      const handle = openSseStream({ url: "/api/v1/stream", onMessage: () => {}, onError: failures });
      await flushStream();
      fake.latest.fail();
      await flushStream();
      expect((failures.mock.calls[0][0] as SseStreamError).message).toBe("Event stream interrupted");
      await vi.advanceTimersByTimeAsync(1000);
      await flushStream();
      fake.latest.end();
      await flushStream();
      expect((failures.mock.calls[1][0] as SseStreamError).message).toBe("Event stream ended");
      handle.close();
    } finally {
      await i18n.changeLanguage("zh");
    }
  });

  it("retries after a transport failure", async () => {
    const fake = stubSseFetch();
    const onError = vi.fn();
    const handle = openSseStream({ url: "/api/v1/stream", onMessage: () => {}, onError });
    await flushStream();
    fake.latest.fail();
    await flushStream();

    expect(onError).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1000);
    await flushStream();
    expect(fake.connections).toHaveLength(2);
    handle.close();
  });

  it("close aborts the in-flight connection and cancels a pending reconnect", async () => {
    const fake = stubSseFetch();
    const onError = vi.fn();
    const handle = openSseStream({ url: "/api/v1/stream", onMessage: () => {}, onError });
    await flushStream();

    handle.close();
    expect(handle.closed).toBe(true);
    expect(fake.latest.aborted).toBe(true);
    await flushStream();
    expect(onError).not.toHaveBeenCalled();

    fake.latest.end();
    await flushStream();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(fake.connections).toHaveLength(1);
    expect(onError).not.toHaveBeenCalled();
  });

  it("reconnects immediately and resets the backoff when the page becomes visible mid-wait", async () => {
    const fake = stubSseFetch(503);
    const handle = openSseStream({ url: "/api/v1/stream", onMessage: () => {} });
    await flushStream();
    expect(fake.connections).toHaveLength(1);

    for (const delay of [1000, 2000, 4000, 8000, 16_000]) {
      await vi.advanceTimersByTimeAsync(delay);
      await flushStream();
    }
    expect(fake.connections).toHaveLength(6);

    await vi.advanceTimersByTimeAsync(29_000);
    await flushStream();
    expect(fake.connections).toHaveLength(6);

    setVisibility("visible");
    document.dispatchEvent(new Event("visibilitychange"));
    await flushStream();
    expect(fake.connections).toHaveLength(7);

    await vi.advanceTimersByTimeAsync(1000);
    await flushStream();
    expect(fake.connections).toHaveLength(8);
    handle.close();
  });

  it("ignores visibilitychange while hidden, while connected, and after close", async () => {
    const fake = stubSseFetch((index) => (index === 0 ? 200 : 503));
    const handle = openSseStream({ url: "/api/v1/stream", onMessage: () => {} });
    await flushStream();
    expect(fake.connections).toHaveLength(1);

    setVisibility("visible");
    document.dispatchEvent(new Event("visibilitychange"));
    await flushStream();
    expect(fake.connections).toHaveLength(1);

    fake.latest.end();
    await flushStream();

    setVisibility("hidden");
    document.dispatchEvent(new Event("visibilitychange"));
    await flushStream();
    expect(fake.connections).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(1000);
    await flushStream();
    expect(fake.connections).toHaveLength(2);

    handle.close();
    setVisibility("visible");
    document.dispatchEvent(new Event("visibilitychange"));
    await flushStream();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(fake.connections).toHaveLength(2);
  });

  it("closing from inside a message handler stops parsing and reconnecting", async () => {
    const fake = stubSseFetch();
    const received: string[] = [];
    const handle = openSseStream({
      url: "/api/v1/stream",
      onMessage: (message) => {
        received.push(message.event);
        if (message.event === "status") handle.close();
      },
    });
    await flushStream();
    fake.latest.write("id: 7\nevent: status\ndata: completed\n\nid: 8\nevent: entry\ndata: 8\n\n");
    fake.latest.emit("entry", { seq: 9 }, "9");
    fake.latest.end();
    await flushStream();
    await vi.advanceTimersByTimeAsync(60_000);

    expect(received).toEqual(["status"]);
    expect(handle.lastEventId).toBe("7");
    expect(fake.connections).toHaveLength(1);
  });

  it("applies ±25% random jitter to retry backoff delays", async () => {
    const randomSpy = vi.spyOn(Math, "random");

    // Lower bound: random = 0 => 0.75 * 1000 = 750ms
    randomSpy.mockReturnValue(0);
    const fakeLow = stubSseFetch();
    const lowHandle = openSseStream({ url: "/api/v1/stream-low", onMessage: () => {} });
    await flushStream();
    fakeLow.latest.end();
    await flushStream();

    await vi.advanceTimersByTimeAsync(749);
    expect(fakeLow.connections).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    await flushStream();
    expect(fakeLow.connections).toHaveLength(2);
    lowHandle.close();

    // Upper bound: random = 1 (exclusive, 0.9999) => ~1.25 * 1000 = 1250ms
    randomSpy.mockReturnValue(0.9999);
    const fakeHigh = stubSseFetch();
    const highHandle = openSseStream({ url: "/api/v1/stream-high", onMessage: () => {} });
    await flushStream();
    fakeHigh.latest.end();
    await flushStream();

    await vi.advanceTimersByTimeAsync(1249);
    expect(fakeHigh.connections).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    await flushStream();
    expect(fakeHigh.connections).toHaveLength(2);
    highHandle.close();
  });

  it("spreads concurrent reconnects across the ±25% jitter window during reconnect storms", async () => {
    vi.restoreAllMocks();
    const scheduledDelays: number[] = [];
    const origSetTimeout = globalThis.setTimeout;
    const setTimeoutSpy = vi.spyOn(globalThis, "setTimeout").mockImplementation(((
      fn: TimerHandler,
      delay?: number,
      ...args: unknown[]
    ) => {
      if (typeof delay === "number") scheduledDelays.push(delay);
      return origSetTimeout(fn, delay, ...args);
    }) as typeof setTimeout);

    const fake = stubSseFetch(503);
    const handles = Array.from({ length: 24 }, (_, idx) =>
      openSseStream({ url: `/api/v1/stream-${idx}`, onMessage: () => {} }),
    );
    await flushStream();
    for (const h of handles) h.close();
    setTimeoutSpy.mockRestore();

    expect(fake.connections).toHaveLength(24);
    expect(scheduledDelays).toHaveLength(24);
    expect(scheduledDelays.every((d) => d >= 750 && d <= 1250)).toBe(true);
    expect(new Set(scheduledDelays).size).toBeGreaterThan(10);
  });
});
