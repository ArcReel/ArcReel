import { useState } from "react";
import { FileEdit, FileSearch, Loader2, ShieldAlert, Terminal, Wrench } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { ApprovalCategory, ApprovalDecision, PendingApproval } from "@/types";

interface AgentApprovalCardProps {
  pendingApproval: PendingApproval;
  responding: boolean;
  error?: string | null;
  onRespond: (approvalId: string, decision: ApprovalDecision, feedback?: string | null) => void;
}

function CategoryIcon({ category }: { category: ApprovalCategory }) {
  switch (category) {
    case "command":
      return <Terminal className="size-4 shrink-0 text-warn" aria-hidden />;
    case "file_read":
      return <FileSearch className="size-4 shrink-0 text-primary" aria-hidden />;
    case "file_write":
      return <FileEdit className="size-4 shrink-0 text-warn" aria-hidden />;
    case "mcp_elicitation":
      return <Wrench className="size-4 shrink-0 text-primary" aria-hidden />;
    default:
      return <ShieldAlert className="size-4 shrink-0 text-warn" aria-hidden />;
  }
}

export function AgentApprovalCard({
  pendingApproval,
  responding,
  error,
  onRespond,
}: AgentApprovalCardProps) {
  const { t } = useTranslation("dashboard");
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [feedback, setFeedback] = useState("");

  const previewText = (() => {
    const input = pendingApproval.tool_input;
    if (!input || Object.keys(input).length === 0) return null;
    if (typeof input.command === "string" && input.command.trim()) return input.command.trim();
    if (typeof input.file_path === "string" && input.file_path.trim()) return input.file_path.trim();
    if (typeof input.path === "string" && input.path.trim()) return input.path.trim();
    try {
      return JSON.stringify(input, null, 2);
    } catch {
      return null;
    }
  })();

  const submit = (decision: ApprovalDecision, text?: string) => {
    if (responding) return;
    onRespond(pendingApproval.approval_id, decision, text);
  };

  return (
    <section
      aria-label={t("agent_approval_title")}
      data-testid="agent-approval-card"
      className="flex shrink-0 flex-col gap-3 border-t border-warn/40 bg-card p-3"
    >
      <div className="flex items-start gap-2.5">
        <CategoryIcon category={pendingApproval.category} />
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-semibold text-foreground">
              {t(`agent_approval_category_${pendingApproval.category}`)}
            </span>
            <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
              {pendingApproval.tool_name}
            </code>
          </div>
          {pendingApproval.decision_reason && (
            <p className="text-xs text-muted-foreground">{pendingApproval.decision_reason}</p>
          )}
          {pendingApproval.blocked_path && (
            <p className="font-mono text-xs wrap-anywhere text-muted-foreground">{pendingApproval.blocked_path}</p>
          )}
          {previewText && (
            <pre className="relative max-h-32 overflow-y-auto rounded-md border border-border bg-muted/50 p-2 font-mono text-xs whitespace-pre-wrap wrap-anywhere text-foreground">
              {previewText}
            </pre>
          )}
        </div>
      </div>

      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}

      {feedbackOpen && (
        <div className="flex items-center gap-2">
          <Input
            value={feedback}
            onChange={(event) => setFeedback(event.target.value)}
            placeholder={t("agent_approval_feedback_placeholder")}
            disabled={responding}
            aria-label={t("agent_approval_feedback_placeholder")}
            className="h-8 flex-1"
          />
          <Button
            type="button"
            size="xs"
            variant="destructive"
            disabled={responding || !feedback.trim()}
            onClick={() => submit("deny_with_feedback", feedback.trim())}
            data-testid="agent-approval-deny-feedback-submit"
          >
            {t("agent_approval_send_feedback")}
          </Button>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-1.5">
        <Button
          type="button"
          size="xs"
          disabled={responding}
          onClick={() => submit("allow_once")}
          data-testid="agent-approval-allow-once"
        >
          {responding && <Loader2 className="animate-spin" aria-hidden />}
          {t("agent_approval_allow_once")}
        </Button>
        <Button
          type="button"
          size="xs"
          variant="secondary"
          disabled={responding}
          onClick={() => submit("allow_session")}
          data-testid="agent-approval-allow-session"
        >
          {t("agent_approval_allow_session")}
        </Button>
        <Button
          type="button"
          size="xs"
          variant="outline"
          disabled={responding}
          onClick={() => submit("allow_always")}
          data-testid="agent-approval-allow-always"
        >
          {t("agent_approval_allow_always")}
        </Button>
        <Button
          type="button"
          size="xs"
          variant="outline"
          disabled={responding}
          onClick={() => setFeedbackOpen((open) => !open)}
          data-testid="agent-approval-deny-feedback-toggle"
        >
          {t("agent_approval_deny_with_feedback")}
        </Button>
        <Button
          type="button"
          size="xs"
          variant="destructive"
          disabled={responding}
          onClick={() => submit("deny")}
          data-testid="agent-approval-deny"
        >
          {t("agent_approval_deny")}
        </Button>
      </div>
    </section>
  );
}
