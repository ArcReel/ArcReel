import { useTranslation } from "react-i18next";

export function CandidateCount({ count, change, disabled }: {
  count: number; change: (value: number) => void; disabled?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  return <select aria-label={t("candidate_count")} title={t("candidate_count")} value={count}
    disabled={disabled} onChange={e => change(Number(e.target.value))}
    className="focus-ring h-8 shrink-0 rounded-lg border bg-background px-1.5 text-xs text-foreground tabular-nums disabled:opacity-60">
    {Array.from({ length: 8 }, (_, i) => <option key={i} value={i + 1}>×{i + 1}</option>)}
  </select>;
}

export function CandidateEstimate({ targets, count, calls, cost }: {
  targets: number; count: number; calls: number; cost: string;
}) {
  const { t } = useTranslation("dashboard");
  return <dl aria-live="polite" className="flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums">
    {([[t("candidate_targets"), targets], [t("candidate_count"), count], [t("candidate_calls"), calls],
      [t("candidate_cost"), cost]] as const).map(([label, value]) =>
      <div key={label} className="flex items-baseline gap-1"><dt className="text-muted-foreground">{label}</dt><dd>{value}</dd></div>)}
  </dl>;
}
