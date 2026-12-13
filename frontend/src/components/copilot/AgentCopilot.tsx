import { useCallback, useEffect, useEffectEvent, useState } from "react";
import { GitBranch, History, PanelRightClose, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useAssistantSession } from "@/hooks/useAssistantSession";
import { useAppStore } from "@/stores/app-store";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { FocusTarget } from "@/types";
import { voidCall } from "@/utils/async";
import { AgentConversation } from "./AgentConversation";
import { SessionHistory } from "./SessionHistory";
import { sessionTitle } from "./session-title";

/** 旧工作台的右侧 Agent 面板外壳（#4517 切换后随旧工作台退役）；会话主体与新工作台共用 AgentConversation。 */
export function AgentCopilot() {
  const { t } = useTranslation(["dashboard", "common"]);
  const turnsCount = useAssistantStore((s) => s.turns.length);
  const currentSessionId = useAssistantStore((s) => s.currentSessionId);
  const sessions = useAssistantStore((s) => s.sessions);
  const isDraftSession = useAssistantStore((s) => s.isDraftSession);
  const sending = useAssistantStore((s) => s.sending);
  const sessionStatus = useAssistantStore((s) => s.sessionStatus);
  const sessionConfig = useAssistantStore((s) => s.sessionConfig);
  const [requested, setRequested] = useState<Extract<FocusTarget, { kind: "approval" }> | null>(null);

  const { currentProjectName } = useProjectsStore();
  const toggleAssistantPanel = useAppStore((s) => s.toggleAssistantPanel);
  const api = useAssistantSession(currentProjectName);
  const [historyOpen, setHistoryOpen] = useState(false);

  const isRunning = sessionStatus === "running";
  const isArchivedReadonly = Boolean(sessionConfig?.archived_readonly);
  const supportsSummaryBranch =
    !isArchivedReadonly &&
    !isDraftSession &&
    Boolean(currentSessionId) &&
    turnsCount > 0 &&
    sessionConfig?.capabilities?.supports_native_fork === false;
  const title =
    isDraftSession || !currentSessionId
      ? t("dashboard:new_session")
      : sessionTitle(
          sessions.find((s) => s.id === currentSessionId),
          t,
        );

  const handlePickSession = useCallback(
    (sessionId: string) => {
      setHistoryOpen(false);
      voidCall(api.switchSession(sessionId));
    },
    [api],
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
    api.createNewSession();
  }, [api]);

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
            onClick={() => voidCall(api.branchFromSummary())}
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

      <AgentConversation
        api={api}
        draftKey={composerDraftKey(currentProjectName, currentSessionId)}
        onNewSession={handleNewSession}
        approvalId={requested?.session_id === currentSessionId ? requested?.approval_id : null}
        replaceFlow={
          historyOpen ? (
            <SessionHistory onPick={handlePickSession} onDelete={api.deleteSession} onClose={() => setHistoryOpen(false)} />
          ) : undefined
        }
        onActivity={() => setHistoryOpen(false)}
      />
    </div>
  );
}
