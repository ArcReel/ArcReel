import { useCallback, useEffect, useRef, type ReactNode } from "react";
import { Archive } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import type { AttachedImage } from "@/hooks/useImageAttachments";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { ApprovalDecision, FocusTarget, ImagePayload } from "@/types";
import { voidCall } from "@/utils/async";
import { AgentApprovalCard } from "./AgentApprovalCard";
import { AgentComposer, type AgentComposerHandle } from "./AgentComposer";
import { AgentQuestionnaire } from "./AgentQuestionnaire";
import { MessageFlow, type MessageFlowHandle } from "./chat/MessageFlow";

export interface AgentConversationProps {
  api: AssistantSessionApi;
  /** 按深链定位的审批；它不在当前会话的待审批里时显示第一项。 */
  approvalId?: string | null;
  /** 替换消息区的内容（会话历史、只读子会话）。 */
  replaceFlow?: ReactNode;
  /** 子会话只读：收起输入框（草稿保留），审批仍回到父会话处理。 */
  readonly?: boolean;
  /** 输入框上方的附加内容（新工作台的草稿引用）。 */
  composerTop?: ReactNode;
  /** 发送前改写正文（附上冻结的对象引用）。 */
  prepareMessage?: (text: string) => string;
  /** 审批卡上的对象定位（新工作台用 openFocus，旧工作台不提供）。 */
  onLocate?: (target: FocusTarget) => void;
  /** 发送、回答、审批后通知外壳（旧工作台借此收起会话历史）。 */
  onActivity?: () => void;
}

/**
 * 两套外壳共用的会话主体：消息流、提问、审批、输入框。外壳只负责标题、导航与开合。
 * 服务端驱动、事件日志、REST + SSE、状态管理和流式 Markdown 都在下层，这里只组合呈现。
 */
export function AgentConversation({
  api,
  approvalId = null,
  replaceFlow,
  readonly = false,
  composerTop,
  prepareMessage,
  onLocate,
  onActivity,
}: AgentConversationProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const currentSessionId = useAssistantStore((s) => s.currentSessionId);
  const projectName = useProjectsStore((s) => s.currentProjectName);
  const draftKey = composerDraftKey(projectName, currentSessionId);
  const sending = useAssistantStore((s) => s.sending);
  const sessionStatus = useAssistantStore((s) => s.sessionStatus);
  const sessionConfig = useAssistantStore((s) => s.sessionConfig);
  const pendingQuestion = useAssistantStore((s) => s.pendingQuestion);
  const answeringQuestion = useAssistantStore((s) => s.answeringQuestion);
  const pendingApprovals = useAssistantStore((s) => s.pendingApprovals);
  const respondingApprovalId = useAssistantStore((s) => s.respondingApprovalId);
  const error = useAssistantStore((s) => s.error);
  const sessionListError = useAssistantStore((s) => s.sessionListError);
  const startupFailureOrigin = useAssistantStore((s) => s.startupFailureOrigin);
  const pendingApproval = pendingApprovals.find((item) => item.approval_id === approvalId) ?? pendingApprovals[0];

  const innerFlowRef = useRef<MessageFlowHandle>(null);
  const composerRef = useRef<AgentComposerHandle>(null);
  const followReply = useCallback(() => {
    onActivity?.();
    innerFlowRef.current?.scrollToEnd();
  }, [onActivity]);

  const isRunning = sessionStatus === "running";
  const isArchivedReadonly = Boolean(sessionConfig?.archived_readonly);
  const supportsRewrite = !isArchivedReadonly && sessionConfig?.capabilities?.supports_native_fork !== false;
  const supportsInterrupt = sessionConfig?.capabilities?.supports_interrupt !== false;
  const supportsQueueWithdrawal = sessionConfig?.capabilities?.supports_queue_withdrawal !== false;
  const inputDisabled =
    isArchivedReadonly || Boolean(pendingQuestion) || answeringQuestion || Boolean(pendingApproval) || sending;

  const handleSend = useCallback(
    (text: string, images?: AttachedImage[]) => {
      followReply();
      return api.sendMessage(prepareMessage ? prepareMessage(text) : text, images);
    },
    [api, followReply, prepareMessage],
  );
  const handleResendQueued = useCallback(
    (id: string) => {
      followReply();
      return api.resendQueuedMessage(id);
    },
    [api, followReply],
  );
  const handleSendQueuedNow = useCallback(
    (id: string) => {
      followReply();
      return api.sendQueuedMessageNow(id);
    },
    [api, followReply],
  );
  const handleSubmitEdit = useCallback(
    (turnUuid: string, text: string, images: ImagePayload[]) => voidCall(api.rewriteMessage(turnUuid, text, images)),
    [api],
  );
  const handleSubmitAnswers = useCallback(
    (questionId: string, answers: Record<string, string>) => {
      followReply();
      voidCall(api.answerQuestion(questionId, answers));
    },
    [api, followReply],
  );
  const handleRespondApproval = useCallback(
    (id: string, decision: ApprovalDecision, feedback?: string | null) => {
      followReply();
      voidCall(api.respondApproval(id, decision, feedback));
    },
    [api, followReply],
  );

  // 深链定位到具体审批卡：滚入视野并取得焦点，键盘用户可直接处理。
  const approvalRef = useRef<HTMLElement>(null);
  const located = pendingApproval !== undefined && pendingApproval.approval_id === approvalId;
  useEffect(() => {
    if (located) approvalRef.current?.focus({ preventScroll: false });
  }, [located]);

  return (
    <>
      {replaceFlow ?? (
        <MessageFlow
          key={currentSessionId ?? "draft"}
          ref={innerFlowRef}
          onSubmitEdit={supportsRewrite ? handleSubmitEdit : undefined}
          onRetryStartup={startupFailureOrigin === "send" ? () => composerRef.current?.send() : undefined}
        />
      )}

      {sessionListError && (
        <AssistantErrorBanner message={sessionListError} onRetry={() => voidCall(api.retrySessionList())} showDetail={false} />
      )}
      {!pendingQuestion && !pendingApproval && error && <AssistantErrorBanner message={error} />}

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
          ref={approvalRef}
          pendingApproval={pendingApproval}
          located={located}
          queued={pendingApprovals.length - 1}
          responding={respondingApprovalId === pendingApproval.approval_id}
          error={error}
          onRespond={handleRespondApproval}
          onLocate={onLocate}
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
          <Button type="button" size="xs" variant="outline" onClick={() => api.createNewSession()}>
            {t("dashboard:new_session_action")}
          </Button>
        </div>
      ) : (
        // 只读子会话里收起输入框但保留挂载，返回父会话时草稿还在。
        <div hidden={readonly}>
        <AgentComposer
          draftKey={draftKey}
          ref={composerRef}
          hidden={Boolean(pendingQuestion || pendingApproval)}
          disabled={inputDisabled}
          running={isRunning}
          sending={sending}
          supportsInterrupt={supportsInterrupt}
          supportsQueueWithdrawal={supportsQueueWithdrawal}
          placeholder={isRunning ? t("dashboard:generating_queue_hint") : t("dashboard:input_placeholder")}
          top={composerTop}
          onSend={handleSend}
          onInterrupt={() => voidCall(api.interrupt())}
          onWithdrawQueued={api.withdrawQueuedMessage}
          onResendQueued={handleResendQueued}
          onSendQueuedNow={handleSendQueuedNow}
          onSwitchConfig={api.updateSessionConfig}
        />
        </div>
      )}
    </>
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
