import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAssistantStore } from "@/stores/assistant-store";
import { SseStreamError, type SseStreamHandle } from "@/utils/sse-stream";
import { createAssistantStreamController } from "./stream-controller";

interface MockStreamOptions {
  onOpen?: () => void;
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

  triggerOpen() {
    this.options.onOpen?.();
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

    // Nothing committed before rAF fires; only one rAF was scheduled.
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

    // Pending rAF was cancelled and draft was cleanly replaced.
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

    // Flushed for active session and rAF cancelled.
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
});
