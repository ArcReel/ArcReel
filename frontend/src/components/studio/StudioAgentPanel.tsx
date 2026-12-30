import { isSubagentBlock } from "@/utils/agent/subagent";
import { useWindowChrome } from "@/desktop/host";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { reducedAgentMotion } from "./agent/panel-morph";
import { MobileSheet } from "./mobile/MobileSheet";
import { AgentHeader } from "./agent/AgentHeader";
import { AgentSubagentView, DelegationContext, SubagentNavContext, useDelegationControls } from "./agent/AgentSubagentView";
import { AgentMessageList, type AgentMessageListHandle } from "./agent/AgentMessageList";
import type { AgentComposerHandle } from "./agent/AgentComposer";
import { AgentDock } from "./agent/AgentDock";
import { voidCall } from "@/utils/async";
import { composerDraftKey, useAssistantStore, type DraftRef } from "@/stores/assistant-store";
import type { ContentBlock, MessageAttachment, Turn } from "@/types";
import { useStudio, useStudioAgent } from "./studio-context";
import { NEW_SESSION } from "./agent/useStudioSessionRoute";
import type { StudioLocation } from "./studio-location";

function refFromLocation(location: StudioLocation): DraftRef | null {
  const selection = location.selection;
  if (selection?.kind === "asset") return { kind: "asset", asset_type: selection.asset_type, asset_id: selection.asset_id };
  if (location.episode === null) return null;
  if (selection?.kind === "shot") return { kind: "shot", episode_id: location.episode, shot_id: selection.shot_id };
  return { kind: "episode", episode_id: location.episode };
}

function findSubagentBlock(turns: Turn[], draft: Turn | null, id: string): ContentBlock | null {
  for (const turn of turns) {
    if (turn.type !== "assistant" || !Array.isArray(turn.content)) continue;
    for (const block of turn.content) {
      if (block.id === id && isSubagentBlock(block)) return block;
    }
  }
  if (draft && draft.type === "assistant" && Array.isArray(draft.content)) {
    for (const block of draft.content) {
      if (block.id === id && isSubagentBlock(block)) return block;
    }
  }
  return null;
}

export function StudioAgentPanel({ drawer = false }: { drawer?: boolean }) {
  const { t } = useTranslation("dashboard");
  const { location, layout, closeAgent } = useStudio();
  if (layout.mode !== "mobile") return <AgentPanelBody drawer={drawer} />;
  return (
    <MobileSheet side="bottom" height="full" open={location.session !== null}
      onOpenChange={next => { if (!next) closeAgent(); }} aria-label={t("studio_agent_panel")} data-testid="studio-agent">
      <AgentPanelBody drawer={false} />
    </MobileSheet>
  );
}

function AgentPanelBody({ drawer }: { drawer: boolean }) {
  const chrome = useWindowChrome();
  const { t } = useTranslation("dashboard");
  const { location, layout, go, openFocus, openSession, closeAgent } = useStudio();
  const agent = useStudioAgent();
  const list = useRef<AgentMessageListHandle>(null);
  const composer = useRef<AgentComposerHandle>(null);
  const follow = useCallback(() => list.current?.scrollToEnd(), []);
  const archived = useAssistantStore(s => s.sessionConfig?.archived_readonly);
  const retry = useAssistantStore((s) => s.startupFailureOrigin === "send");
  const currentSessionId = useAssistantStore((s) => s.currentSessionId);
  const delegation = useDelegationControls(location.project, archived ? null : currentSessionId);
  const [subagentId, setSubagentId] = useState<string | null>(null);
  const [subagentSession, setSubagentSession] = useState(currentSessionId);
  if (subagentSession !== currentSessionId) {
    setSubagentSession(currentSessionId);
    setSubagentId(null);
  }
  // 仅在打开子会话只读视图时按 id 精确订阅对应块；主会话流式 delta 期间返回稳定 null，不触发整面板重渲染。
  const activeSubagentId = subagentSession === currentSessionId ? subagentId : null;
  const openSubagent = useAssistantStore((s) =>
    activeSubagentId ? findSubagentBlock(s.turns, s.draftTurn, activeSubagentId) : null,
  );
  const approvalPending = useAssistantStore(
    (s) => location.approvalId !== null && s.pendingApprovals.some((item) => item.approval_id === location.approvalId),
  );
  const drawerVars = drawer
    ? ({ "--studio-drawer-left": `${layout.sidebarPx + 2 * layout.gap}px`, "--studio-drawer-w": `${layout.agentDrawerPx}px` } as CSSProperties)
    : undefined;

  // 审批处理完后从地址上去掉它，刷新或后退不会再定位到已失效的卡片。
  const seenApproval = useRef<string | null>(null);
  useEffect(() => {
    if (approvalPending) seenApproval.current = location.approvalId;
    else if (location.approvalId && seenApproval.current === location.approvalId) {
      seenApproval.current = null;
      go({ ...location, approvalId: null }, { replace: true });
    }
  }, [approvalPending, location, go]);

  const { rewriteMessage } = agent;
  const handleSubmitEdit = useCallback(
    (id: string, text: string, files: MessageAttachment[]) => voidCall(rewriteMessage(id, text, files)),
    [rewriteMessage],
  );
  const handleRetryStartup = useCallback(() => composer.current?.send(), []);
  const currentRef = useMemo(() => refFromLocation(location), [location]);
  const draftKey = composerDraftKey(location.project, location.session === NEW_SESSION ? null : location.session);
  const opener = useRef<HTMLElement | null>(null);
  const enter = useCallback((id: string) => {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setSubagentId(id);
  }, []);
  const back = useCallback(() => {
    setSubagentId(null);
    requestAnimationFrame(() => opener.current?.focus({ preventScroll: true }));
  }, []);
  const panel = useRef<HTMLElement>(null);
  const messages = useRef<HTMLDivElement>(null);
  const previousSession = useRef(location.session);
  useLayoutEffect(() => {
    if (previousSession.current === location.session) return;
    previousSession.current = location.session;
    if (reducedAgentMotion()) return;
    const settle = messages.current?.animate?.(
      [{ opacity: 0, transform: "translateY(4px)" }, { opacity: 1, transform: "none" }],
      { duration: 160, easing: getComputedStyle(document.documentElement).getPropertyValue("--sg-ease-out") },
    );
    return () => settle?.cancel();
  }, [location.session]);
  const inChild = Boolean(openSubagent);
  useEffect(() => {
    const node = panel.current;
    if (!node || !inChild) return;
    function onKey(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      back();
    }
    node.addEventListener("keydown", onKey);
    return () => node.removeEventListener("keydown", onKey);
  }, [back, inChild]);

  const content = (
    <div className="flex min-h-0 flex-1 flex-col">
      <DelegationContext.Provider value={delegation}>
        <AgentHeader child={openSubagent} onBack={back} onClose={closeAgent} />
        {openSubagent && <AgentSubagentView block={openSubagent} onBack={back} />}
        <SubagentNavContext.Provider value={enter}>
          <div ref={messages} hidden={!!openSubagent} className="flex min-h-0 flex-1 flex-col">
            <AgentMessageList
              key={currentSessionId ?? NEW_SESSION}
              ref={list}
              onSubmitEdit={archived ? undefined : handleSubmitEdit}
              onRetryStartup={retry ? handleRetryStartup : undefined}
            />
          </div>
        </SubagentNavContext.Provider>
      </DelegationContext.Provider>
      <AgentDock agent={agent} approvalId={location.approvalId} onLocate={target => openFocus(target)}
        follow={follow} composer={composer} draftKey={draftKey} currentRef={currentRef}
        readonly={!!openSubagent} onNewSession={() => openSession(NEW_SESSION)} />
    </div>
  );
  if (layout.mode === "mobile") {
    return <section ref={panel} className="@container/agent flex min-h-0 w-full min-w-0 flex-1 flex-col">{content}</section>;
  }
  return (
    <aside
      aria-label={t("studio_agent_panel")}
      data-testid="studio-agent"
      data-studio-drawer={drawer ? "agent" : undefined}
      data-overlay={drawer ? "true" : undefined}
      ref={panel}
      style={drawerVars}
      className={cn(
        "surface-island @container/agent flex min-h-0 min-w-0 flex-col overflow-hidden",
        drawer && `absolute left-(--studio-drawer-left) z-sticky w-(--studio-drawer-w) ${chrome ? "top-[50px] bottom-(--studio-gap)" : "inset-y-(--studio-gap)"}`,
      )}
    >
      {content}
    </aside>
  );
}
