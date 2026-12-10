import type { ReactNode } from "react";
import { LoaderCircle } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { EpisodeItemRefView } from "@/components/shared/episode-item/EpisodeItemRef";
import { TaskElapsedReadout } from "@/components/shared/task-status/TaskElapsedReadout";
import { TextTaskLongWaitHint, TextTaskPhaseLabel } from "@/components/shared/task-status/TextTaskProgress";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Button } from "@/components/ui/button";
import { useNowTick } from "@/hooks/useNowTick";
import { isActiveStatus, useTasksStore } from "@/stores/tasks-store";
import { formatCurrencyAmount } from "@/utils/providers/cost-format";
import { formatShortDateTime } from "@/utils/date-format";
import {
  MEDIA_META,
  STATUS_DOT_CLASSES,
  STATUS_LABEL_KEYS,
  STATUS_TEXT_CLASSES,
  elapsedSince,
  failurePhraseKey,
  formatDurationMs,
  targetParts,
} from "./usage-record-format";
import type { UsageRecordView } from "./usage-record-view";

export interface RecordRowProps {
  record: UsageRecordView;
  layout: "table" | "compact";
  providerLabel: (provider: string | null) => string;
  projectLabel?: (record: UsageRecordView) => string;
  showProject?: boolean;
  onOpenDetail?: (recordId: number) => void;
  trailing?: ReactNode;
}

export function TargetLabel({ record, focusable = true }: { record: UsageRecordView; focusable?: boolean }) {
  const { t } = useTranslation("dashboard");
  const { item, prefix, name } = targetParts(record.segmentId, record.segmentRef, record.purpose, t);
  const text = item?.excerpt ? `${name} · ${item.excerpt}` : name;
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      {item && (
        <EpisodeItemRefView
          item={{ ...item, excerpt: "" }}
          kind={item.kind}
          projectName={record.projectName}
          className="shrink-0"
        />
      )}
      {prefix && <span className="num shrink-0 text-foreground">{prefix}</span>}
      {text && (
        <TruncatedText
          text={text}
          focusable={focusable}
          className={item || prefix ? "text-subtle-foreground" : "text-foreground"}
        />
      )}
    </span>
  );
}

function ActiveTextStatusLabel({ taskId }: { taskId: string }) {
  const { t } = useTranslation("dashboard");
  const task = useTasksStore((s) => s.rowsById.get(taskId));
  const progress = useTasksStore((s) => s.progressById.get(taskId));
  if (!task || !isActiveStatus(task.status)) {
    return (
      <span className="flex min-w-0 items-center gap-1.5">
        <span aria-hidden="true" className={cn("size-1.5 shrink-0 rounded-full", STATUS_DOT_CLASSES.pending)} />
        <span className={cn("shrink-0 whitespace-nowrap", STATUS_TEXT_CLASSES.pending)}>
          {t(STATUS_LABEL_KEYS.pending)}
        </span>
      </span>
    );
  }
  return (
    <span className="flex min-w-0 flex-col gap-0.5">
      <span className="flex min-w-0 items-center gap-1.5">
        <LoaderCircle aria-hidden="true" className="size-3.5 shrink-0 animate-spin text-primary" />
        <TextTaskPhaseLabel
          progress={task.status === "running" ? progress : undefined}
          fallback={t(task.status === "queued" ? "queued_status" : "generating_status")}
          className="wrap-anywhere text-primary"
        />
      </span>
      <TextTaskLongWaitHint task={task} />
    </span>
  );
}

function StatusLabel({
  record,
  showPhrase,
  focusable = true,
}: {
  record: UsageRecordView;
  showPhrase: boolean;
  focusable?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  if (record.status === "pending" && record.mediaType === "text" && record.taskId !== null) {
    return <ActiveTextStatusLabel taskId={record.taskId} />;
  }
  const phraseKey = record.status === "failed" && showPhrase ? failurePhraseKey(record.errorCode) : null;
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span aria-hidden="true" className={cn("size-1.5 shrink-0 rounded-full", STATUS_DOT_CLASSES[record.status])} />
      <span className={cn("shrink-0 whitespace-nowrap", STATUS_TEXT_CLASSES[record.status])}>
        {t(STATUS_LABEL_KEYS[record.status])}
      </span>
      {phraseKey && <TruncatedText text={t(phraseKey)} focusable={focusable} className="text-muted-foreground" />}
    </span>
  );
}

function ElapsedCell({ record }: { record: UsageRecordView }) {
  const { t } = useTranslation("dashboard");
  const now = useNowTick();
  const task = useTasksStore((s) => (record.taskId ? s.rowsById.get(record.taskId) : undefined));
  if (task) return <TaskElapsedReadout task={task} />;
  return <>{elapsedSince(record.startedAt, now, t)}</>;
}

function DurationLabel({ record }: { record: UsageRecordView }) {
  const { t } = useTranslation("dashboard");
  return record.status === "pending" ? <ElapsedCell record={record} /> : <>{formatDurationMs(record.durationMs, t)}</>;
}

function CostLabel({ record }: { record: UsageRecordView }) {
  const { t } = useTranslation("dashboard");
  if (record.status === "pending") return "—";
  if (record.billingMode === "subscription") {
    return (
      <>
        <span className="block">{t("usage_cost_subscription_included")}</span>
        {record.apiEquivalentCost !== null && (
          <span className="num block text-muted-foreground">
            {t("usage_cost_approximate_amount", {
              amount: formatCurrencyAmount(record.currency, record.apiEquivalentCost, { maximumFractionDigits: 4 }),
            })}
          </span>
        )}
      </>
    );
  }
  if (record.costAmount === null) return t("usage_cost_unpriced");
  const amount = formatCurrencyAmount(record.currency, record.costAmount, { maximumFractionDigits: 4 });
  return <span className="num">{amount}</span>;
}

function MediaIcon({ record, className }: { record: UsageRecordView; className?: string }) {
  const { t } = useTranslation("dashboard");
  const media = MEDIA_META[record.mediaType];
  return (
    <media.Icon role="img" aria-label={t(media.labelKey)} className={cn("size-3.5 shrink-0", media.iconClass, className)} />
  );
}

export function RecordRow({
  record,
  layout,
  providerLabel,
  projectLabel,
  showProject = true,
  onOpenDetail,
  trailing,
}: RecordRowProps) {
  const { t } = useTranslation("dashboard");
  const model = record.model ?? t("usage_model_unresolved");
  const recordId = record.recordId;
  const canOpen = recordId !== null && onOpenDetail !== undefined;

  if (layout === "compact") {
    const focusable = !canOpen;
    const body = (
      <>
        <MediaIcon record={record} className="mt-0.5" />
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="flex min-w-0 items-center gap-2 text-sm">
            <TargetLabel record={record} focusable={focusable} />
            <span className="num ml-auto shrink-0 text-xs text-muted-foreground">
              <DurationLabel record={record} />
            </span>
          </span>
          <span className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
            <TruncatedText text={`${providerLabel(record.provider)} · ${model}`} focusable={focusable} />
            <span className="ml-auto shrink-0">
              <StatusLabel record={record} showPhrase={!trailing} focusable={focusable} />
            </span>
          </span>
        </span>
      </>
    );
    return (
      <div className="flex items-start gap-1">
        {canOpen ? (
          <button
            type="button"
            onClick={() => onOpenDetail(recordId)}
            className="flex min-w-0 flex-1 items-start gap-2 rounded-md px-2 py-1.5 text-left transition-colors hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
          >
            {body}
          </button>
        ) : (
          <div className="flex min-w-0 flex-1 items-start gap-2 px-2 py-1.5">{body}</div>
        )}
        {trailing && <div className="shrink-0 py-1 pr-1">{trailing}</div>}
      </div>
    );
  }

  return (
    <tr className="border-t border-border transition-colors hover:bg-muted/30">
      <td className="py-2 pl-3">
        <MediaIcon record={record} />
      </td>
      {showProject && (
        <td className="px-2 py-2">
          <TruncatedText text={projectLabel?.(record) ?? record.projectName} />
        </td>
      )}
      <td className="px-2 py-2">
        <TargetLabel record={record} />
      </td>
      <td className="px-2 py-2">
        <TruncatedText text={model} className="num text-xs text-subtle-foreground" />
        <TruncatedText text={providerLabel(record.provider)} className="text-xs text-muted-foreground" />
      </td>
      <td className="px-2 py-2">
        <StatusLabel record={record} showPhrase />
      </td>
      <td className="num px-2 py-2 text-right text-xs whitespace-nowrap text-muted-foreground">
        <DurationLabel record={record} />
      </td>
      <td className="num px-2 py-2 text-xs whitespace-nowrap text-muted-foreground">
        {formatShortDateTime(record.startedAt) ?? "—"}
      </td>
      <td className="px-2 py-2 text-right text-xs wrap-anywhere">
        <CostLabel record={record} />
      </td>
      <td className="py-2 pr-3 text-right">
        {trailing ??
          (canOpen && (
            <Button variant="ghost" size="xs" onClick={() => onOpenDetail(recordId)}>
              {t("usage_row_detail")}
            </Button>
          ))}
      </td>
    </tr>
  );
}
