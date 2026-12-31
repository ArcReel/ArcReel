import { memo, useMemo } from "react";
import { Brain, ListChecks } from "lucide-react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import type { ContentBlock } from "@/types";
import { ContentBlockRenderer } from "./ContentBlockRenderer";
import { EditReceiptInlineRow } from "./EditReceiptInlineRow";
import { thoughtPreview } from "./ThinkingBlock";
import { useToolCallLabel } from "./ToolCallWithResult";
import { WorkRow } from "./WorkRow";
import { bindLiveElapsed } from "./model/live-clock";
import type { TimelineRow } from "./model/timeline-rows";
import { BACKGROUND_TASK_ICON, SKILL_ICON, TOOL_RESULT_ICON, toolLabel, type WorkLabel } from "./model/work-label";

type Group = Extract<TimelineRow, { kind: "work-live" | "work-group" }>;
type Expansion = { open: boolean; onOpenChange: (open: boolean) => void };

const Elapsed = memo(function Elapsed({ startedAtMs }: { startedAtMs: number | null }) {
  const bind = useMemo(() => bindLiveElapsed(startedAtMs), [startedAtMs]);
  return <span ref={bind} aria-hidden className="ml-auto shrink-0 tabular-nums empty:hidden" />;
});

export function WorkingTimelineRow({ startedAtMs }: { startedAtMs: number | null }) {
  const { t } = useTranslation("dashboard");
  return (
    <div role="status">
      <WorkRow icon={Brain} name={t("thinking_streaming")} status="running" shimmer trailing={<Elapsed startedAtMs={startedAtMs} />} />
    </div>
  );
}

function stepLabel(block: ContentBlock, t: TFunction, tool?: WorkLabel): WorkLabel {
  if (block.type === "thinking") return { icon: Brain, name: t("thinking_streaming"), summary: "" };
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
  const preview = !expansion.open && thoughtPreview(row.latestThought?.thinking);
  return (
    <>
      {preview && (
        <div className="mb-1 flex min-w-0 items-start gap-1 px-1 text-xs/relaxed text-muted-foreground">
          <Brain aria-hidden className="mt-0.5 size-4 shrink-0 opacity-75" />
          <p className="line-clamp-2 min-w-0 flex-1 wrap-anywhere">{preview}</p>
        </div>
      )}
      <WorkRow
        {...stepLabel(block, t, tool)}
        {...expansion}
        status={block.is_error ? "error" : "running"}
        shimmer
        trailing={<Elapsed startedAtMs={row.startedAtMs} />}
      >
        <Steps row={row} />
      </WorkRow>
    </>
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

export function TimelineWorkRow({ row, ...expansion }: {
  row: Group | Extract<TimelineRow, { kind: "work-single" }>;
} & Expansion) {
  const receipts = row.kind === "work-single" ? (row.editReceipt ? [row.editReceipt] : []) : row.editReceipts;
  return (
    <>
      {row.kind === "work-single" ? (
        <ContentBlockRenderer {...row.item} />
      ) : row.kind === "work-live" ? (
        <LiveWorkRow row={row} {...expansion} />
      ) : (
        <SettledWorkGroupRow row={row} {...expansion} />
      )}
      {receipts.map(receipt => (
        <EditReceiptInlineRow key={`${receipt.script}:${receipt.revision}`} receipt={receipt} />
      ))}
    </>
  );
}
