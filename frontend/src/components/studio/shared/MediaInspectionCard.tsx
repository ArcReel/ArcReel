import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Scissors, TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import type { EvaluationFlag, MediaEvaluation } from "@/types/media-evaluation";
import { errMsg } from "@/utils/async";
import { mediaSeconds } from "./media-time";

const findings = {
  tail_decay: { label: "eval_tail_decay", detail: "eval_tail_detail" },
  dialogue_cutoff: { label: "eval_dialogue_cutoff", detail: "eval_dialogue_detail" },
  visual_defect: { label: "eval_visual_defect", detail: "eval_visual_detail" },
} as const;

type Finding = typeof findings[keyof typeof findings];

function buildInspectionFindings(evaluation: MediaEvaluation) {
  if (evaluation.dismissed || evaluation.verdict === "pass") return [];
  return Object.entries(findings).flatMap(([tag, finding]) => {
    if (!evaluation.tags.includes(tag)) return [];
    const out = evaluation.recommended_out_sec;
    return [{
      ...finding,
      detail: tag === "tail_decay" && out != null ? "eval_tail_at" as const : finding.detail,
    }];
  });
}

function FindingBadge({ label }: { label: Finding["label"] }) {
  const { t } = useTranslation("dashboard");
  return <span className="rounded-md bg-warn/15 px-1.5 py-0.5 text-xs text-warn">{t(label)}</span>;
}

export function MediaInspectionBadge({ evaluation, showFindings = true }: { evaluation?: MediaEvaluation; showFindings?: boolean }) {
  const { t } = useTranslation("dashboard");
  if (!evaluation) return null;
  return <>
    {evaluation.auto_selected && <span className="rounded-md bg-primary/15 px-1.5 py-0.5 text-xs">{t("eval_auto_selected")}</span>}
    {showFindings && buildInspectionFindings(evaluation).map(({ label }) => <FindingBadge key={label} label={label} />)}
  </>;
}

interface InspectionProps {
  evaluation?: EvaluationFlag;
  subject?: string;
  disabled?: boolean;
  onDismiss: (evaluation: EvaluationFlag) => Promise<unknown>;
  trimAction?: {
    recommendedOutSec: number;
    disabled?: boolean;
    onApply: () => void;
  };
}

export function MediaInspectionCard({ evaluation, subject, disabled, onDismiss, trimAction }: InspectionProps) {
  const { t } = useTranslation("dashboard");
  const [busy, setBusy] = useState(false);
  if (!evaluation) return null;
  if (evaluation.evaluation_state === "pending") {
    return <div role="status" className="flex items-center gap-2 rounded-lg bg-muted/45 px-2.5 py-1.5 text-xs text-muted-foreground ring-1 ring-border/50">
      <span aria-hidden className="size-1.5 rounded-full bg-current motion-safe:animate-pulse" />
      {t("eval_pending")}
    </div>;
  }
  if (evaluation.dismissed || evaluation.verdict === "pass") return null;
  const out = evaluation.recommended_out_sec;
  const seconds = out == null ? undefined : mediaSeconds(out);
  const dismiss = async () => {
    setBusy(true);
    try {
      await onDismiss(evaluation);
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  return <div className="@container flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg bg-muted/55 px-2.5 py-1.5 text-xs ring-1 ring-border/60">
    <TriangleAlert className="size-3.5 shrink-0 text-warn" aria-hidden />
    {subject && <span className="font-medium text-foreground">{subject}</span>}
    <span className="font-mono text-muted-foreground">v{evaluation.version}</span>
    {trimAction ? (
      <span className="text-foreground">{t("eval_tail_short", { seconds })}</span>
    ) : buildInspectionFindings(evaluation).map(({ label, detail }) => (
      <span key={label} className="inline-flex min-w-0 flex-1 basis-40 flex-wrap items-center gap-x-1.5 gap-y-0.5">
        <FindingBadge label={label} />
        <span className="min-w-24 flex-1 text-subtle-foreground">{t(detail, { seconds })}</span>
      </span>
    ))}
    <div className="ml-auto flex shrink-0 items-center gap-1">
      {trimAction && (
        <Button type="button" size="xs" variant="secondary" disabled={busy || trimAction.disabled}
          onClick={trimAction.onApply}><Scissors aria-hidden />{t("eval_trim", { seconds: mediaSeconds(trimAction.recommendedOutSec) })}</Button>
      )}
      <Button type="button" size="xs" variant="ghost" disabled={disabled || busy}
        onClick={() => void dismiss()}>{t("eval_dismiss")}</Button>
    </div>
  </div>;
}
