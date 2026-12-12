import { useCallback, useEffect, useEffectEvent, useRef, useState } from "react";
import { Archive, GitBranch, History, PanelRightClose, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useAssistantSession } from "@/hooks/useAssistantSession";
import type { AttachedImage } from "@/hooks/useImageAttachments";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { ApprovalDecision, FocusTarget, ImagePayload } from "@/types";
import { voidCall } from "@/utils/async";
import { AgentApprovalCard } from "./AgentApprovalCard";
import { AgentComposer, type AgentComposerHandle } from "./AgentComposer";
import { AgentQuestionnaire } from "./AgentQuestionnaire";
import { SessionHistory } from "./SessionHistory";
import { sessionTitle } from "./session-title";
import { TodoProgress } from "./TodoProgress";
import { MessageFlow, type MessageFlowHandle } from "./chat/MessageFlow";


export function AgentCopilot() {
  const { t } = useTranslation(["dashboard", "common"]);
  const turns = useAssistantStore((s) => s.turns);
  const draftTurn = useAssistantStore((s) => s.draftTurn);
  const currentSessionId = useAssistantStore((s) => s.currentSessionId);
  const sessions = useAssistantStore((s) => s.sessions);
  const isDraftSession = useAssistantStore((s) => s.isDraftSession);
  const sending = useAssistantStore((s) => s.sending);
  const sessionStatus = useAssistantStore((s) => s.sessionStatus);
  const sessionConfig = useAssistantStore((s) => s.sessionConfig);
  const pendingQuestion = useAssistantStore((s) => s.pendingQuestion);
  const answeringQuestion = useAssistantStore((s) => s.answeringQuestion);
  const [requested, setRequested] = useState<Extract<FocusTarget, { kind: "approval" }> | null>(null);
  const pendingApproval = useAssistantStore((s) =>
    s.pendingApprovals.find((item) =>
      requested?.session_id === s.currentSessionId && item.approval_id === requested.approval_id,
    ) ?? s.pendingApprovals[0],
  );
  const respondingApprovalId = useAssistantStore((s) => s.respondingApprovalId);
  const error = useAssistantStore((s) => s.error);
  const sessionListError = useAssistantStore((s) => s.sessionListError);
  const startupFailureOrigin = useAssistantStore((s) => s.startupFailureOrigin);

  const { currentProjectName } = useProjectsStore();
  const toggleAssistantPanel = useAppStore((s) => s.toggleAssistantPanel);
  const {
    sendMessage,
    rewriteMessage,
    branchFromSummary,
    answerQuestion,
    respondApproval,
    interrupt,
    createNewSession,
    retrySessionList,
    switchSession,
    deleteSession,
    withdrawQueuedMessage,
    resendQueuedMessage,
    sendQueuedMessageNow,
    updateSessionConfig,
  } = useAssistantSession(currentProjectName);

  const flowRef = useRef<MessageFlowHandle>(null);
  const composerRef = useRef<AgentComposerHandle>(null);
  const [historyOpen, setHistoryOpen] = useState(false);

  const isRunning = sessionStatus === "running";
  const isArchivedReadonly = Boolean(sessionConfig?.archived_readonly);
  const supportsRewrite =
    !isArchivedReadonly && sessionConfig?.capabilities?.supports_native_fork !== false;
  const supportsSummaryBranch =
    !isArchivedReadonly &&
    !isDraftSession &&
    Boolean(currentSessionId) &&
    turns.length > 0 &&
    sessionConfig?.capabilities?.supports_native_fork === false;
  const supportsInterrupt = sessionConfig?.capabilities?.supports_interrupt !== false;
  const supportsQueueWithdrawal = sessionConfig?.capabilities?.supports_queue_withdrawal !== false;
  const inputDisabled =
    isArchivedReadonly ||
    Boolean(pendingQuestion) ||
    answeringQuestion ||
    Boolean(pendingApproval) ||
    sending;
  const title =
    isDraftSession || !currentSessionId
      ? t("dashboard:new_session")
      : sessionTitle(
          sessions.find((s) => s.id === currentSessionId),
          t,
        );

  const handleSend = useCallback(
    (text: string, images?: AttachedImage[]) => {
      setHistoryOpen(false);
      flowRef.current?.scrollToEnd();
      return sendMessage(text, images);
    },
    [sendMessage],
  );

  const handleResendQueued = useCallback((id: string) => {
    setHistoryOpen(false);
    flowRef.current?.scrollToEnd();
    return resendQueuedMessage(id);
  }, [resendQueuedMessage]);

  const handleSendQueuedNow = useCallback((id: string) => {
    setHistoryOpen(false);
    flowRef.current?.scrollToEnd();
    return sendQueuedMessageNow(id);
  }, [sendQueuedMessageNow]);

  const handleSubmitEdit = useCallback(
    (turnUuid: string, text: string, images: ImagePayload[]) => {
      voidCall(rewriteMessage(turnUuid, text, images));
    },
    [rewriteMessage],
  );

  const handleSubmitAnswers = useCallback(
    (questionId: string, answers: Record<string, string>) => {
      setHistoryOpen(false);
      flowRef.current?.scrollToEnd();
      voidCall(answerQuestion(questionId, answers));
    },
    [answerQuestion],
  );

  const handleRespondApproval = useCallback(
    (approvalId: string, decision: ApprovalDecision, feedback?: string | null) => {
      setHistoryOpen(false);
      flowRef.current?.scrollToEnd();
      voidCall(respondApproval(approvalId, decision, feedback));
    },
    [respondApproval],
  );

  const handlePickSession = useCallback(
    (sessionId: string) => {
      setHistoryOpen(false);
      voidCall(switchSession(sessionId));
    },
    [switchSession],
  );

  const focusSession = useEffectEvent((focus: Extract<FocusTarget, { kind: "session" | "approval" }>) => {
    setRequested(focus.kind === "approval" ? focus : null);
    handlePickSession(focus.session_id);
  });
  useEffect(() => useAppStore.subscribe((state, previous) => {
    const focus = state.assistantFocus;
    if (focus && focus !== previous.assistantFocus) {
      focusSession(focus);
    }
  }), []);

  const handleNewSession = useCallback(() => {
    setHistoryOpen(false);
    createNewSession();
  }, [createNewSession]);

  return (
    <div className="relative isolate flex h-full flex-col">
      <header className="flex h-12 shrink-0 items-center gap-1 border-b border-border px-2">
        <Button variant="ghost" size="icon-sm" onClick={toggleAssistantPanel} aria-label={t("dashboard:collapse_panel")}>
          <PanelRightClose aria-hidden />
        </Button>
        <div className="flex min-w-0 flex-1 items-center gap-2 px-1">
          <h2 className="min-w-0 text-sm font-medium">
            <TruncatedText text={title} />
          </h2>
          {(isRunning || sending) && (
            <span className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
              <span aria-hidden className="size-1.5 animate-breath rounded-full bg-primary" />
              {t("dashboard:thinking")}
            </span>
          )}
        </div>
        {supportsSummaryBranch && (
          <Button
            variant="ghost"
            size="icon-sm"
            disabled={isRunning || sending}
            aria-label={t("dashboard:agent_branch_from_summary_action")}
            title={t("dashboard:agent_branch_from_summary_action")}
            data-testid="agent-branch-from-summary"
            onClick={() => voidCall(branchFromSummary())}
          >
            <GitBranch aria-hidden />
          </Button>
        )}
        <Button
          variant={historyOpen ? "secondary" : "ghost"}
          size="icon-sm"
          aria-pressed={historyOpen}
          aria-label={t("dashboard:session_history_title")}
          onClick={() => setHistoryOpen((open) => !open)}
        >
          <History aria-hidden />
        </Button>
        <Button variant="ghost" size="icon-sm" aria-label={t("dashboard:new_session_action")} onClick={handleNewSession}>
          <Plus aria-hidden />
        </Button>
      </header>

      {historyOpen ? (
        <SessionHistory onPick={handlePickSession} onDelete={deleteSession} onClose={() => setHistoryOpen(false)} />
      ) : (
        <MessageFlow
          key={currentSessionId ?? "draft"}
          ref={flowRef}
          onSubmitEdit={supportsRewrite ? handleSubmitEdit : undefined}
          onRetryStartup={startupFailureOrigin === "send" ? () => composerRef.current?.send() : undefined}
        />
      )}

      <TodoProgress turns={turns} draftTurn={draftTurn} />

      {sessionListError && (
        <AssistantErrorBanner
          message={sessionListError}
          onRetry={() => voidCall(retrySessionList())}
          showDetail={false}
        />
      )}

      {!pendingQuestion && !pendingApproval && error && (
        <AssistantErrorBanner message={error} />
      )}

      {pendingQuestion && (
        <AgentQuestionnaire
          pendingQuestion={pendingQuestion}
          answering={answeringQuestion}
          error={error}
          onSubmit={handleSubmitAnswers}
        />
      )}

      {pendingApproval && !pendingQuestion && (
        <AgentApprovalCard
          key={pendingApproval.approval_id}
          pendingApproval={pendingApproval}
          responding={respondingApprovalId === pendingApproval.approval_id}
          error={error}
          onRespond={handleRespondApproval}
        />
      )}

      {isArchivedReadonly ? (
        <div
          role="status"
          data-testid="agent-archived-readonly-banner"
          className="flex shrink-0 items-center justify-between gap-3 border-t border-border bg-muted/40 px-3 py-2.5 text-xs text-muted-foreground"
        >
          <span className="flex min-w-0 items-center gap-2">
            <Archive className="size-4 shrink-0" aria-hidden />
            <span>{t("dashboard:agent_archived_readonly_banner")}</span>
          </span>
          <Button type="button" size="xs" variant="outline" onClick={handleNewSession}>
            {t("dashboard:new_session_action")}
          </Button>
        </div>
      ) : (
        <AgentComposer
          ref={composerRef}
          hidden={Boolean(pendingQuestion || pendingApproval)}
          disabled={inputDisabled}
          running={isRunning}
          sending={sending}
          supportsInterrupt={supportsInterrupt}
          supportsQueueWithdrawal={supportsQueueWithdrawal}
          placeholder={isRunning ? t("dashboard:generating_queue_hint") : t("dashboard:input_placeholder")}
          onSend={handleSend}
          onInterrupt={() => voidCall(interrupt())}
          onWithdrawQueued={withdrawQueuedMessage}
          onResendQueued={handleResendQueued}
          onSendQueuedNow={handleSendQueuedNow}
          onSwitchConfig={updateSessionConfig}
        />
      )}
    </div>
  );
}

function AssistantErrorBanner({
  message,
  onRetry,
  showDetail = true,
}: {
  message: string;
  onRetry?: () => void;
  showDetail?: boolean;
}) {
  const errorDetail = useAssistantStore((s) => s.errorDetail);
  const { t } = useTranslation("common");
  return (
    <div role="alert" className="shrink-0 border-t border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">
      <div className="flex items-center justify-between gap-2">
        <span>{message}</span>
        {onRetry && (
          <Button type="button" size="xs" variant="outline" onClick={onRetry}>
            {t("retry")}
          </Button>
        )}
      </div>
      {showDetail && errorDetail && (
        <details className="mt-1">
          <summary>{t("error_details")}</summary>
          <pre className="relative mt-1 max-h-32 overflow-y-auto whitespace-pre-wrap wrap-anywhere">{errorDetail}</pre>
        </details>
      )}
    </div>
  );
}
