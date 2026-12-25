import { readSessionRuntime } from "@/types/agent/assistant";
import { API } from "@/api";
import type { useAssistantStore } from "@/stores/assistant-store";
import type {
  DraftDeltaPayload,
  DraftState,
  PendingApproval,
  PendingQuestion,
  SessionStatus,
  TimelineEntry,
} from "@/types";
import type { SseStreamHandle } from "@/utils/sse-stream";
import {
  createConfigRevisionTracker,
  getPendingApprovalFromEvent,
  getPendingQuestionFromEvent,
  isQueuedMessage,
  lastEntrySeq,
  mergeSessionMetaWithConfig,
  parseContextUsage,
  parseSessionStatus,
  sessionMetaToConfig,
  TERMINAL_SESSION_STATUSES,
} from "./protocol";

export type AssistantStoreApi = typeof useAssistantStore;

export interface StreamStatusCursor {
  sessionId: string;
  seq: number;
}

export interface AssistantStreamController {
  connect: (projectName: string, sessionId: string) => void;
  close: () => void;
  getStatus: () => SessionStatus;
  setStatus: (status: SessionStatus) => void;
  getStatusCursor: () => StreamStatusCursor | null;
  acceptConfigRevision: (epoch: string | null, revision: number) => boolean;
  resetSessionTracking: () => void;
  syncPendingQuestion: (question: PendingQuestion | null) => void;
  clearPendingInteractions: () => void;
  removeApproval: (id: string) => void;
}

type FrameHandle =
  | { kind: "raf"; id: number }
  | { kind: "timeout"; id: ReturnType<typeof setTimeout> };

function scheduleFrame(callback: () => void): FrameHandle {
  if (typeof globalThis.requestAnimationFrame === "function") {
    return { kind: "raf", id: globalThis.requestAnimationFrame(() => callback()) };
  }
  return { kind: "timeout", id: setTimeout(callback, 0) };
}

function cancelFrame(handle: FrameHandle): void {
  if (handle.kind === "raf") {
    globalThis.cancelAnimationFrame(handle.id);
  } else {
    clearTimeout(handle.id);
  }
}

export function createAssistantStreamController(deps: {
  store: AssistantStoreApi;
  onTerminalFromRunning: (projectName: string) => void;
}): AssistantStreamController {
  const { store, onTerminalFromRunning } = deps;
  const configRevision = createConfigRevisionTracker();

  let stream: SseStreamHandle | null = null;
  let streamSessionId: string | null = null;
  let approvalReplay: Map<string, PendingApproval | null> | null = null;
  let status: SessionStatus = "idle";
  let statusCursor: StreamStatusCursor | null = null;
  let pendingDeltas: DraftDeltaPayload[] = [];
  let deltaFrame: FrameHandle | null = null;

  const cancelPendingDeltas = () => {
    if (deltaFrame !== null) {
      cancelFrame(deltaFrame);
      deltaFrame = null;
    }
    pendingDeltas = [];
  };

  const flushPendingDeltas = () => {
    if (deltaFrame !== null) {
      cancelFrame(deltaFrame);
      deltaFrame = null;
    }
    if (pendingDeltas.length === 0) return;
    const batch = pendingDeltas;
    pendingDeltas = [];
    if (streamSessionId && store.getState().currentSessionId === streamSessionId) {
      store.getState().applyDeltas(batch);
    }
  };

  const enqueueDelta = (payload: DraftDeltaPayload) => {
    pendingDeltas.push(payload);
    if (deltaFrame === null) {
      deltaFrame = scheduleFrame(() => {
        deltaFrame = null;
        flushPendingDeltas();
      });
    }
  };

  const syncPendingQuestion = (question: PendingQuestion | null) => {
    store.getState().setPendingQuestion(question);
    store.getState().setAnsweringQuestion(false);
  };

  const removeApproval = (id: string) => {
    approvalReplay?.set(id, null);
    store.getState().removePendingApproval(id);
  };

  const clearPendingInteractions = () => {
    syncPendingQuestion(null);
    store.getState().clearPendingApprovals();
  };

  const close = () => {
    flushPendingDeltas();
    if (stream) {
      stream.close();
      stream = null;
    }
    streamSessionId = null;
    approvalReplay = null;
  };

  const buildHandlers = (
    projectName: string,
    sessionId: string,
  ): Record<string, (payload: Record<string, unknown>) => void> => ({
    entry(entry) {
      flushPendingDeltas();
      if (typeof entry.seq === "number" && typeof entry.type === "string") {
        store.getState().appendEntry(entry as unknown as TimelineEntry);
      }
    },
    draft(payload) {
      cancelPendingDeltas();
      const draft = (payload.draft ?? null) as DraftState | null;
      const rev = typeof payload.rev === "number" ? payload.rev : 0;
      store.getState().setDraftSnapshot(draft, rev);
      store.getState().settleHistory();
    },
    delta(payload) {
      if (typeof payload.message_id === "string" && typeof payload.rev === "number") {
        enqueueDelta(payload as unknown as DraftDeltaPayload);
      }
    },
    status(data) {
      flushPendingDeltas();
      if (approvalReplay) {
        const pending = [...approvalReplay.values()].filter((approval) => approval !== null);
        approvalReplay = null;
        store.getState().replacePendingApprovals(pending);
      }
      const nextStatus = data.status === undefined ? status : parseSessionStatus(data.status);
      if (!nextStatus) return;
      statusCursor = { sessionId, seq: lastEntrySeq(store.getState().entries) };
      const wasRunning = status === "running";

      status = nextStatus;
      store.getState().setSessionStatus(nextStatus);
      const runtime = readSessionRuntime(data);
      const session = store.getState().sessions.find((row) => row.id === sessionId);
      if (session && runtime.activity) {
        store.getState().updateSessionMeta({ ...session, status: nextStatus, ...runtime });
      }

      if (TERMINAL_SESSION_STATUSES.has(nextStatus)) {
        store.getState().setInterrupting(false);
        clearPendingInteractions();
        if (nextStatus !== "interrupted") {
          store.getState().clearDraft();
        }
        if (wasRunning) onTerminalFromRunning(projectName);
      }
    },
    queue(payload) {
      if (Array.isArray(payload.messages)) {
        store.getState().setQueuedMessages(payload.messages.filter(isQueuedMessage));
      }
    },
    queue_upsert(payload) {
      if (isQueuedMessage(payload.message)) store.getState().upsertQueuedMessage(payload.message);
    },
    queue_remove(payload) {
      if (typeof payload.id !== "string") return;
      store.getState().removeQueuedMessage(payload.id);
    },
    question(payload) {
      const pendingQuestion = getPendingQuestionFromEvent(payload);
      if (pendingQuestion) {
        syncPendingQuestion(pendingQuestion);
      }
    },
    approval(payload) {
      const raw = (
        payload.approval && typeof payload.approval === "object" ? payload.approval : payload
      ) as Record<string, unknown>;
      const pendingApproval = getPendingApprovalFromEvent(raw);
      if (!pendingApproval) return;
      if (!approvalReplay) {
        store.getState().upsertPendingApproval(pendingApproval);
      } else if (approvalReplay.get(pendingApproval.approval_id) !== null) {
        approvalReplay.set(pendingApproval.approval_id, pendingApproval);
      }
    },
    approval_resolved(payload) {
      const id = typeof payload.approval_id === "string" ? payload.approval_id : null;
      if (id) {
        removeApproval(id);
      } else {
        approvalReplay?.clear();
        store.getState().clearPendingApprovals();
      }
    },
    session_title(payload) {
      if (typeof payload.title === "string") store.getState().applySessionTitle(sessionId, payload.title);
    },
    session_config(payload) {
      const epoch = typeof payload.config_epoch === "string" ? payload.config_epoch : null;
      const revision = typeof payload.config_revision === "number" ? payload.config_revision : 0;
      if (!configRevision.accept(epoch, revision)) return;
      const next = sessionMetaToConfig(payload);
      store.getState().setSessionConfig(next);
      const hasContextUsageField = Object.hasOwn(payload, "context_usage");
      const nextContextUsage = hasContextUsageField ? parseContextUsage(payload.context_usage) : undefined;
      if (hasContextUsageField) {
        store.getState().setContextUsage(nextContextUsage ?? null);
      }
      const existing = store.getState().sessions.find((s) => s.id === sessionId);
      if (existing) {
        store.getState().updateSessionMeta(
          {
            ...mergeSessionMetaWithConfig(existing, next, nextContextUsage, hasContextUsageField),
            ...(typeof payload.title === "string" && { title: payload.title }),
            ...(typeof payload.episode_id === "number" && { episode_id: payload.episode_id }),
          },
        );
      }
    },
    context_usage(payload) {
      const snapshot = parseContextUsage(payload.context_usage);
      store.getState().setContextUsage(snapshot);
      const existing = store.getState().sessions.find((s) => s.id === sessionId);
      if (existing) {
        store.getState().updateSessionMeta({ ...existing, context_usage: snapshot });
      }
    },
  });

  const connect = (projectName: string, sessionId: string) => {
    if (stream && streamSessionId === sessionId && !stream.closed) {
      return;
    }

    close();
    streamSessionId = sessionId;

    const handlers = buildHandlers(projectName, sessionId);
    const after = lastEntrySeq(store.getState().entries);
    const handle = API.openAssistantEntriesStream({
      projectName,
      sessionId,
      after,
      onOpen() {
        if (stream === handle) {
          flushPendingDeltas();
          approvalReplay = new Map();
        }
      },
      onError() {
        if (stream === handle) {
          flushPendingDeltas();
        }
      },
      onEvent(event, payload) {
        const isActiveStream =
          stream === handle &&
          streamSessionId === sessionId &&
          store.getState().currentSessionId === sessionId;
        if (!isActiveStream || !Object.hasOwn(handlers, event)) return;
        handlers[event](payload);
      },
    });
    stream = handle;
  };

  return {
    connect,
    close,
    getStatus: () => status,
    setStatus: (nextStatus) => {
      status = nextStatus;
    },
    getStatusCursor: () => statusCursor,
    acceptConfigRevision: (epoch, revision) => configRevision.accept(epoch, revision),
    resetSessionTracking: () => {
      configRevision.reset();
      statusCursor = null;
    },
    syncPendingQuestion,
    clearPendingInteractions,
    removeApproval,
  };
}
