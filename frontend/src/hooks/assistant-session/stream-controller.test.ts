import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAssistantStore } from "@/stores/assistant-store";
import { SseStreamError, type SseStreamHandle } from "@/utils/sse-stream";
import { createAssistantStreamController } from "./stream-controller";

interface MockStreamOptions {
  onEvent: (event: string, payload: Record<string, unknown>) => void;
  onError?: (error: SseStreamError) => void;
}

class ControllableSseStream implements SseStreamHandle {
  closed = false;
  lastEventId: string | null = null;
  readonly options: MockStreamOptions;

  constructor(options: MockStreamOptions) {
    this.options = options;
  }

  emit(event: string, payload: Record<string, unknown>) {
    this.options.onEvent(event, payload);
  }

  triggerError(retryable = true) {
    this.options.onError?.(new SseStreamError("interrupted", { retryable }));
  }

  close() {
    this.closed = true;
  }
}

describe("createAssistantStreamController rAF batching and flush guarantees", () => {
  let scheduledFrames: Map<number, FrameRequestCallback>;
  let nextFrameId: number;
  let cancelledIds: number[];
  let streams: ControllableSseStream[];

  function flushRaf() {
    const callbacks = [...scheduledFrames.entries()];
    scheduledFrames.clear();
    for (const [, cb] of callbacks) {
      cb(performance.now());
    }
  }

  beforeEach(() => {
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);
    useAssistantStore.getState().setCurrentSessionId("s-1");
    scheduledFrames = new Map();
    nextFrameId = 1;
    cancelledIds = [];
    streams = [];

    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      const id = nextFrameId++;
      scheduledFrames.set(id, cb);
      return id;
    });
    vi.stubGlobal("cancelAnimationFrame", (id: number) => {
      cancelledIds.push(id);
      scheduledFrames.delete(id);
    });
    vi.spyOn(API, "openAssistantEntriesStream").mockImplementation((options) => {
      const stream = new ControllableSseStream(options);
      streams.push(stream);
      return stream;
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("coalesces burst delta events within one animation frame into a single store update", () => {
    const controller = createAssistantStreamController({
      store: useAssistantStore,
      onTerminalFromRunning: vi.fn(),
    });
    controller.connect("demo", "s-1");
    const stream = streams[0];

    let storeNotifications = 0;
    const unsub = useAssistantStore.subscribe(() => {
      storeNotifications += 1;
    });

    stream.emit("delta", { message_id: "m1", delta_type: "block_start", block_index: 0, rev: 1, block: { type: "text", text: "" } });
    for (let i = 0; i < 20; i += 1) {
      stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: i + 2, text: `c${i}-` });
    }

    expect(scheduledFrames.size).toBe(1);
    expect(storeNotifications).toBe(0);
    expect(useAssistantStore.getState().draftTurn).toBeNull();

    flushRaf();

    expect(storeNotifications).toBe(1);
    expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe(
      Array.from({ length: 20 }, (_, i) => `c${i}-`).join(""),
    );
    unsub();
    controller.close();
  });

  it("flushes pending deltas synchronously before authoritative entry so draft is replaced without resurrection", () => {
    const controller = createAssistantStreamController({
      store: useAssistantStore,
      onTerminalFromRunning: vi.fn(),
    });
    controller.connect("demo", "s-1");
    const stream = streams[0];

    stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 1, text: "partial" });
    expect(scheduledFrames.size).toBe(1);

    stream.emit("entry", {
      seq: 0,
      type: "assistant",
      message_id: "m1",
      uuid: "a-1",
      content: [{ type: "text", text: "final authoritative" }],
    });

    expect(scheduledFrames.size).toBe(0);
    expect(cancelledIds.length).toBeGreaterThanOrEqual(1);
    expect(useAssistantStore.getState().draftTurn).toBeNull();
    expect(useAssistantStore.getState().turns[0].content[0].text).toBe("final authoritative");
    controller.close();
  });

  it("flushes pending deltas on interrupted status and clears cleanly on completed status", () => {
    const onTerminal = vi.fn();
    const controller = createAssistantStreamController({
      store: useAssistantStore,
      onTerminalFromRunning: onTerminal,
    });
    controller.connect("demo", "s-1");
    const stream = streams[0];

    stream.emit("status", { status: "running" });
    stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 1, text: "半截回答" });
    expect(scheduledFrames.size).toBe(1);

    // Interrupted status keeps draft visible with all buffered deltas flushed synchronously.
    stream.emit("status", { status: "interrupted" });
    expect(scheduledFrames.size).toBe(0);
    expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("半截回答");
    expect(onTerminal).toHaveBeenCalledWith("demo");

    // Completed status flushes and clears draft with no lingering rAF.
    stream.emit("status", { status: "running" });
    stream.emit("delta", { message_id: "m2", delta_type: "text_delta", block_index: 0, rev: 2, text: "done" });
    stream.emit("status", { status: "completed" });
    expect(scheduledFrames.size).toBe(0);
    expect(useAssistantStore.getState().draftTurn).toBeNull();
    controller.close();
  });

  it("flushes buffered deltas on SSE drop/error and resets cleanly on reconnect draft snapshot", () => {
    const controller = createAssistantStreamController({
      store: useAssistantStore,
      onTerminalFromRunning: vi.fn(),
    });
    controller.connect("demo", "s-1");
    const stream = streams[0];

    stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 1, text: "before-drop" });
    expect(useAssistantStore.getState().draftTurn).toBeNull();

    // Mid-stream network drop flushes immediately so user sees received chunks.
    stream.triggerError(true);
    expect(scheduledFrames.size).toBe(0);
    expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("before-drop");

    // Reconnect sends authoritative snapshot; any stale queued deltas before snapshot are cancelled.
    stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 2, text: "-stale" });
    stream.emit("draft", {
      draft: { message_id: "m1", content: [{ type: "text", text: "before-drop-reconnected" }], rev: 5 },
      rev: 5,
    });
    expect(scheduledFrames.size).toBe(0);
    expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("before-drop-reconnected");
    controller.close();
  });

  it("cancels pending rAF on close and never leaks deltas into a switched session", () => {
    const controller = createAssistantStreamController({
      store: useAssistantStore,
      onTerminalFromRunning: vi.fn(),
    });
    controller.connect("demo", "s-1");
    const stream = streams[0];

    stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 1, text: "kept-on-close" });
    controller.close();

    expect(scheduledFrames.size).toBe(0);
    expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("kept-on-close");

    // Switching sessions before close must not leak deltas into the new session.
    useAssistantStore.getState().resetTimeline();
    controller.connect("demo", "s-1");
    streams[1].emit("delta", { message_id: "m2", delta_type: "text_delta", block_index: 0, rev: 1, text: "from-old-session" });
    useAssistantStore.getState().setCurrentSessionId("s-2");
    controller.close();

    expect(scheduledFrames.size).toBe(0);
    expect(useAssistantStore.getState().draftTurn).toBeNull();
  });

  it("keeps 1-rAF cadence on fast commits and backs off adaptively on heavy commits", () => {
    vi.useFakeTimers();
    try {
      let clockMs = 1000;
      vi.spyOn(performance, "now").mockImplementation(() => clockMs);

      const controller = createAssistantStreamController({
        store: useAssistantStore,
        onTerminalFromRunning: vi.fn(),
      });
      controller.connect("demo", "s-1");
      const stream = streams[0];

      // Fast commit (< 16ms): next delta still uses requestAnimationFrame with zero cooldown.
      let simulatedCommitMs = 4;
      const unsub = useAssistantStore.subscribe(() => {
        clockMs += simulatedCommitMs;
      });

      stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 1, text: "a" });
      expect(scheduledFrames.size).toBe(1);
      flushRaf();
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("a");

      stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 2, text: "b" });
      expect(scheduledFrames.size).toBe(1);

      // Heavy commit (50ms -> smoothed ~27ms >= 16ms -> cooldown = max(120, 27*4) = 120ms).
      simulatedCommitMs = 50;
      flushRaf();
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("ab");

      // Deltas arriving during cooldown are batched onto a timer instead of rAF.
      clockMs += 10;
      stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 3, text: "c" });
      stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 4, text: "d" });
      expect(scheduledFrames.size).toBe(0);
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("ab");

      // Advance past cooldown: single timer flush applies both deltas together.
      simulatedCommitMs = 2;
      clockMs += 120;
      vi.advanceTimersByTime(120);
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("abcd");

      unsub();
      controller.close();
    } finally {
      vi.useRealTimers();
    }
  });

  it("flushes immediately on terminal events even during an active adaptive cooldown and resets budget", () => {
    vi.useFakeTimers();
    try {
      let clockMs = 5000;
      vi.spyOn(performance, "now").mockImplementation(() => clockMs);

      const controller = createAssistantStreamController({
        store: useAssistantStore,
        onTerminalFromRunning: vi.fn(),
      });
      controller.connect("demo", "s-1");
      const stream = streams[0];

      const unsub = useAssistantStore.subscribe(() => {
        clockMs += 80;
      });

      stream.emit("status", { status: "running" });
      stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 1, text: "big-" });
      flushRaf(); // 80ms commit -> 250ms max cooldown

      clockMs += 10;
      stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 2, text: "tail" });
      expect(scheduledFrames.size).toBe(0);
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("big-");

      // Interrupted terminal status flushes pending deltas synchronously without waiting for cooldown.
      stream.emit("status", { status: "interrupted" });
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("big-tail");

      // Budget was reset on terminal status, so a fresh turn immediately uses 1-rAF again.
      unsub();
      stream.emit("status", { status: "running" });
      stream.emit("delta", { message_id: "m2", delta_type: "text_delta", block_index: 0, rev: 3, text: "fresh" });
      expect(scheduledFrames.size).toBe(1);
      flushRaf();
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("fresh");

      controller.close();
    } finally {
      vi.useRealTimers();
    }
  });

  it("samples React-style microtask commit work after applyDeltas to trigger adaptive cooldown", async () => {
    vi.useFakeTimers();
    try {
      let clockMs = 8000;
      vi.spyOn(performance, "now").mockImplementation(() => clockMs);

      const controller = createAssistantStreamController({
        store: useAssistantStore,
        onTerminalFromRunning: vi.fn(),
      });
      controller.connect("demo", "s-1");
      const stream = streams[0];

      // Simulate React 19 useSyncExternalStore: applyDeltas returns fast synchronously,
      // while the heavy commit executes inside a microtask queued during store notification.
      const unsub = useAssistantStore.subscribe(() => {
        queueMicrotask(() => {
          clockMs += 45;
        });
      });

      stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 1, text: "row1\n" });
      flushRaf();
      // Drain microtasks (React commit microtask runs before controller's post-commit sampler).
      await Promise.resolve();
      await Promise.resolve();

      // Next delta arrives 10ms after commit -> must enter adaptive cooldown timer, not immediate rAF.
      clockMs += 10;
      stream.emit("delta", { message_id: "m1", delta_type: "text_delta", block_index: 0, rev: 2, text: "row2\n" });
      expect(scheduledFrames.size).toBe(0);
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("row1\n");

      clockMs += 180;
      vi.advanceTimersByTime(180);
      expect(useAssistantStore.getState().draftTurn?.content[0].text).toBe("row1\nrow2\n");

      unsub();
      controller.close();
    } finally {
      vi.useRealTimers();
    }
  });
});
