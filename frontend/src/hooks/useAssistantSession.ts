import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ComposerAttachment } from "@/hooks/useImageAttachments";
import { useAssistantStore } from "@/stores/assistant-store";
import type {
  AgentSessionConfigPatch,
  ApprovalDecision,
  MessageAttachment,
  QueuedMessage,
  QueuedMessageAction,
} from "@/types";
import { createAssistantSessionActions } from "./assistant-session/session-actions";
import { createAssistantSessionLifecycle } from "./assistant-session/session-lifecycle";
import { createAssistantStreamController } from "./assistant-session/stream-controller";

function createSessionRuntime() {
  let refreshForProject: (projectName: string) => void = () => {};
  const stream = createAssistantStreamController({
    store: useAssistantStore,
    onTerminalFromRunning: (projectName) => refreshForProject(projectName),
  });
  const lifecycle = createAssistantSessionLifecycle({ store: useAssistantStore, stream });
  refreshForProject = (projectName) => {
    lifecycle.refreshSessions(projectName);
    useAssistantStore.getState().refreshSkills({ fresh: true });
  };
  const actions = createAssistantSessionActions({ store: useAssistantStore, stream, lifecycle });
  return { lifecycle, actions };
}

export type AssistantSessionApi = ReturnType<typeof useAssistantSession>;

/** Studio owns session navigation. Loading a project never opens a conversation. */
export function useAssistantSession(projectName: string | null) {
  const { t } = useTranslation("dashboard");
  const [runtime] = useState(createSessionRuntime);
  const tRef = useRef(t);

  useEffect(() => {
    tRef.current = t;
  }, [t]);

  useEffect(() => {
    if (!projectName) {
      useAssistantStore.getState().setMessagesLoading(false);
      return;
    }
    return runtime.lifecycle.activateProject(projectName, () => tRef.current);
  }, [projectName, runtime]);

  const pendingResumeSignals = useAssistantStore((s) => s.sessionResumeSignals);
  useEffect(() => {
    if (pendingResumeSignals.length === 0) return;
    runtime.lifecycle.handleResumeSignals(projectName);
  }, [projectName, pendingResumeSignals, runtime]);

  const sendMessage = useCallback(
    (content: string, files?: ComposerAttachment[], draftKey?: string, episodeId?: number, title?: string) =>
      runtime.actions.sendMessage(projectName, content, t, files, draftKey, episodeId, title),
    [projectName, runtime, t],
  );

  const renameSession = useCallback(
    (sessionId: string, title: string) => runtime.actions.renameSession(projectName, sessionId, title, t),
    [projectName, runtime, t],
  );

  const rewriteMessage = useCallback(
    (anchorEntryUuid: string, content: string, files?: MessageAttachment[]) =>
      runtime.actions.rewriteMessage(projectName, anchorEntryUuid, content, t, files),
    [projectName, runtime, t],
  );

  const branchFromSummary = useCallback(
    (content = "") => runtime.actions.branchFromSummary(projectName, t, content),
    [projectName, runtime, t],
  );

  const answerQuestion = useCallback(
    (questionId: string, answers: Record<string, string>) =>
      runtime.actions.answerQuestion(projectName, questionId, answers),
    [projectName, runtime],
  );

  const respondApproval = useCallback(
    (approvalId: string, decision: ApprovalDecision, feedback?: string | null) =>
      runtime.actions.respondApproval(projectName, approvalId, decision, t, feedback),
    [projectName, runtime, t],
  );

  const updateQueuedMessage = useCallback(
    (message: QueuedMessage, action: QueuedMessageAction) =>
      runtime.actions.updateQueuedMessage(projectName, message, action, t),
    [projectName, runtime, t],
  );

  const interrupt = useCallback(() => runtime.actions.interrupt(projectName), [projectName, runtime]);

  const createNewSession = useCallback(
    () => runtime.lifecycle.createNewSession(projectName),
    [projectName, runtime],
  );

  const retrySessionList = useCallback(
    () => runtime.lifecycle.retrySessionList(projectName, t),
    [projectName, runtime, t],
  );

  const switchSession = useCallback(
    (sessionId: string) => runtime.lifecycle.switchSession(projectName, sessionId, t),
    [projectName, runtime, t],
  );

  const deleteSession = useCallback(
    (sessionId: string) => runtime.lifecycle.deleteSession(projectName, sessionId, t),
    [projectName, runtime, t],
  );

  const updateSessionConfig = useCallback(
    (patch: AgentSessionConfigPatch) => runtime.actions.updateSessionConfig(projectName, patch, t),
    [projectName, runtime, t],
  );

  return {
    sendMessage,
    renameSession,
    rewriteMessage,
    branchFromSummary,
    answerQuestion,
    respondApproval,
    interrupt,
    createNewSession,
    retrySessionList,
    switchSession,
    deleteSession,
    updateQueuedMessage,
    updateSessionConfig,
  };
}
