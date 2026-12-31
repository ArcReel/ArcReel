import { lazy, Suspense, type Ref } from "react";
import type { DraftRef } from "@/stores/assistant-store";
import { AgentComposer, type AgentComposerHandle } from "./AgentComposer";
import { useTranslation } from "react-i18next";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { useAssistantStore } from "@/stores/assistant-store";
import type { FocusTarget, PendingApproval } from "@/types";
import { voidCall } from "@/utils/async";
import { AgentPlanCard } from "./AgentPlanCard";
import { AgentApprovalCard } from "./AgentApprovalCard";
import { AgentOptionsSkeleton } from "../shared/StudioSkeleton";
import { Button } from "@/components/ui/button";

const AgentQuestionnaireCard = lazy(async () => ({
  default: (await import("./AgentQuestionnaireCard")).AgentQuestionnaireCard,
}));

export function AgentDock({ agent, approvalId, onLocate, follow, composer, draftKey, currentRef, readonly, onNewSession }: {
  agent: AssistantSessionApi;
  approvalId?: string | null;
  onLocate?: (target: FocusTarget) => void;
  follow?: () => void;
  composer?: Ref<AgentComposerHandle>;
  draftKey: string;
  currentRef: DraftRef | null;
  readonly?: boolean;
  onNewSession: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const config = useAssistantStore((s) => s.sessionConfig);
  const archived = config?.archived_readonly;
  const sending = useAssistantStore((s) => s.sending);
  const question = useAssistantStore(s => !!s.pendingQuestion || s.answeringQuestion);
  const approvals = useAssistantStore(s => s.pendingApprovals);
  const approval = question ? undefined : approvals.find(item => item.approval_id === approvalId) ?? approvals[0];
  const responding = useAssistantStore(s => s.respondingApprovalId !== null);
  const running = useAssistantStore(s => s.sessionStatus === "running");
  const placeholder = question ? t("question_waiting")
    : approval ? t("agent_approval_feedback_placeholder")
    : running ? t("generating_queue_hint") : t("input_placeholder");
  return (
    <>
      {!readonly && (
        <AgentInteraction api={agent} approvalId={approvalId} pendingApproval={approval} responding={responding}
          queued={approvals.length - 1} onLocate={onLocate} follow={follow} />
      )}
      {archived ? (
        <div role="status" className="surface-well flex items-center justify-between gap-2 p-3 text-xs">
          {t("agent_archived_readonly_banner")}
          <Button size="xs" variant="outline" onClick={onNewSession}>{t("new_session_action")}</Button>
        </div>
      ) : (
        <div hidden={readonly} className="shrink-0">
          <AgentPlanCard key={draftKey} hidden={readonly || question || Boolean(approval)} />
          <AgentComposer
            ref={composer}
            currentRef={currentRef}
            draftKey={draftKey}
            disabled={question || (approval ? responding : sending)}
            feedbackId={approval?.approval_id}
            questionPending={question}
            running={running || question || !!approval}
            sending={approval ? responding : sending}
            supportsInterrupt={config?.capabilities?.supports_interrupt !== false}
            supportsSteer={config?.capabilities?.supports_steer}
            placeholder={placeholder}
            onSend={(text, files) => {
              const { composerDrafts, currentSessionId } = useAssistantStore.getState();
              follow?.();
              return agent.sendMessage(text, files, draftKey, undefined, currentSessionId ? undefined : composerDrafts[draftKey]?.title);
            }}
            onFeedback={(id, text) => { follow?.(); voidCall(agent.respondApproval(id, "deny_with_feedback", text)); }}
            onInterrupt={() => voidCall(agent.interrupt())}
            onQueueAction={agent.updateQueuedMessage}
            onSwitchConfig={agent.updateSessionConfig}
          />
        </div>
      )}
    </>
  );
}

function focusApproval(node: HTMLElement | null) {
  node?.focus();
}

function AgentInteraction({ api, approvalId, pendingApproval, queued, responding, onLocate, follow }: {
  pendingApproval?: PendingApproval;
  responding: boolean;
  queued: number;
  api: AssistantSessionApi;
  approvalId?: string | null;
  onLocate?: (target: FocusTarget) => void;
  follow?: () => void;
}) {
  const pendingQuestion = useAssistantStore((s) => s.pendingQuestion);
  const answering = useAssistantStore((s) => s.answeringQuestion);
  const error = useAssistantStore((s) => s.error);
  const listError = useAssistantStore((s) => s.sessionListError);

  if (pendingQuestion) return (
    <Suspense fallback={<div className="mx-3 mb-3"><AgentOptionsSkeleton /></div>}>
      <AgentQuestionnaireCard
        pendingQuestion={pendingQuestion} answering={answering} error={error}
        onSubmit={(id, answers) => { follow?.(); voidCall(api.answerQuestion(id, answers)); }}
      />
    </Suspense>
  );
  if (pendingApproval) return (
    <AgentApprovalCard
      key={pendingApproval.approval_id}
      ref={approvalId === pendingApproval.approval_id ? focusApproval : undefined}
      pendingApproval={pendingApproval}
      located={approvalId === pendingApproval.approval_id}
      queued={queued}
      responding={responding}
      error={error}
      onRespond={(id, decision) => { follow?.(); voidCall(api.respondApproval(id, decision)); }}
      onLocate={onLocate}
    />
  );
  return <>
    {listError && <AssistantErrorBanner message={listError} onRetry={() => voidCall(api.retrySessionList())} showDetail={false} />}
    {error && <AssistantErrorBanner message={error} />}
  </>;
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
