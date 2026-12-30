import { ArrowLeft, Check, ChevronRight, CircleStop, Loader2, Square, X } from "lucide-react";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { voidCall } from "@/utils/async";
import { formatClockTime } from "@/utils/date-format";
import { isDelegation } from "@/utils/agent/subagent";
import type { ContentBlock } from "@/types";
import { useArrivedFailures } from "./arrived-failures";
import { LeafContentBlockRenderer } from "./LeafContentBlockRenderer";
import { TextBlock } from "./TextBlock";
import { CodeBlockFocusDelegatedContext, useKeepCodeBlockFocus } from "./model/StreamMarkdown";
import { WorkRow, useSessionDone } from "./WorkRow";
import { SUBAGENT_ICON, segmentWorkBlocks, type WorkStatus } from "./model/work-label";


export const SubagentNavContext = createContext<((blockId: string) => void) | null>(null);

type CancelState = "cancelling" | Awaited<ReturnType<typeof API.cancelDelegatedTask>>["status"];

export function useDelegationControls(project: string, sessionId: string | null) {
  const { t } = useTranslation("dashboard");
  const [requests, setRequests] = useState<Record<string, CancelState | undefined>>({});
  if (!sessionId) return null;
  return {
    requests,
    async cancel(id: string) {
      setRequests(previous => ({ ...previous, [id]: "cancelling" }));
      try {
        const result = await API.cancelDelegatedTask(project, sessionId, id);
        setRequests(previous => ({ ...previous, [id]: result.status }));
      } catch {
        setRequests(previous => ({ ...previous, [id]: undefined }));
        useAppStore.getState().pushToast(t("cancel_failed"), "error");
      }
    },
  };
}

export const DelegationContext = createContext<ReturnType<typeof useDelegationControls>>(null);

function isActive(status?: string) {
  return status === "queued" || status === "starting" || status === "running";
}

function useSubagentState(block: ContentBlock) {
  const controls = useContext(DelegationContext);
  const task = block.task_info;
  const id = isDelegation(block) && !block.is_error && isActive(task?.task_status) ? task?.task_id : undefined;
  const request = id && controls?.requests[id];
  const pending = request === "cancelling";
  const status = request && !pending ? request : task?.task_status;
  const cancel = controls && id && (!request || pending) ? () => voidCall(controls.cancel(id)) : null;
  return { status, cancel, pending };
}

export function SubagentCancel({ block }: { block: ContentBlock }) {
  const { t } = useTranslation("dashboard");
  const { cancel, pending } = useSubagentState(block);
  if (!cancel) return null;
  const title = deriveDescription(block);
  const label = title ? t("subagent_cancel", { title }) : t("cancel_task");
  const tooltip = pending ? t("cancelling") : t("subagent_stop_tooltip");
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Button
            variant="ghost"
            size="icon-xs"
            className="size-6 shrink-0 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
            disabled={pending}
            onClick={(event) => {
              event.stopPropagation();
              cancel();
            }}
            aria-label={pending ? t("cancelling") : label}
          />
        }
      >
        {pending ? (
          <Loader2 aria-hidden className="size-3 animate-spin" />
        ) : (
          <Square aria-hidden className="size-2.5 fill-current text-destructive" />
        )}
      </TooltipTrigger>
      <TooltipContent side="top">{tooltip}</TooltipContent>
    </Tooltip>
  );
}

export function SubagentTarget({ block }: { block: ContentBlock }) {
  const task = block.task_info ?? block;
  const label = [task?.target_engine_kind, task?.target_model].filter(Boolean).join(" · ");
  if (!label) return null;
  return <span title={label} className="block w-fit max-w-full truncate rounded bg-muted px-1 text-xs font-normal text-muted-foreground">{label}</span>;
}

function deriveStatus(block: ContentBlock, status: string | undefined, sessionDone: boolean): WorkStatus {
  if (status === "failed" || status === "timeout" || block.is_error) return "error";
  if (status === "cancelled" || status === "interrupted" || status === "stopped") return "stopped";
  if (isActive(status)) return "running";
  if (status === "completed" || block.result !== undefined) return "ok";
  return sessionDone ? "stopped" : "running";
}

export function deriveDescription(block: ContentBlock): string {
  const input = block.input ?? {};
  const task = block.task_info;
  return [task?.title, input.title, input.description, input.task, task?.description, input.prompt]
    .find((value): value is string => typeof value === "string" && !!value.trim()) ?? "";
}

function deriveTaskPrompt(block: ContentBlock): string {
  const input = block.input ?? {};
  return [input.task, input.prompt]
    .find((value): value is string => typeof value === "string" && !!value.trim())
    ?.trim() ?? "";
}

export function renderSubagent(block: ContentBlock, index: number) {
  return <SubagentLink key={block.id ?? `block-${index}`} block={block} />;
}

export function renderDelegatedReport(block: ContentBlock, index: number) {
  return <DelegatedTaskReportRow key={block.task_id ?? block.id ?? `report-${index}`} block={block} />;
}

function DelegatedTaskReportRow({ block }: { block: ContentBlock }) {
  const { t } = useTranslation("dashboard");
  const openSubagent = useContext(SubagentNavContext);
  const title = block.title || t("subagent_card_label");
  const targetLabel = [block.target_engine_kind, block.target_model].filter(Boolean).join(" · ");
  const summary = block.summary?.trim() ?? "";
  const time = formatClockTime(block.timestamp);
  const status = block.task_status;
  const failed = status === "failed" || status === "timeout";
  const stopped = status === "cancelled" || status === "interrupted" || status === "stopped";
  const statusText = failed
    ? t("subagent_report_failed")
    : stopped
      ? t("work_status_stopped")
      : t("subagent_report_completed");
  const anchorId = block.tool_use_id;
  const clickable = Boolean(openSubagent && anchorId);
  const Icon = SUBAGENT_ICON;

  const content = (
    <>
      <div className="flex min-w-0 items-center gap-1.5 text-xs">
        <Icon aria-hidden className={cn("size-3.5 shrink-0", failed ? "text-destructive" : "text-muted-foreground")} />
        <span className="min-w-0 truncate font-medium text-foreground">{title}</span>
        {targetLabel && (
          <span className="max-w-32 shrink-0 truncate rounded bg-muted px-1 text-[11px] font-normal text-muted-foreground">
            {targetLabel}
          </span>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1 text-[11px] text-muted-foreground tabular-nums">
          {failed ? (
            <X aria-hidden className="size-3 text-destructive" />
          ) : stopped ? (
            <CircleStop aria-hidden className="size-3 text-muted-foreground" />
          ) : (
            <Check aria-hidden className="size-3 text-success" />
          )}
          <span className={cn(failed && "text-destructive")}>{statusText}</span>
          {time && <span>{time}</span>}
          {clickable && <ChevronRight aria-hidden className="size-3 opacity-60" />}
        </span>
      </div>
      {summary && (
        <p className="mt-1 line-clamp-2 pl-5 text-xs leading-relaxed text-muted-foreground">
          {summary}
        </p>
      )}
    </>
  );

  const shellClass = cn(
    "w-full min-w-0 rounded-lg border border-border/60 bg-muted/25 px-2.5 py-2 text-left transition-colors",
    clickable && "cursor-pointer hover:bg-muted/50 focus-visible:outline-2 focus-visible:outline-ring",
  );

  if (clickable && openSubagent && anchorId) {
    return (
      <button
        type="button"
        data-testid="delegated-task-report"
        className={shellClass}
        onClick={() => openSubagent(anchorId)}
      >
        {content}
      </button>
    );
  }

  return (
    <div data-testid="delegated-task-report" className={shellClass}>
      {content}
    </div>
  );
}

function SubagentLink({ block }: { block: ContentBlock }) {
  const { t } = useTranslation("dashboard");
  const sessionDone = useSessionDone();
  const state = useSubagentState(block);
  const status = deriveStatus(block, state.status, sessionDone);
  const openSubagent = useContext(SubagentNavContext);

  const arrived = useArrivedFailures();
  const subTurns = block.sub_turns ?? [];
  const subBlocks = subTurns.flatMap((turn) => (Array.isArray(turn.content) ? turn.content : []));
  const announced = new Set(
    subTurns.flatMap((turn) =>
      turn.uuid !== undefined && arrived.has(turn.uuid) && Array.isArray(turn.content) ? turn.content : [],
    ),
  );
  const conclusion = subagentConclusion(block);
  const tokens = status === "running" ? block.task_info?.usage?.total_tokens : undefined;
  const description = deriveDescription(block);
  const summary = [description, tokens != null ? t("subagent_tokens", { count: tokens }) : ""]
    .filter(Boolean)
    .join(" · ");

  if (openSubagent && block.id) {
    const id = block.id;
    return (
      <div className="flex min-w-0 items-center gap-1">
        <div className="min-w-0">
          <WorkRow
            icon={SUBAGENT_ICON}
            name={t("subagent_card_label")}
            summary={summary}
            detail={<SubagentTarget block={block} />}
            status={status}
            onOpen={() => openSubagent(id)}
          />
        </div>
        <SubagentCancel block={block} />
      </div>
    );
  }

  return (
    <WorkRow icon={SUBAGENT_ICON} name={t("subagent_card_label")} summary={summary} status={status}>
      {(subBlocks.length > 0 || conclusion) && (
        <SubagentBody subBlocks={subBlocks} announced={announced} conclusion={conclusion} />
      )}
    </WorkRow>
  );
}

/** 子 Agent 的过程与结论；在只读子会话里整页显示。 */
function SubagentBody({
  subBlocks,
  announced,
  conclusion,
}: {
  subBlocks: ContentBlock[];
  announced: ReadonlySet<ContentBlock>;
  conclusion: string;
}) {
  const { t } = useTranslation("dashboard");
  const lastText = [...subBlocks].reverse().find((block) => block.type === "text");
  const shownConclusion = lastText?.type === "text" && lastText.text?.trim() === conclusion ? "" : conclusion;
  return (
    <>
      {subBlocks.length > 0 && (
        <SubagentNavContext.Provider value={null}>
          <SubTimeline blocks={subBlocks} announced={announced} />
        </SubagentNavContext.Provider>
      )}
      {shownConclusion && (
        <div className="flex min-w-0 flex-col gap-0.5">
          <p className="text-xs text-muted-foreground">{t("work_subagent_conclusion")}</p>
          <div className="text-xs text-subtle-foreground">
            <TextBlock text={shownConclusion} size="compact" />
          </div>
        </div>
      )}
    </>
  );
}

function subagentConclusion(block: ContentBlock): string {
  if (isDelegation(block) && !block.is_error) return block.task_info?.summary?.trim() ?? "";
  return (typeof block.result === "string" ? block.result : (block.task_info?.summary ?? "")).trim();
}

function SubTimeline({
  blocks,
  announced,
}: {
  blocks: ContentBlock[];
  announced: ReadonlySet<ContentBlock>;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5 text-xs text-subtle-foreground">
      {segmentWorkBlocks(blocks).map(({ work, items }) =>
        work ? (
          <div key={items[0].index} className="flex min-w-0 flex-col">
            {items.map(({ block, index }) => (
              <div key={block.id ?? index} className="contents">
                <LeafContentBlockRenderer block={block} index={index} announce={announced.has(block)} renderSubagent={renderSubagent} />
              </div>
            ))}
          </div>
        ) : items[0].block.type === "text" ? (
          <TextBlock key={items[0].block.id ?? items[0].index} text={items[0].block.text} size="compact" />
        ) : (
          <div key={items[0].block.id ?? items[0].index} className="contents">
            <LeafContentBlockRenderer
              block={items[0].block}
              index={items[0].index}
              announce={announced.has(items[0].block)}
              renderSubagent={renderSubagent}
            />
          </div>
        ),
      )}
    </div>
  );
}

export function AgentSubagentView({ block, onBack }: { block: ContentBlock; onBack: () => void }) {
  const back = useRef<HTMLButtonElement>(null);
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  useKeepCodeBlockFocus(container);
  useEffect(() => { back.current?.focus({ preventScroll: true }); }, [block.id]);
  const { t } = useTranslation("dashboard");
  const subBlocks = (block.sub_turns ?? []).flatMap((turn) => (Array.isArray(turn.content) ? turn.content : []));
  const conclusion = subagentConclusion(block);
  const taskPrompt = deriveTaskPrompt(block);
  return (
    <>
      <div
        ref={setContainer}
        data-testid="studio-agent-subagent"
        className="relative flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto px-3 pb-3"
      >
        {taskPrompt && (
          <div className="rounded-lg border border-border/60 bg-muted/30 px-2.5 py-2">
            <p className="mb-1 text-[11px] font-medium text-muted-foreground">{t("subagent_task_brief_label")}</p>
            <p className="whitespace-pre-wrap text-xs leading-relaxed text-foreground">{taskPrompt}</p>
          </div>
        )}
        <CodeBlockFocusDelegatedContext.Provider value={true}>
          {subBlocks.length > 0 || conclusion ? (
            <SubagentBody subBlocks={subBlocks} announced={new Set()} conclusion={conclusion} />
          ) : (
            <p className="text-xs text-muted-foreground">{t("studio_agent_subagent_empty")}</p>
          )}
        </CodeBlockFocusDelegatedContext.Provider>
      </div>
      <div className="shrink-0 border-t p-3">
        <Button ref={back} variant="outline" className="w-full" onClick={onBack}>
          <ArrowLeft aria-hidden />{t("studio_agent_subagent_back")}
        </Button>
      </div>
    </>
  );
}
