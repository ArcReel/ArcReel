import { isSubagentBlock } from "@/utils/agent/subagent";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { reducedAgentMotion } from "./agent/panel-morph";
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

export function AgentPanelContent() {
  const { location, go, openFocus, openSession, closeAgent } = useStudio();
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
  const activeSubagentId = subagentSession === currentSessionId ? subagentId : null;
  const openSubagent = useAssistantStore((s) =>
    activeSubagentId ? findSubagentBlock(s.turns, s.draftTurn, activeSubagentId) : null,
  );
  const approvalPending = useAssistantStore(
    (s) => location.approvalId !== null && s.pendingApprovals.some((item) => item.approval_id === location.approvalId),
  );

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
  const panel = useRef<HTMLDivElement>(null);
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

  return (
    <div ref={panel} className="flex min-h-0 flex-1 flex-col">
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
}
