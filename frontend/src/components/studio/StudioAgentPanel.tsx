import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import { ArrowLeft, AtSign, Bot, X } from "lucide-react";
import { cn } from "cn";
import { AgentConversation } from "@/components/copilot/AgentConversation";
import {
  deriveDescription,
  deriveStatus,
  SubagentBody,
  subagentConclusion,
  SubagentNavContext,
} from "@/components/copilot/chat/SubagentCard";
import { Button } from "@/components/ui/button";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { ContentBlock, Turn } from "@/types";
import { useStudio, useStudioAgent } from "./studio-context";
import { useStudioStore } from "./studio-store";
import type { StudioLocation } from "./studio-location";

/** 草稿引用的对象：随画布选中项变化，首次输入时冻结。 */
type DraftRef =
  | { kind: "shot"; episode: number; shot_id: string }
  | { kind: "asset"; asset_type: string; asset_id: string }
  | { kind: "episode"; episode: number };

function refFromLocation(location: StudioLocation): DraftRef | null {
  const selection = location.selection;
  if (selection?.kind === "asset") return { kind: "asset", asset_type: selection.asset_type, asset_id: selection.asset_id };
  if (location.episode === null) return null;
  if (selection?.kind === "shot") return { kind: "shot", episode: location.episode, shot_id: selection.shot_id };
  return { kind: "episode", episode: location.episode };
}

/** 冻结后带 ref（可为 null 表示冻结时没有选中项）；只移除过引用、还没输入时只有 dismissed。 */
type DraftRefEntry = { ref?: DraftRef | null; dismissed: boolean };

function sameRef(a: DraftRef | null, b: DraftRef | null): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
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

/**
 * 新工作台的 Agent 面板。会话主体（消息流、提问、审批、输入框）与旧工作台共用 AgentConversation；
 * 这里只负责标题与开合、子会话导航，以及把画布选中项作为草稿引用附在消息正文之后。
 * 占列时宽度来自列宽方案；视口 < 1180 时覆盖在侧栏右侧。打开与关闭由侧栏会话行经 openSession / closeAgent 驱动。
 */
export function StudioAgentPanel({ drawer = false }: { drawer?: boolean }) {
  const { t } = useTranslation("dashboard");
  const { location, layout, go, openFocus, closeAgent } = useStudio();
  const agent = useStudioAgent();
  const isDraft = useAssistantStore((s) => s.isDraftSession);
  const currentSessionId = useAssistantStore((s) => s.currentSessionId);
  const session = useAssistantStore((s) => s.sessions.find((entry) => entry.id === location.session) ?? null);
  const sessionStatus = useAssistantStore((s) => s.sessionStatus);
  const turns = useAssistantStore((s) => s.turns);
  const draftTurn = useAssistantStore((s) => s.draftTurn);
  const pendingApprovals = useAssistantStore((s) => s.pendingApprovals);
  const headingRef = useRef<HTMLHeadingElement>(null);

  const name = isDraft && !session ? t("studio_session_new") : session?.title || t("studio_session_untitled");
  const drawerVars = drawer
    ? ({ "--studio-drawer-left": `${layout.sidebarPx + 2 * layout.gap}px`, "--studio-drawer-w": `${layout.agentDrawerPx}px` } as CSSProperties)
    : undefined;

  // 打开面板时焦点进入标题；深链审批时由审批卡自己取得焦点。只看打开那一刻的地址。
  const [openedWithApproval] = useState(location.approvalId !== null);
  useEffect(() => {
    if (!openedWithApproval) headingRef.current?.focus({ preventScroll: true });
  }, [openedWithApproval]);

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

  // 子会话：父会话里的 Agent/Task 调用，列在顶部，点开后只读查看，可随时回到父会话。
  const subagents = useMemo(() => collectSubagents(turns, draftTurn), [turns, draftTurn]);
  const [subagentId, setSubagentId] = useState<string | null>(null);
  const [subagentSession, setSubagentSession] = useState(currentSessionId);
  if (subagentSession !== currentSessionId) {
    setSubagentSession(currentSessionId);
    setSubagentId(null);
  }
  const openSubagent = subagents.find((block) => block.id === subagentId) ?? null;
  const sessionDone = sessionStatus !== "running";

  // 草稿引用：输入框为空时跟随画布选中项；首次输入时冻结，之后选中项变化只提示，可一键改绑或移除。
  const refKey = JSON.stringify(refFromLocation(location));
  const currentRef = useMemo(() => JSON.parse(refKey) as DraftRef | null, [refKey]);
  // 与输入框草稿同一归属保存：关闭面板或换会话再回来，引用随草稿还原，不会被换成当前选中项。
  const projectName = useProjectsStore((s) => s.currentProjectName);
  const draftKey = composerDraftKey(projectName, currentSessionId);
  const refKeyInView = `agent-draft-ref:${draftKey}`;
  const hasText = useAssistantStore((s) => Boolean(s.composerDrafts[draftKey]?.trim()));
  const refEntry = useStudioStore((s) => s.viewState[refKeyInView]) as DraftRefEntry | undefined;
  const setViewState = useStudioStore((s) => s.setViewState);
  useEffect(() => {
    const entry = useStudioStore.getState().viewState[refKeyInView] as DraftRefEntry | undefined;
    const frozen = entry !== undefined && "ref" in entry;
    if (!hasText && frozen) setViewState(refKeyInView, undefined);
    else if (hasText && !frozen) setViewState(refKeyInView, { ref: currentRef, dismissed: entry?.dismissed ?? false });
  }, [currentRef, hasText, refKeyInView, setViewState]);
  const frozenRef = refEntry !== undefined && "ref" in refEntry ? refEntry.ref : undefined;
  const dismissed = refEntry?.dismissed ?? false;
  const setFrozenRef = (ref: DraftRef | null) => setViewState(refKeyInView, { ref, dismissed: false });
  const setDismissed = () => setViewState(refKeyInView, { ...refEntry, dismissed: true });
  const draftRef = dismissed ? null : frozenRef === undefined ? currentRef : frozenRef;
  const stale = !dismissed && frozenRef !== undefined && currentRef !== null && !sameRef(frozenRef, currentRef);

  const refLabel = useCallback(
    (ref: DraftRef) => {
      if (ref.kind === "shot") return t("studio_agent_ref_shot", { episode: ref.episode, id: ref.shot_id });
      if (ref.kind === "asset") return t("studio_agent_ref_asset", { type: t(`studio_agent_ref_type_${ref.asset_type}`), id: ref.asset_id });
      return t("studio_episode_number", { episode: ref.episode });
    },
    [t],
  );
  const prepareMessage = useCallback(
    // 引用附在正文之后：会话标题取自首条消息开头，不能被引用占满。
    (text: string) => (draftRef ? `${text}\n\n${t("studio_agent_ref_note", { ref: refLabel(draftRef) })}` : text),
    [draftRef, refLabel, t],
  );

  const composerTop = draftRef || stale ? (
    <div data-testid="studio-agent-draft-ref" className="mb-2 flex min-w-0 flex-wrap items-center gap-1.5 text-xs">
      {draftRef && (
        <span className="inline-flex h-6 min-w-0 max-w-full items-center gap-1 rounded-md bg-muted pr-0.5 pl-1.5 text-foreground">
          <AtSign aria-hidden className="size-3 shrink-0 text-muted-foreground" />
          <span className="min-w-0 truncate">{stale ? t("studio_agent_ref_still", { ref: refLabel(draftRef) }) : refLabel(draftRef)}</span>
          <button
            type="button"
            aria-label={t("studio_agent_ref_remove", { ref: refLabel(draftRef) })}
            onClick={setDismissed}
            className="grid size-5 shrink-0 place-items-center rounded-sm text-muted-foreground outline-none hover:bg-background focus-visible:ring-3 focus-visible:ring-ring/50"
          >
            <X aria-hidden className="size-3" />
          </button>
        </span>
      )}
      {stale && currentRef && (
        <Button type="button" variant="link" size="xs" onClick={() => setFrozenRef(currentRef)}>
          {t("studio_agent_ref_rebind", { ref: refLabel(currentRef) })}
        </Button>
      )}
    </div>
  ) : null;

  // Esc 先退出只读子会话；抽屉形态的关闭由壳层统一处理（与检查器抽屉按最近打开的先关）。
  const asideRef = useRef<HTMLElement>(null);
  const backRef = useRef<HTMLButtonElement>(null);
  const inSubagent = openSubagent !== null;
  // 进入子会话时焦点落到返回按钮，键盘用户可直接 Enter 或 Esc 回到父会话。
  useEffect(() => {
    if (inSubagent) backRef.current?.focus();
  }, [inSubagent]);
  useEffect(() => {
    const aside = asideRef.current;
    if (!aside || !inSubagent) return;
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      setSubagentId(null);
    };
    aside.addEventListener("keydown", onKeyDown);
    return () => aside.removeEventListener("keydown", onKeyDown);
  }, [inSubagent]);

  return (
    <aside
      aria-label={t("studio_agent_panel")}
      data-testid="studio-agent"
      data-agent-morph=""
      data-studio-drawer={drawer ? "agent" : undefined}
      data-overlay={drawer ? "true" : undefined}
      ref={asideRef}
      style={drawerVars}
      className={cn(
        "glass-surface flex min-h-0 min-w-0 flex-col overflow-hidden rounded-xl",
        drawer && "absolute inset-y-(--studio-gap) left-(--studio-drawer-left) z-sticky w-(--studio-drawer-w)",
      )}
    >
      <div className="flex h-12 shrink-0 items-center gap-1 px-3">
        {openSubagent ? (
          <Button ref={backRef} variant="ghost" size="icon-sm" aria-label={t("studio_agent_subagent_back")} title={t("studio_agent_subagent_back")} onClick={() => setSubagentId(null)}>
            <ArrowLeft aria-hidden />
          </Button>
        ) : null}
        <h2 ref={headingRef} tabIndex={-1} className="min-w-0 flex-1 truncate text-sm font-semibold outline-none" title={name}>
          {openSubagent ? deriveDescription(openSubagent) || t("subagent_card_label") : name}
        </h2>
        <Button variant="ghost" size="icon-sm" aria-label={t("studio_agent_close")} title={t("studio_agent_close")} onClick={closeAgent}>
          <X aria-hidden />
        </Button>
      </div>

      {subagents.length > 0 && !openSubagent && (
        <nav aria-label={t("studio_agent_subagents")} className="relative flex shrink-0 gap-1 overflow-x-auto px-3 pb-2" data-testid="studio-agent-subagents">
          {subagents.map((block) => {
            const status = deriveStatus(block, sessionDone);
            return (
              <button
                key={block.id}
                type="button"
                data-status={status}
                onClick={() => setSubagentId(block.id ?? null)}
                className="inline-flex h-7 max-w-48 shrink-0 items-center gap-1.5 rounded-md border border-border px-2 text-xs outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50"
              >
                <Bot
                  aria-hidden
                  className={cn(
                    "size-3.5 shrink-0",
                    status === "running" ? "animate-pulse text-primary" : status === "error" ? "text-destructive" : "text-muted-foreground",
                  )}
                />
                <span className="min-w-0 truncate">{deriveDescription(block) || t("subagent_card_label")}</span>
              </button>
            );
          })}
        </nav>
      )}

      <div className="flex min-h-0 flex-1 flex-col">
        <SubagentNavContext.Provider value={setSubagentId}>
          <AgentConversation
            api={agent}
            approvalId={location.approvalId}
            readonly={openSubagent !== null}
            replaceFlow={openSubagent ? <SubagentView block={openSubagent} /> : undefined}
            composerTop={composerTop}
            prepareMessage={prepareMessage}
            onLocate={(target) => openFocus(target)}
          />
        </SubagentNavContext.Provider>
      </div>
    </aside>
  );
}

function SubagentView({ block }: { block: ContentBlock }) {
  const { t } = useTranslation("dashboard");
  const subBlocks = (block.sub_turns ?? []).flatMap((turn) => (Array.isArray(turn.content) ? turn.content : []));
  const conclusion = subagentConclusion(block);
  return (
    <div data-testid="studio-agent-subagent" className="relative flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto px-3 pb-3">
      <p role="note" className="text-xs text-muted-foreground">{t("studio_agent_subagent_readonly")}</p>
      {subBlocks.length > 0 || conclusion ? (
        <SubagentBody subBlocks={subBlocks} announced={new Set()} conclusion={conclusion} />
      ) : (
        <p className="text-xs text-muted-foreground">{t("studio_agent_subagent_empty")}</p>
      )}
    </div>
  );
}
