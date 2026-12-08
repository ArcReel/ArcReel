import { useCallback, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { errMsg, voidCall } from "@/utils/async";
import { AgentFailureError, ApiRequestError, API } from "@/api";
import { uid } from "@/utils/id";
import type { AttachedImage } from "@/hooks/useImageAttachments";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import type { SseStreamHandle } from "@/utils/sse-stream";
import { ALL_REASONING_EFFORTS, type ReasoningEffort } from "@/types/system/system";
import type {
  AgentSessionConfig,
  AgentSessionConfigPatch,
  ApprovalDecision,
  ContextUsageSnapshot,
  DraftDeltaPayload,
  DraftState,
  EngineCapabilities,
  ImagePayload,
  PendingApproval,
  PendingQuestion,
  PermissionMode,
  QueuedMessage,
  QueuedMessageWithdrawal,
  SessionMeta,
  TimelineEntry,
} from "@/types";
import { ALL_PERMISSION_MODES } from "@/types";


const TERMINAL = new Set(["completed", "error", "interrupted"]);

function configErrorDetail(error: unknown): string | null {
  if (!(error instanceof ApiRequestError)) return null;
  const detail = error.detail;
  const candidates = detail && typeof detail === "object"
    ? ["raw_detail" in detail && detail.raw_detail, "diagnostic" in detail && detail.diagnostic, error.diagnostic]
    : [error.diagnostic];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
  }
  return null;
}

function parseAllowedEfforts(raw: unknown): ReasoningEffort[] {
  if (!Array.isArray(raw)) return [...ALL_REASONING_EFFORTS];
  return raw.filter((v): v is ReasoningEffort =>
    typeof v === "string" && (ALL_REASONING_EFFORTS as readonly string[]).includes(v),
  );
}

function parseReasoningEffort(raw: unknown): ReasoningEffort | null {
  if (typeof raw === "string" && (ALL_REASONING_EFFORTS as readonly string[]).includes(raw)) {
    return raw as ReasoningEffort;
  }
  return null;
}

function parseContextUsage(raw: unknown): ContextUsageSnapshot | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  const source = obj.source;
  if (source !== "sdk_context_usage" && source !== "main_turn_fallback") return null;
  const used = obj.used_tokens;
  if (typeof used !== "number" || !Number.isFinite(used) || used < 0) return null;
  const maxRaw = obj.max_tokens;
  const maxTokens =
    typeof maxRaw === "number" && Number.isFinite(maxRaw) && maxRaw > 0 ? Math.round(maxRaw) : null;
  const pctRaw = obj.percentage;
  const percentage =
    maxTokens !== null && typeof pctRaw === "number" && Number.isFinite(pctRaw) && pctRaw >= 0
      ? Math.min(100, pctRaw)
      : null;
  return {
    source,
    model: typeof obj.model === "string" && obj.model.trim() ? obj.model.trim() : null,
    used_tokens: Math.round(used),
    max_tokens: maxTokens,
    percentage,
    updated_at: typeof obj.updated_at === "string" ? obj.updated_at : null,
  };
}

function parsePermissionMode(raw: unknown): PermissionMode {
  if (typeof raw === "string" && (ALL_PERMISSION_MODES as readonly string[]).includes(raw)) {
    return raw as PermissionMode;
  }
  return "full-access";
}

function sessionMetaToConfig(meta: Record<string, unknown>): AgentSessionConfig {
  const known = Boolean(meta.reasoning_efforts_known);
  const allowed = Array.isArray(meta.allowed_reasoning_efforts)
    ? parseAllowedEfforts(meta.allowed_reasoning_efforts)
    : [...ALL_REASONING_EFFORTS];
  return {
    source_kind: meta.source_kind === "provider" || meta.source_kind === "direct" ? meta.source_kind : undefined,
    engine_kind: typeof meta.engine_kind === "string" ? meta.engine_kind : undefined,
    connection_id: typeof meta.connection_id === "number" ? meta.connection_id : null,
    provider_id: typeof meta.provider_id === "string" && meta.provider_id.trim() ? meta.provider_id : null,
    credential_type:
      meta.credential_type === "builtin" || meta.credential_type === "custom" ? meta.credential_type : null,
    credential_id: typeof meta.credential_id === "number" ? meta.credential_id : null,
    wire_protocol:
      meta.wire_protocol === "anthropic" ||
      meta.wire_protocol === "openai_responses" ||
      meta.wire_protocol === "openai_chat" ||
      meta.wire_protocol === "gemini"
        ? meta.wire_protocol
        : null,
    model: typeof meta.model === "string" && meta.model.trim() ? meta.model : null,
    reasoning_effort: parseReasoningEffort(meta.reasoning_effort),
    permission_mode: parsePermissionMode(meta.permission_mode),
    connection_missing: Boolean(meta.connection_missing),
    account_changed: Boolean(meta.account_changed),
    archived_readonly: Boolean(meta.archived_readonly),
    capabilities: (meta.capabilities && typeof meta.capabilities === "object"
      ? (meta.capabilities as EngineCapabilities)
      : null),
    reasoning_efforts_known: known,
    allowed_reasoning_efforts: allowed,
    hide_reasoning_effort: typeof meta.hide_reasoning_effort === "boolean"
      ? meta.hide_reasoning_effort
      : (known && allowed.length === 0),
  };
}

function lastEntrySeq(entries: TimelineEntry[]): number {
  return entries.length > 0 ? entries[entries.length - 1].seq : -1;
}

function deletingKey(projectName: string, sessionId: string): string {
  return `${projectName}\n${sessionId}`;
}


const LAST_SESSION_KEY = "arcreel:lastSessionByProject";

function getLastSessionId(projectName: string): string | null {
  try {
    const map = JSON.parse(localStorage.getItem(LAST_SESSION_KEY) || "{}") as Record<string, unknown>;
    const value = map[projectName];
    return typeof value === "string" ? value : null;
  } catch {
    return null;
  }
}

function saveLastSessionId(projectName: string, sessionId: string): void {
  try {
    const map = JSON.parse(localStorage.getItem(LAST_SESSION_KEY) || "{}") as Record<string, unknown>;
    map[projectName] = sessionId;
    localStorage.setItem(LAST_SESSION_KEY, JSON.stringify(map));
  } catch {
    // 静默失败
  }
}

export function useAssistantSession(projectName: string | null) {
  const { t } = useTranslation("dashboard");
  const store = useAssistantStore;
  const streamRef = useRef<SseStreamHandle | null>(null);
  const streamSessionRef = useRef<string | null>(null);
  const approvalReplay = useRef<Map<string, PendingApproval | null> | null>(null);
  const statusRef = useRef<string>("idle");
  const streamStatusCursorRef = useRef<{ sessionId: string; seq: number } | null>(null);
  const deferredResumeRef = useRef<{ projectName: string; sessionId: string } | null>(null);
  const appliedConfigRevisionRef = useRef<{ epoch: string | null; revision: number }>({ epoch: null, revision: 0 });
  const sessionGeneration = useRef(0);
  const sessionAbort = useRef<AbortController | null>(null);
  const failedSendRef = useRef<{ clientKey: string; signature: string } | null>(null);
  const pendingEditsRef = useRef(new Set<string>());
  const summaryBranchAttemptRef = useRef<Map<string, { clientKey: string }>>(new Map());
  const rewriteAttemptRef = useRef<{ clientKey: string; signature: string } | null>(null);

  const syncPendingQuestion = useCallback((question: PendingQuestion | null) => {
    store.getState().setPendingQuestion(question);
    store.getState().setAnsweringQuestion(false);
  }, [store]);

  const removeApproval = useCallback((id: string) => {
    approvalReplay.current?.set(id, null);
    store.getState().removePendingApproval(id);
  }, [store]);

  const clearPendingInteractions = useCallback(() => {
    syncPendingQuestion(null);
    store.getState().clearPendingApprovals();
  }, [store, syncPendingQuestion]);

  const loadAbortRef = useRef<AbortController | null>(null);
  const defaultsAbortRef = useRef<AbortController | null>(null);
  const defaultsVersionRef = useRef(0);
  const projectAbortRef = useRef<AbortController | null>(null);
  const projectAbortOwnerRef = useRef<string | null>(null);

  const acceptConfigRevision = useCallback((epoch: string | null, revision: number): boolean => {
    const current = appliedConfigRevisionRef.current;
    if (epoch !== null && current.epoch !== null && epoch !== current.epoch) {
      appliedConfigRevisionRef.current = { epoch, revision };
      return true;
    }
    if (revision < current.revision) return false;
    appliedConfigRevisionRef.current = { epoch: epoch ?? current.epoch, revision };
    return true;
  }, []);

  const invalidateSession = useCallback(() => {
    appliedConfigRevisionRef.current = { epoch: null, revision: 0 };
    sessionGeneration.current += 1;
    sessionAbort.current?.abort();
    sessionAbort.current = null;
    defaultsVersionRef.current += 1;
    defaultsAbortRef.current?.abort();
    defaultsAbortRef.current = null;
    deferredResumeRef.current = null;
    streamStatusCursorRef.current = null;
    clearPendingInteractions();
    store.getState().setSending(false);
    store.getState().setSwitchingConfig(false);
  }, [clearPendingInteractions, store]);

  const sessionOperation = useCallback(() => {
    const generation = sessionGeneration.current;
    const controller = sessionAbort.current ??= new AbortController();
    const sessionId = store.getState().currentSessionId;
    return {
      sessionId,
      signal: controller.signal,
      isCurrent: (expectedId = sessionId) =>
        generation === sessionGeneration.current &&
        projectAbortOwnerRef.current === projectName &&
        store.getState().currentSessionId === expectedId,
    };
  }, [projectName, store]);

  const abortSessionLoad = useCallback(() => {
    loadAbortRef.current?.abort();
    loadAbortRef.current = null;
  }, []);

  const beginSessionLoad = useCallback(() => {
    abortSessionLoad();
    const controller = new AbortController();
    loadAbortRef.current = controller;
    return AbortSignal.any([controller.signal, sessionOperation().signal]);
  }, [abortSessionLoad, sessionOperation]);

  const sessionsWriteVersionRef = useRef(0);
  const loadedSessionRef = useRef<string | null>(null);
  const deletingCurrentRef = useRef<Record<string, number>>({});
  const deferredRefreshRef = useRef<Set<string>>(new Set());

  const writeSessions = useCallback((sessions: SessionMeta[]) => {
    if (projectAbortOwnerRef.current !== projectName) return;
    sessionsWriteVersionRef.current += 1;
    store.getState().setSessions(sessions.filter((s) => s.project_name === projectName));
  }, [projectName, store]);

  const refreshSessions = useCallback(() => {
    if (!projectName) return;
    if (projectAbortOwnerRef.current !== projectName) return;
    const signal = projectAbortRef.current?.signal;
    if (!signal) return;
    const writeVersion = sessionsWriteVersionRef.current;
    API.listAssistantSessions(projectName, null, { signal })
      .then((res) => {
        if (signal.aborted) return;
        if (projectAbortOwnerRef.current !== projectName) return;
        if (sessionsWriteVersionRef.current !== writeVersion) return;
        const fresh = res.sessions ?? [];
        if (fresh.length > 0) store.getState().setSessions(fresh);
      })
      .catch(() => { });
  }, [projectName, store]);

  const reconcileAfterStaleBranch = useCallback((originSessionId: string) => {
    if (!projectName) return;
    const key = deletingKey(projectName, originSessionId);
    if ((deletingCurrentRef.current[key] ?? 0) > 0) {
      deferredRefreshRef.current.add(key);
      return;
    }
    refreshSessions();
  }, [projectName, refreshSessions]);

  const closeStream = useCallback(() => {
    if (streamRef.current) {
      streamRef.current.close();
      streamRef.current = null;
    }
    streamSessionRef.current = null;
    approvalReplay.current = null;
  }, []);

  const connectStream = useCallback(
    (sessionId: string) => {
      if (streamRef.current && streamSessionRef.current === sessionId && !streamRef.current.closed) {
        return;
      }

      closeStream();
      streamSessionRef.current = sessionId;

      const handlers: Record<string, (payload: Record<string, unknown>) => void> = {
        entry(entry) {
          if (typeof entry.seq === "number" && typeof entry.type === "string") {
            store.getState().appendEntry(entry as unknown as TimelineEntry);
          }
        },
        draft(payload) {
          const draft = (payload.draft ?? null) as DraftState | null;
          const rev = typeof payload.rev === "number" ? payload.rev : 0;
          store.getState().setDraftSnapshot(draft, rev);
          store.getState().settleHistory();
        },
        delta(payload) {
          if (typeof payload.message_id === "string" && typeof payload.rev === "number") {
            store.getState().applyDelta(payload as unknown as DraftDeltaPayload);
          }
        },
        status(data) {
          if (approvalReplay.current) {
            const pending = [...approvalReplay.current.values()].filter((approval) => approval !== null);
            approvalReplay.current = null;
            store.getState().replacePendingApprovals(pending);
          }
          streamStatusCursorRef.current = { sessionId, seq: lastEntrySeq(store.getState().entries) };
          const status = (data.status as string) ?? statusRef.current;
          const wasRunning = statusRef.current === "running";

          statusRef.current = status;
          store.getState().setSessionStatus(status as "idle");

          if (TERMINAL.has(status)) {
            store.getState().setInterrupting(false);
            clearPendingInteractions();
            if (status !== "interrupted") {
              store.getState().clearDraft();
            }

            if (wasRunning) refreshSessions();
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
          if (
            pendingEditsRef.current.delete(payload.id) &&
            payload.withdrawn === "edit" &&
            isQueuedMessage(payload.message)
          ) {
            store.getState().appendToComposer(payload.message.content);
          }
          store.getState().removeQueuedMessage(payload.id);
        },
        question(payload) {
          const pendingQuestion = getPendingQuestionFromEvent(payload);
          if (pendingQuestion) {
            syncPendingQuestion(pendingQuestion);
          }
        },
        approval(payload) {
          const raw = (payload.approval && typeof payload.approval === "object" ? payload.approval : payload) as Record<string, unknown>;
          const pendingApproval = getPendingApprovalFromEvent(raw);
          if (pendingApproval) {
            const replay = approvalReplay.current;
            if (!replay) store.getState().upsertPendingApproval(pendingApproval);
            else if (replay.get(pendingApproval.approval_id) !== null) replay.set(pendingApproval.approval_id, pendingApproval);
          }
        },
        approval_resolved(payload) {
          const id = typeof payload.approval_id === "string" ? payload.approval_id : null;
          if (id) {
            removeApproval(id);
          } else {
            approvalReplay.current?.clear();
            store.getState().clearPendingApprovals();
          }
        },
        session_config(payload) {
          const epoch = typeof payload.config_epoch === "string" ? payload.config_epoch : null;
          const revision = typeof payload.config_revision === "number" ? payload.config_revision : 0;
          if (!acceptConfigRevision(epoch, revision)) return;
          const next = sessionMetaToConfig(payload);
          store.getState().setSessionConfig(next);
          const hasContextUsageField = Object.hasOwn(payload, "context_usage");
          const nextContextUsage = hasContextUsageField ? parseContextUsage(payload.context_usage) : undefined;
          if (hasContextUsageField) {
            store.getState().setContextUsage(nextContextUsage ?? null);
          }
          const existing = store.getState().sessions.find((s) => s.id === sessionId);
          if (existing) {
            store.getState().updateSessionMeta({
              ...existing,
              source_kind: next.source_kind ?? existing.source_kind,
              engine_kind: next.engine_kind ?? existing.engine_kind,
              connection_id: next.connection_id,
              provider_id: next.provider_id,
              credential_type: next.credential_type,
              credential_id: next.credential_id,
              wire_protocol: next.wire_protocol,
              model: next.model,
              reasoning_effort: next.reasoning_effort,
              permission_mode: next.permission_mode,
              connection_missing: next.connection_missing,
              account_changed: next.account_changed,
              archived_readonly: next.archived_readonly,
              capabilities: next.capabilities,
              reasoning_efforts_known: next.reasoning_efforts_known,
              allowed_reasoning_efforts: next.allowed_reasoning_efforts,
              hide_reasoning_effort: next.hide_reasoning_effort,
              ...(hasContextUsageField ? { context_usage: nextContextUsage ?? null } : {}),
            });
          }
        },
        context_usage(payload) {
          const snapshot = parseContextUsage(payload.context_usage);
          store.getState().setContextUsage(snapshot);
          const existing = store.getState().sessions.find((s) => s.id === sessionId);
          if (existing) {
            store.getState().updateSessionMeta({
              ...existing,
              context_usage: snapshot,
            });
          }
        },
      };

      const after = lastEntrySeq(store.getState().entries);
      const stream = API.openAssistantEntriesStream({
        projectName: projectName!,
        sessionId,
        after,
        onOpen() {
          if (streamRef.current === stream) approvalReplay.current = new Map();
        },
        onEvent(event, payload) {
          const isActiveStream =
            streamRef.current === stream &&
            streamSessionRef.current === sessionId &&
            store.getState().currentSessionId === sessionId;
          if (!isActiveStream || !Object.hasOwn(handlers, event)) return;
          handlers[event](payload);
        },
      });
      streamRef.current = stream;
    },
    [acceptConfigRevision, clearPendingInteractions, projectName, closeStream, refreshSessions, removeApproval, store, syncPendingQuestion],
  );

  const pendingResumeSignals = useAssistantStore((s) => s.sessionResumeSignals);
  useEffect(() => {
    if (pendingResumeSignals.length === 0) return;
    const signals = store.getState().takeSessionResumeSignals();
    const sessionId = store.getState().currentSessionId;
    if (!projectName || !sessionId) return;
    const relevant = signals.some(
      (s) => s.projectName === projectName && (s.kind === "resync" || s.sessionId === sessionId),
    );
    if (!relevant) return;
    if (store.getState().messagesLoading) {
      deferredResumeRef.current = { projectName, sessionId };
      return;
    }
    connectStream(sessionId);
  }, [projectName, pendingResumeSignals, connectStream, store]);

  const loadSessionDefaults = useCallback(
    (signal?: AbortSignal) => {
      defaultsVersionRef.current += 1;
      const version = defaultsVersionRef.current;
      defaultsAbortRef.current?.abort();
      const controller = new AbortController();
      defaultsAbortRef.current = controller;
      const combinedSignal = signal ? AbortSignal.any([signal, controller.signal]) : controller.signal;
      API.getAgentSessionDefaults({ signal: combinedSignal })
        .then((res) => {
          if (combinedSignal.aborted) return;
          if (defaultsVersionRef.current !== version) return;
          if (projectAbortOwnerRef.current !== projectName) return;
          if (store.getState().currentSessionId !== null) return;
          store.getState().setSessionConfig({
            source_kind: res.source_kind,
            engine_kind: res.engine_kind ?? undefined,
            connection_id: res.connection_id,
            provider_id: res.provider_id ?? null,
            credential_type: res.credential_type ?? null,
            credential_id: res.credential_id ?? null,
            wire_protocol: res.wire_protocol ?? null,
            model: res.model,
            reasoning_effort: res.reasoning_effort,
            permission_mode: parsePermissionMode(res.permission_mode),
            connection_missing: false,
            account_changed: false,
            archived_readonly: false,
            capabilities: res.capabilities ?? null,
            reasoning_efforts_known: res.reasoning_efforts_known,
            allowed_reasoning_efforts: res.allowed_reasoning_efforts,
            hide_reasoning_effort: res.hide_reasoning_effort,
          });
        })
        .catch(() => {});
    },
    [projectName, store],
  );

  const loadSession = useCallback(async (sessionId: string, options: { signal: AbortSignal }) => {
    const { signal } = options;
    store.getState().beginHistory();
    let sessionLoaded = false;
    try {
      const res = await API.getAssistantSession(projectName!, sessionId, { signal });
      if (signal.aborted) return;
      sessionLoaded = true;
      const raw = res as Record<string, unknown>;
      const sessionObj = (raw.session ?? raw) as Record<string, unknown>;
      const status = (sessionObj.status as string) ?? "idle";
      statusRef.current = status;
      store.getState().setSessionStatus(status as "idle");
      store.getState().setSessionConfig(sessionMetaToConfig(sessionObj));
      store.getState().setContextUsage(parseContextUsage(sessionObj.context_usage));
      if (typeof sessionObj.id === "string") {
        store.getState().updateSessionMeta(sessionObj as unknown as SessionMeta);
      }
      clearPendingInteractions();

      if (status !== "running") {
        const data = await API.listAssistantEntries(projectName!, sessionId, -1, { signal });
        if (signal.aborted) return;
        store.getState().setEntries(data.entries ?? []);
        store.getState().setDraftSnapshot(data.draft ?? null, data.draft_rev ?? 0);
        store.getState().settleHistory();
      }
    } finally {
      const deferred = deferredResumeRef.current;
      const resumed = deferred?.projectName === projectName && deferred.sessionId === sessionId;
      if (!signal.aborted && (sessionLoaded || resumed)) {
        if (resumed) deferredResumeRef.current = null;
        connectStream(sessionId);
      }
    }
  }, [projectName, clearPendingInteractions, connectStream, store]);

  useEffect(() => {
    if (!projectName) {
      store.getState().setMessagesLoading(false);
      return;
    }
    const projectAbort = new AbortController();
    projectAbortRef.current = projectAbort;
    projectAbortOwnerRef.current = projectName;
    loadedSessionRef.current = null;

    async function init() {
      let loadSignal = beginSessionLoad();
      store.getState().setMessagesLoading(true);
      store.getState().resetTimeline();
      store.getState().setError(null);
      const writeVersion = sessionsWriteVersionRef.current;
      try {
        const res = await API.listAssistantSessions(projectName!, null, { signal: projectAbort.signal });
        if (projectAbort.signal.aborted) return;
        const sessions = res.sessions ?? [];
        if (sessionsWriteVersionRef.current !== writeVersion) return;
        store.getState().setSessions(sessions);
        if (loadSignal.aborted) return;

        const lastId = getLastSessionId(projectName!);
        const sessionId = (lastId && sessions.some((s: SessionMeta) => s.id === lastId))
          ? lastId
          : sessions[0]?.id;
        if ((sessionId ?? null) !== store.getState().currentSessionId) {
          invalidateSession();
          loadSignal = beginSessionLoad();
        }
        if (!sessionId) {
          store.getState().setCurrentSessionId(null);
          clearPendingInteractions();
          loadSessionDefaults(projectAbort.signal);
          store.getState().setMessagesLoading(false);
          return;
        }

        store.getState().setCurrentSessionId(sessionId);
        await loadSession(sessionId, { signal: loadSignal });
        if (!loadSignal.aborted) loadedSessionRef.current = sessionId;
      } catch {
        // 静默失败（含被 abort 中止的请求）
      } finally {
        if (!loadSignal.aborted) store.getState().setMessagesLoading(false);
      }
    }

    API.listAssistantSkills(projectName, { signal: projectAbort.signal })
      .then((res) => {
        if (projectAbort.signal.aborted) return;
        store.getState().setSkills(res.skills ?? []);
      })
      .catch(() => {});

    voidCall(init());

    return () => {
      projectAbort.abort();
      if (projectAbortRef.current === projectAbort) {
        projectAbortRef.current = null;
        projectAbortOwnerRef.current = null;
        loadedSessionRef.current = null;
      }
      abortSessionLoad();
      invalidateSession();
      closeStream();
    };
  }, [
    projectName,
    abortSessionLoad,
    beginSessionLoad,
    clearPendingInteractions,
    closeStream,
    invalidateSession,
    loadSession,
    loadSessionDefaults,
    store,
  ]);

  const sendMessage = useCallback(
    async (content: string, images?: AttachedImage[]): Promise<boolean> => {
      if ((!content.trim() && (!images || images.length === 0)) || store.getState().sending) {
        return false;
      }

      const operation = sessionOperation();
      if (!projectName || !operation.isCurrent()) return false;
      let { sessionId } = operation;
      store.getState().setSending(true);
      store.getState().setError(null);
      store.getState().setStartupFailure(null);

      const imagePayload = images?.map((img) => ({
        data: img.dataUrl.split(",")[1] ?? "",
        media_type: img.mimeType,
      }));

      const signature = JSON.stringify([projectName, sessionId, content.trim(), imagePayload ?? []]);
      const clientKey =
        failedSendRef.current?.signature === signature
          ? failedSendRef.current.clientKey
          : uid();

      const draftConfig = !sessionId ? store.getState().sessionConfig : null;
      const sessionConfigArg =
        draftConfig &&
        (draftConfig.source_kind !== undefined ||
          draftConfig.connection_id !== null ||
          Boolean(draftConfig.provider_id) ||
          draftConfig.model !== null ||
          draftConfig.reasoning_effort !== null ||
          draftConfig.permission_mode !== "full-access")
          ? {
              ...(draftConfig.source_kind ? { source_kind: draftConfig.source_kind } : {}),
              ...(draftConfig.connection_id !== null ? { connection_id: draftConfig.connection_id } : {}),
              ...(draftConfig.provider_id ? { provider_id: draftConfig.provider_id } : {}),
              ...(draftConfig.wire_protocol ? { wire_protocol: draftConfig.wire_protocol } : {}),
              ...(draftConfig.engine_kind ? { engine_kind: draftConfig.engine_kind } : {}),
              model: draftConfig.model,
              reasoning_effort: draftConfig.reasoning_effort,
              permission_mode: draftConfig.permission_mode,
            }
          : undefined;

      try {
        const result = sessionConfigArg
          ? await API.sendAssistantMessage(
              projectName,
              content,
              sessionId,
              imagePayload,
              clientKey,
              sessionConfigArg,
            )
          : await API.sendAssistantMessage(
              projectName,
              content,
              sessionId,
              imagePayload,
              clientKey,
            );

        if (!operation.isCurrent(sessionId)) return false;
        failedSendRef.current = null;
        abortSessionLoad();
        store.getState().setMessagesLoading(false);

        const returnedSessionId = result.session_id;

        if (!sessionId) {
          const newSession: SessionMeta = {
            id: returnedSessionId,
            project_name: projectName,
            title: content.trim().slice(0, 30) || "图片消息",
            status: "running",
            source_kind: draftConfig?.source_kind,
            engine_kind: draftConfig?.engine_kind,
            connection_id: draftConfig?.connection_id ?? null,
            provider_id: draftConfig?.provider_id ?? null,
            credential_type: draftConfig?.credential_type ?? null,
            credential_id: draftConfig?.credential_id ?? null,
            wire_protocol: draftConfig?.wire_protocol ?? null,
            model: draftConfig?.model ?? null,
            reasoning_effort: draftConfig?.reasoning_effort ?? null,
            permission_mode: draftConfig?.permission_mode ?? "full-access",
            connection_missing: false,
            account_changed: false,
            archived_readonly: false,
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          };
          store.getState().setCurrentSessionId(returnedSessionId);
          writeSessions([newSession, ...store.getState().sessions]);
          store.getState().setIsDraftSession(false);
          saveLastSessionId(projectName, returnedSessionId);
          sessionId = returnedSessionId;
        }

        if (!operation.isCurrent(sessionId)) return false;

        if (result.entry) {
          const lastSeq = lastEntrySeq(store.getState().entries);
          if (result.entry.seq > lastSeq + 1) {
            const gap = await API.listAssistantEntries(projectName, sessionId, lastSeq, {
              signal: operation.signal,
            }).catch(() => null);
            if (!operation.isCurrent(sessionId)) return false;
            if (gap) store.getState().setEntries(gap.entries ?? []);
          }
          if (result.entry.seq === lastEntrySeq(store.getState().entries) + 1) {
            store.getState().appendEntry(result.entry);
          }
        }
        const acceptedId = result.queued_message?.id;
        const acceptedEntry =
          result.entry ?? (acceptedId ? store.getState().entries.find((e) => e.uuid === acceptedId) : undefined);
        const discarded = !acceptedEntry && acceptedId !== undefined && store.getState().hasLeftQueue(acceptedId);
        const statusCursor = streamStatusCursorRef.current;
        if (
          !discarded &&
          (!acceptedEntry || statusCursor?.sessionId !== sessionId || statusCursor.seq < acceptedEntry.seq)
        ) {
          statusRef.current = "running";
          store.getState().setSessionStatus("running");
        }
        store.getState().setSending(false);
        connectStream(sessionId);
        return true;
      } catch (err) {
        if (!operation.isCurrent(sessionId)) return false;
        failedSendRef.current = { clientKey, signature };
        if (err instanceof AgentFailureError) {
          store.getState().setStartupFailure(err.failure);
        } else {
          store.getState().setError(errMsg(err, "发送失败"));
        }
        store.getState().setSending(false);
        return false;
      }
    },
    [projectName, abortSessionLoad, connectStream, sessionOperation, store, writeSessions],
  );

  const answerQuestion = useCallback(
    async (questionId: string, answers: Record<string, string>) => {
      const operation = sessionOperation();
      const { sessionId } = operation;
      if (!projectName || !sessionId || !operation.isCurrent()) return;

      store.getState().setError(null);
      store.getState().setAnsweringQuestion(true);

      try {
        await API.answerAssistantQuestion(projectName, sessionId, questionId, answers);
        if (operation.isCurrent()) store.getState().setPendingQuestion(null);
      } catch (err) {
        if (operation.isCurrent()) store.getState().setError(errMsg(err, "回答失败"));
      } finally {
        if (operation.isCurrent()) store.getState().setAnsweringQuestion(false);
      }
    },
    [projectName, sessionOperation, store],
  );

  const respondApproval = useCallback(
    async (approvalId: string, decision: ApprovalDecision, feedback?: string | null) => {
      const operation = sessionOperation();
      const { sessionId } = operation;
      if (!projectName || !sessionId || !operation.isCurrent()) return;

      const state = store.getState();
      if (state.pendingApprovals[0]?.approval_id !== approvalId || state.respondingApprovalId === approvalId) return;
      state.setRespondingApprovalId(approvalId);
      state.setError(null);

      try {
        const result = await API.respondAssistantApproval(projectName, sessionId, approvalId, decision, feedback);
        if (!operation.isCurrent()) return;
        removeApproval(approvalId);
        if (result.status === "rule_saved") useAppStore.getState().pushToast(t("agent_approval_rule_saved_after_cancel"), "info");
      } catch (err) {
        if (!operation.isCurrent() || store.getState().respondingApprovalId !== approvalId) return;
        store.getState().setRespondingApprovalId(null);
        store.getState().setError(errMsg(err, t("agent_approval_respond_failed")));
      }
    },
    [projectName, removeApproval, sessionOperation, store, t],
  );

  const withdrawQueuedMessage = useCallback(
    async (messageId: string, intent: QueuedMessageWithdrawal) => {
      const operation = sessionOperation();
      const { sessionId } = operation;
      if (!projectName || !sessionId || !operation.isCurrent()) return;
      if (intent === "edit") pendingEditsRef.current.add(messageId);
      try {
        const result = await API.withdrawQueuedMessage(projectName, sessionId, messageId, intent);
        if (result.message && pendingEditsRef.current.delete(messageId)) {
          store.getState().appendToComposer(result.message.content);
        }
        if (!operation.isCurrent()) return;
        if (result.outcome === "accepted") {
          useAppStore.getState().pushToast(t("queued_message_already_accepted"), "info");
          return;
        }
        store.getState().removeQueuedMessage(messageId);
      } catch (err) {
        pendingEditsRef.current.delete(messageId);
        if (!operation.isCurrent()) return;
        store.getState().setError(errMsg(err, t("queued_message_withdraw_failed")));
      }
    },
    [projectName, sessionOperation, store, t],
  );

  const resendQueuedMessage = useCallback(
    async (messageId: string) => {
      const operation = sessionOperation();
      const { sessionId } = operation;
      if (!projectName || !sessionId || !operation.isCurrent()) return;
      try {
        await API.resendQueuedMessage(projectName, sessionId, messageId);
      } catch (err) {
        if (!operation.isCurrent()) return;
        store.getState().setError(errMsg(err, t("queued_message_resend_failed")));
      }
    },
    [projectName, sessionOperation, store, t],
  );

  const sendQueuedMessageNow = useCallback(
    async (messageId: string) => {
      const operation = sessionOperation();
      const { sessionId } = operation;
      if (!projectName || !sessionId || !operation.isCurrent()) return;
      try {
        const result = await API.sendQueuedMessageNow(projectName, sessionId, messageId);
        if (!operation.isCurrent()) return;
        if (result.outcome === "accepted") useAppStore.getState().pushToast(t("queued_message_already_accepted"), "info");
      } catch (err) {
        if (!operation.isCurrent()) return;
        store.getState().setError(errMsg(err, t("queued_message_send_now_failed")));
      }
    },
    [projectName, sessionOperation, store, t],
  );

  const interrupt = useCallback(async () => {
    const operation = sessionOperation();
    const { sessionId } = operation;
    if (!projectName || !sessionId || !operation.isCurrent() || statusRef.current !== "running") return;

    store.getState().setInterrupting(true);
    try {
      await API.interruptAssistantSession(projectName, sessionId);
    } catch (err) {
      if (!operation.isCurrent()) return;
      store.getState().setError(errMsg(err, "中断失败"));
      store.getState().setInterrupting(false);
    }
  }, [projectName, sessionOperation, store]);

  const createNewSession = useCallback(() => {
    if (!projectName) return;

    abortSessionLoad();
    invalidateSession();
    closeStream();
    store.getState().resetTimeline();
    store.getState().setError(null);
    store.getState().setSessionStatus("idle");
    clearPendingInteractions();
    store.getState().setCurrentSessionId(null);
    store.getState().setIsDraftSession(true);
    store.getState().setMessagesLoading(false);
    statusRef.current = "idle";
    loadSessionDefaults(projectAbortRef.current?.signal);
  }, [projectName, abortSessionLoad, clearPendingInteractions, closeStream, invalidateSession, loadSessionDefaults, store]);

  const updateSessionConfig = useCallback(
    async (patch: AgentSessionConfigPatch): Promise<boolean> => {
      if (!projectName) return false;
      const state = store.getState();
      if (
        state.switchingConfig ||
        state.sending ||
        state.sessionStatus === "running" ||
        state.queuedMessages.length > 0 ||
        state.pendingQuestion !== null ||
        state.pendingApprovals.length > 0
      ) {
        return false;
      }

      const operation = sessionOperation();
      const { sessionId } = operation;
      if (!operation.isCurrent(sessionId)) return false;

      store.getState().setSwitchingConfig(true);
      store.getState().setError(null);
      store.getState().setStartupFailure(null);

      try {
        if (sessionId) {
          const res = await API.updateAssistantSessionConfig(projectName, sessionId, patch);
          if (!operation.isCurrent(sessionId)) return false;
          const epoch = typeof res.config_epoch === "string" ? res.config_epoch : null;
          const revision = res.config_revision ?? 0;
          if (!acceptConfigRevision(epoch, revision)) return true;
          store.getState().setSessionConfig(sessionMetaToConfig(res.session as unknown as Record<string, unknown>));
          store.getState().setContextUsage(parseContextUsage(res.session.context_usage));
          store.getState().updateSessionMeta(res.session);
          if (res.reasoning_effort_reset && res.reasoning_effort_reset_from) {
            useAppStore.getState().pushToast(
              t("agent_reasoning_effort_reset_toast", {
                effort: t(`pm_cap_reasoning_effort_${res.reasoning_effort_reset_from}`),
              }),
              "info",
            );
          }
          return true;
        }
        defaultsVersionRef.current += 1;
        defaultsAbortRef.current?.abort();
        defaultsAbortRef.current = null;
        const res = await API.updateAgentSessionDefaults(patch);
        if (!operation.isCurrent(null)) return false;
        store.getState().setSessionConfig({
          source_kind: res.source_kind,
          engine_kind: res.engine_kind ?? undefined,
          connection_id: res.connection_id,
          provider_id: res.provider_id ?? null,
          credential_type: res.credential_type ?? null,
          credential_id: res.credential_id ?? null,
          wire_protocol: res.wire_protocol ?? null,
          model: res.model,
          reasoning_effort: res.reasoning_effort,
          permission_mode: parsePermissionMode(res.permission_mode),
          connection_missing: false,
          account_changed: false,
          archived_readonly: false,
          capabilities: res.capabilities ?? null,
          reasoning_efforts_known: res.reasoning_efforts_known,
          allowed_reasoning_efforts: res.allowed_reasoning_efforts,
          hide_reasoning_effort: res.hide_reasoning_effort,
        });
        if (res.reasoning_effort_reset && res.reasoning_effort_reset_from) {
          useAppStore.getState().pushToast(
            t("agent_reasoning_effort_reset_toast", {
              effort: t(`pm_cap_reasoning_effort_${res.reasoning_effort_reset_from}`),
            }),
            "info",
          );
        }
        return true;
      } catch (err) {
        if (!operation.isCurrent(sessionId)) return false;
        if (sessionId === null && store.getState().sessionConfig === null) {
          loadSessionDefaults(projectAbortRef.current?.signal);
        }
        if (err instanceof AgentFailureError) {
          store.getState().setStartupFailure(err.failure);
        } else {
          store.getState().setError(errMsg(err, t("agent_config_switch_failed")), configErrorDetail(err));
        }
        return false;
      } finally {
        if (operation.isCurrent(sessionId)) {
          store.getState().setSwitchingConfig(false);
        }
      }
    },
    [acceptConfigRevision, loadSessionDefaults, projectName, sessionOperation, store, t],
  );

  const switchSession = useCallback(async (sessionId: string) => {
    if (!projectName) return;
    if (store.getState().currentSessionId === sessionId && loadedSessionRef.current === sessionId) return;

    invalidateSession();
    const signal = beginSessionLoad();
    closeStream();
    store.getState().setCurrentSessionId(sessionId);
    store.getState().setIsDraftSession(false);
    store.getState().resetTimeline();
    clearPendingInteractions();
    store.getState().setError(null);
    store.getState().setMessagesLoading(true);

    saveLastSessionId(projectName, sessionId);

    loadedSessionRef.current = null;
    try {
      await loadSession(sessionId, { signal });
      if (!signal.aborted) loadedSessionRef.current = sessionId;
    } catch {
      if (!signal.aborted) store.getState().setError(t("session_load_failed"));
    } finally {
      if (!signal.aborted) store.getState().setMessagesLoading(false);
    }
  }, [projectName, beginSessionLoad, clearPendingInteractions, closeStream, invalidateSession, loadSession, store, t]);

  const rewriteMessage = useCallback(
    async (anchorEntryUuid: string, content: string, images?: ImagePayload[]): Promise<boolean> => {
      const originSessionId = store.getState().currentSessionId;
      if (!projectName || !originSessionId) return false;
      if (!content.trim() && (!images || images.length === 0)) return false;
      if (store.getState().sending) return false;

      const operation = sessionOperation();
      const projectSignal = projectAbortRef.current?.signal;
      if (!operation.isCurrent()) return false;
      store.getState().setSending(true);
      store.getState().setError(null);
      store.getState().setStartupFailure(null);

      const signature = JSON.stringify([
        projectName,
        originSessionId,
        anchorEntryUuid,
        content.trim(),
        images ?? [],
      ]);
      const clientKey =
        rewriteAttemptRef.current?.signature === signature
          ? rewriteAttemptRef.current.clientKey
          : uid();

      rewriteAttemptRef.current = { clientKey, signature };
      try {
        const result = await API.rewriteAssistantMessage(
          projectName,
          originSessionId,
          anchorEntryUuid,
          content,
          images,
          clientKey,
        );

        if (!operation.isCurrent()) {
          if (!projectSignal?.aborted) reconcileAfterStaleBranch(originSessionId);
          return false;
        }
        rewriteAttemptRef.current = null;

        const newSessionId = result.session_id;
        const sessions = store.getState().sessions;
        const origin = sessions.find((s) => s.id === originSessionId);
        const branch: SessionMeta = {
          id: newSessionId,
          project_name: projectName,
          title: origin?.title ?? "",
          status: "running",
          source_kind: origin?.source_kind ?? store.getState().sessionConfig?.source_kind,
          engine_kind: origin?.engine_kind ?? store.getState().sessionConfig?.engine_kind,
          connection_id: origin?.connection_id ?? store.getState().sessionConfig?.connection_id ?? null,
          provider_id: origin?.provider_id ?? store.getState().sessionConfig?.provider_id ?? null,
          credential_type: origin?.credential_type ?? store.getState().sessionConfig?.credential_type ?? null,
          credential_id: origin?.credential_id ?? store.getState().sessionConfig?.credential_id ?? null,
          wire_protocol: origin?.wire_protocol ?? store.getState().sessionConfig?.wire_protocol ?? null,
          model: origin?.model ?? store.getState().sessionConfig?.model ?? null,
          reasoning_effort: origin?.reasoning_effort ?? store.getState().sessionConfig?.reasoning_effort ?? null,
          permission_mode: origin?.permission_mode ?? store.getState().sessionConfig?.permission_mode ?? "full-access",
          created_at: origin?.created_at ?? new Date().toISOString(),
          updated_at: new Date().toISOString(),
        };
        writeSessions([
          branch,
          ...sessions.filter((s) => s.id !== originSessionId && s.id !== newSessionId),
        ]);
        store.getState().setSending(false);

        await switchSession(newSessionId);
        return true;
      } catch (err) {
        if (!operation.isCurrent()) {
          if (!projectSignal?.aborted) reconcileAfterStaleBranch(originSessionId);
          return false;
        }
        if (err instanceof AgentFailureError) {
          store.getState().setStartupFailure(err.failure, "rewrite");
        } else {
          store.getState().setError(errMsg(err, t("message_rewrite_failed")));
        }
        store.getState().setSending(false);
        return false;
      }
    },
    [projectName, reconcileAfterStaleBranch, sessionOperation, switchSession, store, t, writeSessions],
  );

  const branchFromSummary = useCallback(
    async (content = ""): Promise<boolean> => {
      const originSessionId = store.getState().currentSessionId;
      if (!projectName || !originSessionId) return false;
      if (store.getState().sending) return false;

      const operation = sessionOperation();
      const projectSignal = projectAbortRef.current?.signal;
      if (!operation.isCurrent()) return false;
      store.getState().setSending(true);
      store.getState().setError(null);
      store.getState().setStartupFailure(null);

      const signature = JSON.stringify([projectName, originSessionId, content]);
      const existing = summaryBranchAttemptRef.current.get(signature);
      const attempt = { clientKey: existing?.clientKey ?? uid() };
      summaryBranchAttemptRef.current.set(signature, attempt);
      try {
        const result = await API.branchAssistantSessionFromSummary(
          projectName,
          originSessionId,
          content,
          undefined,
          undefined,
          attempt.clientKey,
        );
        if (summaryBranchAttemptRef.current.get(signature) === attempt) {
          summaryBranchAttemptRef.current.delete(signature);
        }
        if (!operation.isCurrent()) {
          if (!projectSignal?.aborted) reconcileAfterStaleBranch(originSessionId);
          return false;
        }

        const newSessionId = result.session_id;
        const sessions = store.getState().sessions;
        const origin = sessions.find((s) => s.id === originSessionId);
        const branch: SessionMeta = {
          id: newSessionId,
          project_name: projectName,
          title: origin?.title ?? "",
          status: "running",
          source_kind: origin?.source_kind ?? store.getState().sessionConfig?.source_kind,
          engine_kind: origin?.engine_kind ?? store.getState().sessionConfig?.engine_kind,
          connection_id: origin?.connection_id ?? store.getState().sessionConfig?.connection_id ?? null,
          provider_id: origin?.provider_id ?? store.getState().sessionConfig?.provider_id ?? null,
          credential_type: origin?.credential_type ?? store.getState().sessionConfig?.credential_type ?? null,
          credential_id: origin?.credential_id ?? store.getState().sessionConfig?.credential_id ?? null,
          wire_protocol: origin?.wire_protocol ?? store.getState().sessionConfig?.wire_protocol ?? null,
          model: origin?.model ?? store.getState().sessionConfig?.model ?? null,
          reasoning_effort: origin?.reasoning_effort ?? store.getState().sessionConfig?.reasoning_effort ?? null,
          permission_mode: origin?.permission_mode ?? store.getState().sessionConfig?.permission_mode ?? "full-access",
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        };
        writeSessions([branch, ...sessions.filter((s) => s.id !== newSessionId)]);
        store.getState().setSending(false);

        await switchSession(newSessionId);
        return true;
      } catch (err) {
        if (!operation.isCurrent()) {
          if (!projectSignal?.aborted) reconcileAfterStaleBranch(originSessionId);
          return false;
        }
        if (err instanceof AgentFailureError) {
          store.getState().setStartupFailure(err.failure, "summary_branch");
        } else {
          store.getState().setError(errMsg(err, t("agent_branch_from_summary_failed")));
        }
        store.getState().setSending(false);
        return false;
      }
    },
    [projectName, reconcileAfterStaleBranch, sessionOperation, store, switchSession, t, writeSessions],
  );

  const deleteSession = useCallback(async (sessionId: string): Promise<boolean> => {
    if (!projectName) return false;
    const invalidatedForDelete = store.getState().currentSessionId === sessionId;
    const deleteKey = deletingKey(projectName, sessionId);
    if (invalidatedForDelete) {
      invalidateSession();
      deletingCurrentRef.current[deleteKey] = (deletingCurrentRef.current[deleteKey] ?? 0) + 1;
    }
    const operation = sessionOperation();
    const projectSignal = projectAbortRef.current?.signal;
    try {
      await API.deleteAssistantSession(projectName, sessionId);
      if (projectSignal?.aborted || projectAbortOwnerRef.current !== projectName) return true;
      const sessions = store.getState().sessions.filter((s) => s.id !== sessionId);
      writeSessions(sessions);

      if (store.getState().currentSessionId === sessionId) {
        if (sessions.length > 0) {
          await switchSession(sessions[0].id);
        } else {
          abortSessionLoad();
          invalidateSession();
          closeStream();
          store.getState().setCurrentSessionId(null);
          store.getState().resetTimeline();
          store.getState().setError(null);
          store.getState().setSessionStatus(null);
          clearPendingInteractions();
          store.getState().setMessagesLoading(false);
          statusRef.current = "idle";
          loadSessionDefaults(projectAbortRef.current?.signal);
        }
      }
      return true;
    } catch {
      if (invalidatedForDelete && operation.isCurrent(sessionId)) {
        loadedSessionRef.current = null;
        await switchSession(sessionId);
      }
      return false;
    } finally {
      if (invalidatedForDelete) {
        deletingCurrentRef.current[deleteKey] -= 1;
        if (deletingCurrentRef.current[deleteKey] === 0 && deferredRefreshRef.current.delete(deleteKey) && !projectSignal?.aborted) {
          refreshSessions();
        }
      }
    }
  }, [
    projectName,
    abortSessionLoad,
    clearPendingInteractions,
    closeStream,
    invalidateSession,
    loadSessionDefaults,
    refreshSessions,
    sessionOperation,
    switchSession,
    store,
    writeSessions,
  ]);

  return {
    sendMessage,
    rewriteMessage,
    branchFromSummary,
    answerQuestion,
    respondApproval,
    interrupt,
    createNewSession,
    switchSession,
    deleteSession,
    withdrawQueuedMessage,
    resendQueuedMessage,
    sendQueuedMessageNow,
    updateSessionConfig,
  };
}

function isQueuedMessage(value: unknown): value is QueuedMessage {
  if (typeof value !== "object" || value === null) return false;
  const message = value as Record<string, unknown>;
  return typeof message.id === "string" && Array.isArray(message.content) && typeof message.state === "string";
}

function getPendingQuestionFromEvent(payload: Record<string, unknown>): PendingQuestion | null {
  if (!(typeof payload.question_id === "string" && Array.isArray(payload.questions))) {
    return null;
  }

  return {
    question_id: payload.question_id,
    questions: payload.questions as PendingQuestion["questions"],
  };
}

function getPendingApprovalFromEvent(payload: Record<string, unknown>): PendingApproval | null {
  if (typeof payload.approval_id !== "string" || typeof payload.tool_name !== "string") {
    return null;
  }
  return {
    approval_id: payload.approval_id,
    session_id: typeof payload.session_id === "string" ? payload.session_id : "",
    category: (typeof payload.category === "string" ? payload.category : "generic") as PendingApproval["category"],
    tool_name: payload.tool_name,
    title: typeof payload.title === "string" ? payload.title : undefined,
    description: typeof payload.description === "string" ? payload.description : undefined,
    tool_input: (payload.tool_input && typeof payload.tool_input === "object"
      ? (payload.tool_input as Record<string, unknown>)
      : undefined),
    blocked_path: typeof payload.blocked_path === "string" ? payload.blocked_path : null,
    decision_reason: typeof payload.decision_reason === "string" ? payload.decision_reason : null,
    tool_use_id: typeof payload.tool_use_id === "string" ? payload.tool_use_id : null,
    created_at: typeof payload.created_at === "string" ? payload.created_at : undefined,
  };
}
