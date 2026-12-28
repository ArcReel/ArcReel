import { useTranslation } from "react-i18next";
import type { EvaluationFlag, MediaEvaluation } from "@/types/media-evaluation";

interface Props {
  evaluation?: MediaEvaluation | EvaluationFlag | null;
  pending?: boolean;
  prefix?: string;
}

export function MediaScoreBadge({ evaluation, pending, prefix }: Props) {
  const { t } = useTranslation("dashboard");
  const label = prefix ? prefix + " " : "";
  if (pending || (evaluation && "evaluation_state" in evaluation && evaluation.evaluation_state === "pending")) {
    return <span role="status" className="inline-flex items-center gap-1 rounded-md bg-muted px-1.5 py-0.5 text-xs whitespace-nowrap text-muted-foreground">
      <span aria-hidden className="size-1.5 rounded-full bg-current motion-safe:animate-pulse" />
      {label}{t("eval_pending")}
    </span>;
  }
  if (!evaluation || typeof evaluation.score !== "number") return null;
  const score = Math.round(evaluation.score);
  const color = score >= 75 ? "bg-emerald-500/12 text-emerald-700 dark:text-emerald-400"
    : score >= 55 ? "bg-muted text-muted-foreground" : "bg-warn/15 text-warn";
  const title = [
    t("eval_score_hint"),
    evaluation.low_confidence && t("eval_uncertain"),
    evaluation.coverage?.speech_state === "unchecked" && t("eval_audio_unchecked"),
  ].filter(Boolean).join(" ");
  return <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap">
    <span title={title} className={`rounded-md px-1.5 py-0.5 text-xs tabular-nums ${color}`}>
      {label}{t("eval_score", { score })}
    </span>
    {evaluation.auto_selected && <span className="rounded-md bg-primary/15 px-1.5 py-0.5 text-xs text-primary">{t("eval_auto_selected")}</span>}
  </span>;
}
