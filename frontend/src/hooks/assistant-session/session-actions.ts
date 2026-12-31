import type { TFunction } from "i18next";
import { AgentFailureError, API } from "@/api";
import type { ComposerAttachment } from "@/hooks/useImageAttachments";
import { useAppStore } from "@/stores/app-store";
import { composerDraftKey, hasActiveQueuedMessages } from "@/stores/assistant-store";
import type {
  AgentSessionConfigPatch,
  ApprovalDecision,
  MessageAttachment,
  QueuedMessage,
  QueuedMessageAction,
} from "@/types";
import { errMsg, fallbackOnNonAbort } from "@/utils/async";
import { isCompactCommand } from "@/utils/agent/slash-commands";
import { uid } from "@/utils/id";
import {
  buildDraftSessionConfigArg,
  buildOptimisticBranchSession,
  buildOptimisticNewSession,
  configErrorDetail,
  defaultsResponseToConfig,
  lastEntrySeq,
  parseContextUsage,
  sessionMetaToConfig,
  toMessageAttachments,
} from "./protocol";
import type { AssistantSessionLifecycle } from "./session-lifecycle";
import type { AssistantStoreApi, AssistantStreamController } from "./stream-controller";

export interface AssistantSessionActions {
  sendMessage: (
    projectName: string | null,
    content: string,
    t: TFunction<"dashboard">,
    files?: ComposerAttachment[],
    draftKey?: string,
    episodeId?: number,
    title?: string,
  ) => Promise<boolean>;
  renameSession: (
    projectName: string | null,
    sessionId: string,
    title: string,
    t: TFunction<"dashboard">,
  ) => Promise<boolean>;
  rewriteMessage: (
    projectName: string | null,
    anchorEntryUuid: string,
    content: string,
    t: TFunction<"dashboard">,
    files?: MessageAttachment[],
  ) => Promise<boolean>;
  branchFromSummary: (projectName: string | null, t: TFunction<"dashboard">, content?: string) => Promise<boolean>;
  answerQuestion: (
    projectName: string | null,
    questionId: string,
    answers: Record<string, string>,
  ) => Promise<void>;
  respondApproval: (
    projectName: string | null,
    approvalId: string,
    decision: ApprovalDecision,
    t: TFunction<"dashboard">,
    feedback?: string | null,
  ) => Promise<void>;
  updateQueuedMessage: (
    projectName: string | null,
    message: QueuedMessage,
    action: QueuedMessageAction,
    t: TFunction<"dashboard">,
  ) => Promise<boolean>;
  interrupt: (projectName: string | null) => Promise<void>;
  updateSessionConfig: (
    projectName: string | null,
    patch: AgentSessionConfigPatch,
    t: TFunction<"dashboard">,
  ) => Promise<boolean>;
}

export function createAssistantSessionActions(deps: {
  store: AssistantStoreApi;
  stream: AssistantStreamController;
  lifecycle: AssistantSessionLifecycle;
}): AssistantSessionActions {
  const { store, stream, lifecycle } = deps;

  let failedSend: { clientKey: string; signature: string } | null = null;
  let rewriteAttempt: { clientKey: string; signature: string } | null = null;
  const summaryBranchAttempts = new Map<string, { clientKey: string }>();

  const notifyReasoningEffortReset = (
    t: TFunction<"dashboard">,
    reset: boolean | undefined,
    resetFrom: string | null | undefined,
  ) => {
    if (!reset || !resetFrom) return;
    useAppStore.getState().pushToast(
      t("agent_reasoning_effort_reset_toast", {
        effort: t(`pm_cap_reasoning_effort_${resetFrom}`),
      }),
      "info",
    );
  };

  const sendMessage = async (
    projectName: string | null,
    content: string,
    t: TFunction<"dashboard">,
    files?: ComposerAttachment[],
    draftKey?: string,
    episodeId?: number,
    title?: string,
  ): Promise<boolean> => {
    if ((!content.trim() && (!files || files.length === 0)) || store.getState().sending) {
      return false;
    }

    const operation = lifecycle.sessionOperation(projectName);
    if (!projectName || !operation.isCurrent()) return false;
    let { sessionId } = operation;
    if (draftKey && draftKey !== composerDraftKey(projectName, sessionId)) return false;
    const draft = draftKey ? store.getState().composerDrafts[draftKey] : undefined;
    const engineKind = store.getState().sessionConfig?.engine_kind;
    const compact = !files?.length && isCompactCommand(content, engineKind);
    const references = compact ? [] : [...(draft?.references ?? [])];
    if (!compact && episodeId !== undefined) {
      if (references.some(ref => ref.kind !== "asset" && ref.episode_id !== episodeId)) {
        useAppStore.getState().pushToast(t("authoring_episode_conflict", { episode: episodeId }), "warning");
        return false;
      }
      if (!references.some(ref => ref.kind === "episode")) {
        references.unshift({ kind: "episode", episode_id: episodeId });
      }
    }
    store.getState().setSending(true);
    store.getState().setError(null);
    store.getState().setStartupFailure(null);

    const filePayload = toMessageAttachments(files);
    const signature = JSON.stringify([projectName, sessionId, content.trim(), filePayload ?? [], references, title]);
    const clientKey = failedSend?.signature === signature ? failedSend.clientKey : uid();

    const draftConfig = !sessionId ? store.getState().sessionConfig : null;
    const sessionConfigArg = buildDraftSessionConfigArg(draftConfig);

    try {
      const result = await API.sendAssistantMessage(
        projectName, content, sessionId, filePayload, clientKey, sessionConfigArg, references, title,
      );

      const current = operation.isCurrent(sessionId);
      // 旧会话的回执只能清除它已被接收的重试键，保留新会话的失败记录。
      if (current || failedSend?.clientKey === clientKey) failedSend = null;
      if (!current) return false;
      lifecycle.abortSessionLoad();
      store.getState().setMessagesLoading(false);

      const returnedSessionId = result.session_id;
      const entryId = result.entry?.uuid ?? result.queued_message?.id;
      if (entryId && references.length) {
        store.setState(s => ({ submittedRefs: { ...s.submittedRefs, [entryId]: references } }));
      }
      // 首条消息先移交余稿再公布 ID，路由切换和补读消息都可能早于 sendMessage 返回。
      if (draftKey && draft) {
        const target = sessionId ? draftKey : composerDraftKey(projectName, returnedSessionId);
        store.getState().acceptComposerDraft(draftKey, { ...draft, references }, target);
      }
      if (!sessionId) {
        const newSession = buildOptimisticNewSession(
          projectName,
          returnedSessionId,
          content,
          draftConfig,
          files?.some(file => "attachment_id" in file) ? t("chat_media_title") : t("image_message_session_title"),
          undefined,
          title,
        );
        newSession.episode_id = episodeId ?? null;
        store.getState().setCurrentSessionId(returnedSessionId);
        // 首轮活动可能早于发送回执，侧栏已读到的会话和待确认状态优先。
        const { sessions, sessionActivities } = store.getState();
        if (!sessions.some((session) => session.id === returnedSessionId)) {
          const activity = sessionActivities[returnedSessionId];
          if (activity) {
            if (activity.title) newSession.title = activity.title;
            newSession.status = activity.status;
            newSession.attention = activity.attention;
            newSession.activity = activity.activity;
            newSession.last_outcome = activity.last_outcome;
            newSession.process_status = activity.process_status;
          }
          lifecycle.writeSessions(projectName, [newSession, ...sessions]);
        }
        store.getState().setIsDraftSession(false);
        lifecycle.markLoaded(returnedSessionId);
        sessionId = returnedSessionId;
      }

      if (!operation.isCurrent(sessionId)) return false;

      if (result.entry) {
        const lastSeq = lastEntrySeq(store.getState().entries);
        if (result.entry.seq > lastSeq + 1) {
          const gap = await API.listAssistantEntries(projectName, sessionId, lastSeq, {
            signal: operation.signal,
          }).catch(fallbackOnNonAbort("assistant-session:fill-gap", null, operation.signal));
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
      const statusCursor = stream.getStatusCursor();
      if (
        (!acceptedId || acceptedEntry) &&
        (!acceptedEntry || statusCursor?.sessionId !== sessionId || statusCursor.seq < acceptedEntry.seq)
      ) {
        stream.setStatus("running");
        store.getState().setSessionStatus("running");
      }
      store.getState().setSending(false);
      stream.connect(projectName, sessionId);
      return true;
    } catch (err) {
      if (!operation.isCurrent(sessionId)) return false;
      failedSend = { clientKey, signature };
      if (err instanceof AgentFailureError) {
        store.getState().setStartupFailure(err.failure);
      } else {
        store.getState().setError(errMsg(err, "发送失败"));
      }
      store.getState().setSending(false);
      return false;
    }
  };

  const renameSession: AssistantSessionActions["renameSession"] = async (projectName, sessionId, title, t) => {
    if (!projectName) return false;
    try {
      const result = await API.updateAssistantSessionTitle(projectName, sessionId, title);
      store.getState().applySessionTitle(sessionId, result.title);
      return true;
    } catch (error) {
      useAppStore.getState().pushToast(t("session_title_update_failed", { message: errMsg(error) }), "error");
      return false;
    }
  };

  const rewriteMessage = async (
    projectName: string | null,
    anchorEntryUuid: string,
    content: string,
    t: TFunction<"dashboard">,
    files?: MessageAttachment[],
  ): Promise<boolean> => {
    const originSessionId = store.getState().currentSessionId;
    if (!projectName || !originSessionId) return false;
    if (!content.trim() && (!files || files.length === 0)) return false;
    if (store.getState().sending) return false;

    const operation = lifecycle.sessionOperation(projectName);
    const projectSignal = lifecycle.getProjectSignal();
    if (!operation.isCurrent()) return false;
    store.getState().setSending(true);
    store.getState().setError(null);
    store.getState().setStartupFailure(null);

    const signature = JSON.stringify([projectName, originSessionId, anchorEntryUuid, content.trim(), files ?? []]);
    const clientKey = rewriteAttempt?.signature === signature ? rewriteAttempt.clientKey : uid();
    rewriteAttempt = { clientKey, signature };

    try {
      const result = await API.rewriteAssistantMessage(
        projectName,
        originSessionId,
        anchorEntryUuid,
        content,
        files,
        clientKey,
      );

      if (!operation.isCurrent()) {
        if (!projectSignal?.aborted) lifecycle.reconcileAfterStaleBranch(projectName, originSessionId);
        return false;
      }
      rewriteAttempt = null;

      const newSessionId = result.session_id;
      const sessions = store.getState().sessions;
      const origin = sessions.find((s) => s.id === originSessionId);
      const branch = buildOptimisticBranchSession(
        projectName,
        newSessionId,
        origin,
        store.getState().sessionConfig,
        true,
      );
      lifecycle.writeSessions(projectName, [
        branch,
        ...sessions.filter((s) => s.id !== newSessionId).map((s) =>
          s.id === originSessionId ? { ...s, archived_readonly: true } : s,
        ),
      ]);
      store.getState().setSending(false);

      await lifecycle.switchSession(projectName, newSessionId, t);
      return true;
    } catch (err) {
      if (!operation.isCurrent()) {
        if (!projectSignal?.aborted) lifecycle.reconcileAfterStaleBranch(projectName, originSessionId);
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
  };

  const branchFromSummary = async (
    projectName: string | null,
    t: TFunction<"dashboard">,
    content = "",
  ): Promise<boolean> => {
    const originSessionId = store.getState().currentSessionId;
    if (!projectName || !originSessionId || store.getState().sending) return false;

    const operation = lifecycle.sessionOperation(projectName);
    const projectSignal = lifecycle.getProjectSignal();
    if (!operation.isCurrent()) return false;
    store.getState().setSending(true);
    store.getState().setError(null);
    store.getState().setStartupFailure(null);

    const signature = JSON.stringify([projectName, originSessionId, content]);
    const existing = summaryBranchAttempts.get(signature);
    const attempt = { clientKey: existing?.clientKey ?? uid() };
    summaryBranchAttempts.set(signature, attempt);

    try {
      const result = await API.branchAssistantSessionFromSummary(
        projectName,
        originSessionId,
        content,
        undefined,
        undefined,
        attempt.clientKey,
      );
      if (summaryBranchAttempts.get(signature) === attempt) {
        summaryBranchAttempts.delete(signature);
      }
      if (!operation.isCurrent()) {
        if (!projectSignal?.aborted) lifecycle.reconcileAfterStaleBranch(projectName, originSessionId);
        return false;
      }

      const newSessionId = result.session_id;
      const sessions = store.getState().sessions;
      const origin = sessions.find((s) => s.id === originSessionId);
      const branch = buildOptimisticBranchSession(
        projectName,
        newSessionId,
        origin,
        store.getState().sessionConfig,
        false,
      );
      lifecycle.writeSessions(projectName, [branch, ...sessions.filter((s) => s.id !== newSessionId)]);
      store.getState().setSending(false);

      await lifecycle.switchSession(projectName, newSessionId, t);
      return true;
    } catch (err) {
      if (!operation.isCurrent()) {
        if (!projectSignal?.aborted) lifecycle.reconcileAfterStaleBranch(projectName, originSessionId);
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
  };

  const answerQuestion = async (
    projectName: string | null,
    questionId: string,
    answers: Record<string, string>,
  ) => {
    const operation = lifecycle.sessionOperation(projectName);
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
  };

  const respondApproval = async (
    projectName: string | null,
    approvalId: string,
    decision: ApprovalDecision,
    t: TFunction<"dashboard">,
    feedback?: string | null,
  ) => {
    const operation = lifecycle.sessionOperation(projectName);
    const { sessionId } = operation;
    if (!projectName || !sessionId || !operation.isCurrent()) return;

    const state = store.getState();
    if (state.respondingApprovalId || !state.pendingApprovals.some((item) => item.approval_id === approvalId)) return;
    state.setRespondingApprovalId(approvalId);
    state.setError(null);

    try {
      await API.respondAssistantApproval(projectName, sessionId, approvalId, decision, feedback);
      if (!operation.isCurrent()) return;
      stream.removeApproval(approvalId);
    } catch (err) {
      if (!operation.isCurrent() || store.getState().respondingApprovalId !== approvalId) return;
      store.getState().setRespondingApprovalId(null);
      store.getState().setError(errMsg(err, t("agent_approval_respond_failed")));
    }
  };

  const updateQueuedMessage = async (
    projectName: string | null,
    message: QueuedMessage,
    action: QueuedMessageAction,
    t: TFunction<"dashboard">,
  ) => {
    const operation = lifecycle.sessionOperation(projectName);
    const { sessionId } = operation;
    if (!projectName || !sessionId || !operation.isCurrent()) return false;
    try {
      const result = await API.updateQueuedMessage(projectName, sessionId, message, action);
      if (!operation.isCurrent()) return false;
      if (action === "delete" || (typeof action === "object" && "text" in action)) {
        const submittedRefs = { ...store.getState().submittedRefs };
        delete submittedRefs[message.id];
        store.setState({ submittedRefs });
      }
      if (result.outcome === "next") useAppStore.getState().pushToast(t("queued_message_next"), "info");
      return true;
    } catch (err) {
      if (operation.isCurrent()) store.getState().setError(errMsg(err, t("queued_message_update_failed")));
      return false;
    }
  };

  const interrupt = async (projectName: string | null) => {
    const operation = lifecycle.sessionOperation(projectName);
    const { sessionId } = operation;
    if (!projectName || !sessionId || !operation.isCurrent()) return;
    // 重连时审批和提问可能先于运行状态到达，此时仍要能停止这一轮。
    const { pendingApprovals, pendingQuestion } = store.getState();
    if (stream.getStatus() !== "running" && !pendingApprovals.length && !pendingQuestion) return;

    store.getState().setInterrupting(true);
    try {
      await API.interruptAssistantSession(projectName, sessionId);
    } catch (err) {
      if (!operation.isCurrent()) return;
      store.getState().setError(errMsg(err, "中断失败"));
      store.getState().setInterrupting(false);
    }
  };

  const updateSessionConfig = async (
    projectName: string | null,
    patch: AgentSessionConfigPatch,
    t: TFunction<"dashboard">,
  ): Promise<boolean> => {
    if (!projectName) return false;
    const state = store.getState();
    if (
      state.switchingConfig ||
      state.sending ||
      state.sessionStatus === "running" ||
      hasActiveQueuedMessages(state) ||
      state.pendingQuestion !== null ||
      state.pendingApprovals.length > 0
    ) {
      return false;
    }

    const operation = lifecycle.sessionOperation(projectName);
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
        if (!stream.acceptConfigRevision(epoch, revision)) return true;
        store.getState().setSessionConfig(sessionMetaToConfig(res.session as unknown as Record<string, unknown>));
        store.getState().setContextUsage(parseContextUsage(res.session.context_usage));
        store.getState().updateSessionMeta(res.session);
        notifyReasoningEffortReset(t, res.reasoning_effort_reset, res.reasoning_effort_reset_from);
        return true;
      }
      lifecycle.invalidateDefaults();
      const res = await API.updateAgentSessionDefaults(patch);
      if (!operation.isCurrent(null)) return false;
      store.getState().setSessionConfig(defaultsResponseToConfig(res));
      notifyReasoningEffortReset(t, res.reasoning_effort_reset, res.reasoning_effort_reset_from);
      return true;
    } catch (err) {
      if (!operation.isCurrent(sessionId)) return false;
      if (sessionId === null && store.getState().sessionConfig === null) {
        lifecycle.loadSessionDefaults(projectName, lifecycle.getProjectSignal());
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
  };

  return {
    sendMessage,
    renameSession,
    rewriteMessage,
    branchFromSummary,
    answerQuestion,
    respondApproval,
    updateQueuedMessage,
    interrupt,
    updateSessionConfig,
  };
}
