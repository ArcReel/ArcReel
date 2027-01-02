import { memo, useCallback, useMemo } from "react";
import { cn } from "cn";
import { Brain, ChevronRight, CircleAlert, ListChecks } from "lucide-react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import type { ContentBlock } from "@/types";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { formatClockTime } from "@/utils/date-format";
import { ContentBlockRenderer } from "./ContentBlockRenderer";
import { EditReceiptInlineRow } from "./EditReceiptInlineRow";
import { thoughtPreview } from "./ThinkingBlock";
import { useToolCallLabel } from "./ToolCallWithResult";
import { WorkRow } from "./WorkRow";
import { bindLiveElapsed, formatElapsed } from "./model/live-clock";
import type { TimelineRow } from "./model/timeline-rows";
import { BACKGROUND_TASK_ICON, SKILL_ICON, TOOL_RESULT_ICON, toolLabel, type WorkLabel } from "./model/work-label";

type Group = Extract<TimelineRow, { kind: "work-live" | "work-group" | "turn-fold" }>;
type Expansion = { open: boolean; onOpenChange: (open: boolean) => void };

const Elapsed = memo(function Elapsed({ startedAtMs }: { startedAtMs: number | null }) {
  const bind = useMemo(() => bindLiveElapsed(startedAtMs), [startedAtMs]);
  return <span ref={bind} aria-hidden className="ml-auto shrink-0 tabular-nums empty:hidden" />;
});

const headerClass = "border-b border-border/60 pb-1.5 pt-0.5 text-xs text-muted-foreground select-none";
const headerLineClass = "flex min-h-[24px] items-center gap-1";

export function WorkingTimelineRow({ startedAtMs }: { startedAtMs: number | null }) {
  const { t } = useTranslation("dashboard");
  return (
    <div role="status" className={headerClass}>
      <div className={headerLineClass}>
        <span className="px-1">{t("agent_working")}</span>
        <Elapsed startedAtMs={startedAtMs} />
      </div>
    </div>
  );
}

function TurnFoldRow({ row, observedMs, open, onOpenChange }: {
  row: Extract<Group, { kind: "turn-fold" }>;
  observedMs?: number;
} & Expansion) {
  const { t } = useTranslation("dashboard");
  const count = row.items.length;
  const ms = row.durationMs ?? observedMs ?? 0;
  const time = formatClockTime(row.timestamp);
  return (
    <Collapsible className={headerClass} open={open} onOpenChange={onOpenChange}>
      <div className={headerLineClass}>
        <CollapsibleTrigger className={cn(
          "group/fold inline-flex min-w-0 cursor-pointer items-center gap-1 rounded-md px-1 py-0.5 text-left transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring",
          row.hasError && "text-destructive",
        )}>
          {row.hasError && <CircleAlert aria-label={t("work_status_failed")} className="size-3.5 shrink-0 text-destructive" />}
          <span className="truncate">
            {ms >= 1000
              ? t("turn_fold_worked", { count, duration: formatElapsed(Math.floor(ms / 1000)) })
              : t("turn_fold_steps", { count })}
          </span>
          <ChevronRight aria-hidden className="size-3.5 shrink-0 opacity-70 transition-transform group-aria-expanded/fold:rotate-90" />
        </CollapsibleTrigger>
        {time && <time className="ml-auto shrink-0 tabular-nums text-muted-foreground/80">{time}</time>}
      </div>
      {open && (
        <CollapsibleContent className="sg-agent-fold">
          <div className="min-h-0 overflow-hidden">
            <div className="mt-1 mb-0.5 ml-1.5 flex min-w-0 flex-col gap-1 border-l border-border pl-2">
              <Steps row={row} />
            </div>
          </div>
        </CollapsibleContent>
      )}
    </Collapsible>
  );
}

export function ThinkingTimelineRow() {
  const { t } = useTranslation("dashboard");
  return <WorkRow icon={Brain} name={t("thinking_streaming")} status="running" shimmer />;
}

function stepLabel(block: ContentBlock, t: TFunction, tool?: WorkLabel): WorkLabel {
  if (block.type === "thinking") return { icon: Brain, name: t("thinking_streaming"), summary: thoughtPreview(block.thinking) };
  if (block.type === "task_progress") {
    return { icon: BACKGROUND_TASK_ICON, name: t("work_background_task"), summary: block.summary || block.description || "" };
  }
  if (block.type === "tool_result") {
    return { icon: TOOL_RESULT_ICON, name: t("work_tool_result"), summary: block.content?.split("\n", 1)[0] ?? "" };
  }
  if (block.type === "skill_invocation" || block.name === "Skill") {
    const skill = block.skill_name || block.input?.skill || block.input?.name;
    return { icon: SKILL_ICON, name: `/${typeof skill === "string" ? skill : t("skill_chip_unknown")}`, summary: block.skill_args ?? "" };
  }
  const label = tool ?? toolLabel(block.name ?? "", undefined, t, []);
  return { ...label, name: label.name || t("work_tool_fallback") };
}

function groupSummary(items: Group["items"], t: TFunction) {
  const counts = new Map<string, number>();
  for (const { block } of items) {
    if (block.type === "thinking") continue;
    const { name } = stepLabel(block, t);
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  if (!counts.size) return t("thinking_process_label");
  const list = Array.from(counts, ([name, count]) => count > 1 ? `${name} ×${count}` : name);
  if (list.length <= 3) return list.join(" · ");
  return t("work_group_more", { list: list.slice(0, 2).join(t("tool_summary_separator")), total: items.length });
}

function LiveWorkRow({ row, ...expansion }: { row: Extract<Group, { kind: "work-live" }> } & Expansion) {
  const { t } = useTranslation("dashboard");
  const { block } = row.currentItem;
  const tool = useToolCallLabel(block);
  const count = row.items.length;
  return (
    <WorkRow
      {...stepLabel(block, t, tool)}
      {...expansion}
      status={block.is_error ? "error" : "running"}
      shimmer
      trailing={count >= 2 ? <span className="ml-auto shrink-0 tabular-nums">{t("work_live_steps", { count })}</span> : undefined}
    >
      <Steps row={row} />
    </WorkRow>
  );
}

function SettledWorkGroupRow({ row, ...expansion }: { row: Extract<Group, { kind: "work-group" }> } & Expansion) {
  const { t } = useTranslation("dashboard");
  return (
    <WorkRow icon={ListChecks} name={groupSummary(row.items, t)} status={row.hasError ? "error" : "ok"} {...expansion}>
      <Steps row={row} />
    </WorkRow>
  );
}

function Steps({ row }: { row: Group }) {
  if (row.items.every(({ block }) => block.type === "thinking")) {
    return row.items.map(({ block, index }) => (
      block.thinking ? (
        <p key={block.id ?? index} className="text-xs/relaxed whitespace-pre-wrap text-subtle-foreground wrap-anywhere">
          {block.thinking}
        </p>
      ) : null
    ));
  }
  return row.items.map(({ block, index }, i) => (
    <ContentBlockRenderer
      key={block.id ?? index}
      block={block}
      index={index}
      streaming={row.kind === "work-live" && row.streaming && i === row.items.length - 1}
    />
  ));
}

type TimelineWorkRowItem = Group | Extract<TimelineRow, { kind: "work-single" }>;

interface TimelineWorkRowProps {
  observedMs?: number;
  row: TimelineWorkRowItem;
  open: boolean;
  groupKey: string;
  onToggleOpen: (key: string, open: boolean) => void;
}

function sameWorkRow(a: TimelineWorkRowItem, b: TimelineWorkRowItem): boolean {
  if (a === b) return true;
  if (a.kind !== b.kind || a.key !== b.key) return false;
  if (a.kind === "work-single" && b.kind === "work-single") {
    return a.item.block === b.item.block && a.item.index === b.item.index && a.editReceipt === b.editReceipt;
  }
  if (a.kind === "work-single" || b.kind === "work-single") return false;
  if (a.groupKey !== b.groupKey || a.items.length !== b.items.length) return false;
  if (a.kind === "turn-fold" && b.kind === "turn-fold") {
    if (a.hasError !== b.hasError || a.durationMs !== b.durationMs || a.timestamp !== b.timestamp || a.anchor !== b.anchor) {
      return false;
    }
  } else if (a.kind === "work-group" && b.kind === "work-group") {
    if (a.hasError !== b.hasError) return false;
  } else if (a.kind === "work-live" && b.kind === "work-live") {
    if (a.streaming !== b.streaming || a.currentItem.block !== b.currentItem.block) return false;
  }
  for (let i = 0; i < a.items.length; i += 1) {
    if (a.items[i].block !== b.items[i].block || a.items[i].index !== b.items[i].index) return false;
  }
  if (a.editReceipts.length !== b.editReceipts.length) return false;
  for (let i = 0; i < a.editReceipts.length; i += 1) {
    if (a.editReceipts[i].revision !== b.editReceipts[i].revision || a.editReceipts[i].script !== b.editReceipts[i].script) {
      return false;
    }
  }
  return true;
}

export const TimelineWorkRow = memo(
  function TimelineWorkRow({ row, observedMs, open, groupKey, onToggleOpen }: TimelineWorkRowProps) {
    const onOpenChange = useCallback((nextOpen: boolean) => onToggleOpen(groupKey, nextOpen), [groupKey, onToggleOpen]);
    const receipts = row.kind === "work-single" ? (row.editReceipt ? [row.editReceipt] : []) : row.editReceipts;
    return (
      <>
        {row.kind === "work-single" ? (
          <ContentBlockRenderer {...row.item} />
        ) : row.kind === "work-live" ? (
          <LiveWorkRow row={row} open={open} onOpenChange={onOpenChange} />
        ) : row.kind === "turn-fold" ? (
          <TurnFoldRow row={row} observedMs={observedMs} open={open} onOpenChange={onOpenChange} />
        ) : (
          <SettledWorkGroupRow row={row} open={open} onOpenChange={onOpenChange} />
        )}
        {receipts.map(receipt => (
          <EditReceiptInlineRow key={`${receipt.script}:${receipt.revision}`} receipt={receipt} />
        ))}
      </>
    );
  },
  (prev, next) =>
    prev.open === next.open &&
    prev.observedMs === next.observedMs &&
    prev.groupKey === next.groupKey &&
    prev.onToggleOpen === next.onToggleOpen &&
    sameWorkRow(prev.row, next.row),
);
