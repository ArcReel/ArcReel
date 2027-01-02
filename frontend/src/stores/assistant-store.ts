import { editSkillRefs } from "@/utils/agent/slash-commands";
import { create } from "zustand";
import type {
  AgentSessionConfig,
  AssistantSessionActivityPayload,
  ContextUsageSnapshot,
  DraftDeltaPayload,
  DraftState,
  FailureObservation,
  DraftRef,
  PendingApproval,
  PendingQuestion,
  QueuedMessage,
  SessionMeta,
  SessionStatus,
  SkillInfo,
  SkillReference,
  TimelineEntry,
  Turn,
} from "@/types";
import {
  applyDraftDelta,
  buildDraftTurn,
  collectCommittedMessageIds,
  createTimelineProjector,
  isDraftReplaced,
  mergeEntriesBySeq,
  type DraftMirror,
} from "@/utils/agent/entry-projection";

export type StartupFailureOrigin = "send" | "rewrite" | "summary_branch";

export type SessionResumeSignal =
  | { kind: "resumed"; projectName: string; sessionId: string }
  | { kind: "resync"; projectName: string; refreshList: boolean }
  | { kind: "list"; projectName: string };

export type { DraftRef } from "@/types/projects/focus";

export function draftRefKey(ref: DraftRef) {
  if (ref.kind === "asset") return `asset:${ref.asset_type}:${ref.asset_id}`;
  if (ref.kind === "shot") return `shot:${ref.episode_id}:${ref.shot_id}`;
  return `episode:${ref.episode_id}`;
}

interface ComposerDraft {
  skillRefs?: SkillReference[];
  text: string;
  references: DraftRef[];
  title?: string;
}

interface AssistantState {
  sessions: SessionMeta[];
  currentSessionId: string | null;

  entries: TimelineEntry[];
  draft: DraftMirror | null;
  draftRev: number;
  turns: Turn[];
  draftTurn: Turn | null;
  messagesLoading: boolean;
  historySeq: number | null;
  queuedMessages: QueuedMessage[];

  input: string;
  /** 未发送的输入框文字与引用，按项目与会话分开保存；面板关闭或切换会话后回来仍在。 */
  composerDrafts: Record<string, ComposerDraft>;
  composerFocus: { key: string; seq: number } | null;
  /** 当前会话已提交的画布引用。排队时保留，直到对应用户条目进入消息流才标记。 */
  submittedRefs: Record<string, DraftRef[]>;
  sending: boolean;
  interrupting: boolean;
  error: string | null;
  errorDetail: string | null;
  sessionListError: string | null;
  startupFailure: FailureObservation | null;
  startupFailureOrigin: StartupFailureOrigin | null;

  sessionStatus: SessionStatus | null;
  sessionConfig: AgentSessionConfig | null;
  contextUsage: ContextUsageSnapshot | null;
  switchingConfig: boolean;

  pendingQuestion: PendingQuestion | null;
  answeringQuestion: boolean;
  pendingApprovals: PendingApproval[];
  respondingApprovalId: string | null;

  skills: SkillInfo[];
  skillsRevision: number;
  refreshSkills: (options?: { fresh?: boolean; onFocus?: boolean }) => void;
  isDraftSession: boolean;

  sessionResumeSignals: SessionResumeSignal[];
  /** 按会话缓存最近活动与标题（LRU 有界），供列表刷新对齐请求期间到达的事件。 */
  sessionActivities: Record<string, AssistantSessionActivityPayload>;
  sessionTitles: Record<string, { title: string }>;
  getSessionActivitySeq: () => number;
  getSessionActivitySince: (id: string, sinceSeq: number) => AssistantSessionActivityPayload | undefined;
  getSessionTitleSince: (id: string, sinceSeq: number) => { title: string } | undefined;
  clearSessionActivityCache: () => void;
  applySessionTitle: (id: string, title: string) => void;

  setSessions: (sessions: SessionMeta[]) => void;
  setCurrentSessionId: (id: string | null) => void;
  setEntries: (entries: TimelineEntry[]) => void;
  appendEntry: (entry: TimelineEntry) => void;
  setDraftSnapshot: (draft: DraftState | null, rev: number) => void;
  applyDeltas: (payloads: DraftDeltaPayload[]) => void;
  clearDraft: () => void;
  resetTimeline: () => void;
  setMessagesLoading: (loading: boolean) => void;
  beginHistory: () => void;
  settleHistory: () => void;
  setQueuedMessages: (messages: QueuedMessage[]) => void;
  upsertQueuedMessage: (message: QueuedMessage) => void;
  removeQueuedMessage: (id: string) => void;
  setInput: (input: string) => void;
  setComposerDraft: (key: string, text: string, selection?: SkillReference, cursor?: number) => void;
  prefillComposerDraft: (key: string, prompt: string, options?: { reference?: DraftRef; title?: string }) => void;
  acceptComposerDraft: (key: string, submitted: ComposerDraft, target: string) => void;
  setComposerReference: (key: string, reference: DraftRef) => void;
  removeComposerReference: (key: string, reference: DraftRef) => void;
  setSending: (sending: boolean) => void;
  setInterrupting: (interrupting: boolean) => void;
  setError: (error: string | null, detail?: string | null) => void;
  setSessionListError: (error: string | null) => void;
  setStartupFailure: (failure: FailureObservation | null, origin?: StartupFailureOrigin) => void;
  setSessionStatus: (status: SessionStatus | null) => void;
  setSessionConfig: (config: AgentSessionConfig | null) => void;
  setContextUsage: (usage: ContextUsageSnapshot | null) => void;
  setSwitchingConfig: (switching: boolean) => void;
  updateSessionMeta: (session: SessionMeta) => void;
  setPendingQuestion: (question: PendingQuestion | null) => void;
  setAnsweringQuestion: (answering: boolean) => void;
  replacePendingApprovals: (approvals: PendingApproval[]) => void;
  upsertPendingApproval: (approval: PendingApproval) => void;
  removePendingApproval: (id: string) => void;
  clearPendingApprovals: () => void;
  setRespondingApprovalId: (id: string | null) => void;
  setSkills: (skills: SkillInfo[]) => void;
  setIsDraftSession: (draft: boolean) => void;
  requestSessionResync: (projectName: string, refreshList?: boolean) => void;
  /** 项目事件流报来的会话状态；不认识的会话（别的窗口新建）改为重新拉取列表。 */
  applySessionActivity: (payload: AssistantSessionActivityPayload) => void;
  takeSessionResumeSignals: () => SessionResumeSignal[];
}

export function hasActiveQueuedMessages(state: AssistantState): boolean {
  return state.queuedMessages.some((message) => message.state !== "unknown");
}

/** 输入框草稿的归属：同一项目里每个会话（新会话为 draft）各有一份。 */
export function composerDraftKey(project: string | null, sessionId: string | null): string {
  return `${project ?? ""}:${sessionId ?? "draft"}`;
}

const MAX_SESSION_ACTIVITY_CACHE = 256;
const MAX_SESSION_TITLE_CACHE = 256;
const MAX_SESSION_RESUME_SIGNALS = 64;

function resumeSignalKey(signal: SessionResumeSignal): string {
  if (signal.kind === "resumed") return `resumed:${signal.projectName}:${signal.sessionId}`;
  if (signal.kind === "resync") return `resync:${signal.projectName}:${signal.refreshList ? "1" : "0"}`;
  return `list:${signal.projectName}`;
}

export const useAssistantStore = create<AssistantState>((set, get) => {
  let projector = createTimelineProjector();
  let projectorSource: TimelineEntry[] | null = null;
  let committedIds = new Set<string>();
  let committedSource: TimelineEntry[] | null = null;
  let settledQueuedIds = new Set<string>();
  let activitySeq = 0;
  let activitySeqById = new Map<string, number>();
  let titleSeqById = new Map<string, number>();
  let activitiesOwner: Record<string, AssistantSessionActivityPayload> | null = null;
  let titlesOwner: Record<string, { title: string }> | null = null;
  let resumeSignalKeys = new Set<string>();
  let resumeSignalsOwner: SessionResumeSignal[] | null = null;

  const syncActivityCache = (activities: Record<string, AssistantSessionActivityPayload>) => {
    if (activitiesOwner === activities) return;
    activitySeqById = new Map<string, number>();
    const keys = Object.keys(activities);
    if (keys.length > 0) {
      const seq = ++activitySeq;
      for (const key of keys) activitySeqById.set(key, seq);
    }
    activitiesOwner = activities;
  };

  const syncTitleCache = (titles: Record<string, { title: string }>) => {
    if (titlesOwner === titles) return;
    titleSeqById = new Map<string, number>();
    const keys = Object.keys(titles);
    if (keys.length > 0) {
      const seq = ++activitySeq;
      for (const key of keys) titleSeqById.set(key, seq);
    }
    titlesOwner = titles;
  };

  const syncResumeSignals = (signals: SessionResumeSignal[]) => {
    if (resumeSignalsOwner === signals) return;
    resumeSignalKeys = new Set(signals.map(resumeSignalKey));
    resumeSignalsOwner = signals;
  };

  const recordActivity = (
    activities: Record<string, AssistantSessionActivityPayload>,
    id: string,
    activity: AssistantSessionActivityPayload,
  ) => {
    syncActivityCache(activities);
    activitySeq += 1;
    activitySeqById.delete(id);
    activitySeqById.set(id, activitySeq);
    activities[id] = activity;
    while (activitySeqById.size > MAX_SESSION_ACTIVITY_CACHE) {
      const oldest = activitySeqById.keys().next().value;
      if (oldest === undefined) break;
      activitySeqById.delete(oldest);
      delete activities[oldest];
    }
  };

  const recordTitle = (titles: Record<string, { title: string }>, id: string, title: string) => {
    syncTitleCache(titles);
    activitySeq += 1;
    titleSeqById.delete(id);
    titleSeqById.set(id, activitySeq);
    titles[id] = { title };
    while (titleSeqById.size > MAX_SESSION_TITLE_CACHE) {
      const oldest = titleSeqById.keys().next().value;
      if (oldest === undefined) break;
      titleSeqById.delete(oldest);
      delete titles[oldest];
    }
  };

  const enqueueResumeSignals = (
    current: SessionResumeSignal[],
    incoming: SessionResumeSignal[],
  ): SessionResumeSignal[] | null => {
    syncResumeSignals(current);
    const additions: SessionResumeSignal[] = [];
    for (const signal of incoming) {
      const key = resumeSignalKey(signal);
      if (resumeSignalKeys.has(key)) continue;
      resumeSignalKeys.add(key);
      additions.push(signal);
    }
    if (additions.length === 0) return null;
    let next = current.length === 0 ? additions : [...current, ...additions];
    if (next.length > MAX_SESSION_RESUME_SIGNALS) {
      const overflow = next.length - MAX_SESSION_RESUME_SIGNALS;
      for (let i = 0; i < overflow; i += 1) {
        resumeSignalKeys.delete(resumeSignalKey(next[i]));
      }
      next = next.slice(overflow);
    }
    resumeSignalsOwner = next;
    return next;
  };

  const withoutQueued = (messages: QueuedMessage[], id: string): QueuedMessage[] => {
    settledQueuedIds.add(id);
    return messages.some((m) => m.id === id) ? messages.filter((m) => m.id !== id) : messages;
  };

  const projectEntries = (base: TimelineEntry[], next: TimelineEntry[]): Turn[] => {
    if (projectorSource !== base) {
      projector = createTimelineProjector();
    }
    const turns = projector.project(next);
    projectorSource = next;
    return turns;
  };

  const committedFor = (entries: TimelineEntry[]): Set<string> => {
    if (committedSource !== entries) {
      committedIds = collectCommittedMessageIds(entries);
      committedSource = entries;
    }
    return committedIds;
  };

  return {
    sessions: [],
    currentSessionId: null,
    entries: [],
    draft: null,
    draftRev: 0,
    turns: [],
    draftTurn: null,
    messagesLoading: false,
    historySeq: -1,
    queuedMessages: [],
    input: "",
    composerDrafts: {},
    composerFocus: null,
    submittedRefs: {},
    sending: false,
    interrupting: false,
    error: null,
    errorDetail: null,
    sessionListError: null,
    startupFailure: null,
    startupFailureOrigin: null,
    sessionStatus: null,
    sessionConfig: null,
    contextUsage: null,
    switchingConfig: false,
    pendingQuestion: null,
    answeringQuestion: false,
    pendingApprovals: [],
    respondingApprovalId: null,
    skills: [],
    skillsRevision: 0,
    refreshSkills: () => {},
    isDraftSession: false,
    sessionResumeSignals: [],
    sessionActivities: {},
    sessionTitles: {},
    getSessionActivitySeq: () => {
      const state = get();
      syncActivityCache(state.sessionActivities);
      syncTitleCache(state.sessionTitles);
      return activitySeq;
    },
    getSessionActivitySince: (id, sinceSeq) => {
      const state = get();
      syncActivityCache(state.sessionActivities);
      const seq = activitySeqById.get(id);
      return seq !== undefined && seq > sinceSeq ? state.sessionActivities[id] : undefined;
    },
    getSessionTitleSince: (id, sinceSeq) => {
      const state = get();
      syncTitleCache(state.sessionTitles);
      const seq = titleSeqById.get(id);
      return seq !== undefined && seq > sinceSeq ? state.sessionTitles[id] : undefined;
    },
    clearSessionActivityCache: () => {
      activitySeqById = new Map();
      titleSeqById = new Map();
      const sessionActivities: Record<string, AssistantSessionActivityPayload> = {};
      const sessionTitles: Record<string, { title: string }> = {};
      activitiesOwner = sessionActivities;
      titlesOwner = sessionTitles;
      set({ sessionActivities, sessionTitles });
    },
    applySessionTitle: (id, title) => {
      const state = get();
      recordTitle(state.sessionTitles, id, title);
      const idx = state.sessions.findIndex((s) => s.id === id);
      if (idx >= 0 && state.sessions[idx].title !== title) {
        const nextSessions = state.sessions.slice();
        nextSessions[idx] = { ...state.sessions[idx], title };
        set({ sessions: nextSessions });
      }
    },

    setSessions: (sessions) => set({ sessions }),
    setCurrentSessionId: (id) => set({ currentSessionId: id }),

    setEntries: (entries) => {
      const prevEntries = get().entries;
      const merged = mergeEntriesBySeq(prevEntries, entries);
      const draft = get().draft;
      committedIds = collectCommittedMessageIds(merged);
      committedSource = merged;
      set({
        entries: merged,
        turns: projectEntries(prevEntries, merged),
        draftTurn: buildDraftTurn(draft, isDraftReplaced(draft, committedIds)),
      });
    },
    appendEntry: (entry) => {
      const { entries, draft } = get();
      const lastSeq = entries.length > 0 ? entries[entries.length - 1].seq : -1;
      if (entry.seq <= lastSeq) return;
      const next = [...entries, entry];
      const ids = committedFor(entries);
      if (entry.type === "assistant" && entry.message_id != null) ids.add(entry.message_id);
      committedSource = next;
      const draftReplaced =
        draft !== null &&
        entry.type === "assistant" &&
        entry.message_id != null &&
        entry.message_id === draft.message_id;
      const nextDraft = draftReplaced ? null : draft;
      const queuedMessages =
        entry.type === "user" && entry.uuid ? withoutQueued(get().queuedMessages, entry.uuid) : get().queuedMessages;
      set({
        entries: next,
        draft: nextDraft,
        queuedMessages,
        turns: projectEntries(entries, next),
        draftTurn: buildDraftTurn(nextDraft, isDraftReplaced(nextDraft, ids)),
      });
    },
    setDraftSnapshot: (draft, rev) => {
      const mirror: DraftMirror | null = draft
        ? { ...draft, content: [...(draft.content ?? [])], toolJson: { ...(draft.tool_json ?? {}) } }
        : null;
      set({
        draft: mirror,
        draftRev: rev,
        draftTurn: buildDraftTurn(mirror, isDraftReplaced(mirror, committedFor(get().entries))),
      });
    },
    applyDeltas: (payloads) => {
      if (payloads.length === 0) return;
      const { draft, draftRev, entries } = get();
      let nextDraft = draft;
      let nextRev = draftRev;
      let applied = false;
      for (const payload of payloads) {
        if (typeof payload.rev !== "number" || payload.rev <= nextRev) continue;
        nextDraft = applyDraftDelta(nextDraft, payload);
        nextRev = payload.rev;
        applied = true;
      }
      if (!applied) return;
      set({
        draft: nextDraft,
        draftRev: nextRev,
        draftTurn: buildDraftTurn(nextDraft, isDraftReplaced(nextDraft, committedFor(entries))),
      });
    },
    clearDraft: () => set({ draft: null, draftTurn: null }),
    resetTimeline: () => {
      projector = createTimelineProjector();
      projectorSource = null;
      committedIds = new Set<string>();
      committedSource = null;
      settledQueuedIds = new Set<string>();
      set({
        entries: [],
        queuedMessages: [],
        submittedRefs: {},
        draft: null,
        draftRev: 0,
        turns: [],
        draftTurn: null,
        historySeq: -1,
        startupFailure: null,
        startupFailureOrigin: null,
        interrupting: false,
        sessionConfig: null,
        contextUsage: null,
      });
    },

    setMessagesLoading: (loading) => set({ messagesLoading: loading }),
    beginHistory: () => set({ historySeq: null }),
    settleHistory: () => {
      const { historySeq, entries } = get();
      if (historySeq === null) set({ historySeq: entries.at(-1)?.seq ?? -1 });
    },
    setQueuedMessages: (messages) => set({ queuedMessages: messages }),
    upsertQueuedMessage: (message) => {
      const { queuedMessages, entries } = get();
      if (settledQueuedIds.has(message.id) || entries.some((e) => e.uuid === message.id)) return;
      const index = queuedMessages.findIndex((m) => m.id === message.id);
      set({
        queuedMessages:
          index < 0
            ? [...queuedMessages, message]
            : queuedMessages.map((m, i) => (i === index ? message : m)),
      });
    },
    removeQueuedMessage: (id) => {
      const queuedMessages = withoutQueued(get().queuedMessages, id);
      if (queuedMessages !== get().queuedMessages) set({ queuedMessages });
    },
    setInput: (input) => set({ input }),
    setComposerDraft: (key, text, selection, cursor) => {
      const drafts = get().composerDrafts;
      const next = { ...drafts };
      const references = drafts[key]?.references ?? [];
      const skillRefs = editSkillRefs(drafts[key]?.text ?? "", text, drafts[key]?.skillRefs, cursor)
        .filter(ref => !selection || ref.end <= selection.start || ref.start >= selection.end);
      if (selection) skillRefs.push(selection);
      const title = text.trim() ? drafts[key]?.title : undefined;
      if (!text && !references.length) delete next[key];
      else next[key] = { text, references, ...(skillRefs.length ? { skillRefs } : {}), ...(title ? { title } : {}) };
      set({ composerDrafts: next });
    },
    prefillComposerDraft: (key, prompt, options) => {
      const drafts = get().composerDrafts;
      const prev = drafts[key];
      const text = prev?.text ?? "";
      const nextText = text.includes(prompt) ? text : [text.trimEnd(), prompt].filter(Boolean).join("\n");
      const references = prev?.references ?? [];
      const ref = options?.reference;
      const baseRefs = !text.trim() && ref?.kind === "episode"
        ? references.filter(item => item.kind !== "episode") : references;
      const nextRefs = ref && !baseRefs.some(item => draftRefKey(item) === draftRefKey(ref))
        ? [...baseRefs, ref] : baseRefs;
      const title = options?.title ?? prev?.title;
      set({
        composerDrafts: { ...drafts, [key]: { ...prev, text: nextText, references: nextRefs, ...(title ? { title } : {}) } },
        composerFocus: { key, seq: (get().composerFocus?.seq ?? 0) + 1 },
      });
    },
    acceptComposerDraft: (key, submitted, target) => {
      const drafts = get().composerDrafts;
      const draft = drafts[key];
      if (!draft) return;
      const sent = submitted.text.trimEnd();
      // 预填会去掉末尾空白再换行追加。被替换的草稿不属于本次发送。
      if (sent && draft.text !== submitted.text && !draft.text.startsWith(`${sent}\n`)) return;
      const text = draft.text.slice(sent.length).trimStart();
      const next = { ...drafts };
      delete next[key];
      // 目标已有独立草稿时，保留两份各自的引用。
      const destination = drafts[target] ? key : target;
      const references = draft.references.filter(ref => !submitted.references.includes(ref));
      const skillRefs = editSkillRefs(draft.text, text, draft.skillRefs, 0);
      if (text || references.length) next[destination] = { references, text, ...(skillRefs.length ? { skillRefs } : {}) };
      set({ composerDrafts: next });
    },
    setComposerReference: (key, reference) => {
      const drafts = get().composerDrafts;
      const draft = drafts[key] ?? { text: "", references: [] };
      if (draft.references.some(ref => draftRefKey(ref) === draftRefKey(reference))) return;
      set({ composerDrafts: { ...drafts, [key]: { ...draft, references: [...draft.references, reference] } } });
    },
    removeComposerReference: (key, reference) => {
      const next = { ...get().composerDrafts };
      const draft = next[key];
      if (!draft) return;
      const references = draft.references.filter(ref => draftRefKey(ref) !== draftRefKey(reference));
      if (draft.text || references.length) next[key] = { ...draft, references };
      else delete next[key];
      set({ composerDrafts: next });
    },
    setSending: (sending) => set({ sending }),
    setInterrupting: (interrupting) => set({ interrupting }),
    setError: (error, errorDetail = null) => set({ error, errorDetail }),
    setSessionListError: (sessionListError) => set({ sessionListError }),
    setStartupFailure: (failure, origin = "send") =>
      set({ startupFailure: failure, startupFailureOrigin: failure ? origin : null }),
    setSessionStatus: (status) => set({ sessionStatus: status }),
    setSessionConfig: (config) => set({ sessionConfig: config }),
    setContextUsage: (usage) => set({ contextUsage: usage }),
    setSwitchingConfig: (switching) => set({ switchingConfig: switching }),
    updateSessionMeta: (session) =>
      set((s) => ({
        sessions: s.sessions.some((item) => item.id === session.id)
          ? s.sessions.map((item) => (item.id === session.id ? { ...item, ...session } : item))
          : s.sessions,
      })),
    setPendingQuestion: (question) => set({ pendingQuestion: question }),
    setAnsweringQuestion: (answering) => set({ answeringQuestion: answering }),
    replacePendingApprovals: (pendingApprovals) => set(({ respondingApprovalId }) => ({
      pendingApprovals,
      respondingApprovalId: pendingApprovals.some((item) => item.approval_id === respondingApprovalId)
        ? respondingApprovalId : null,
    })),
    upsertPendingApproval: (approval) => set(({ pendingApprovals }) => {
      const index = pendingApprovals.findIndex((item) => item.approval_id === approval.approval_id);
      return {
        pendingApprovals: index < 0
          ? [...pendingApprovals, approval]
          : pendingApprovals.map((item, i) => i === index ? approval : item),
      };
    }),
    removePendingApproval: (id) => set(({ pendingApprovals, respondingApprovalId }) => ({
      pendingApprovals: pendingApprovals.filter((item) => item.approval_id !== id),
      respondingApprovalId: respondingApprovalId === id ? null : respondingApprovalId,
    })),
    clearPendingApprovals: () => set({ pendingApprovals: [], respondingApprovalId: null }),
    setRespondingApprovalId: (respondingApprovalId) => set({ respondingApprovalId }),
    setSkills: (skills) => set({ skills: skills.filter((skill) => skill.user_invocable !== false) }),
    setIsDraftSession: (draft) => set({ isDraftSession: draft }),
    requestSessionResync: (projectName, refreshList = true) => {
      const next = enqueueResumeSignals(get().sessionResumeSignals, [
        { kind: "resync", projectName, refreshList },
      ]);
      if (next !== null) set({ sessionResumeSignals: next });
    },
    applySessionActivity: (activity) => {
      const { project_name: projectName, session_id: id, resumed, ...runtime } = activity;
      const state = get();
      recordActivity(state.sessionActivities, id, activity);
      if (activity.title !== undefined) {
        recordTitle(state.sessionTitles, id, activity.title);
      }

      const { sessions, sessionResumeSignals } = state;
      const idx = sessions.findIndex((s) => s.id === id);
      let nextSessions: SessionMeta[] | null = null;
      if (idx >= 0) {
        const existing = sessions[idx];
        let changed = false;
        for (const [key, value] of Object.entries(runtime)) {
          if ((existing as unknown as Record<string, unknown>)[key] !== value) {
            changed = true;
            break;
          }
        }
        if (changed) {
          nextSessions = sessions.slice();
          nextSessions[idx] = { ...existing, ...runtime };
        }
      }

      const incoming: SessionResumeSignal[] = [];
      if (resumed) incoming.push({ kind: "resumed", projectName, sessionId: id });
      if (idx < 0) incoming.push({ kind: "list", projectName });
      const nextSignals = incoming.length > 0 ? enqueueResumeSignals(sessionResumeSignals, incoming) : null;

      if (nextSessions !== null || nextSignals !== null) {
        set({
          ...(nextSessions !== null ? { sessions: nextSessions } : {}),
          ...(nextSignals !== null ? { sessionResumeSignals: nextSignals } : {}),
        });
      }
    },
    takeSessionResumeSignals: () => {
      const signals = get().sessionResumeSignals;
      if (signals.length > 0) {
        const empty: SessionResumeSignal[] = [];
        resumeSignalKeys = new Set();
        resumeSignalsOwner = empty;
        set({ sessionResumeSignals: empty });
      }
      return signals;
    },
  };
});
