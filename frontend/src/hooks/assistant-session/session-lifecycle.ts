import type { TFunction } from "i18next";
import { API } from "@/api";
import { composerDraftKey } from "@/stores/assistant-store";
import type { SessionMeta, SkillInfo } from "@/types";
import { reportNonAbortError, voidCall } from "@/utils/async";
import {
  defaultsResponseToConfig,
  deletingKey,
  parseContextUsage,
  parseSessionStatus,
  sessionMetaToConfig,
} from "./protocol";
import type { AssistantStoreApi, AssistantStreamController } from "./stream-controller";

export interface SessionOperation {
  sessionId: string | null;
  signal: AbortSignal;
  isCurrent: (expectedId?: string | null) => boolean;
}

export interface AssistantSessionLifecycle {
  activateProject: (
    projectName: string,
    getT: () => TFunction<"dashboard">,
  ) => () => void;
  /** 草稿首条消息拿到会话 ID 后登记为已加载，按 ID 切换时不再重载。 */
  markLoaded: (sessionId: string) => void;
  handleResumeSignals: (projectName: string | null) => void;
  sessionOperation: (projectName: string | null) => SessionOperation;
  invalidateSession: () => void;
  abortSessionLoad: () => void;
  writeSessions: (projectName: string | null, sessions: SessionMeta[]) => void;
  refreshSessions: (projectName: string | null) => void;
  reconcileAfterStaleBranch: (projectName: string | null, originSessionId: string) => void;
  loadSessionDefaults: (projectName: string | null, signal?: AbortSignal) => void;
  invalidateDefaults: () => void;
  getProjectSignal: () => AbortSignal | undefined;
  createNewSession: (projectName: string | null) => void;
  retrySessionList: (projectName: string | null, t: TFunction<"dashboard">) => Promise<void>;
  switchSession: (projectName: string | null, sessionId: string, t: TFunction<"dashboard">) => Promise<boolean>;
  deleteSession: (projectName: string | null, sessionId: string, t: TFunction<"dashboard">) => Promise<boolean>;
}

export function createAssistantSessionLifecycle(deps: {
  store: AssistantStoreApi;
  stream: AssistantStreamController;
}): AssistantSessionLifecycle {
  const { store, stream } = deps;

  let sessionGeneration = 0;
  let sessionAbort: AbortController | null = null;
  let loadAbort: AbortController | null = null;
  let defaultsAbort: AbortController | null = null;
  let defaultsVersion = 0;
  let projectAbort: AbortController | null = null;
  let projectAbortOwner: string | null = null;
  let sessionsWriteVersion = 0;
  let listRequest = 0;
  let appliedListRequest = 0;
  let loadedSessionId: string | null = null;
  let deferredResume: { projectName: string; sessionId: string } | null = null;
  const deletingCurrent: Record<string, number> = {};
  const deferredRefresh = new Set<string>();
  const deletedSessionIds = new Set<string>();

  const invalidateDefaults = () => {
    defaultsVersion += 1;
    defaultsAbort?.abort();
    defaultsAbort = null;
  };

  const invalidateSession = () => {
    const state = store.getState();
    state.cancelAuthoring(composerDraftKey(projectAbortOwner, state.currentSessionId));
    stream.resetSessionTracking();
    sessionGeneration += 1;
    sessionAbort?.abort();
    sessionAbort = null;
    invalidateDefaults();
    deferredResume = null;
    stream.clearPendingInteractions();
    store.getState().setSending(false);
    store.getState().setSwitchingConfig(false);
  };

  const sessionOperation = (projectName: string | null): SessionOperation => {
    const generation = sessionGeneration;
    const controller = (sessionAbort ??= new AbortController());
    const sessionId = store.getState().currentSessionId;
    return {
      sessionId,
      signal: controller.signal,
      isCurrent: (expectedId = sessionId) =>
        generation === sessionGeneration &&
        projectAbortOwner === projectName &&
        store.getState().currentSessionId === expectedId,
    };
  };

  const abortSessionLoad = () => {
    loadAbort?.abort();
    loadAbort = null;
  };

  const beginSessionLoad = (projectName: string) => {
    abortSessionLoad();
    const controller = new AbortController();
    loadAbort = controller;
    return AbortSignal.any([controller.signal, sessionOperation(projectName).signal]);
  };

  const writeSessions = (projectName: string | null, sessions: SessionMeta[]) => {
    if (projectAbortOwner !== projectName) return;
    sessionsWriteVersion += 1;
    store.getState().setSessions(sessions.filter((s) => s.project_name === projectName));
  };

  // 初次加载、重试和后台刷新共用读取顺序。保留请求期间的活动，同时接入列表里新发现的会话。
  const beginListRead = () => {
    const request = ++listRequest;
    const { sessionActivities: before, sessionTitles: titles } = store.getState();
    return (sessions: SessionMeta[]) => {
      const state = store.getState();
      if (request < appliedListRequest) return state.sessions;
      appliedListRequest = request;
      if (state.sessionActivities === before && state.sessionTitles === titles) return sessions;
      return sessions.map((session) => {
        const title = state.sessionTitles[session.id];
        if (title && title !== titles[session.id]) session = { ...session, ...title };
        const activity = state.sessionActivities[session.id];
        return activity && activity !== before[session.id]
          ? { ...session, status: activity.status, attention: activity.attention, activity: activity.activity,
              last_outcome: activity.last_outcome, process_status: activity.process_status }
          : session;
      });
    };
  };

  const refreshSessions = (projectName: string | null) => {
    if (!projectName || projectAbortOwner !== projectName) return;
    const signal = projectAbort?.signal;
    if (!signal) return;
    const writeVersion = sessionsWriteVersion;
    const reconcile = beginListRead();
    API.listAssistantSessions(projectName, null, { signal })
      .then((res) => {
        if (signal.aborted) return;
        if (projectAbortOwner !== projectName) return;
        if (sessionsWriteVersion !== writeVersion) return;
        const fresh = reconcile(res.sessions ?? []);
        store.getState().setSessionListError(null);
        store.getState().setSessions(fresh);
      })
      .catch((err: unknown) => {
        reportNonAbortError("assistant-session:refresh-sessions", err, signal);
      });
  };

  const reconcileAfterStaleBranch = (projectName: string | null, originSessionId: string) => {
    if (!projectName) return;
    const key = deletingKey(projectName, originSessionId);
    if ((deletingCurrent[key] ?? 0) > 0) {
      deferredRefresh.add(key);
      return;
    }
    refreshSessions(projectName);
  };

  const loadSessionDefaults = (projectName: string | null, signal?: AbortSignal) => {
    defaultsVersion += 1;
    const version = defaultsVersion;
    defaultsAbort?.abort();
    const controller = new AbortController();
    defaultsAbort = controller;
    const combinedSignal = signal ? AbortSignal.any([signal, controller.signal]) : controller.signal;
    API.getAgentSessionDefaults({ signal: combinedSignal })
      .then((res) => {
        if (combinedSignal.aborted) return;
        if (defaultsVersion !== version) return;
        if (projectAbortOwner !== projectName) return;
        if (store.getState().currentSessionId !== null) return;
        store.getState().setSessionConfig(defaultsResponseToConfig(res));
      })
      .catch((err: unknown) => {
        reportNonAbortError("assistant-session:load-defaults", err, combinedSignal);
      });
  };

  const loadSession = async (projectName: string, sessionId: string, options: { signal: AbortSignal }) => {
    const { signal } = options;
    store.getState().beginHistory();
    let sessionLoaded = false;
    try {
      const res = await API.getAssistantSession(projectName, sessionId, { signal });
      if (signal.aborted) return;
      sessionLoaded = true;
      const raw = res as Record<string, unknown>;
      const sessionObj = (raw.session ?? raw) as Record<string, unknown>;
      const status = parseSessionStatus(sessionObj.status) ?? "idle";
      stream.setStatus(status);
      store.getState().setSessionStatus(status);
      store.getState().setSessionConfig(sessionMetaToConfig(sessionObj));
      store.getState().setContextUsage(parseContextUsage(sessionObj.context_usage));
      if (typeof sessionObj.id === "string") {
        store.getState().updateSessionMeta(sessionObj as unknown as SessionMeta);
      }
      stream.clearPendingInteractions();

      if (status !== "running") {
        const data = await API.listAssistantEntries(projectName, sessionId, -1, { signal });
        if (signal.aborted) return;
        store.getState().setEntries(data.entries ?? []);
        store.getState().setDraftSnapshot(data.draft ?? null, data.draft_rev ?? 0);
        store.getState().settleHistory();
      }
    } finally {
      const resumed =
        deferredResume?.projectName === projectName && deferredResume.sessionId === sessionId;
      if (!signal.aborted && (sessionLoaded || resumed)) {
        if (resumed) deferredResume = null;
        stream.connect(projectName, sessionId);
      }
    }
  };

  const loadProjectSessions = async (
    projectName: string,
    currentProjectAbort: AbortController,
    getT: () => TFunction<"dashboard">,
    options: { isRetry?: boolean } = {},
  ) => {
    const isRetry = options.isRetry === true;
    const loadSignal = isRetry ? currentProjectAbort.signal : beginSessionLoad(projectName);
    const ownsLoadingIndicator = !isRetry;
    if (!isRetry) {
      store.getState().setMessagesLoading(true);
      store.getState().resetTimeline();
      store.getState().setError(null);
    }
    store.getState().setSessionListError(null);
    const writeVersion = sessionsWriteVersion;
    const reconcile = beginListRead();
    let sessions: SessionMeta[];
    try {
      const res = await API.listAssistantSessions(projectName, null, { signal: currentProjectAbort.signal });
      if (currentProjectAbort.signal.aborted) return;
      sessions = reconcile(res.sessions ?? []);
    } catch (err) {
      if (!loadSignal.aborted && !currentProjectAbort.signal.aborted) {
        reportNonAbortError("assistant-session:list-sessions", err, loadSignal);
        store.getState().setSessionListError(getT()("session_list_load_failed"));
      }
      if (ownsLoadingIndicator && !loadSignal.aborted) store.getState().setMessagesLoading(false);
      return;
    }

    if (ownsLoadingIndicator && !loadSignal.aborted) store.getState().setMessagesLoading(false);
    if (projectAbortOwner !== projectName || currentProjectAbort.signal.aborted) return;
    if (sessionsWriteVersion !== writeVersion) {
      if (!isRetry) return;
      const localSessions = store.getState().sessions.filter((s) => s.project_name === projectName);
      const visible = sessions.filter((s) => !deletedSessionIds.has(s.id));
      const serverIds = new Set(visible.map((s) => s.id));
      sessions = [...localSessions.filter((s) => !serverIds.has(s.id)), ...visible];
    }
    store.getState().setSessions(sessions);
    store.getState().setSessionListError(null);
  };

  const skillSnapshots = new Map<string, SkillInfo[]>();

  const activateProject = (
    projectName: string,
    getT: () => TFunction<"dashboard">,
  ) => {
    const currentProjectAbort = new AbortController();
    projectAbort = currentProjectAbort;
    projectAbortOwner = projectName;
    loadedSessionId = null;
    deletedSessionIds.clear();
    store.setState({ sessionActivities: {}, sessionTitles: {} });

    let request = 0;
    let currentKey: string | undefined;
    let lastFetch = 0;
    const refreshSkills = ({ fresh = false, onFocus = false } = {}) => {
      const agentId = store.getState().sessionConfig?.agent_id ?? null;
      const key = JSON.stringify([projectName, agentId]);
      if (onFocus && key === currentKey && Date.now() - lastFetch < 10_000) return;
      const id = ++request;
      lastFetch = Date.now();
      if (key !== currentKey) {
        currentKey = key;
        store.getState().setSkills(skillSnapshots.get(key) ?? []);
      }
      API.listAssistantSkills(projectName, { agentId, fresh, signal: currentProjectAbort.signal })
        .then((res) => {
          if (currentProjectAbort.signal.aborted || id !== request) return;
          const skills = res.skills ?? [];
          skillSnapshots.set(key, skills);
          store.getState().setSkills(skills);
        })
        .catch((err: unknown) => {
          reportNonAbortError("assistant-session:list-skills", err, currentProjectAbort.signal);
        });
    };
    store.setState({ refreshSkills });
    refreshSkills();
    const unsubscribe = store.subscribe((next, previous) => {
      if (next.skillsRevision !== previous.skillsRevision) {
        skillSnapshots.clear();
        refreshSkills({ fresh: true });
      } else if (next.sessionConfig?.agent_id !== previous.sessionConfig?.agent_id) {
        refreshSkills();
      }
    });
    voidCall(loadProjectSessions(projectName, currentProjectAbort, getT));

    return () => {
      unsubscribe();
      currentProjectAbort.abort();
      abortSessionLoad();
      invalidateSession();
      if (projectAbort === currentProjectAbort) {
        store.setState({ refreshSkills: () => {} });
        projectAbort = null;
        projectAbortOwner = null;
        loadedSessionId = null;
      }
      stream.close();
    };
  };

  const retrySessionList = async (projectName: string | null, t: TFunction<"dashboard">) => {
    if (!projectName || projectAbortOwner !== projectName || !projectAbort || projectAbort.signal.aborted) return;
    await loadProjectSessions(projectName, projectAbort, () => t, { isRetry: true });
  };

  const handleResumeSignals = (projectName: string | null) => {
    const signals = store.getState().takeSessionResumeSignals();
    if (signals.some((s) => s.projectName === projectName && (s.kind === "list" || (s.kind === "resync" && s.refreshList)))) {
      refreshSessions(projectName);
    }
    const sessionId = store.getState().currentSessionId;
    if (!projectName || !sessionId) return;
    const relevant = signals.some(
      (s) => s.projectName === projectName && (s.kind === "resync" || (s.kind === "resumed" && s.sessionId === sessionId)),
    );
    if (!relevant) return;
    if (store.getState().messagesLoading) {
      deferredResume = { projectName, sessionId };
      return;
    }
    stream.connect(projectName, sessionId);
  };

  const createNewSession = (projectName: string | null) => {
    if (!projectName) return;
    abortSessionLoad();
    invalidateSession();
    stream.close();
    store.getState().resetTimeline();
    store.getState().setError(null);
    store.getState().setSessionStatus("idle");
    stream.clearPendingInteractions();
    store.getState().setCurrentSessionId(null);
    store.getState().setIsDraftSession(true);
    store.getState().setMessagesLoading(false);
    stream.setStatus("idle");
    loadSessionDefaults(projectName, projectAbort?.signal);
  };

  const switchSession = async (projectName: string | null, sessionId: string, t: TFunction<"dashboard">) => {
    if (!projectName) return false;
    if (store.getState().currentSessionId === sessionId && loadedSessionId === sessionId) return true;

    invalidateSession();
    const signal = beginSessionLoad(projectName);
    stream.close();
    store.getState().setCurrentSessionId(sessionId);
    store.getState().setIsDraftSession(false);
    store.getState().resetTimeline();
    stream.clearPendingInteractions();
    store.getState().setError(null);
    store.getState().setMessagesLoading(true);

    loadedSessionId = null;
    try {
      await loadSession(projectName, sessionId, { signal });
      if (signal.aborted) return false;
      loadedSessionId = sessionId;
      return true;
    } catch (err) {
      if (!signal.aborted) {
        reportNonAbortError("assistant-session:switch", err, signal);
        store.getState().setError(t("session_load_failed"));
      }
      return false;
    } finally {
      if (!signal.aborted) store.getState().setMessagesLoading(false);
    }
  };

  const deleteSession = async (
    projectName: string | null,
    sessionId: string,
    t: TFunction<"dashboard">,
  ): Promise<boolean> => {
    if (!projectName) return false;
    const invalidatedForDelete = store.getState().currentSessionId === sessionId;
    const deleteKey = deletingKey(projectName, sessionId);
    if (invalidatedForDelete) {
      invalidateSession();
      deletingCurrent[deleteKey] = (deletingCurrent[deleteKey] ?? 0) + 1;
    }
    const operation = sessionOperation(projectName);
    const projectSignal = projectAbort?.signal;
    try {
      await API.deleteAssistantSession(projectName, sessionId);
      if (projectSignal?.aborted || projectAbortOwner !== projectName) return true;
      deletedSessionIds.add(sessionId);
      const sessions = store.getState().sessions.filter((s) => s.id !== sessionId);
      writeSessions(projectName, sessions);

      if (store.getState().currentSessionId === sessionId) {
        if (sessions.length > 0) {
          await switchSession(projectName, sessions[0].id, t);
        } else {
          abortSessionLoad();
          invalidateSession();
          stream.close();
          store.getState().setCurrentSessionId(null);
          store.getState().resetTimeline();
          store.getState().setError(null);
          store.getState().setSessionStatus(null);
          stream.clearPendingInteractions();
          store.getState().setMessagesLoading(false);
          stream.setStatus("idle");
          loadSessionDefaults(projectName, projectAbort?.signal);
        }
      }
      return true;
    } catch (err) {
      reportNonAbortError("assistant-session:delete", err, projectSignal);
      if (invalidatedForDelete && operation.isCurrent(sessionId)) {
        loadedSessionId = null;
        await switchSession(projectName, sessionId, t);
      }
      return false;
    } finally {
      if (invalidatedForDelete) {
        deletingCurrent[deleteKey] -= 1;
        if (deletingCurrent[deleteKey] === 0 && deferredRefresh.delete(deleteKey) && !projectSignal?.aborted) {
          refreshSessions(projectName);
        }
      }
    }
  };

  return {
    activateProject,
    handleResumeSignals,
    sessionOperation,
    invalidateSession,
    abortSessionLoad,
    writeSessions,
    refreshSessions,
    reconcileAfterStaleBranch,
    loadSessionDefaults,
    invalidateDefaults,
    getProjectSignal: () => projectAbort?.signal,
    markLoaded: (sessionId) => {
      loadedSessionId = sessionId;
    },
    createNewSession,
    retrySessionList,
    switchSession,
    deleteSession,
  };
}
