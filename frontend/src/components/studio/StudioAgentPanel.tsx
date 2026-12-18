import { useWindowChrome } from "@/desktop/host";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { reducedAgentMotion } from "./agent/panel-morph";
import { AgentHeader } from "./agent/AgentHeader";
import { AgentSubagentView, SubagentNavContext } from "./agent/AgentSubagentView";
import { AgentMessageList, type AgentMessageListHandle } from "./agent/AgentMessageList";
import type { AgentComposerHandle } from "./agent/AgentComposer";
import { AgentDock } from "./agent/AgentDock";
import { voidCall } from "@/utils/async";
import { composerDraftKey, useAssistantStore, type DraftRef } from "@/stores/assistant-store";
import type { ContentBlock, Turn } from "@/types";
import { useStudio, useStudioAgent } from "./studio-context";
import { NEW_SESSION } from "./agent/useStudioSessionRoute";
import type { StudioLocation } from "./studio-location";

/** 草稿引用的对象：随画布选中项变化，首次输入时冻结。 */
function refFromLocation(location: StudioLocation): DraftRef | null {
  const selection = location.selection;
  if (selection?.kind === "asset") return { kind: "asset", asset_type: selection.asset_type, asset_id: selection.asset_id };
  if (location.episode === null) return null;
  if (selection?.kind === "shot") return { kind: "shot", episode_id: location.episode, shot_id: selection.shot_id };
  return { kind: "episode", episode_id: location.episode };
}

function isSubagentBlock(block: ContentBlock): boolean {
  return block.type === "tool_use" && (block.name === "Agent" || block.name === "Task" || Boolean(block.sub_turns));
}

function collectSubagents(turns: Turn[], draft: Turn | null): ContentBlock[] {
  const found: ContentBlock[] = [];
  for (const turn of draft ? [...turns, draft] : turns) {
    if (turn.type !== "assistant" || !Array.isArray(turn.content)) continue;
    for (const block of turn.content) if (block.id && isSubagentBlock(block)) found.push(block);
  }
  return found;
}

export function StudioAgentPanel({ drawer = false }: { drawer?: boolean }) {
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
  const turns = useAssistantStore((s) => s.turns);
  const draftTurn = useAssistantStore((s) => s.draftTurn);
  const pendingApprovals = useAssistantStore((s) => s.pendingApprovals);
  const drawerVars = drawer
    ? ({ "--studio-drawer-left": `${layout.sidebarPx + 2 * layout.gap}px`, "--studio-drawer-w": `${layout.agentDrawerPx}px` } as CSSProperties)
    : undefined;

  // 审批处理完后从地址上去掉它，刷新或后退不会再定位到已失效的卡片。
  const seenApproval = useRef<string | null>(null);
  const approvalPending = location.approvalId !== null && pendingApprovals.some((item) => item.approval_id === location.approvalId);
  useEffect(() => {
    if (approvalPending) seenApproval.current = location.approvalId;
    else if (location.approvalId && seenApproval.current === location.approvalId) {
      seenApproval.current = null;
      go({ ...location, approvalId: null }, { replace: true });
    }
  }, [approvalPending, location, go]);

  // 子会话：父会话里的 Agent/Task 调用，显示在消息流，点开后只读查看，可随时回到父会话。
  const subagents = useMemo(() => collectSubagents(turns, draftTurn), [turns, draftTurn]);
  const [subagentId, setSubagentId] = useState<string | null>(null);
  const [subagentSession, setSubagentSession] = useState(currentSessionId);
  if (subagentSession !== currentSessionId) {
    setSubagentSession(currentSessionId);
    setSubagentId(null);
  }
  const openSubagent = subagents.find((block) => block.id === subagentId) ?? null;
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
      <div className="flex min-h-0 flex-1 flex-col">
        <AgentHeader child={openSubagent} onClose={closeAgent} />
        {openSubagent && <AgentSubagentView block={openSubagent} onBack={back} />}
        <SubagentNavContext.Provider value={enter}>
          <div ref={messages} hidden={!!openSubagent} className="flex min-h-0 flex-1 flex-col">
            <AgentMessageList
              key={currentSessionId ?? NEW_SESSION}
              ref={list}
              onSubmitEdit={archived ? undefined : (id, text, images) => voidCall(agent.rewriteMessage(id, text, images))}
              onRetryStartup={retry ? () => composer.current?.send() : undefined}
            />
          </div>
        </SubagentNavContext.Provider>
        <AgentDock agent={agent} approvalId={location.approvalId} onLocate={target => openFocus(target)}
          follow={follow} composer={composer} draftKey={draftKey} currentRef={currentRef}
          readonly={!!openSubagent} onNewSession={() => openSession(NEW_SESSION)} />
      </div>
    </aside>
  );
}
